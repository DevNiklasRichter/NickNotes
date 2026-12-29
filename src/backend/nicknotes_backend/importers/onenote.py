"""Leser fuer OneNote-Dateien (.one, .onepkg, .zip) ohne installiertes OneNote.

Ein eigener kleiner Prozess (`src/onenote-reader`, Rust) liest jeden Abschnitt fuer sich und schreibt
JSON und Mediendateien in einen Temp-Ordner; hier entsteht daraus Markdown.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .archive import SourceReader, resolve_source_paths
from .html_markdown import (
    BLOCKED_LINK_SCHEMES,
    Block,
    Run,
    apply_style_traits,
    clean_lines,
    escape_block_start,
    escape_link_target,
    join_blocks,
    render_runs,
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
    normalize_wiki_compare,
    safe_path_token,
    tag_token,
    wikilink,
)
from ..markdown_syntax import transform_prose
from ..process_limits import bounded_export
from ..todos import format_todo_tail
from ..vault import VaultManager
from ... import config

SOURCE_EXTENSIONS = {".one", ".onepkg", ".zip"}
ONENOTE_TAG_GROUP_ID = "onenote"
ONENOTE_TAG_GROUP_NAME = "OneNote"
EMPTY_PAGE_BODY = "_Leere OneNote-Seite importiert._"
UNTITLED_PAGE = "Unbenannte Seite"
_RECYCLE_BIN = "onenote_recyclebin"
_MAX_ZIP_FILE_BYTES = 1024 * 1024 * 1024
_MAX_TOTAL_BYTES = 4 * 1024 * 1024 * 1024
_MAX_RESULT_BYTES = 128 * 1024 * 1024
_MAX_ALL_RESULTS_BYTES = 512 * 1024 * 1024

_TODO_TAG_NAME_PATTERN = re.compile(r"to ?do|aufgabe|erledigen", re.IGNORECASE)
_PAGE_ID_PATTERN = re.compile(r"page-id=(\{[0-9a-f-]+\})", re.IGNORECASE)
_GUID_PATTERN = re.compile(r"\{[0-9A-F-]+\}")
_GENERATED_ALT_TEXT_PATTERN = re.compile(r"^(computergenerierter alternativtext|machine generated alternative text)", re.IGNORECASE)
# OneNote keeps formulas as plain text with these three marks around and between the parts.
_FORMULA_MARKS = str.maketrans({"\ufdd0": "(", "\ufdee": "; ", "\ufdef": ")"})
# Characters OneNote leaves out of the page title in a link.
_NOT_IN_LINK_TITLES = re.compile(r'[\\/:*?"<>|#%&]')
_HEADING_LEVELS = {f"h{level}": level for level in range(1, 7)}
_QUOTE_STYLES = {"blockquote", "cite"}
_MISSING_READER_MESSAGE = (
    "Der OneNote-Leser fehlt. In der installierten App ist er enthalten; aus dem Quellcode "
    "muss er einmal mit „npm run build:onenote-reader“ gebaut werden."
)


@dataclass
class _Section:
    path: Path
    notebook: str
    groups: list[str]
    name: str
    origin: str  # file name the user selected, for messages


@dataclass
class ImportPage:
    data: dict[str, Any]
    media: Path
    notebook: str
    section_parts: list[str]
    title: str

    @property
    def location(self) -> str:
        return " / ".join(part for part in [self.notebook, *self.section_parts, self.title] if part)


class OneNoteReader:
    kind = "onenote"
    source = "onenote"
    label = "OneNote"
    noun = "Seite"
    plural = "Seiten"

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
        self._temp: tempfile.TemporaryDirectory[str] | None = None
        self._pages: dict[str, ImportPage] = {}
        self._title_ids: dict[str, str] = {}

    def _sources(self) -> list[Path]:
        return resolve_source_paths(
            self.source_paths,
            vault_path=self.vault.vault_path,
            extensions=SOURCE_EXTENSIONS,
            file_hint=".one-, .onepkg- oder ZIP-Dateien",
            max_bytes=_MAX_TOTAL_BYTES,
        )

    def check_ready(self) -> None:
        self._sources()
        if not config.ONENOTE_READER.is_file():
            raise ImportValidationError("import.onenote_reader_missing", _MISSING_READER_MESSAGE)

    def preview(self) -> ImportPreview:
        self.check_ready()
        sources = self._sources()
        pages = self._scan()
        attachments = tags = 0
        names: set[str] = set()
        for page in pages:
            for content in _contents(page.data):
                attachments += content.get("type") in {"image", "file"} and bool(content.get("file"))
            names.update(tag_token(label) for label in _tag_labels(page.data))
        tags = len(names - {""})
        return ImportPreview(
            sources=[str(path) for path in sources],
            notes=len(pages),
            attachments=attachments,
            tags=tags,
            warnings=self.warnings[:200],
            source_name=self.label,
        )

    def notes(self) -> Iterator[NoteHead]:
        pages = self._scan()
        heads: list[NoteHead] = []
        ambiguous: set[str] = set()
        for page in pages:
            page_id = str(page.data.get("id") or "").upper()
            persistent = bool(_GUID_PATTERN.fullmatch(page_id))
            # Pages without a OneNote page id get a one-off id and are never treated as duplicates.
            source_id = page_id if persistent else f"run:{uuid.uuid4().hex}"
            self._pages.setdefault(source_id, page)
            folder = tuple(part for part in (page.notebook, *page.section_parts) if part)
            heads.append(NoteHead(source_id, page.title, folder, persistent=persistent))
            link_title = " ".join(_NOT_IN_LINK_TITLES.sub("", page.title).split())
            for key in (page.title, safe_path_token(self.vault, page.title, "OneNote"), link_title):
                clean = normalize_wiki_compare(key)
                if not clean or clean in ambiguous:
                    continue
                if self._title_ids.setdefault(clean, source_id) != source_id:
                    del self._title_ids[clean]
                    ambiguous.add(clean)
        yield from heads

    # -- reading ---------------------------------------------------------------

    def _scan(self) -> list[ImportPage]:
        sources = self._sources()
        self.close()
        self._temp = tempfile.TemporaryDirectory(prefix="nicknotes_onenote_", ignore_cleanup_errors=True)
        root = Path(self._temp.name).resolve()
        self.warnings = []
        sections: list[_Section] = []
        for index, source in enumerate(sources, start=1):
            self._progress(f"{source.name} wird geöffnet ...", index - 1, len(sources), str(source))
            try:
                sections.extend(self._sections(source, root / f"source{index}"))
            except (ImportValidationError, OSError) as exc:
                reason = exc.message if isinstance(exc, ImportValidationError) else "Die Datei kann nicht gelesen werden."
                self.warnings.append(f"{source.name}: {reason}")

        pages: list[ImportPage] = []
        total = 0
        for index, section in enumerate(sections, start=1):
            self._progress(f"Abschnitt {index} von {len(sections)} wird gelesen ...", index - 1, len(sections), None)
            where = f"{section.origin}: Abschnitt „{section.name}“"
            output = root / f"section{index}"
            output.mkdir()
            completed = self._run("read", section.path, output)
            result = output / "section.json"
            if completed is None or completed.returncode != 0 or not result.is_file():
                locked = completed is not None and b"encrypt" in completed.stderr.lower()
                reason = "ist kennwortgeschützt" if locked else "konnte nicht gelesen werden (beschädigt, kennwortgeschützt oder zu groß)"
                self.warnings.append(f"{where} {reason} und wird übersprungen.")
                continue
            size = result.stat().st_size
            total += size
            if size > _MAX_RESULT_BYTES or total > _MAX_ALL_RESULTS_BYTES:
                self.warnings.append(f"{where} ist zu groß und wird übersprungen.")
                continue
            try:
                data = json.loads(result.read_text(encoding="utf-8"))
                found = list(data["pages"])
                unreadable = int(data.get("unreadable") or 0)
            except (ValueError, KeyError, TypeError, RecursionError):
                self.warnings.append(f"{where} konnte nicht gelesen werden und wird übersprungen.")
                continue
            if unreadable:
                self.warnings.append(f"{where}: {unreadable} Element(e) konnten nicht gelesen werden.")
            if not found:
                self.warnings.append(f"{where} enthält keine lesbaren Seiten (leer oder kennwortgeschützt).")
            for page in found:
                title = " ".join(str(page.get("title") or "").split()) or UNTITLED_PAGE
                pages.append(ImportPage(page, output, section.notebook, [*section.groups, section.name], title))

        if not pages:
            reason = f" {self.warnings[0]}" if self.warnings else ""
            raise ImportValidationError("import.no_pages", f"Es wurden keine importierbaren OneNote-Seiten gefunden.{reason}")
        return pages

    def _sections(self, source: Path, work: Path) -> list[_Section]:
        suffix = source.suffix.lower()
        if suffix == ".one":
            return [_Section(source, "", [], source.stem, source.name)]
        work.mkdir()
        if suffix == ".onepkg":
            completed = self._run("unpack", source, work)
            if completed is None or completed.returncode != 0:
                raise ImportValidationError(
                    "import.invalid_archive",
                    "Das OneNote-Paket ist beschädigt oder zu groß. Alternativ das Notizbuch als ZIP von OneDrive laden.",
                )
        else:
            _extract_zip(source, work)

        files = sorted(
            (path.relative_to(work) for path in work.rglob("*") if path.is_file() and path.suffix.lower() == ".one"),
            key=lambda path: path.as_posix().casefold(),
        )
        files = [path for path in files if not any(part.casefold() == _RECYCLE_BIN for part in path.parts)]
        if not files:
            raise ImportValidationError("import.no_sections", "Keine OneNote-Abschnitte (.one-Dateien) gefunden.")
        notebook = source.stem
        # A download from OneDrive usually holds one folder named like the notebook. A table of
        # contents at the top means the top level already is the notebook.
        top = {path.parts[0] for path in files}
        if suffix == ".zip" and len(top) == 1 and all(len(path.parts) > 1 for path in files):
            if not any(path.is_file() and path.suffix.lower() == ".onetoc2" for path in work.iterdir()):
                notebook = next(iter(top))
                files = [path.relative_to(notebook) for path in files]
                work = work / notebook
        return [_Section(work / path, _name(notebook), [_name(p) for p in path.parts[:-1]], _name(path.stem), source.name) for path in files]

    def _run(self, command: str, source: Path, output: Path) -> subprocess.CompletedProcess | None:
        """None if a limit stopped the reader."""
        try:
            return bounded_export(
                [str(config.ONENOTE_READER), command, str(source), str(output)],
                output,
                self.vault.vault_path,
                config.ONENOTE_IMPORT_UNPACK_TIMEOUT_SECONDS if command == "unpack" else config.ONENOTE_IMPORT_TIMEOUT_SECONDS,
                config.ONENOTE_IMPORT_MAX_OUTPUT_BYTES,
                max_disk=_MAX_TOTAL_BYTES,
            )
        except (ValueError, subprocess.TimeoutExpired):
            return None

    def load(self, head: NoteHead) -> ImportedNote:
        page = self._pages[head.source_id]
        converter = _PageConverter(page.data, page.media, _LinkResolver(self.links, self._title_ids))
        converted = converter.convert()
        body = _link_typed_wikilinks(converted.body, self.links, self._title_ids) or EMPTY_PAGE_BODY

        extra: dict[str, Any] = {}
        if page.notebook:
            extra["onenote_notebook"] = page.notebook
        extra["onenote_section"] = "/".join(page.section_parts)
        if head.persistent:
            extra["onenote_page_id"] = head.source_id
        if converted.page_level > 1:
            extra["onenote_page_level"] = converted.page_level
        warnings = [f"Seite „{page.location}“: {message}" for message in converted.messages]
        return ImportedNote(
            source_id=head.source_id,
            title=page.title,
            folder=head.folder,
            body=body,
            created=converted.created,
            updated=converted.updated,
            body_tags=[(ONENOTE_TAG_GROUP_NAME, key, name) for key, name in converted.tags.items()],
            extra=extra,
            assets=converted.assets,
            warnings=warnings,
            missing_media=converted.missing_media,
        )

    def close(self) -> None:
        if self._temp:
            self._temp.cleanup()
            self._temp = None

    def _progress(self, phase: str, processed: int, total: int, current_path: str | None) -> None:
        if self.progress_callback:
            self.progress_callback(phase, processed, total, current_path)


def _name(value: str) -> str:
    return " ".join(value.replace("_", " ").split()) or "OneNote"


def _extract_zip(source: Path, target: Path) -> None:
    """Writes only what the reader needs, with names that are valid on Windows."""
    with SourceReader(max_total_bytes=_MAX_TOTAL_BYTES) as archive:
        archive.add_zip(source)
        for entry in archive.entries:
            parts = [re.sub(r'[<>:"|?*\x00-\x1f]', "_", part).rstrip(". ") or "_" for part in entry.name.split("/")]
            folded = [part.casefold() for part in parts]
            wanted = folded[-1].endswith((".one", ".onetoc2")) or any(part.endswith("onefiles") for part in folded[:-1])
            if not wanted or _RECYCLE_BIN in folded:
                continue
            path = target.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(archive.read(entry, _MAX_ZIP_FILE_BYTES))


def _elements(elements: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for element in elements:
        yield element
        for content in element.get("contents", []):
            for row in content.get("rows", []):
                for cell in row:
                    yield from _elements(cell)
        yield from _elements(element.get("children", []))


def _page_elements(page: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for item in page.get("objects", []):
        yield from _elements(item.get("elements", []))


def _contents(page: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for element in _page_elements(page):
        yield from element.get("contents", [])


def _is_todo(tag: dict[str, Any]) -> bool:
    return bool(tag.get("checkbox") or tag.get("done") or tag.get("completed") or _TODO_TAG_NAME_PATTERN.search(str(tag.get("label") or "")))


def _tag_labels(page: dict[str, Any]) -> Iterator[str]:
    for element in _page_elements(page):
        for tag in element.get("tags", []):
            if not _is_todo(tag):
                yield " ".join(str(tag.get("label") or "").split())


class _LinkResolver:
    """Turns a onenote: link into a placeholder; the writer knows which pages end up where."""

    def __init__(self, links: LinkPlaceholders, title_ids: dict[str, str]):
        self.links = links
        self.title_ids = title_ids

    def link(self, href: str, label: str) -> str:
        source_ids = []
        match = _PAGE_ID_PATTERN.search(unquote(href))
        if match:
            source_ids.append(match.group(1))
        title = _onenote_wiki_target_from_href(href)
        if title and (by_title := self.title_ids.get(normalize_wiki_compare(title))):
            source_ids.append(by_title)
        # Links to sections or notebooks have no note to point at; keep their text.
        fallback = wikilink(title, label) if title else label
        return self.links.note(source_ids, label, fallback=fallback) if source_ids else fallback


@dataclass
class _ConvertedPage:
    body: str
    created: datetime | None
    updated: datetime | None
    page_level: int
    tags: dict[str, str]
    assets: list[ImportedAsset]
    messages: list[str]
    missing_media: int


def _moment(value: Any) -> datetime | None:
    """Seconds since 1970; OneNote knows nothing before 1980."""
    if not isinstance(value, int) or value <= 315532800:
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc).astimezone()
    except (OSError, OverflowError, ValueError):
        return None


def _timestamp(value: Any) -> str:
    moment = _moment(value)
    return moment.isoformat(timespec="seconds") if moment else ""


class _PageConverter:
    """Turns the JSON of one page into NickNotes Markdown."""

    def __init__(self, page: dict[str, Any], media: Path, resolver: _LinkResolver | None = None):
        self.page = page
        self.media = media
        self.resolver = resolver
        self.tags: dict[str, str] = {}
        self.assets: dict[str, ImportedAsset] = {}
        self.messages: list[str] = []
        self.ink_count = 0
        self.unknown_count = 0
        self.has_formulas = False
        self.missing_media = 0
        self.images = 0
        self.in_cell = False

    def convert(self) -> _ConvertedPage:
        blocks: list[Block] = []
        for item in self._objects_in_reading_order():
            self._container(item.get("elements", []), "", blocks)
        if self.ink_count:
            self.messages.append(f"{self.ink_count} Freihandelement(e) (Zeichnungen, Handschrift) wurden nicht übernommen.")
        if self.unknown_count:
            self.messages.append(f"{self.unknown_count} Element(e) unbekannter Art wurden nicht übernommen.")
        if self.has_formulas:
            self.messages.append("Formeln wurden als einfacher Text übernommen, ohne Brüche und Hochstellung.")
        created = _moment(self.page.get("created"))
        level = self.page.get("level")
        return _ConvertedPage(
            body=join_blocks(blocks),
            created=created,
            updated=_moment(self.page.get("updated")) or created,
            page_level=max(1, level) if isinstance(level, int) else 1,
            tags=self.tags,
            assets=list(self.assets.values()),
            messages=self.messages,
            missing_media=self.missing_media,
        )

    def _objects_in_reading_order(self) -> list[dict[str, Any]]:
        # Page objects float freely in OneNote; their stored order is not the reading order.
        keyed: list[tuple[tuple[float, float, int], dict[str, Any]]] = []
        last_y = last_x = 0.0
        for index, item in enumerate(self.page.get("objects", [])):
            last_y = item["y"] if isinstance(item.get("y"), (int, float)) else last_y
            last_x = item["x"] if isinstance(item.get("x"), (int, float)) else last_x
            keyed.append(((round(last_y), last_x, index), item))
        return [item for _key, item in sorted(keyed, key=lambda pair: pair[0])]

    def _container(self, elements: list[dict[str, Any]], indent: str, blocks: list[Block]) -> None:
        number = 0
        for element in elements:
            entry = element.get("list")
            if entry and entry.get("numbered"):
                start = entry.get("start")
                number = start if isinstance(start, int) and start > 0 else number + 1
            else:
                number = 0
            marker = (f"{number}." if number else "-") if entry else ""
            self._element(element, marker, indent, blocks)

    def _element(self, element: dict[str, Any], list_marker: str, indent: str, blocks: list[Block]) -> None:
        style = str(element.get("style") or "").lower()
        todo: tuple[bool, str, str] | None = None
        tag_keys: list[str] = []
        for tag in element.get("tags", []):
            todo = self._tag(tag, tag_keys) or todo
        texts: list[str] = []
        others: list[dict[str, Any]] = []
        for content in element.get("contents", []):
            if content.get("type") == "text":
                text = self._text(content.get("runs", []), code=style == "code", heading=style in _HEADING_LEVELS)
                if text:
                    texts.append(text)
            else:
                others.append(content)

        text = " ".join(texts)
        # Code keeps its leading indentation; everything else is trimmed.
        text = text.rstrip() if style == "code" else text.strip()
        tag_suffix = "".join(f" {{tag:{ONENOTE_TAG_GROUP_ID}/{key}}}" for key in tag_keys)
        child_indent = indent
        if todo is not None:
            checked, created_at, completed_at = todo
            line_text = (" ".join(text.split()) + tag_suffix).strip()
            box = "[x]" if checked else "[ ]"
            if self.in_cell:
                blocks.append(Block("list", f"{box} {line_text}"))
            else:
                block_ref = f"nn-todo_{uuid.uuid4().hex[:16]}"
                tail = format_todo_tail(line_text or "...", block_ref, created_at, completed_at if checked else None)
                blocks.append(Block("list", f"{indent}- {box} {tail}"))
            child_indent = indent + "  "
        elif text or tag_suffix:
            content = (text + tag_suffix).strip()
            if list_marker:
                continuation = indent + " " * (len(list_marker) + 1)
                lines = content.split("\n")
                blocks.append(Block("list", "\n".join([f"{indent}{list_marker} {lines[0]}", *(continuation + line for line in lines[1:])])))
                child_indent = continuation
            elif style in _HEADING_LEVELS and not indent:
                blocks.append(Block("heading", f"{'#' * _HEADING_LEVELS[style]} {' '.join(content.split())}"))
            elif style == "code" and not indent:
                blocks.append(Block("code", text))
            elif style in _QUOTE_STYLES and not indent:
                blocks.append(Block("quote", "\n".join(f"> {line}" for line in content.split("\n"))))
            elif indent:
                blocks.append(Block("list", "\n".join(indent + line for line in content.split("\n"))))
            else:
                blocks.append(Block("text", escape_block_start(content)))
        elif list_marker:
            child_indent = indent + " " * (len(list_marker) + 1)

        for content in others:
            self._object(content, child_indent, blocks)
        self._container(element.get("children", []), child_indent, blocks)

    def _object(self, content: dict[str, Any], indent: str, blocks: list[Block]) -> None:
        kind = content.get("type")
        if kind == "table":
            table = self._table(content.get("rows", []))
            if table:
                blocks.append(Block("table", table))
        elif kind == "image":
            self._append_line(self._image(content), indent, "image", blocks)
        elif kind == "file":
            self._append_line(self._file(content), indent, "file", blocks)
        elif kind == "ink":
            self.ink_count += 1
        else:
            self.unknown_count += 1

    @staticmethod
    def _append_line(line: str, indent: str, kind: str, blocks: list[Block]) -> None:
        if line:
            # Inside a list item the object stays part of the item instead of breaking the list.
            blocks.append(Block("list", f"{indent}{line}") if indent else Block(kind, line))

    def _tag(self, tag: dict[str, Any], tag_keys: list[str]) -> tuple[bool, str, str] | None:
        if _is_todo(tag):
            # A single to-do has no creation time in the file; the page's time stands in.
            return bool(tag.get("done")), _timestamp(self.page.get("created")), _timestamp(tag.get("completed"))
        name = " ".join(str(tag.get("label") or "").split())
        key = tag_token(name)
        if key:
            self.tags[key] = name
            if key not in tag_keys:
                tag_keys.append(key)
        return None

    def _text(self, raw_runs: list[dict[str, Any]], *, code: bool, heading: bool) -> str:
        if code:
            return clean_lines("".join(str(run.get("text") or "") for run in raw_runs), keep_spaces=True)
        links: list[str] = []
        runs: list[Run] = []
        for raw in raw_runs:
            traits = apply_style_traits(set(), f"font-family:{raw.get('font') or ''}")
            # A heading is bold by itself.
            traits.update(name for name in ("bold", "italic", "strike") if raw.get(name) and not (heading and name == "bold"))
            link = None
            href = raw.get("link")
            if href:
                if not links or links[-1] != href:
                    links.append(str(href))
                link = len(links) - 1
            text = str(raw.get("text") or "")
            plain = text.translate(_FORMULA_MARKS)
            self.has_formulas = self.has_formulas or plain != text
            runs.append(Run(plain, frozenset(traits), link))
        parts: list[str] = []
        for link, group in groupby(runs, key=lambda run: run.link):
            if link is None:
                parts.append(render_runs(list(group), linkify=True))
            else:
                parts.append(self._render_link(links[link], render_runs(list(group), linkify=False)))
        return clean_lines("".join(parts))

    def _render_link(self, href: str, label: str) -> str:
        href = href.strip()
        label = " ".join(label.split())
        if href.lower().startswith("onenote:"):
            if self.resolver:
                return self.resolver.link(href, label)
            title = _onenote_wiki_target_from_href(href)
            return wikilink(title, label) if title else label
        scheme = urlparse(href).scheme.lower()
        if not scheme or scheme in BLOCKED_LINK_SCHEMES:
            return label
        return f"[{escape_link_label(label or href)}]({escape_link_target(href)})"

    def _table(self, rows: list[list[list[dict[str, Any]]]]) -> str:
        cells = [[self._cell(cell) for cell in row] for row in rows if row]
        if not cells:
            return ""
        width = max(len(row) for row in cells)
        normalized = [row + [""] * (width - len(row)) for row in cells]
        lines = ["| " + " | ".join(normalized[0]) + " |", "| " + " | ".join(["---"] * width) + " |"]
        lines.extend("| " + " | ".join(row) + " |" for row in normalized[1:])
        return "\n".join(lines)

    def _cell(self, elements: list[dict[str, Any]]) -> str:
        blocks: list[Block] = []
        previous = self.in_cell
        self.in_cell = True
        try:
            self._container(elements, "", blocks)
        finally:
            self.in_cell = previous
        lines: list[str] = []
        for block in blocks:
            lines.extend(line.strip() for line in block.text.split("\n") if line.strip())
        return "<br>".join(lines).replace("|", "\\|")

    def _media_path(self, content: dict[str, Any]) -> Path | None:
        name = str(content.get("file") or "")
        # The reader names its files itself; anything else is not taken.
        if not re.fullmatch(r"m\d{5}\.bin", name):
            return None
        path = self.media / name
        return path if path.is_file() else None

    def _image(self, content: dict[str, Any]) -> str:
        path = self._media_path(content)
        if not path:
            self.missing_media += 1
            return "_[Bild aus OneNote nicht übernommen]_"
        self.images += 1
        with path.open("rb") as stream:
            suffix = _image_suffix_from_bytes(stream.read(64))
        key = f"image-{self.images}"
        self.assets[key] = ImportedAsset(key, f"image_{self.images:03d}{suffix}", lambda path=path: path.open("rb"))
        alt = " ".join(str(content.get("alt") or "").split())
        if not alt or _GENERATED_ALT_TEXT_PATTERN.match(alt):
            alt = "Bild"
        return self._asset(key, alt[:120], image=True)

    def _asset(self, key: str, label: str, *, image: bool) -> str:
        if self.resolver:
            return self.resolver.links.asset(key, label, image=image)
        return f"{'!' if image else ''}[{escape_link_label(label)}]({key})"

    def _file(self, content: dict[str, Any]) -> str:
        label = " ".join(str(content.get("name") or "").split()) or "Anhang"
        path = self._media_path(content)
        if not path:
            self.missing_media += 1
            if content.get("tooLarge"):
                self.messages.append(f"Anhang „{label}“ ist größer als 50 MB und wurde nicht übernommen.")
            return f"_[Anhang „{label}“ aus OneNote nicht übernommen]_"
        key = f"file-{path.stem}"
        stem = Path(label).stem or "Anhang"
        suffix = Path(label).suffix.lower()
        suffix = suffix if re.fullmatch(r"\.[a-z0-9]{1,10}", suffix) else ".bin"
        self.assets[key] = ImportedAsset(key, f"{stem}{suffix}", lambda path=path: path.open("rb"))
        return self._asset(key, label, image=False)


def _onenote_wiki_target_from_href(href: str | None) -> str:
    clean = _clean_optional_text(href)
    if not clean.lower().startswith("onenote:"):
        return ""
    fragment = clean.split("#", 1)[1] if "#" in clean else ""
    title = unquote(fragment.split("&", 1)[0]).strip()
    title = re.sub(r"\.(one|onepkg)$", "", title, flags=re.IGNORECASE).strip()
    # Section and notebook links start straight with their parameters ("#section-id={...}&end").
    if not title or "=" in title or title.lower() == "end":
        return ""
    return title[:160]


def _link_typed_wikilinks(markdown: str, links: LinkPlaceholders, title_ids: dict[str, str]) -> str:
    """Points wikilinks typed as page titles ("[[Seite]]") at the imported note."""

    def replace(match: re.Match[str]) -> str:
        raw = match.group(1).strip()
        if not raw:
            return match.group(0)
        target, separator, alias = raw.partition("|")
        clean_target = normalize_wiki_compare(target)
        source_id = title_ids.get(clean_target)
        clean_alias = _clean_optional_text(alias)
        if not source_id:
            if separator and clean_alias and normalize_wiki_compare(clean_alias) == clean_target:
                return f"[[{_clean_optional_text(target)}]]"
            return match.group(0)
        return links.note([source_id], clean_alias if separator and clean_alias else target, fallback=match.group(0))

    return transform_prose(markdown, lambda part: re.sub(r"\[\[([^\[\]\n]+)\]\]", replace, part))


def _clean_optional_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _image_suffix_from_bytes(payload: bytes) -> str:
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if payload.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if payload.startswith(b"GIF87a") or payload.startswith(b"GIF89a"):
        return ".gif"
    if payload.startswith(b"BM"):
        return ".bmp"
    if payload.startswith(b"RIFF") and payload[8:12] == b"WEBP":
        return ".webp"
    if payload.startswith(b"II*\x00") or payload.startswith(b"MM\x00*"):
        return ".tif"
    if payload.startswith(b"\xd7\xcd\xc6\x9a") or payload.startswith(b"\x01\x00\x00\x00"):
        return ".emf" if payload[40:44] == b" EMF" else ".wmf"
    stripped = payload.lstrip()
    if stripped.startswith(b"<svg") or stripped.startswith(b"<?xml"):
        return ".svg"
    return ".png"
