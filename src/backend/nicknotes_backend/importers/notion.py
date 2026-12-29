"""Leser fuer den HTML-Export von Notion (eine oder mehrere ZIP-Dateien).

Seiten werden nur ueber ihre 32-stellige ID verknuepft; Dateinamen kuerzt Notion.
"""
from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from html import unescape
from typing import Any
from urllib.parse import unquote, urlsplit

from .archive import SourceEntry, SourceReader, resolve_source_paths
from .html_markdown import (
    Block,
    HtmlConverter,
    HtmlHooks,
    Node,
    escape_inline,
    escape_link_target,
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
    escape_link_label,
    tag_token,
)
from ..vault import VaultManager
from ...config import IMPORT_MAX_NOTE_BYTES

# Markup is much larger than the text it carries; the writer still limits the resulting note.
_MAX_HTML_BYTES = 4 * IMPORT_MAX_NOTE_BYTES
_MAX_PREVIEW_WARNINGS = 200

_ID = r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])"
_UUID = r"(?<![0-9a-f])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![0-9a-f])"
_ANY_ID = re.compile(f"{_UUID}|{_ID}", re.IGNORECASE)
_WRAPPER = re.compile(r"^Export-[0-9a-f-]{8,}[^/]*/", re.IGNORECASE)
_MARKDOWN_EXPORT = re.compile(r" [0-9a-f]{32}(?:_all)?\.(?:md)$", re.IGNORECASE)
_ARTICLE_ID = re.compile(r"<article\b[^<>]*?\sid=\"([0-9a-fA-F-]{32,36})\"")
_TITLE = re.compile(r"<title>([^<]*)</title>", re.IGNORECASE)
_HEADING_SIZES = {"1.875em": 1, "1.5em": 2, "1.25em": 3}

_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            "january jan januar", "february feb februar", "march mar märz", "april apr", "may mai", "june jun juni",
            "july jul juli", "august aug", "september sep sept", "october oct oktober okt", "november nov",
            "december dec dezember dez",
        ),
        start=1,
    )
    for name in names.split()
}
_TIME = r"(?:,?[ \t]+(?P<hour>\d{1,2}):(?P<minute>\d{2})(?:[ \t]*(?P<ampm>[AP]M))?)?"
_DATE_PATTERNS = [
    re.compile(pattern + _TIME, re.IGNORECASE)
    for pattern in (
        r"(?P<year>\d{4})[-/](?P<month>\d{1,2})[-/](?P<day>\d{1,2})",
        r"(?P<name>[^\W\d_]+)\.?[ \t]+(?P<day>\d{1,2}),[ \t]*(?P<year>\d{4})",
        r"(?P<day>\d{1,2})\.?[ \t]+(?P<name>[^\W\d_]+)\.?[ \t]+(?P<year>\d{4})",
        r"(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.(?P<year>\d{4})",
        r"(?P<first>\d{1,2})/(?P<second>\d{1,2})/(?P<year>\d{4})",
    )
]


@dataclass
class _Page:
    entry: SourceEntry
    path: str  # inside the export, without the wrapper folder
    title: str
    folder: tuple[str, ...] = ()


@dataclass
class _Converted:
    body: str = ""
    assets: dict[str, SourceEntry] = field(default_factory=dict)
    tags: dict[tuple[str, str], tuple[str, str, str]] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)
    created: datetime | None = None
    updated: datetime | None = None
    warnings: list[str] = field(default_factory=list)


