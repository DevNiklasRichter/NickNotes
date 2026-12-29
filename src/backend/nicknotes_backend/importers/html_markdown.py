"""HTML -> Markdown fuer Importquellen, dazu die Markdown-Bausteine, die auch der OneNote-Leser nutzt.

Nichts hier kennt eine bestimmte Quelle; Sonderfaelle kommen ueber `HtmlHooks`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from .model import escape_link_label

BLOCKED_LINK_SCHEMES = {"javascript", "vbscript", "data"}
MAX_DEPTH = 100  # deeper elements stay part of their parent; this bounds every recursion

_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_DROPPED_TAGS = {"script", "style", "svg", "template", "noscript"}
_BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "body", "center", "dd", "details", "div", "dl", "dt", "figcaption",
    "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "html", "li", "main", "nav", "ol",
    "p", "pre", "section", "summary", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
}
_TRAIT_TAGS = {"b": "bold", "strong": "bold", "i": "italic", "em": "italic", "s": "strike", "strike": "strike", "del": "strike", "code": "code", "tt": "code"}


# -- shared Markdown helpers ----------------------------------------------------


@dataclass
class Block:
    kind: str
    text: str


@dataclass
class Run:
    text: str
    traits: frozenset[str]
    link: int | None = None
    raw: bool = False  # already Markdown, never escaped


_BLOCK_START_PATTERN = re.compile(r"^(#{1,6}(\s|$)|>|\d{1,9}[.)](\s|$)|[-+*](\s|$))")


def escape_block_start(text: str) -> str:
    """Keeps a plain paragraph from turning into a heading, quote or list."""
    if not _BLOCK_START_PATTERN.match(text):
        return text
    # A digit cannot be escaped; in "1." the backslash belongs before the dot.
    position = len(text) - len(text.lstrip("0123456789"))
    return f"{text[:position]}\\{text[position:]}"


def join_blocks(blocks: list[Block]) -> str:
    """Blank lines between blocks, except within a list, a quote or a run of "line" blocks ("break" ends such a run)."""
    lines: list[str] = []
    previous = ""
    for block in blocks:
        if block.kind == "break" and previous == "line":
            previous = "break"
        if not block.text.strip():
            continue
        if block.kind == "code":
            if previous != "code":
                if lines:
                    lines.append("")
                lines.append("```")
            lines.extend(block.text.split("\n"))
            previous = "code"
            continue
        if previous == "code":
            lines.append("```")
        if lines and not (previous == block.kind and block.kind in {"line", "list", "quote"}):
            lines.append("")
        lines.extend(block.text.split("\n"))
        previous = block.kind
    if previous == "code":
        lines.append("```")
    return "\n".join(lines).strip()


def apply_style_traits(traits: set[str], style: str | None) -> set[str]:
    for declaration in str(style or "").strip().split(";"):
        if ":" not in declaration:
            continue
        key, value = declaration.split(":", 1)
        key = key.strip().lower()
        value = " ".join(value.strip().lower().split())
        if key == "font-weight":
            if value == "bold" or value == "bolder" or (value.isdigit() and int(value) >= 600):
                traits.add("bold")
            elif value == "normal" or (value.isdigit() and int(value) < 600):
                traits.discard("bold")
        elif key == "font-style":
            if "italic" in value or "oblique" in value:
                traits.add("italic")
            elif value == "normal":
                traits.discard("italic")
        elif key == "text-decoration" and "line-through" in value:
            traits.add("strike")
        elif key == "font-family" and any(font in value for font in ("consolas", "courier", "monospace", "lucida console")):
            traits.add("code")
    return traits


def render_runs(runs: list[Run], *, linkify: bool) -> str:
    merged: list[Run] = []
    for run in runs:
        if merged and merged[-1].traits == run.traits:
            merged[-1] = Run(merged[-1].text + run.text, run.traits, run.link)
        else:
            merged.append(run)
    rendered: list[str] = []
    for run in merged:
        segments = []
        for segment in run.text.replace("\xa0", " ").split("\n"):
            lead, core, trail = _split_padding(segment)
            segments.append(f"{lead}{wrap_markup(core, run.traits, linkify)}{trail}")
        rendered.append("\n".join(segments))
    return "".join(rendered)


def _split_padding(segment: str) -> tuple[str, str, str]:
    core = segment.strip()
    if not core:
        return segment, "", ""
    start = len(segment) - len(segment.lstrip())
    return segment[:start], core, segment[start + len(core) :]


def wrap_markup(core: str, traits: frozenset[str], linkify: bool) -> str:
    if not core:
        return ""
    if "code" in traits:
        return code_span(core)
    text = linkify_plain_urls(core) if linkify else core
    # Markers wrap only visible text; "**Text **" would not render as bold.
    if "strike" in traits:
        text = f"~~{text}~~"
    if "italic" in traits:
        text = f"*{text}*"
    if "bold" in traits:
        text = f"**{text}**"
    return text


def code_span(text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    if not longest:
        return f"`{text}`"
    fence = "`" * (longest + 1)
    return f"{fence} {text} {fence}"


def clean_lines(text: str, *, keep_spaces: bool = False) -> str:
    lines: list[str] = []
    for line in text.replace("\xa0", " ").replace("\r", "").split("\n"):
        clean = line.rstrip() if keep_spaces else " ".join(line.split())
        if clean.strip():
            lines.append(clean)
    return "\n".join(lines)


def linkify_plain_urls(markdown: str) -> str:
    def replace(match: re.Match[str]) -> str:
        url = match.group(0)
        end = len(url)
        while end and url[end - 1] in ".,;:!?)]}":
            end -= 1
        return f"[{url[:end]}]({escape_link_target(url[:end])}){url[end:]}"

    return re.sub(r"(?<![\[(<])https?://[^\s<>\]]+", replace, markdown)


def escape_link_target(target: str | None) -> str:
    return str(target or "").strip().replace(" ", "%20").replace("(", "%28").replace(")", "%29")


# Characters that would be read as Markdown or as NickNotes syntax. A backslash shows them literally.
_URL = re.compile(r"(https?://[^\s<>\[\]]+)")
_INLINE_ESCAPES = re.compile(
    r"\\(?=[!-/:-@\[-`{-~])"
    r"|`"
    r"|\*(?!(?<=\s\*)\s)"
    r"|_(?!(?<=\s_)\s)(?!(?<=[^\W_]_)[^\W_])"
    r"|~(?=~)|(?<=~)~"
    r"|\[(?=\[)|(?<=\[)\["
    r"|\](?=[(\[:])"
    r"|<(?=[A-Za-z!/?][^<>]*>)"
)


def escape_inline(text: str) -> str:
    """Text of the source must stay text: no emphasis, code, link, wikilink or tag."""
    parts = _URL.split(text)
    for index in range(0, len(parts), 2):
        parts[index] = _INLINE_ESCAPES.sub(lambda match: "\\" + match.group(0), parts[index]).replace("{tag:", "{tag\\:")
    return "".join(parts)


_LINE_ESCAPES = re.compile(r"^(?:\|(?!\|)|[-=_](?=[-=_ \t|:]*$)|~~~|:?-{2,}:?[ \t]*\||\[[ xX]?\](?=\s|$))")


def escape_line_starts(text: str) -> str:
    """Applies to finished paragraph or list item text: nothing may start a block."""
    lines = []
    for line in text.split("\n"):
        line = escape_block_start(line)
        lines.append(f"\\{line}" if _LINE_ESCAPES.match(line) else line)
    return "\n".join(lines)


def code_block(text: str, language: str = "") -> str:
    longest = max((len(run) for run in re.findall(r"^\s*(`{3,})", text, re.MULTILINE)), default=2)
    fence = "`" * (longest + 1)
    return f"{fence}{re.sub(r'[^A-Za-z0-9+#.-]', '', language)}\n{text}\n{fence}"


# -- HTML tree -------------------------------------------------------------------


class Node:
    __slots__ = ("tag", "attrs", "children", "parent", "has_block")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "Node | None" = None):
        self.tag = tag
        self.attrs = attrs
        self.children: list[Node | str] = []
        self.parent = parent
        self.has_block = False

    @property
    def classes(self) -> list[str]:
        return self.attrs.get("class", "").split()

    def elements(self) -> "list[Node]":
        return [child for child in self.children if isinstance(child, Node)]

    def walk(self) -> "list[Node]":
        """All descendants in document order, without recursion."""
        found: list[Node] = []
        stack = self.elements()[::-1]
        while stack:
            node = stack.pop()
            found.append(node)
            stack.extend(node.elements()[::-1])
        return found

    def find_all(self, tag: str = "", css_class: str = "") -> "list[Node]":
        return [node for node in self.walk() if (not tag or node.tag == tag) and (not css_class or css_class in node.classes)]

    def find(self, tag: str = "", css_class: str = "") -> "Node | None":
        return next(iter(self.find_all(tag, css_class)), None)

    def text(self) -> str:
        parts: list[str] = []
        stack: list[Node | str] = [self]
        while stack:
            item = stack.pop()
            if isinstance(item, str):
                parts.append(item)
            elif item.tag == "br":
                parts.append("\n")
            elif item.tag not in _DROPPED_TAGS:
                stack.extend(item.children[::-1])
        return "".join(parts)


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("", {})
        self.stack = [self.root]
        self.open_tags: dict[str, int] = {}
        self.flattened: dict[str, int] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        parent = self.stack[-1]
        node = Node(tag, {key: value or "" for key, value in attrs}, parent)
        if tag not in _VOID_TAGS and len(self.stack) > MAX_DEPTH:
            self.flattened[tag] = self.flattened.get(tag, 0) + 1
            return
        parent.children.append(node)
        if tag in _BLOCK_TAGS:
            ancestor: Node | None = parent
            while ancestor is not None and not ancestor.has_block:
                ancestor.has_block = True
                ancestor = ancestor.parent
        if tag not in _VOID_TAGS:
            self.stack.append(node)
            self.open_tags[tag] = self.open_tags.get(tag, 0) + 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.flattened.get(tag):
            self.flattened[tag] -= 1
            return
        if not self.open_tags.get(tag):
            return  # stray end tag
        while len(self.stack) > 1:
            node = self.stack.pop()
            self.open_tags[node.tag] -= 1
            if node.tag == tag:
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def parse_html(text: str) -> Node:
    builder = _TreeBuilder()
    builder.feed(text)
    builder.close()
    return builder.root


# -- conversion ------------------------------------------------------------------


class HtmlHooks:
    """What a source may override. Every method returns None to keep the default."""

    keep_newlines = False  # True: line breaks in text are meant as such

    def skip(self, node: Node) -> bool:
        return False

    def block(self, node: Node, converter: "HtmlConverter") -> list[Block] | None:
        return None

    def inline(self, node: Node, converter: "HtmlConverter") -> str | None:
        """Markdown that replaces an inline element."""
        return None

    def link(self, href: str, label: str) -> str | None:
        return None

    def image(self, src: str, alt: str) -> str | None:
        return None

    def checkbox(self, item: Node) -> bool | None:
        """For a list item: ticked, open, or None when it is no to-do."""
        box = next((child for child in item.elements() if child.tag == "input" and child.attrs.get("type") == "checkbox"), None)
        return None if box is None else "checked" in box.attrs


class HtmlConverter:
    def __init__(self, hooks: HtmlHooks | None = None):
        self.hooks = hooks or HtmlHooks()

    def convert(self, node: Node) -> str:
        return join_blocks(self.blocks(node.children))

    def blocks(self, nodes: list[Node | str]) -> list[Block]:
        blocks: list[Block] = []
        inline: list[Node | str] = []

        def flush() -> None:
            text = self.inline(inline)
            inline.clear()
            if text:
                blocks.append(Block("text", escape_line_starts(text)))

        for node in nodes:
            if isinstance(node, Node):
                if node.tag in _DROPPED_TAGS or self.hooks.skip(node):
                    continue
                custom = self.hooks.block(node, self)
                if custom is not None:
                    flush()
                    blocks.extend(custom)
                    continue
                if node.tag in _BLOCK_TAGS or node.has_block:
                    flush()
                    blocks.extend(self._block(node))
                    continue
            inline.append(node)
        flush()
        return blocks

    def _block(self, node: Node) -> list[Block]:
        tag = node.tag
        if len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
            text = " ".join(self.inline(node.children).split())
            return [Block("heading", f"{'#' * int(tag[1])} {text}")] if text else []
        if tag in {"ul", "ol"}:
            return self._list(node)
        if tag == "li":
            return self._item(node, "-")
        if tag == "blockquote":
            return self.quote(self.blocks(node.children))
        if tag == "pre":
            return self._code(node)
        if tag == "table":
            return self._table(node)
        if tag == "hr":
            return [Block("rule", "---")]
        return self.blocks(node.children)

    @staticmethod
    def quote(blocks: list[Block], prefix: str = "") -> list[Block]:
        text = join_blocks(blocks)
        text = f"{prefix}{text}" if prefix else text
        # Not "quote": join_blocks would merge two neighbouring quotes into one.
        return [Block("blockquote", "\n".join(f"> {line}" if line else ">" for line in text.split("\n")))] if text else []

    def _list(self, node: Node) -> list[Block]:
        lines: list[str] = []
        number = int(node.attrs["start"]) if re.fullmatch(r"\d{1,9}", node.attrs.get("start", "")) else 1
        for child in node.children:
            if isinstance(child, str) or self.hooks.skip(child):
                continue
            if child.tag == "li":
                marker = f"{number}." if node.tag == "ol" else "-"
                number += 1
                lines.extend(block.text for block in self._item(child, marker))
            else:  # a nested list without its own item
                lines.extend("  " + line for block in self.blocks([child]) for line in block.text.split("\n"))
        return [Block("list", "\n".join(lines))] if lines else []

    def _item(self, item: Node, marker: str) -> list[Block]:
        checked = self.hooks.checkbox(item)
        head = marker if checked is None else f"- [{'x' if checked else ' '}]"
        blocks = self.blocks(item.children)
        first = blocks.pop(0).text if blocks and blocks[0].kind in {"text", "line"} else ""
        indent = " " * (len(marker) + 1 if checked is None else 2)
        first_lines = first.split("\n")
        lines = [f"{head} {first_lines[0]}".rstrip(), *(indent + line for line in first_lines[1:])]
        for block in blocks:
            if block.kind != "list":
                lines.append("")
            lines.extend(indent + line if line else "" for line in join_blocks([block]).split("\n"))
        return [Block("list", "\n".join(lines))]

    def _code(self, node: Node) -> list[Block]:
        language = ""
        for element in [node, *node.elements()]:
            language = language or next((name[9:] for name in element.classes if name.startswith("language-")), "")
        text = node.text().replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        return [Block("fence", code_block(text, language))] if text.strip() else []

    def _table(self, table: Node) -> list[Block]:
        rows: list[list[str]] = []
        pending = table.elements()[::-1]
        while pending:
            node = pending.pop()
            if node.tag == "tr":
                cells = [self.cell(cell) for cell in node.elements() if cell.tag in {"td", "th"}]
                if cells:
                    rows.append(cells)
            else:
                pending.extend(node.elements()[::-1])
        if not rows:
            return []
        width = max(len(row) for row in rows)
        rows = [row + [""] * (width - len(row)) for row in rows]
        lines = ["| " + " | ".join(rows[0]) + " |", "| " + " | ".join(["---"] * width) + " |"]
        lines.extend("| " + " | ".join(row) + " |" for row in rows[1:])
        return [Block("table", "\n".join(lines))]

    def cell(self, cell: Node) -> str:
        """One line; a nested table is flattened to its text."""
        if cell.find("table"):
            text = escape_inline(" ".join(cell.text().split()))
        else:
            text = join_blocks(self.blocks(cell.children))
        return "<br>".join(line.strip() for line in text.split("\n") if line.strip()).replace("|", "\\|")

    def inline(self, nodes: list[Node | str]) -> str:
        runs: list[Run] = []
        links: list[str] = []
        self._runs(nodes, frozenset(), None, runs, links)
        parts: list[str] = []
        start = 0
        while start < len(runs):
            end = start
            while end < len(runs) and runs[end].link == runs[start].link:
                end += 1
            group, link = runs[start:end], runs[start].link
            if link is None:
                parts.append(self._render(group, linkify=True))
            else:
                parts.append(self._link(links[link], self._render(group, linkify=False), "".join(run.text for run in group)))
            start = end
        return clean_lines("".join(parts))

    def _render(self, runs: list[Run], *, linkify: bool) -> str:
        """Escapes plain text, then adds the markers around runs with the same style."""
        merged: list[tuple[frozenset[str], list[Run]]] = []
        for run in runs:
            if merged and merged[-1][0] == run.traits:
                merged[-1][1].append(run)
            else:
                merged.append((run.traits, [run]))
        output: list[str] = []
        for traits, group in merged:
            pieces: list[str] = []
            plain: list[str] = []

            def flush() -> None:
                text = "".join(plain)
                plain.clear()
                pieces.append(text if "code" in traits else escape_inline(text))

            for run in group:
                if run.raw:
                    flush()
                    pieces.append(run.text)
                else:
                    plain.append(run.text)
            flush()
            segments = []
            for segment in "".join(pieces).replace("\xa0", " ").split("\n"):
                lead, core, trail = _split_padding(segment)
                segments.append(f"{lead}{wrap_markup(core, traits, linkify and 'code' not in traits)}{trail}")
            output.append("\n".join(segments))
        return "".join(output)

    def _runs(self, nodes: list[Any], traits: frozenset[str], link: int | None, runs: list[Run], links: list[str]) -> None:
        for node in nodes:
            if isinstance(node, str):
                text = node.replace("\r", "")
                if not self.hooks.keep_newlines:
                    text = re.sub(r"\s+", " ", text)
                runs.append(Run(text, traits, link))
                continue
            if node.tag in _DROPPED_TAGS or self.hooks.skip(node):
                continue
            custom = self.hooks.inline(node, self)
            if custom is not None:
                runs.append(Run(custom, traits, link, raw="code" not in traits))
                continue
            if node.tag == "br":
                runs.append(Run("\n", traits, link))
                continue
            if node.tag == "img":
                image = self._image(node)
                if image:
                    runs.append(Run(image, traits, link, raw=True))
                continue
            styled = apply_style_traits(set(traits), node.attrs.get("style"))
            if node.tag in _TRAIT_TAGS:
                styled.add(_TRAIT_TAGS[node.tag])
            next_link = link
            if node.tag == "a" and node.attrs.get("href") is not None:
                links.append(node.attrs["href"])
                next_link = len(links) - 1
            self._runs(node.children, frozenset(styled), next_link, runs, links)

    def _link(self, href: str, label: str, plain: str) -> str:
        href = href.strip()
        label = " ".join(label.split())
        custom = self.hooks.link(href, " ".join(plain.split()))
        if custom is not None:
            return custom
        try:
            scheme = urlsplit(href).scheme.lower()
        except ValueError:
            return label
        # Relative targets would point nowhere after the import.
        if not scheme or scheme in BLOCKED_LINK_SCHEMES or len(scheme) == 1:
            return label
        if label.startswith("!["):
            return label
        return f"[{label or escape_link_label(href)}]({escape_link_target(href)})"

    def _image(self, node: Node) -> str:
        src = node.attrs.get("src", "").strip()
        alt = " ".join(node.attrs.get("alt", "").split())[:120]
        custom = self.hooks.image(src, alt)
        if custom is not None:
            return custom
        if src.lower().startswith(("http://", "https://")):
            # The app loads no images from the internet; a link keeps the address.
            return f"[{escape_link_label(alt or 'Bild')}]({escape_link_target(src)})"
        return escape_inline(alt)
