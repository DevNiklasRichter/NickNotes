"""Leser fuer Google Keep aus einem Google-Takeout (eine oder mehrere ZIP-Dateien).

Ordnernamen sind uebersetzt, deshalb zaehlt nur der Inhalt: eine Keep-Notiz ist eine JSON-Datei mit
beiden Zeitstempeln. Freigaben (`sharees`, E-Mail-Adressen) werden nie gelesen.
"""
from __future__ import annotations

import hashlib
import json
import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .archive import SourceEntry, SourceReader, resolve_source_paths
from .html_markdown import (
    HtmlConverter,
    Node,
    apply_style_traits,
    escape_inline,
    escape_line_starts,
    escape_link_target,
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
    escape_link_label,
    tag_token,
)
from ..vault import VaultManager
from ...config import (
    IMPORT_MAX_NOTE_BYTES,
    IMPORT_MAX_TAKEOUT_BYTES,
    IMPORT_MAX_TAKEOUT_ENTRIES,
    IMPORT_MAX_TAKEOUT_SOURCES,
)

_TIME_KEYS = ("createdTimestampUsec", "userEditedTimestampUsec")
_ARCHIVE_FOLDER = "Archiv"
_TITLE_LENGTH = 60
_EMAIL = re.compile(r"[^\s@<>()\[\]]+@[^\s@<>()\[\]]+\.[^\s@<>()\[\]]+")
_SAME_EXTENSIONS = {".jpg": (".jpeg",), ".jpeg": (".jpg",), ".3gp": (".3gpp",), ".3gpp": (".3gp",)}
_HEADINGS = {f"h{level}": level for level in range(1, 7)}
_FORMAT_TAGS = {"a", "b", "strong", "i", "em", "s", "strike", "del", *_HEADINGS}


@dataclass
class _Head:
    entry: SourceEntry
    source_id: str
    title: str
    archived: bool
    labels: list[str]
    attachments: list[str]