class NotionReader:
    kind = source = "notion"
    label = "Notion"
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
        self.tags_from_selects = bool(getattr(options, "tags_from_selects", True))
        self.links = LinkPlaceholders()
        self.warnings: list[str] = []
        self._files = SourceReader()
        self._pages: dict[str, _Page] = {}  # id -> page
        self._attachments: dict[str, SourceEntry] = {}  # lowercase path -> entry

    def check_ready(self) -> None:
        self._sources()

    def close(self) -> None:
        self._files.close()

    def preview(self) -> ImportPreview:
        sources = self._sources()
        self._scan()
        attachments: set[str] = set()
        tags: set[tuple[str, str]] = set()
        warnings: list[str] = []
        for index, (page_id, page) in enumerate(self._pages.items(), start=1):
            if index % 50 == 0:
                self._progress("Seiten werden gelesen ...", index, len(self._pages), page.title)
            try:
                converted = self._convert(page_id, page)
            except (OSError, ValueError) as exc:
                warnings.append(f"Seite „{page.title}“ kann nicht gelesen werden: {exc}")
                continue
            attachments.update(converted.assets)
            tags.update((tag_token(group), tag_token(tag)) for group, tag, _name in converted.tags.values())
            warnings.extend(f"Seite „{page.title}“: {warning}" for warning in converted.warnings)
        warnings = [*self.warnings, *warnings]
        return ImportPreview(
            sources=[str(path) for path in sources],
            notes=len(self._pages),
            attachments=len(attachments),
            tags=len({tag for tag in tags if all(tag)}),
            warnings=warnings[:_MAX_PREVIEW_WARNINGS],
            source_name=self.label,
        )

    def notes(self) -> Iterator[NoteHead]:
        self._scan()
        for page_id, page in self._pages.items():
            yield NoteHead(page_id, page.title, page.folder)

    def load(self, head: NoteHead) -> ImportedNote:
        page = self._pages[head.source_id]
        converted = self._convert(head.source_id, page)
        return ImportedNote(
            source_id=head.source_id,
            title=page.title,
            folder=page.folder,
            body=converted.body,
            created=converted.created,
            updated=converted.updated or converted.created,
            tags=list(converted.tags.values()),
            extra=converted.extra,
            assets=[
                ImportedAsset(key, posixpath.basename(entry.name), entry.open) for key, entry in converted.assets.items()
            ],
            warnings=[f"Seite „{page.title}“: {warning}" for warning in converted.warnings],
        )

    # -- source ----------------------------------------------------------------

    def _sources(self):
        return resolve_source_paths(
            self.source_paths, vault_path=self.vault.vault_path, extensions={".zip"}, file_hint="ZIP-Dateien"
        )

    def _scan(self) -> None:
        """Pass 1: ids, titles and folders of all pages."""
        for path in self._sources():
            self._files.add_zip(path)
        html: list[tuple[str, SourceEntry]] = []
        for entry in self._files.entries:
            name = _WRAPPER.sub("", entry.name)
            lower = name.lower()
            if _MARKDOWN_EXPORT.search(lower):
                raise ImportValidationError(
                    "import.notion.markdown_export",
                    "Das ist der Notion-Export im Format Markdown & CSV. "
                    "Bitte in Notion noch einmal als HTML exportieren, sonst fehlen Daten.",
                )
            if lower.endswith(".html"):
                if lower != "index.html":
                    html.append((name, entry))
            elif not lower.endswith(".csv"):
                self._attachments[lower] = entry

        for index, (name, entry) in enumerate(html, start=1):
            if index % 100 == 0:
                self._progress("Seiten werden gelesen ...", index, len(html), None)
            try:
                text = self._read(entry)
            except (OSError, ValueError, ImportValidationError) as exc:
                self.warnings.append(f"„{_without_ids(posixpath.basename(name))}“ konnte nicht gelesen werden: {exc}")
                continue
            match = _ARTICLE_ID.search(text)
            page_id = match.group(1).replace("-", "").lower() if match else _file_id(name)
            if not page_id:
                self.warnings.append(f"„{posixpath.basename(name)}“ ist keine Notion-Seite und wird nicht übernommen.")
                continue
            title_match = _TITLE.search(text)
            title = " ".join(unescape(title_match.group(1)).split()) if title_match else ""
            title = _without_ids(title) or _without_ids(posixpath.basename(name)[:-5]) or "Unbenannt"
            self._pages.setdefault(page_id, _Page(entry, name, title))

        # Sub pages lie in a folder named like their parent; newer exports leave the id out of that name.
        by_stem = {
            (posixpath.dirname(page.path).lower(), _without_ids(posixpath.basename(page.path)[:-5]).lower()): page
            for page in self._pages.values()
        }
        for page in self._pages.values():
            parts = page.path.split("/")[:-1]
            folder = []
            for depth, part in enumerate(parts):
                parent = self._pages.get(_file_id(part))
                parent = parent or by_stem.get(("/".join(parts[:depth]).lower(), _without_ids(part).lower()))
                name = parent.title if parent else _without_ids(part)
                if name:
                    folder.append(name)
            page.folder = tuple(folder)

    def _read(self, entry: SourceEntry) -> str:
        return self._files.read(entry, _MAX_HTML_BYTES).decode("utf-8-sig", errors="replace")

    def _progress(self, phase: str, processed: int, total: int, current_path: str | None) -> None:
        if self.progress_callback:
            self.progress_callback(phase, processed, total, current_path)

    # -- one page ----------------------------------------------------------------

    def _convert(self, page_id: str, page: _Page) -> _Converted:
        try:
            document = parse_html(self._read(page.entry))
            article = document.find("article")
            if article is None:
                raise ValueError("Die Datei enthält keine Notion-Seite.")
            converted = _Converted()
            hooks = _NotionHooks(self, page, converted)
            converter = HtmlConverter(hooks)
            blocks: list[Block] = []
            header = next((node for node in article.elements() if node.tag == "header"), None)
            relations: list[str] = []
            if header is not None:
                description = header.find("p", "page-description")
                if description is not None:
                    blocks.extend(converter.blocks([description]))
                properties = header.find("table", "properties")
                if properties is not None:
                    relations = self._properties(properties, converter, hooks, converted)
            body = article.find("div", "page-body")
            if body is not None:
                blocks.extend(converter.blocks(body.children))
            if relations:
                blocks.append(Block("heading", "## Verknüpfungen"))
                blocks.append(Block("list", "\n".join(relations)))
            converted.body = join_blocks(blocks)
            return converted
        except (ArithmeticError, AssertionError, AttributeError, IndexError, KeyError, RecursionError, TypeError) as exc:
            # One page with unexpected markup must not end the whole import.
            raise ValueError(f"Die Seite ist unerwartet aufgebaut ({type(exc).__name__}).") from exc

    def _properties(self, table: Node, converter: HtmlConverter, hooks: "_NotionHooks", converted: _Converted) -> list[str]:
        relations: list[str] = []
        for row in table.find_all("tr"):
            kind = next((name[len("property-row-"):] for name in row.classes if name.startswith("property-row-")), "")
            cells = [node for node in row.elements() if node.tag in {"th", "td"}]
            if not kind or len(cells) < 2:
                continue
            name = " ".join(cells[0].text().split()) or kind
            value = cells[1]
            text = " ".join(value.text().split())
            if kind in {"created_time", "last_edited_time"}:
                parsed = _parse_date(text)
                if parsed:
                    moment = parsed if isinstance(parsed, datetime) else datetime(parsed.year, parsed.month, parsed.day)
                    moment = moment.astimezone()
                    if kind == "created_time":
                        converted.created = moment
                    else:
                        converted.updated = moment
                    continue
            if kind == "checkbox":
                _add_extra(converted.extra, name, value.find("div", "checkbox-on") is not None)
                continue
            if kind in {"multi_select", "select"}:
                values = [" ".join(item.text().split()) for item in value.find_all("span", "selected-value")] or [text]
                values = [item for item in values if item]
                if self.tags_from_selects:
                    group = "topic" if name.casefold() == "tags" else name
                    kept = [item for item in values if not (tag_token(group) and tag_token(item))]
                    for item in values:
                        if item not in kept:
                            converted.tags[(group, item)] = (group, item, item)
                    if kept:  # no tag possible, e.g. for Japanese text: the value must not get lost
                        _add_extra(converted.extra, name, kept if kind == "multi_select" else kept[0])
                elif values:
                    _add_extra(converted.extra, name, values if kind == "multi_select" else values[0])
                continue
            if kind in {"relation", "file"}:
                links = [converter.inline([anchor]) for anchor in value.find_all("a")]
                links = [link for link in links if link]
                if links:
                    relations.append(f"- {escape_inline(name)}: {', '.join(links)}")
                    continue
            if not text:
                continue
            if kind == "url":  # the visible text may be shortened
                anchor = value.find("a")
                href = anchor.attrs.get("href", "").strip() if anchor is not None else ""
                text = href if href.lower().startswith(("http://", "https://")) else text
            if kind == "number" and re.fullmatch(r"-?\d{1,15}(\.\d{1,10})?", text):
                _add_extra(converted.extra, name, float(text) if "." in text else int(text))
            elif kind in {"date", "created_time", "last_edited_time"}:
                _add_extra(converted.extra, name, _date_text(text))
            else:
                _add_extra(converted.extra, name, text.lstrip("@") if kind == "person" else text)
        return relations


