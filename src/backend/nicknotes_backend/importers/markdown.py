"""Leser fuer Obsidian-Vaults und Markdown-Ordner (auch Exporte aus Joplin, Bear, Typora, Apple Notes)."""
from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .archive import SourceEntry, SourceReader, resolve_source_paths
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
from ..markdown_io import MarkdownFormatError, parse_markdown_text
from ..markdown_syntax import prose_text
from ..vault import MEDIA_IMAGE_EXTENSIONS, VaultManager
from ...config import IMPORT_MAX_NOTE_BYTES

_IMAGE_SUFFIXES = MEDIA_IMAGE_EXTENSIONS | {".jpeg"}
# Formats without a NickNotes counterpart; counted and reported.
_UNSUPPORTED_SUFFIXES = (".canvas", ".base", ".excalidraw.md")
# A link to a missing file with one of these endings is a missing attachment, not a missing note.
_ATTACHMENT_SUFFIXES = _IMAGE_SUFFIXES | {
    ".pdf", ".zip", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".txt", ".csv", ".json",
    ".mp3", ".m4a", ".wav", ".ogg", ".mp4", ".mov", ".webm", ".mkv", ".tif", ".tiff", ".heic",
}
_DATE_KEYS = {"created": ("created", "created_at", "date"), "updated": ("updated", "updated_at", "modified")}

_FENCE = re.compile(r"^((?:[ \t]*>)*)[ \t]*(`{3,}|~{3,})")
_TOKEN = re.compile(
    r"(?P<code>(?<!`)(`+)(?!`)(?:(?!\n[ \t]*\n).)+?(?<!`)\2(?!`))"
    r"|(?P<comment>%%.*?%%)"
    r"|(?P<math>\$\$.*?\$\$)"
    r"|(?P<wiki>(?P<embed>!?)\[\[(?P<inner>[^\[\]\n]+)\]\])"
    r"|(?P<link>(?P<bang>!?)\[(?P<label>(?:[^\[\]\n]|\[[^\[\]\n]*\])*)\]"
    r"\((?P<dest><[^<>\n]*>|(?:[^()\n]|\([^()\n]*\))+?)(?P<title>[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*'))?\))"
    # Also HTML tags: a "#fff" in a style attribute is not a tag.
    r"|(?P<url><[a-zA-Z][\w+.-]*:[^<>\s]*>|</?[a-zA-Z][^<>\n]*>|(?<![\w+.-])[a-zA-Z][\w+.-]*://[^\s<>\[\]]+)"
    r"|(?<!\S)#(?P<tag>[\w/\-]+)",
    re.DOTALL,
)
_CUSTOM_CHECKBOX = re.compile(r"^((?:[ \t]*>)*[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+)\[([^ xX\]\n])\](?=[ \t]|$)", re.MULTILINE)
_TASKS_DUE = re.compile(
    r"^((?:[ \t]*>)*[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+\[[ xX]\][^\n]*?)\U0001F4C5\ufe0f?[ \t]*(\d{4}-\d{2}-\d{2})",
    re.MULTILINE,
)


@dataclass
class _Note:
    entry: SourceEntry
    path: str  # relative to the source folder
    title: str
    aliases: list[str]