class KeepReader:
    kind = source = "keep"
    label = "Google Keep"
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
        self._files = SourceReader(max_entries=IMPORT_MAX_TAKEOUT_ENTRIES)
        self._heads: dict[str, _Head] = {}
        self._by_name: dict[str, list[SourceEntry]] = {}  # lowercase file name -> attachments
        self._by_stem: dict[str, list[SourceEntry]] = {}  # lowercase path without extension
        self._keep_folders: set[str] = set()

    def check_ready(self) -> None:
        self._sources()

    def close(self) -> None:
        self._files.close()

    def preview(self) -> ImportPreview:
        sources = self._sources()
        self._scan()
        attachments: set[int] = set()
        for head in self._heads.values():
            for path in head.attachments:
                entry = self._attachment(head.entry, path)
                if entry is not None:
                    attachments.add(id(entry))
        tags = {tag_token(label) for head in self._heads.values() for label in head.labels}
        return ImportPreview(
            sources=[str(path) for path in sources],
            notes=len(self._heads),
            attachments=len(attachments),
            tags=len(tags - {""}),
            warnings=self.warnings[:200],
            source_name=self.label,
        )

    def notes(self) -> Iterator[NoteHead]:
        self._scan()
        for head in self._heads.values():
            yield NoteHead(head.source_id, head.title, (_ARCHIVE_FOLDER,) if head.archived else ())

    # -- pass 1 ----------------------------------------------------------------

    def _sources(self) -> list[Path]:
        return resolve_source_paths(
            self.source_paths,
            vault_path=self.vault.vault_path,
            extensions={".zip"},
            file_hint="ZIP-Dateien",
            max_sources=IMPORT_MAX_TAKEOUT_SOURCES,
            max_bytes=IMPORT_MAX_TAKEOUT_BYTES,
        )

    def _scan(self) -> None:
        self.close()
        self._files = SourceReader(max_entries=IMPORT_MAX_TAKEOUT_ENTRIES)
        self._heads = {}
        self._by_name = {}
        self._by_stem = {}
        self.warnings = []
        for path in self._sources():
            self._files.add_zip(path)
        candidates: list[SourceEntry] = []
        for entry in self._files.entries:
            lower = entry.name.lower()
            if lower.endswith(".json"):
                candidates.append(entry)
            elif not lower.endswith(".html"):
                self._by_name.setdefault(posixpath.basename(lower), []).append(entry)
                self._by_stem.setdefault(posixpath.splitext(lower)[0], []).append(entry)

        found: dict[str, dict[bytes, _Head]] = {}  # file name and creation time -> content hash -> note
        keep_folders = self._keep_folders = set()
        broken: list[tuple[SourceEntry, str]] = []
        trashed: set[tuple[str, bytes]] = set()
        for index, entry in enumerate(candidates, start=1):
            if index % 100 == 0:
                self._progress("Notizen werden gelesen ...", index, len(candidates), None)
            try:
                data = self._files.read(entry, IMPORT_MAX_NOTE_BYTES)
                note = json.loads(data.decode("utf-8-sig"))
            except (OSError, ValueError, RecursionError, ImportValidationError) as exc:
                reason = "zu groß" if isinstance(exc, ImportValidationError) else "nicht lesbar"
                broken.append((entry, reason))
                continue
            if not isinstance(note, dict) or not all(key in note for key in _TIME_KEYS):
                continue  # another Google service
            keep_folders.add(posixpath.dirname(entry.name))
            name = posixpath.basename(entry.name)
            digest = hashlib.sha256(data).digest()
            try:
                if note.get("isTrashed") is True:
                    trashed.add((name, digest))
                    continue
                head = _head(entry, note)
            except ValueError as exc:
                self.warnings.append(f"„{_shown(name)}“ wird nicht übernommen: {exc}")
                continue
            found.setdefault(head.source_id, {}).setdefault(digest, head)

        for entry, reason in broken:
            # A broken file of another service is none of our business.
            if posixpath.dirname(entry.name) in keep_folders:
                self.warnings.append(f"„{_shown(posixpath.basename(entry.name))}“ ist {reason} und wird nicht übernommen.")
        if not keep_folders:
            raise ImportValidationError(
                "import.keep.no_notes",
                "In der Auswahl sind keine Google-Keep-Notizen. Bitte in Google Takeout „Keep“ auswählen "
                "und alle Teile des Exports zusammen angeben.",
            )
        for key, versions in sorted(found.items()):
            # Equal name and time with different content: the hash keeps the ids independent of the ZIP order.
            for position, (digest, head) in enumerate(sorted(versions.items())):
                head.source_id = key if position == 0 else f"{key}:{digest.hex()[:16]}"
                self._heads[head.source_id] = head
        if trashed:
            count = "1 Notiz" if len(trashed) == 1 else f"{len(trashed)} Notizen"
            self.warnings.append(f"{count} aus dem Papierkorb {'wird' if len(trashed) == 1 else 'werden'} nicht importiert.")

    def _progress(self, phase: str, processed: int, total: int, current_path: str | None) -> None:
        if self.progress_callback:
            self.progress_callback(phase, processed, total, current_path)

    def _attachment(self, note: SourceEntry, path: str) -> SourceEntry | None:
        """By file name, then with the other spelling of the extension; the folder of the note wins.

        Elsewhere only a Keep folder counts: a Takeout may hold pictures of the same name from other services.

        Last, the one file next to the note that differs only in its extension.
        """
        name = posixpath.basename(path.replace("\\", "/")).lower()
        stem, suffix = posixpath.splitext(name)
        folder = posixpath.dirname(note.name)
        for candidate in (name, *(stem + other for other in _SAME_EXTENSIONS.get(suffix, ()))):
            entries = self._by_name.get(candidate)
            if entries:
                same = [entry for entry in entries if posixpath.dirname(entry.name) == folder]
                same = same or [entry for entry in entries if posixpath.dirname(entry.name) in self._keep_folders]
                if same:
                    return same[0]
        beside = self._by_stem.get(posixpath.join(folder, stem).lower(), [])
        return beside[0] if len(beside) == 1 else None

    # -- pass 2 ----------------------------------------------------------------

    def load(self, head: NoteHead) -> ImportedNote:
        entry = self._heads[head.source_id]
        note = json.loads(self._files.read(entry.entry, IMPORT_MAX_NOTE_BYTES).decode("utf-8-sig"))
        warnings: list[str] = []
        parts: list[str] = []
        text = _text_body(note)
        if text:
            parts.append(text)
        items = "\n".join(_list_item(item) for item in _objects(note, "listContent"))
        if items:
            parts.append(items)

        links: list[str] = []
        for annotation in _objects(note, "annotations"):
            url = _string(annotation, "url").strip()
            if urlsplit(url).scheme.lower() not in {"http", "https"} or url in _string(note, "textContent"):
                continue
            label = " ".join(_string(annotation, "title").split()) or url
            links.append(f"- [{escape_link_label(label)}]({escape_link_target(url)})")
        if links:
            parts.append("\n".join(links))

        assets: dict[str, ImportedAsset] = {}
        for attachment in _objects(note, "attachments"):
            path = _string(attachment, "filePath")
            found = self._attachment(entry.entry, path)
            name = posixpath.basename((found.name if found else path).replace("\\", "/")) or "Anhang"
            image = _string(attachment, "mimetype").lower().startswith("image/")
            key = found.name if found else f"?{name}"
            if found:
                assets.setdefault(key, ImportedAsset(key, name, found.open))
            parts.append(self.links.asset(key, name, image=image and found is not None))

        tags: list[tuple[str, str, str]] = []
        unusable: list[str] = []
        for label in entry.labels:
            if tag_token(label):
                tags.append(("topic", label, label))
            else:
                unusable.append(label)
        extra: dict[str, Any] = {}
        if unusable:  # no tag possible, e.g. for Japanese text: the value must not get lost
            extra["keep_labels"] = unusable
        if note.get("isPinned") is True:
            extra["keep_pinned"] = True
        color = _string(note, "color")
        if color and color != "DEFAULT":
            extra["keep_color"] = color

        created = _time(note.get("createdTimestampUsec"))
        return ImportedNote(
            source_id=head.source_id,
            title=head.title,
            folder=head.folder,
            body="\n\n".join(parts),
            created=created,
            updated=_time(note.get("userEditedTimestampUsec")) or created,
            tags=tags,
            extra=extra,
            assets=list(assets.values()),
            warnings=[f"Notiz „{_shown(head.title)}“: {warning}" for warning in warnings],
        )