class _NotionHooks(HtmlHooks):
    keep_newlines = True

    def __init__(self, reader: NotionReader, page: _Page, converted: _Converted):
        self.reader = reader
        self.folder = posixpath.dirname(page.path)
        self.converted = converted

    def skip(self, node: Node) -> bool:
        classes = node.classes
        if "table_of_contents" in classes:  # only repeats the headings
            return True
        if node.tag in {"span", "img"} and ("icon" in classes or "user-icon" in classes):
            return True
        return "checkbox" in classes and node.parent is not None and node.parent.tag == "li"

    def checkbox(self, item: Node) -> bool | None:
        box = next((child for child in item.elements() if "checkbox" in child.classes), None)
        return None if box is None else "checkbox-on" in box.classes

    def block(self, node: Node, converter: HtmlConverter) -> list[Block] | None:
        classes = node.classes
        if "checkbox" in classes:  # in a database table
            return [Block("text", "x")] if "checkbox-on" in classes else []
        if node.tag == "figure" and "callout" in classes:
            parts = node.elements()
            if not parts:
                return []
            icon = " ".join(parts[0].text().split()) if len(parts) > 1 else ""
            content = converter.blocks(parts[-1].children)
            return converter.quote(content, prefix=f"{icon} " if icon else "")
        if node.tag == "figure" and "equation" in classes:
            formula = _formula(node)
            return [Block("text", f"$${formula}$$")] if formula else []
        if node.tag == "a" and "bookmark" in classes:
            title = node.find("div", "bookmark-title")
            label = " ".join(title.text().split()) if title is not None else ""
            href = node.attrs.get("href", "")
            if not href.lower().startswith(("http://", "https://")):
                return [Block("text", escape_inline(label))] if label else []
            return [Block("text", f"[{escape_link_label(label or href)}]({escape_link_target(href)})")]
        if node.tag == "ul" and "toggle" in classes:
            return [block for item in node.elements() for block in converter.blocks(item.children)]
        if node.tag == "details":
            return self._toggle(node, converter)
        return None

    def _toggle(self, node: Node, converter: HtmlConverter) -> list[Block]:
        summary = next((child for child in node.elements() if child.tag == "summary"), None)
        rest = [child for child in node.children if child is not summary]
        blocks: list[Block] = []
        if summary is not None:
            title = " ".join(converter.inline(summary.children).split())
            level = next((level for size, level in _HEADING_SIZES.items() if size in summary.attrs.get("style", "")), 0)
            if title and level:
                blocks.append(Block("heading", f"{'#' * level} {title}"))
            elif title:
                blocks.append(Block("text", title if title.startswith("**") else f"**{title}**"))
        return [*blocks, *converter.blocks(rest)]

    def inline(self, node: Node, converter: HtmlConverter) -> str | None:
        classes = node.classes
        if "notion-text-equation-token" in classes:
            formula = " ".join(_formula(node).split())
            return f"${formula}$" if formula else ""
        if node.tag == "time":
            return escape_inline(node.text().strip().lstrip("@"))
        if node.tag == "span" and "selected-value" in classes and node.parent is not None:
            following = node.parent.elements()
            separator = "" if following and following[-1] is node else ", "
            return escape_inline(" ".join(node.text().split())) + separator
        if node.tag == "a":
            children = [child for child in node.children if not isinstance(child, str) or child.strip()]
            if len(children) == 1 and isinstance(children[0], Node) and children[0].tag == "img":
                # Notion wraps every picture in a link to its own file.
                return converter.inline(children)
        return None

    def link(self, href: str, label: str) -> str | None:
        try:
            parts = urlsplit(href)
        except ValueError:
            return None
        if parts.scheme.lower() in {"http", "https"}:
            host = (parts.hostname or "").lower()
            if host == "notion.so" or host.endswith((".notion.so", ".notion.site")):
                ids = _ANY_ID.findall(f"{parts.path}?{parts.query}")
                page_id = ids[-1].replace("-", "").lower() if ids else ""
                if page_id in self.reader._pages:
                    return self.reader.links.note([page_id], label or self.reader._pages[page_id].title)
            return None
        if parts.scheme or not parts.path:
            return None
        path = unquote(parts.path)
        if path.lower().endswith(".html"):
            page_id = _file_id(path)
            if not page_id:
                return None
            page = self.reader._pages.get(page_id)
            return self.reader.links.note([page_id], label or (page.title if page else "Seite"))
        if path.lower().endswith(".csv"):
            return escape_inline(label)
        return self._asset(path, label or posixpath.basename(path), image=False)

    def image(self, src: str, alt: str) -> str | None:
        try:
            parts = urlsplit(src)
        except ValueError:
            return ""
        if parts.scheme or not parts.path:
            return None
        path = unquote(parts.path)
        return self._asset(path, alt or posixpath.basename(path), image=True)

    def _asset(self, path: str, label: str, *, image: bool) -> str:
        key = posixpath.normpath(posixpath.join(self.folder, path)).lower()
        entry = self.reader._attachments.get(key)
        if entry is None:
            return self.reader.links.asset(f"?{path}", label, image=False)
        self.converted.assets[key] = entry
        return self.reader.links.asset(key, label, image=image)