@dataclass
class _Converted:
    body: str
    assets: dict[str, SourceEntry] = field(default_factory=dict)
    body_tags: dict[tuple[str, str], str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


class MarkdownReader:
    kind = "markdown"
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
        # Set from the folder content: a vault with `.obsidian/` is an Obsidian vault.
        self.source, self.label = "markdown", "Markdown"
        self._files = SourceReader()
        self._root_name = ""
        self._read_warnings: list[str] = []  # per note; reported again by load()
        self._notes: dict[str, _Note] = {}  # source id -> note
        self._by_path: dict[str, str] = {}  # lowercase relative path -> source id
        self._note_names: dict[str, list[str]] = {}  # lowercase file name without .md -> paths
        self._aliases: dict[str, list[str]] = {}  # lowercase alias -> paths
        self._attachments: dict[str, SourceEntry] = {}  # lowercase relative path -> entry
        self._attachment_names: dict[str, list[str]] = {}

    def check_ready(self) -> None:
        self._root()

    def close(self) -> None:
        self._files.close()

    def preview(self) -> ImportPreview:
        root = self._root()
        attachments, tags = self._scan()
        return ImportPreview(
            sources=[str(root)],
            notes=len(self._notes),
            attachments=attachments,
            tags=tags,
            warnings=[*self.warnings, *self._read_warnings],
            source_name=self.label,
        )

    def notes(self) -> Iterator[NoteHead]:
        self._scan()
        for source_id, note in self._notes.items():
            yield NoteHead(source_id, note.title, tuple(note.path.split("/")[:-1]))

    def load(self, head: NoteHead) -> ImportedNote:
        note = self._notes[head.source_id]
        meta, body, warnings = self._read(note.entry, note.path)
        converted = self._convert(body, note)
        extra = dict(meta)
        extra.pop("title", None)
        tags = self._frontmatter_tags(extra.pop("tags", None), extra.pop("tag", None))
        created = self._date(extra, "created") or self._file_time(note.entry.created)
        updated = self._date(extra, "updated") or self._file_time(note.entry.modified)
        return ImportedNote(
            source_id=head.source_id,
            title=head.title,
            folder=head.folder,
            body=converted.body,
            created=created,
            updated=updated or created,
            tags=tags,
            body_tags=[(group, tag, name) for (group, tag), name in converted.body_tags.items()],
            extra=extra,
            assets=[
                ImportedAsset(key, posixpath.basename(entry.name), entry.open) for key, entry in converted.assets.items()
            ],
            warnings=[f"Notiz „{note.path}“: {warning}" for warning in [*warnings, *converted.warnings]],
        )

    # -- source ----------------------------------------------------------------

    def _root(self) -> Path:
        paths = resolve_source_paths(
            self.source_paths, vault_path=self.vault.vault_path, extensions=set(), file_hint="Ordner", allow_directories=True
        )
        if len(paths) > 1 or not paths[0].is_dir():
            raise ImportValidationError("import.one_folder", "Bitte genau einen Ordner auswählen.")
        return paths[0]

    def _scan(self) -> tuple[int, int]:
        """Reads every note once: titles and aliases for the links, referenced files and tags for the preview."""
        root = self._root()
        if (root / ".obsidian").is_dir():
            self.source, self.label = "obsidian", "Obsidian"
        self._root_name = root.name or "Ordner"
        self._files.add_folder(root, skip=lambda name, is_dir: name.startswith(".") or (is_dir and name == "node_modules"))

        unsupported: dict[str, int] = {}
        entries: list[SourceEntry] = []
        for entry in self._files.entries:
            lower = entry.name.lower()
            suffix = next((item for item in _UNSUPPORTED_SUFFIXES if lower.endswith(item)), "")
            if suffix:
                unsupported[suffix] = unsupported.get(suffix, 0) + 1
            if lower.endswith(".md"):
                if suffix != ".excalidraw.md":
                    entries.append(entry)
                continue
            self._attachments[lower] = entry
            self._attachment_names.setdefault(posixpath.basename(lower), []).append(lower)

        parsed: dict[str, tuple[dict[str, Any], str]] = {}
        for index, entry in enumerate(entries, start=1):
            if index % 100 == 0:
                self._progress("Notizen werden gelesen ...", index, len(entries), entry.name)
            stem = posixpath.basename(entry.name)[:-3]
            try:
                meta, body, warnings = self._read(entry, entry.name)
            except (OSError, ValueError, ImportValidationError) as exc:
                self.warnings.append(f"Notiz „{entry.name}“ konnte nicht gelesen werden: {exc}")
                continue
            self._read_warnings += [f"Notiz „{entry.name}“: {warning}" for warning in warnings]
            title = meta.get("title")
            title = " ".join(str(title).split()) if isinstance(title, (str, int, float)) else ""
            source_id = f"{self._root_name}/{entry.name}"
            note = _Note(entry, entry.name, title or stem, _strings(meta.get("aliases", meta.get("alias"))))
            self._notes[source_id] = note
            parsed[source_id] = (meta, body)
            self._by_path[entry.name.lower()] = source_id
            self._note_names.setdefault(stem.lower(), []).append(entry.name.lower())
            for alias in note.aliases:
                self._aliases.setdefault(alias.strip().lower(), []).append(entry.name.lower())

        # Only now all link targets are known.
        used: set[str] = set()
        tags: set[tuple[str, str]] = set()
        for source_id, note in self._notes.items():
            meta, body = parsed.pop(source_id)
            converted = self._convert(body, note)
            used.update(converted.assets)
            tags.update(converted.body_tags)
            tags.update((tag_token(g), tag_token(t)) for g, t, _name in self._frontmatter_tags(meta.get("tags"), meta.get("tag")))

        for suffix, count in sorted(unsupported.items()):
            self.warnings.append(f"{count} Datei(en) vom Typ {suffix} werden nicht als Notiz übernommen.")
        unused = sum(1 for name in self._attachments if name not in used and not name.endswith(_UNSUPPORTED_SUFFIXES))
        if unused:
            self.warnings.append(f"{unused} Datei(en) werden von keiner Notiz verwendet und nicht kopiert.")
        return len(used), len({tag for tag in tags if all(tag)})

    def _read(self, entry: SourceEntry, path: str) -> tuple[dict[str, Any], str, list[str]]:
        data = self._files.read(entry, IMPORT_MAX_NOTE_BYTES)
        warnings: list[str] = []
        try:
            text = data.decode("utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        except UnicodeError:
            text = data.decode("cp1252", errors="replace")
            warnings.append("Die Datei ist nicht UTF-8 und wurde als Windows-1252 gelesen.")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        try:
            meta, body = parse_markdown_text(text)
        except (MarkdownFormatError, ValueError, RecursionError):
            lines = text.split("\n")
            end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
            if end is None:  # no frontmatter at all, only a horizontal rule
                return {}, text, warnings
            raw = "\n".join(lines[1:end])
            fence = "`" * max(3, *(len(run) + 1 for run in re.findall(r"`+", raw)), 3)
            body = f"{fence}yaml\n{raw}\n{fence}\n\n" + "\n".join(lines[end + 1 :]).lstrip("\n")
            warnings.append("Die Eigenschaften (Frontmatter) sind nicht lesbar und stehen als Codeblock am Anfang der Notiz.")
            return {}, body, warnings
        return meta, body, warnings

    # -- metadata --------------------------------------------------------------

    def _frontmatter_tags(self, *values: Any) -> list[tuple[str, str, str]]:
        tags = []
        for value in values:
            # Obsidian and others also write "a, b" or "#a #b" as one string.
            parts = re.split(r"[,\s]+", value) if isinstance(value, str) else _strings(value)
            for part in parts:
                name = part.strip().lstrip("#").strip("/")
                if name:
                    tags.append(_split_tag(name))
        return tags

    def _date(self, extra: dict[str, Any], which: str) -> datetime | None:
        for key in _DATE_KEYS[which]:
            value = extra.get(key)
            if not isinstance(value, str) or not value.strip():
                continue
            try:
                parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00")).astimezone()
            except (ValueError, OverflowError, OSError):
                continue
            if key != "date":  # "date" often means something else; it stays a property as well
                del extra[key]
            return parsed
        return None

    def _file_time(self, timestamp: float | None) -> datetime | None:
        try:
            return datetime.fromtimestamp(timestamp).astimezone() if timestamp else None
        except (ValueError, OverflowError, OSError):
            return None

    # -- text ------------------------------------------------------------------

    def _convert(self, body: str, note: _Note) -> _Converted:
        converted = _Converted(body="")
        originals: dict[str, str] = {}  # placeholder -> source text

        def placeholder(value: str, original: str) -> str:
            originals[value] = original
            return value

        def token(match: re.Match[str]) -> str:
            if match.group("wiki"):
                return self._wiki(match, note, converted, placeholder)
            if match.group("link"):
                return self._markdown_link(match, note, converted, placeholder)
            if match.group("tag") is not None:
                return self._inline_tag(match, converted)
            return match.group(0)

        def prose(segment: str) -> str:
            segment = _CUSTOM_CHECKBOX.sub(r"\1[ ] \2", segment)
            segment = _TASKS_DUE.sub(r"\1@\2", segment)
            return _TOKEN.sub(token, segment)

        text = _outside_fences(body, prose)
        # The writer only replaces placeholders in visible prose; anywhere else the source text stays.
        visible = prose_text(text)
        for value, original in originals.items():
            if value not in visible:
                text = text.replace(value, original)
        converted.body = text
        return converted

    def _inline_tag(self, match: re.Match[str], converted: _Converted) -> str:
        name = match.group("tag").strip("/")
        if not name or name.replace("/", "").isdigit():
            return match.group(0)
        group, tag, display = _split_tag(name)
        group_id, tag_id = tag_token(group), tag_token(tag)
        if not group_id or not tag_id:
            converted.warnings.append(f"Aus „#{name}“ lässt sich kein Tag bilden; es bleibt als Text stehen.")
            return match.group(0)
        converted.body_tags[(group_id, tag_id)] = display
        rest = "/" if match.group("tag").endswith("/") else ""
        return f"{{tag:{group_id}/{tag_id}}}{rest}"

    def _wiki(self, match: re.Match[str], note: _Note, converted: _Converted, placeholder: Callable[[str, str], str]) -> str:
        original = match.group(0)
        embed = bool(match.group("embed"))
        # In tables the alias separator is escaped.
        target, _separator, alias = match.group("inner").replace("\\|", "|").partition("|")
        target, _hash, anchor = target.strip().partition("#")
        target, alias = target.strip(), alias.strip()
        if not target:  # link to a heading of the same note
            return alias or anchor.lstrip("^").strip()
        is_note_name = target.lower().endswith(".md")

        found = None if is_note_name else self._find_file(target, note)
        if found is None:
            path, ambiguous = self._find_note(target, note)
            if path:
                anchor = "" if anchor.startswith("^") else anchor.strip()
                text = alias or posixpath.basename(target[:-3] if is_note_name else target)
                return placeholder(self.links.note([self._by_path[path]], text, anchor=anchor), original)
            if ambiguous:
                converted.warnings.append(f"Linkziel „{target}“ ist nicht eindeutig; der Link bleibt als Text stehen.")
                return alias or target
        size = bool(re.fullmatch(r"\d+(x\d+)?", alias))
        label = posixpath.basename(target) if not alias or size else alias
        suffix = posixpath.splitext(target)[1].lower()
        if found:
            converted.assets[found] = self._attachments[found]
            return placeholder(self.links.asset(found, label, image=embed and suffix in _IMAGE_SUFFIXES), original)
        if suffix in _ATTACHMENT_SUFFIXES:
            return placeholder(self.links.asset(f"?{target}", label, image=False), original)
        return placeholder(self.links.note([], alias or target), original)

    def _markdown_link(
        self, match: re.Match[str], note: _Note, converted: _Converted, placeholder: Callable[[str, str], str]
    ) -> str:
        original = match.group(0)
        destination = match.group("dest").strip().strip("<>")
        try:
            scheme = urlsplit(destination).scheme
        except ValueError:
            return original
        if scheme:  # web, mail, other apps: stays as it is
            return original
        path, _hash, anchor = destination.partition("#")
        path = unquote(path).replace("\\", "/")
        label = match.group("label")
        image = bool(match.group("bang"))
        if image:
            label = re.sub(r"\|\d+(x\d+)?$", "", label)
        if not path:
            return label
        if path.lower().endswith(".md"):
            found, ambiguous = self._find_note(path, note)
            if found:
                anchor = "" if anchor.startswith("^") else unquote(anchor)
                return placeholder(self.links.note([self._by_path[found]], label or posixpath.basename(path)[:-3], anchor=anchor), original)
            if ambiguous:
                converted.warnings.append(f"Linkziel „{path}“ ist nicht eindeutig; der Link bleibt als Text stehen.")
                return label or path
            return placeholder(self.links.note([], label or path), original)
        found = self._find_file(path, note)
        label = label or posixpath.basename(path)
        if found:
            converted.assets[found] = self._attachments[found]
            return placeholder(self.links.asset(found, label, image=image), original)
        return placeholder(self.links.asset(f"?{path}", label, image=False), original)

    # -- link targets ----------------------------------------------------------

    def _find_note(self, target: str, note: _Note) -> tuple[str, bool]:
        """(lowercase path of the note, ambiguous). Exact path, relative path, unique ending, unique alias."""
        wanted = target.strip().strip("/").lower()
        wanted = wanted[:-3] if wanted.endswith(".md") else wanted
        folder = posixpath.dirname(note.path).lower()
        for candidate in (wanted, posixpath.normpath(posixpath.join(folder, wanted))):
            if f"{candidate}.md" in self._by_path:
                return f"{candidate}.md", False
        matches = [
            path for path in self._note_names.get(posixpath.basename(wanted), []) if f"/{path}".endswith(f"/{wanted}.md")
        ]
        found, ambiguous = _pick(matches, folder)
        if found or ambiguous:
            return found, ambiguous
        return _pick(self._aliases.get(target.strip().lower(), []), folder)

    def _find_file(self, target: str, note: _Note) -> str | None:
        wanted = target.strip().lower()
        folder = posixpath.dirname(note.path).lower()
        for candidate in (wanted.lstrip("/"), posixpath.normpath(posixpath.join(folder, wanted))):
            if candidate in self._attachments:
                return candidate
        wanted = wanted.lstrip("./")
        matches = [path for path in self._attachment_names.get(posixpath.basename(wanted), []) if f"/{path}".endswith(f"/{wanted}")]
        return _pick(matches, folder)[0] or None

    def _progress(self, phase: str, processed: int, total: int, current_path: str | None) -> None:
        if self.progress_callback:
            self.progress_callback(phase, processed, total, current_path)


def _pick(paths: list[str], folder: str) -> tuple[str, bool]:
    unique = list(dict.fromkeys(paths))
    if len(unique) > 1:
        same_folder = [path for path in unique if posixpath.dirname(path) == folder]
        unique = same_folder if len(same_folder) == 1 else unique
    return (unique[0], False) if len(unique) == 1 else ("", bool(unique))


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [str(item) for item in value if isinstance(item, (str, int, float)) and str(item).strip()]
    return []


def _split_tag(name: str) -> tuple[str, str, str]:
    """`a/b/c` -> group `a`, tag `b/c`; a flat tag belongs to the group `topic`."""
    group, separator, tag = name.partition("/")
    return (group, tag, tag) if separator else ("topic", name, name)


def _outside_fences(body: str, transform: Callable[[str], str]) -> str:
    """Applies `transform` to everything that is not a fenced code block, also inside quotes and callouts."""
    output: list[str] = []
    prose: list[str] = []
    fence = ""
    depth = 0

    def flush() -> None:
        if prose:
            output.append(transform("".join(prose)))
            prose.clear()

    for line in body.splitlines(keepends=True):
        match = _FENCE.match(line)
        quote_depth = match.group(1).count(">") if match else len(re.match(r"^(?:[ \t]*>)*", line).group(0).replace(" ", "").replace("\t", ""))
        if fence and quote_depth < depth:  # the quote ended and took its code block with it
            fence = ""
        if not fence:
            if match:
                flush()
                fence, depth = match.group(2), quote_depth
                output.append(line)
            else:
                prose.append(line)
            continue
        output.append(line)
        if match and match.group(2)[0] == fence[0] and len(match.group(2)) >= len(fence) and not line[match.end() :].strip():
            fence = ""
    flush()
    return "".join(output)