def _shown(name: str) -> str:
    """Reports and warnings never carry an address."""
    return _EMAIL.sub("(Adresse)", name)


def _string(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"Das Feld „{key}“ hat einen unerwarteten Typ.")
    return value


def _objects(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"Das Feld „{key}“ hat einen unerwarteten Typ.")
    return value


def _time(value: Any) -> datetime | None:
    """Microseconds since 1970; None when it is no plausible time."""
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value / 1_000_000).astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def _head(entry: SourceEntry, note: dict[str, Any]) -> _Head:
    """Checks all field types, so that a strange note is left out before anything is planned."""
    created, edited = (note[key] for key in _TIME_KEYS)
    if not all(isinstance(value, int) and not isinstance(value, bool) for value in (created, edited)):
        raise ValueError("Die Zeitstempel sind keine Zahlen.")
    text = _string(note, "textContent")
    _string(note, "textContentHtml")
    _string(note, "color")
    items = _objects(note, "listContent")
    for item in items:
        _string(item, "text")
        _string(item, "textHtml")
    for annotation in _objects(note, "annotations"):
        urlsplit(_string(annotation, "url"))
        _string(annotation, "title")
    attachments = [_string(item, "filePath") for item in _objects(note, "attachments")]
    for item in _objects(note, "attachments"):
        _string(item, "mimetype")
    labels = [" ".join(_string(label, "name").split()) for label in _objects(note, "labels")]

    title = " ".join(_string(note, "title").split())
    if not title:
        lines = [*text.split("\n"), *(_string(item, "text") for item in items)]
        # A title made up from the text goes into reports and file names: no addresses there.
        title = next((clean for line in lines if (clean := " ".join(_EMAIL.sub(" ", line).split()))), "")
        title = title[:_TITLE_LENGTH].rstrip()
    if not title:
        moment = _time(created)
        title = moment.date().isoformat() if moment else "Ohne Titel"
    return _Head(
        entry,
        f"{created}:{posixpath.basename(entry.name)}",
        title,
        note.get("isArchived") is True,
        [label for label in labels if label],
        [path for path in attachments if path],
    )