def _formula(node: Node) -> str:
    annotation = node.find("annotation")
    return annotation.text().strip() if annotation is not None else ""


def _without_ids(value: str) -> str:
    return " ".join(_ANY_ID.sub(" ", value).split())


def _file_id(path: str) -> str:
    """The id at the end of a file or folder name."""
    name = posixpath.basename(path)
    name = name[:-5] if name.lower().endswith(".html") else name
    name = name[:-4] if name.lower().endswith("_all") else name
    match = re.search(rf"(?:{_UUID}|{_ID})$", name, re.IGNORECASE)
    return match.group(0).replace("-", "").lower() if match else ""


def _add_extra(extra: dict[str, Any], name: str, value: Any) -> None:
    key = f"notion_{name}"
    counter = 2
    while key in extra:
        key = f"notion_{name}_{counter}"
        counter += 1
    extra[key] = value


def _parse_date(text: str) -> date | datetime | None:
    """A date only when it can be read in one way; otherwise None."""
    clean = text.strip().lstrip("@").strip()
    for pattern in _DATE_PATTERNS:
        match = pattern.fullmatch(clean)
        if not match:
            continue
        parts = match.groupdict()
        if parts.get("name"):
            month, day = _MONTHS.get(parts["name"].lower(), 0), int(parts["day"])
        elif parts.get("first"):
            first, second = int(parts["first"]), int(parts["second"])
            if first <= 12 and second <= 12 and first != second:
                return None  # 03/04 is March 4th or April 3rd
            month, day = (second, first) if first > 12 else (first, second)
        else:
            month, day = int(parts["month"]), int(parts["day"])
        try:
            if parts["hour"] is None:
                return date(int(parts["year"]), month, day)
            hour = int(parts["hour"])
            if parts["ampm"]:
                hour = hour % 12 + (12 if parts["ampm"].upper() == "PM" else 0)
            return datetime(int(parts["year"]), month, day, hour, int(parts["minute"]))
        except ValueError:
            return None
    return None


def _date_text(text: str) -> str:
    """ISO for a readable date or range, else the original text."""
    values = [_parse_date(part) for part in text.split("→")]
    if not all(values):
        return text.lstrip("@")
    return " - ".join(
        value.isoformat(timespec="minutes") if isinstance(value, datetime) else value.isoformat() for value in values
    )
