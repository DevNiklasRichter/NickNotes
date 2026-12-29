"""Leser fuer Evernote-Exporte (`.enex`, eine Datei je Notizbuch).

ENEX-Dateien koennen mehrere GB gross sein. Durchgang 1 merkt sich je Notiz nur Kopfdaten und die
Position in der Datei, Durchgang 2 liest genau diese Stelle. Anhaenge werden stueckweise in
Temporaerdateien dekodiert.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import mimetypes
import re
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlsplit
from xml.parsers import expat

from .archive import resolve_source_paths
from .html_markdown import (
    Block,
    HtmlConverter,
    HtmlHooks,
    Node,
    code_block,
    escape_inline,
    escape_line_starts,
    join_blocks,
    parse_html,
)
from .model import (
    ImportedAsset,
    ImportedNote,
    ImportPreview,
    ImportValidationError,
    LinkPlaceholders,
    NoteHead,
    ProgressCallback,
    tag_token,
)
from ..vault import VaultManager
from ...config import (
    IMPORT_MAX_ATTACHMENT_BYTES,
    IMPORT_MAX_ENEX_BYTES,
    IMPORT_MAX_ENEX_SOURCES,
    IMPORT_MAX_NOTE_BYTES,
)

_CHUNK_BYTES = 1024 * 1024
_MAX_CONTENT_CHARS = 4 * IMPORT_MAX_NOTE_BYTES  # markup is much larger than the resulting text
_MAX_FIELD_CHARS = 10_000
_MAX_RESTARTS = 100
_NOTE_START = re.compile(rb"<note[\s>]")
_PREFIX = b"<en-export>"

_ENCRYPTED = "(Verschlüsselter Abschnitt – nicht importiert)"
_DONE_STATUS = {"completed", "closed"}
# `guess_extension` differs between systems for the common ones.
_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "application/pdf": ".pdf", "audio/wav": ".wav", "audio/amr": ".amr"}


def _xml_parser() -> Any:
    """A parser that never expands entities: an internal DTD subset is refused, an external one never loaded."""
    parser = expat.ParserCreate()

    def doctype(_name: str, _system: str | None, _public: str | None, has_internal_subset: int) -> None:
        if has_internal_subset:
            raise ImportValidationError("import.xml_entities", "Die XML-Datei definiert eigene Entities und wird nicht gelesen.")

    parser.StartDoctypeDeclHandler = doctype
    parser.buffer_text = True
    return parser


@dataclass
class _Head:
    path: Path
    start: int
    end: int
    title: str
    created: str
    resources: int
    tags: list[str]
    source_id: str = ""


@dataclass
class _Resource:
    mime: str = ""
    name: str = ""
    path: Path | None = None
    md5: str = ""
    broken: bool = False


@dataclass
class _Note:
    content: list[str] = field(default_factory=list)
    content_chars: int = 0
    title: str = ""
    created: str = ""
    updated: str = ""
    source_url: str = ""
    author: str = ""
    tags: list[str] = field(default_factory=list)
    resources: list[_Resource] = field(default_factory=list)
    tasks: list[dict[str, str]] = field(default_factory=list)


class _Decoder:
    """Base64 in pieces; hashes everything, keeps at most one byte more than an attachment may have."""

    def __init__(self, target: BinaryIO):
        self.target = target
        self.hash = hashlib.md5(usedforsecurity=False)
        self.pending = ""
        self.size = 0
        self.padded = False
        self.broken = False

    def feed(self, text: str) -> None:
        if self.broken:
            return
        clean = self.pending + "".join(text.split())
        usable = len(clean) - len(clean) % 4
        self.pending = clean[usable:]
        chunk = clean[:usable]
        if not chunk:
            return
        try:
            if self.padded:
                raise binascii.Error("data after padding")
            data = base64.b64decode(chunk, validate=True)
        except (binascii.Error, ValueError):
            self.broken = True
            return
        self.padded = chunk.endswith("=")
        self.hash.update(data)
        room = IMPORT_MAX_ATTACHMENT_BYTES + 1 - self.size
        if room > 0:
            self.target.write(data[:room])
            self.size += min(room, len(data))


class EvernoteReader:
    kind = source = "evernote"
    label = "Evernote"
    noun = "Notiz"
    plural = "Notizen"

    def __init__(
        self,
        source_paths: list[str],
        options: Any,
        vault: VaultManager,
        progress_callback: ProgressCallback | None = None,
    ):
        self.source_paths = source_paths
        self.vault = vault
        self.progress_callback = progress_callback
        self.links = LinkPlaceholders()
        self.warnings: list[str] = []
        self._heads: dict[str, _Head] = {}
        self._titles: dict[str, list[str]] = {}  # casefolded title -> source ids
        self._temp: tempfile.TemporaryDirectory[str] | None = None

    def check_ready(self) -> None:
        self._sources()

    def close(self) -> None:
        if self._temp is not None:
            self._temp.cleanup()
            self._temp = None

    def preview(self) -> ImportPreview:
        sources = self._sources()
        self._scan()
        tags = {tag_token(tag) for head in self._heads.values() for tag in head.tags}
        advice = "Wähle alle Notizbücher zusammen aus, damit Links zwischen ihnen aufgelöst werden."
        return ImportPreview(
            sources=[str(path) for path in sources],
            notes=len(self._heads),
            attachments=sum(head.resources for head in self._heads.values()),
            tags=len(tags - {""}),
            warnings=[*self.warnings[:200], advice],
            source_name=self.label,
        )

    def notes(self) -> Iterator[NoteHead]:
        self._scan()
        for head in self._heads.values():
            yield NoteHead(head.source_id, head.title, tuple(part for part in head.path.stem.split("@@@") if part))

    # -- pass 1 ----------------------------------------------------------------

    def _sources(self) -> list[Path]:
        paths = resolve_source_paths(
            self.source_paths,
            vault_path=self.vault.vault_path,
            extensions={".enex"},
            file_hint="ENEX-Dateien",
            max_sources=IMPORT_MAX_ENEX_SOURCES,
            max_bytes=IMPORT_MAX_ENEX_BYTES,
        )
        # The order of selection must not change which of two equal notes gets which id.
        return sorted(paths, key=lambda path: (path.stem.casefold(), str(path).casefold()))

    def _scan(self) -> None:
        self._heads = {}
        self._titles = {}
        self.warnings = []
        paths = self._sources()
        total = max(1, sum(path.stat().st_size for path in paths))
        seen: dict[str, int] = {}
        done = 0
        for path in paths:
            notebook = path.stem
            for head in self._scan_file(path, done, total):
                key = "\0".join((notebook.casefold(), head.title, head.created))
                seen[key] = seen.get(key, 0) + 1
                head.source_id = hashlib.sha256(f"{key}\0{seen[key]}".encode()).hexdigest()
                self._heads[head.source_id] = head
                self._titles.setdefault(_title_key(head.title), []).append(head.source_id)
            done += path.stat().st_size

    def _scan_file(self, path: Path, done: int, total: int) -> list[_Head]:
        heads: list[_Head] = []
        position = 0
        restarts = 0
        with path.open("rb") as stream:
            declaration = stream.read(200)
            encoding = re.search(rb"encoding=[\"']([A-Za-z0-9_-]+)", declaration)
            if declaration[:2] in {b"\xff\xfe", b"\xfe\xff"} or (encoding and encoding.group(1).lower() not in {b"utf-8", b"us-ascii"}):
                raise ImportValidationError("import.enex.encoding", f"„{path.name}“ ist nicht in UTF-8 gespeichert.")
            while True:
                failed = self._scan_from(stream, path, position, heads, done, total)
                if failed is None:
                    return heads
                line, search_from, title = failed
                position = -1 if restarts >= _MAX_RESTARTS else _find_note(stream, search_from)
                restarts += 1
                where = f"Notiz „{title}“" if title else f"Zeile {line}" if line else "eine Stelle"
                if position < 0:
                    self.warnings.append(
                        f"„{path.name}“ ist ab hier beschädigt oder unvollständig: {where}. "
                        f"{'1 Notiz' if len(heads) == 1 else f'{len(heads)} Notizen'} davor {'wird' if len(heads) == 1 else 'werden'} übernommen, "
                        "der Rest der Datei fehlt."
                    )
                    return heads
                self.warnings.append(f"„{path.name}“: {where} ist beschädigt und wird nicht übernommen.")

    def _scan_from(
        self, stream: BinaryIO, path: Path, position: int, heads: list[_Head], done: int, total: int
    ) -> tuple[int, int, str] | None:
        """Parses from `position` to the end. After an XML error: line, where to go on, title."""
        parser = _xml_parser()
        prefix = _PREFIX if position else b""
        stream.seek(position)
        depth = 0
        current: _Head | None = None
        collecting: str | None = None
        text: list[str] = []
        fed = 0  # bytes handed to the parser before the current chunk

        def offset() -> int:
            # The index may be a 32 bit value; it is always close to what has been fed.
            delta = (parser.CurrentByteIndex - fed + 2**31) % 2**32 - 2**31
            return position + fed + delta - len(prefix)

        def collect(value: str) -> None:
            if sum(map(len, text)) < _MAX_FIELD_CHARS:
                text.append(value)

        def start(name: str, _attributes: dict[str, str]) -> None:
            nonlocal depth, current, collecting
            depth += 1
            if depth == 1 and name != "en-export":
                raise ImportValidationError("import.enex.not_enex", f"„{path.name}“ ist keine Evernote-Exportdatei.")
            if depth == 2 and name == "note":
                current = _Head(path, offset(), 0, "", "", 0, [])
            elif depth == 3 and current is not None:
                if name == "resource":
                    current.resources += 1
                elif name in {"title", "created", "tag"}:
                    collecting = name
                    parser.CharacterDataHandler = collect

        def end(name: str) -> None:
            nonlocal depth, current, collecting
            depth -= 1
            if collecting == name and depth == 2 and current is not None:
                value = " ".join("".join(text).split())
                if name == "title":
                    current.title = value
                elif name == "created":
                    current.created = value
                elif value:
                    current.tags.append(value)
                text.clear()
                collecting = None
                parser.CharacterDataHandler = None
            elif depth == 1 and name == "note" and current is not None:
                current.end = offset()
                current.title = current.title or "Unbenannt"
                heads.append(current)
                current = None

        parser.StartElementHandler = start
        parser.EndElementHandler = end
        reported = 0
        try:
            if prefix:
                parser.Parse(prefix, False)
                fed = len(prefix)
            while True:
                chunk = stream.read(_CHUNK_BYTES)
                parser.Parse(chunk, not chunk)
                fed += len(chunk)
                if not chunk:
                    return None
                reported += 1
                if reported % 16 == 0:
                    self._progress("Notizbücher werden gelesen ...", done + stream.tell(), total, path.name)
        except expat.ExpatError as exc:
            failed_at = position + max(0, parser.ErrorByteIndex - len(prefix))
            search_from = current.start + 1 if current is not None else max(position + 1, failed_at)
            return 0 if position else exc.lineno, search_from, current.title if current else ""

    def _progress(self, phase: str, processed: int, total: int, current_path: str | None) -> None:
        if self.progress_callback:
            self.progress_callback(phase, processed, total, current_path)

    # -- pass 2 ----------------------------------------------------------------

    def load(self, head: NoteHead) -> ImportedNote:
        entry = self._heads[head.source_id]
        self.close()  # attachments of the previous note
        self._temp = tempfile.TemporaryDirectory(prefix="nn-enex-")
        note = self._read_note(entry, Path(self._temp.name))
        if note.content_chars > _MAX_CONTENT_CHARS:
            raise ValueError("Der Notizinhalt ist zu groß.")
        warnings: list[str] = []
        extra: dict[str, Any] = {}

        created = _time(note.created)
        updated = _time(note.updated)
        for name, raw, parsed in (("created", note.created, created), ("updated", note.updated, updated)):
            if raw and parsed is None:
                extra[f"evernote_{name}"] = raw
                warnings.append(f"Die Zeitangabe „{raw}“ ist nicht lesbar und wurde unverändert übernommen.")
        if note.source_url:
            extra["evernote_source_url"] = note.source_url
        if note.author:
            extra["evernote_author"] = note.author
        tags: list[tuple[str, str, str]] = []
        unusable: list[str] = []
        for tag in note.tags:
            if tag_token(tag):
                tags.append(("topic", tag, tag))
            else:
                unusable.append(tag)
        if unusable:  # no tag possible, e.g. for Japanese text: the value must not get lost
            extra["evernote_tags"] = unusable

        assets: dict[str, ImportedAsset] = {}
        images: set[str] = set()
        names: dict[str, str] = {}
        for resource in note.resources:
            name = _file_name(resource)
            if resource.broken or resource.path is None:
                warnings.append(f"Anhang „{name}“ ist beschädigt (Base64) und wurde nicht übernommen.")
                continue
            path = resource.path
            assets.setdefault(resource.md5, ImportedAsset(resource.md5, name, lambda path=path: path.open("rb")))
            names.setdefault(resource.md5, name)
            if resource.mime.startswith("image/"):
                images.add(resource.md5)

        hooks = _EnmlHooks(self, assets, names, images, note.tasks, Path(self._temp.name))
        document = parse_html("".join(note.content))
        _prepare(document)
        converter = HtmlConverter(hooks)
        blocks = converter.blocks(document.children)
        orphans = [task for task in note.tasks if task.get("taskgroupnotelevelid", "") not in hooks.placed]
        if orphans:
            blocks.append(Block("list", "\n".join(hooks.task_line(task) for task in _sorted_tasks(orphans))))
        attached = [key for key in assets if key not in hooks.used]
        blocks.extend(Block("text", self.links.asset(key, names.get(key, "Anhang"), image=key in images)) for key in attached)

        return ImportedNote(
            source_id=head.source_id,
            title=entry.title,
            folder=head.folder,
            body=join_blocks(blocks),
            created=created,
            updated=updated or created,
            tags=tags,
            extra=extra,
            assets=list(assets.values()),
            warnings=[f"Notiz „{entry.title}“: {warning}" for warning in [*warnings, *hooks.warnings]],
        )

    def _read_note(self, entry: _Head, folder: Path) -> _Note:
        note = _Note()
        path: list[str] = []
        text: list[str] = []
        task: dict[str, str] = {}
        resource: _Resource | None = None
        decoder: _Decoder | None = None
        parser = _xml_parser()

        def data(value: str) -> None:
            if decoder is not None and path[-1] == "data":
                decoder.feed(value)
            elif path[-1] == "content":
                note.content_chars += len(value)
                if note.content_chars <= _MAX_CONTENT_CHARS:
                    note.content.append(value)
            elif sum(map(len, text)) < _MAX_FIELD_CHARS:
                text.append(value)

        def start(name: str, _attributes: dict[str, str]) -> None:
            nonlocal resource, decoder, task
            path.append(name)
            text.clear()
            if len(path) == 2 and name == "resource":
                resource = _Resource()
            elif len(path) == 2 and name == "task":
                task = {}
            elif len(path) == 3 and name == "data" and resource is not None:
                resource.path = folder / f"{len(note.resources)}.bin"
                decoder = _Decoder(resource.path.open("wb"))

        def end(name: str) -> None:
            nonlocal resource, decoder
            value = "".join(text).strip()
            parent = path[-2] if len(path) > 1 else ""
            depth = len(path)
            path.pop()
            text.clear()
            if depth == 2:
                if name == "title":
                    note.title = value
                elif name == "created":
                    note.created = value
                elif name == "updated":
                    note.updated = value
                elif name == "tag" and value:
                    note.tags.append(" ".join(value.split()))
                elif name == "resource" and resource is not None:
                    note.resources.append(resource)
                    resource = None
                elif name == "task":
                    note.tasks.append(task)
            elif parent == "note-attributes":
                if name == "source-url":
                    note.source_url = value
                elif name == "author":
                    note.author = value
            elif name == "data" and decoder is not None and resource is not None:
                decoder.target.close()
                resource.md5 = decoder.hash.hexdigest()
                resource.broken = decoder.broken or bool(decoder.pending) or decoder.size == 0
                decoder = None
            elif resource is not None and name == "mime":
                resource.mime = value.lower()
            elif resource is not None and parent == "resource-attributes" and name == "file-name":
                resource.name = value
            elif parent == "task":
                task[name.lower()] = value

        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.CharacterDataHandler = data
        try:
            with entry.path.open("rb") as stream:
                stream.seek(entry.start)
                remaining = entry.end - entry.start
                while remaining > 0:
                    chunk = stream.read(min(_CHUNK_BYTES, remaining))
                    if not chunk:
                        raise ValueError("Die Datei wurde während des Imports verändert.")
                    remaining -= len(chunk)
                    parser.Parse(chunk, False)
                parser.Parse(b"</note>", True)
        except expat.ExpatError as exc:
            raise ValueError(f"Die Notiz ist nicht lesbar: {expat.ErrorString(exc.code)}") from exc
        finally:
            if decoder is not None:
                decoder.target.close()
        return note

    def note_link(self, label: str) -> str | None:
        """Evernote links carry an id that is nowhere in the export; only a unique title identifies the target."""
        matches = self._titles.get(_title_key(label), [])
        return self.links.note(matches, label) if len(matches) == 1 else None


class _EnmlHooks(HtmlHooks):
    def __init__(
        self,
        reader: EvernoteReader,
        assets: dict[str, ImportedAsset],
        names: dict[str, str],
        images: set[str],
        tasks: list[dict[str, str]],
        folder: Path,
    ):
        self.reader = reader
        self.assets = assets
        self.names = names
        self.images = images
        self.tasks: dict[str, list[dict[str, str]]] = {}
        for task in tasks:
            self.tasks.setdefault(task.get("taskgroupnotelevelid", ""), []).append(task)
        self.folder = folder
        self.used: set[str] = set()
        self.placed: set[str] = set()
        self.warnings: list[str] = []

    def block(self, node: Node, converter: HtmlConverter) -> list[Block] | None:
        style = _style(node)
        if "--en-task-group:true" in style:
            group = re.search(r"--en-id:([^;]+)", node.attrs.get("style", ""))
            key = group.group(1).strip() if group else ""
            tasks = self.tasks.get(key, [])
            if key in self.placed or not tasks:
                return []
            self.placed.add(key)
            return [Block("list", "\n".join(self.task_line(task) for task in _sorted_tasks(tasks)))]
        if "-en-codeblock:true" in style:
            lines = [(child if isinstance(child, str) else child.text()).rstrip("\n") for child in node.children]
            content = "\n".join(line for line in lines).strip("\n").replace("\xa0", " ")
            language = re.search(r"--en-codeblocklanguage:([a-z0-9+#.-]+)(?:;|$)", style)
            name = language.group(1) if language and language.group(1) != "plaintext" else ""
            return [Block("fence", code_block(content, name))] if content else []
        if any(isinstance(child, Node) and child.tag == "en-todo" for child in node.children):
            return self._todo_lines(node, converter)
        if node.tag == "div" and not node.has_block:  # Evernote keeps every line in its own <div>
            text = converter.inline(node.children)
            return [Block("line", escape_line_starts(text)) if text else Block("break", "")]
        return None

    def _todo_lines(self, node: Node, converter: HtmlConverter) -> list[Block]:
        """Old checklists: every `<en-todo>` starts a line, a `<br>` ends it."""
        blocks: list[Block] = []
        segment: list[Node | str] = []
        ticked: bool | None = None

        def flush() -> None:
            nonlocal ticked
            if ticked is None:
                blocks.extend(converter.blocks(segment))
            else:
                text = " ".join(converter.inline(segment).split())
                blocks.append(Block("list", f"- [{'x' if ticked else ' '}] {text}".rstrip()))
            segment.clear()
            ticked = None

        for child in node.children:
            if isinstance(child, Node) and child.tag == "en-todo":
                flush()
                ticked = child.attrs.get("checked", "").lower() == "true"
            elif isinstance(child, Node) and (child.tag == "br" or child.has_block or child.tag in {"div", "ul", "ol", "table"}):
                flush()
                if child.tag != "br":
                    segment.append(child)
                    flush()
            else:
                segment.append(child)
        flush()
        return blocks

    def task_line(self, task: dict[str, str]) -> str:
        done = task.get("taskstatus", "").lower() in _DONE_STATUS
        title = escape_inline(" ".join(task.get("title", "").split()))
        line = f"- [{'x' if done else ' '}] {title}".rstrip()
        due = task.get("duedate", "")
        moment = _time(due)
        if moment:
            return f"{line} @{moment.date().isoformat()}"
        return f"{line} (fällig: {escape_inline(due)})" if due else line

    def checkbox(self, item: Node) -> bool | None:
        if "data-todo" in item.attrs:
            return item.attrs["data-todo"] == "true"
        checked = re.search(r"--en-checked:(true|false)", _style(item))
        return checked.group(1) == "true" if checked else None

    def inline(self, node: Node, converter: HtmlConverter) -> str | None:
        if node.tag == "en-media":
            return self._media(node.attrs.get("hash", "").strip().lower())
        if node.tag == "en-todo":  # in a place where no to-do line is possible, e.g. a heading
            return "☑ " if node.attrs.get("checked", "").lower() == "true" else "☐ "
        if node.tag == "en-crypt":
            warning = "Ein verschlüsselter Abschnitt wurde nicht übernommen."
            if warning not in self.warnings:
                self.warnings.append(warning)
            return f"*{_ENCRYPTED}*"
        return None

    def _media(self, key: str) -> str:
        self.used.add(key)
        name = self.names.get(key, "Anhang")
        return self.reader.links.asset(key, name, image=key in self.images)

    def link(self, href: str, label: str) -> str | None:
        try:
            parts = urlsplit(href)
        except ValueError:
            return None
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").lower()
        shared = scheme in {"http", "https"} and host == "www.evernote.com" and parts.path.startswith(("/shard/", "/l/"))
        if scheme != "evernote" and not shared:
            return None
        resolved = self.reader.note_link(label)
        if resolved:
            return resolved
        if shared:
            return None  # still a working web address
        self.warnings.append(f"Notizlink „{label}“ lässt sich nicht eindeutig zuordnen und steht als Text in der Notiz.")
        return escape_inline(label)

    def image(self, src: str, alt: str) -> str | None:
        match = re.match(r"data:(image/[a-z0-9.+-]+);base64,", src, re.IGNORECASE)
        if not match:
            return None
        path = self.folder / f"data{len(self.assets)}.bin"
        with path.open("wb") as target:
            decoder = _Decoder(target)
            decoder.feed(src[match.end():])
        if decoder.broken or decoder.pending or not decoder.size:
            self.warnings.append("Ein eingebettetes Bild ist beschädigt und wurde nicht übernommen.")
            return ""
        key = decoder.hash.hexdigest()
        name = alt.strip() or "Bild"
        name = name if Path(name).suffix else f"{name}{_extension(match.group(1).lower())}"
        self.assets.setdefault(key, ImportedAsset(key, name, lambda: path.open("rb")))
        self.used.add(key)
        return self.reader.links.asset(key, alt.strip() or name, image=True)


def _prepare(document: Node) -> None:
    """Removes ciphertext and moves `<en-todo>` to where the converter looks for it."""
    removed: set[Node] = set()
    before: dict[Node, list[Node]] = {}
    changed: set[Node] = set()
    for node in document.walk():
        if node.tag == "en-crypt":
            # Also for places that read the plain text, such as code blocks: nothing of the secret may stay.
            node.attrs = {}
            node.children = [_ENCRYPTED]
        elif node.tag == "en-todo" and node.parent is not None:
            item: Node | None = node.parent
            while item is not None and item.tag != "li":
                item = item.parent
            if item is not None:
                item.attrs["data-todo"] = "true" if node.attrs.get("checked", "").lower() == "true" else "false"
                removed.add(node)
                changed.add(node.parent)
                continue
            # "<span><en-todo/>Text</span>": the box belongs in front of the outermost inline element.
            outer = node
            while outer.parent is not None and outer.parent.tag not in {"div", "p", "en-note", "td", ""}:
                outer = outer.parent
            if outer is not node and outer.parent is not None:
                removed.add(node)
                before.setdefault(outer, []).append(node)
                changed.update((node.parent, outer.parent))
    # Each list of children is rebuilt once; moving one box at a time would be quadratic.
    for parent in changed:
        children: list[Node | str] = []
        for child in parent.children:
            if isinstance(child, Node):
                for moved in before.get(child, []):
                    moved.parent = parent
                    children.append(moved)
                if child in removed:
                    continue
            children.append(child)
        parent.children = children


def _style(node: Node) -> str:
    return "".join(node.attrs.get("style", "").split()).lower()


def _title_key(title: str) -> str:
    return " ".join(title.replace("\xa0", " ").split()).casefold()


def _sorted_tasks(tasks: list[dict[str, str]]) -> list[dict[str, str]]:
    return sorted(tasks, key=lambda task: task.get("sortweight", ""))


def _time(value: str) -> datetime | None:
    """`20241009T162241Z` (UTC) in local time; anything else is not guessed."""
    if not re.fullmatch(r"\d{8}T\d{6}Z", value):
        return None
    try:
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def _extension(mime: str) -> str:
    return _EXTENSIONS.get(mime) or mimetypes.guess_extension(mime) or ".bin"


def _file_name(resource: _Resource) -> str:
    name = resource.name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name:
        name = "Bild" if resource.mime.startswith("image/") else "Anhang"
    if resource.mime.startswith("image/") and "?" in name:  # web clips: "logo.png?width=120"
        name = name.split("?", 1)[0] or "Bild"
    return name if Path(name).suffix else f"{name}{_extension(resource.mime)}"


def _find_note(stream: BinaryIO, position: int) -> int:
    """Position of the next `<note>`, or -1."""
    stream.seek(position)
    overlap = b""
    while chunk := stream.read(_CHUNK_BYTES):
        data = overlap + chunk
        match = _NOTE_START.search(data)
        if match:
            return stream.tell() - len(data) + match.start()
        overlap = data[-5:]
    return -1