def _plain_line(line: str) -> str:
    """One line of plain text as Markdown that shows exactly this text."""
    stripped = line.lstrip()
    # Leading blanks would make a code block; non-breaking spaces keep the indentation.
    indent = "\u00a0" * len(line[: len(line) - len(stripped)].expandtabs(4))
    markdown = escape_line_starts(escape_inline(stripped.rstrip()))
    if (len(markdown) - len(markdown.rstrip("\\"))) % 2:
        markdown += "\\"  # a single trailing backslash would be a line break
    return f"{indent}{markdown}" if stripped else ""


def _plain_lines(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _text_body(note: dict[str, Any]) -> str:
    text = _string(note, "textContent")
    formatted = _formatted(_string(note, "textContentHtml"), text)
    return formatted if formatted is not None else "\n".join(_plain_line(line) for line in _plain_lines(text))


def _formatted(html: str, text: str) -> str | None:
    """Markdown from the HTML version, only if it has formatting and says line by line what the plain text says."""
    if not html:
        return None
    document = parse_html(html)
    nodes = document.children
    while len(wrapper := [node for node in nodes if isinstance(node, Node)]) == 1 and wrapper[0].tag in {"html", "body"}:
        nodes = wrapper[0].children
    if not any(_has_format(node) for node in document.walk()):
        return None

    converter = HtmlConverter()
    said: list[str] = []
    markdown: list[str] = []
    for node in nodes:
        if isinstance(node, str):
            if node.strip():
                return None
        elif node.tag == "br":
            said.append("")
            markdown.append("")
        elif node.tag == "p" or node.tag in _HEADINGS:
            content = node.text().removesuffix("\n")
            said.extend(content.split("\n"))
            rendered = converter.inline(node.children)
            if node.tag in _HEADINGS:
                rendered = " ".join(rendered.split())
                markdown.append(f"{'#' * _HEADINGS[node.tag]} {rendered}" if rendered else "")
            else:
                markdown.append(escape_line_starts(rendered))
        else:
            return None

    expected = [line.replace("\xa0", " ").rstrip() for line in _plain_lines(text)]
    actual = [line.replace("\xa0", " ").rstrip() for line in _plain_lines("\n".join(said))]
    # Indentation and repeated blanks would be lost by the conversion.
    if actual != expected or any(line != " ".join(line.split()) for line in expected):
        return None
    return "\n".join(markdown).strip("\n")


def _has_format(node: Node) -> bool:
    return node.tag in _FORMAT_TAGS or bool(apply_style_traits(set(), node.attrs.get("style")) - {"code"})


def _list_item(item: dict[str, Any]) -> str:
    text = _string(item, "text")
    formatted = _formatted(_string(item, "textHtml"), text) if "\n" not in text else None
    lines = formatted.split("\n") if formatted else [_plain_line(line) for line in _plain_lines(text)]
    box = "- [x]" if item.get("isChecked") is True else "- [ ]"
    if not lines:
        return box
    # Further lines belong to the item; an empty one must not end the list.
    return "\n".join([f"{box} {lines[0]}", *(f"  {line or chr(0xa0)}" for line in lines[1:])])
