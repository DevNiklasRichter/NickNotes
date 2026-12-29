"""HTML -> Markdown, ohne Wissen ueber eine Quelle."""
from __future__ import annotations

import time
import unittest

from src.backend.nicknotes_backend.importers.html_markdown import MAX_DEPTH, HtmlConverter, parse_html
from src.backend.nicknotes_backend.markdown_syntax import prose_text
from src.backend.nicknotes_backend.todos import TODO_LINE_PATTERN, WIKILINK_PATTERN
from src.backend.nicknotes_backend.vault import INLINE_TAG_PATTERN


def convert(html: str) -> str:
    return HtmlConverter().convert(parse_html(html))


class HtmlMarkdownTests(unittest.TestCase):
    def test_blocks_and_inline_formatting(self) -> None:
        body = convert(
            "<h2>Titel</h2><p><b>fett</b> <em>kursiv</em> <s>weg</s> <code>a*b_c</code><br>zweite Zeile</p>"
            "<ul><li>eins<ul><li>darunter</li></ul></li><li>zwei</li></ul><ol start='3'><li>drei</li></ol>"
            "<ul><li><input type='checkbox' checked> fertig</li><li><input type='checkbox'>offen</li></ul>"
            "<blockquote><p>Zitat</p><p>weiter</p></blockquote><hr><p>Ende</p>"
        )
        self.assertEqual(
            body,
            "## Titel\n\n**fett** *kursiv* ~~weg~~ `a*b_c`\nzweite Zeile\n\n- eins\n  - darunter\n- zwei\n3. drei\n"
            "- [x] fertig\n- [ ] offen\n\n> Zitat\n>\n> weiter\n\n---\n\nEnde",
        )

    def test_code_block_and_table(self) -> None:
        body = convert(
            "<pre><code class='language-python'>x = '**' # [[a]] {tag:a/b}\n```\n  y</code></pre>"
            "<table><thead><tr><th>A|B</th><th>C</th></tr></thead><tbody><tr><td><p>1</p><p>2</p></td><td><code>a|b</code></td></tr></tbody></table>"
        )
        self.assertIn("````python\nx = '**' # [[a]] {tag:a/b}\n```\n  y\n````", body)
        self.assertIn("| A\\|B | C |\n| --- | --- |\n| 1<br>2 | `a\\|b` |", body)

    def test_links_and_images(self) -> None:
        body = convert(
            "<p><a href='https://example.org/a_(b)'>Seite</a> <a href='javascript:alert(1)'>boese</a> "
            "<a href='relativ.html'>relativ</a> <img src='https://example.org/x.png' alt='Bild'> https://example.org/a_b_*c*</p>"
            "<script>alert(1)</script><style>p{}</style><custom>bleibt</custom>"
        )
        self.assertIn("[Seite](https://example.org/a_%28b%29) boese relativ [Bild](https://example.org/x.png)", body)
        self.assertIn("[https://example.org/a_b_*c*](https://example.org/a_b_*c*)", body)
        self.assertIn("bleibt", body)
        self.assertNotIn("alert", body)
        self.assertNotIn("p{}", body)

    def test_text_that_looks_like_markdown_stays_text(self) -> None:
        samples = [
            "*stern* und **zwei**", "_unter_", "# keine Ueberschrift", "[[kein Link]]", "{tag:kein/tag}",
            "- [ ] kein Todo", "[ ] auch nicht", "> kein Zitat", "1. keine Liste", "---", "```", "~~nein~~",
            "[a](https://example.org)", "<b>kein HTML</b>", "| a | b |", "a `nicht` code",
        ]
        html = "".join(f"<p>{sample.replace('<', '&lt;').replace('>', '&gt;')}</p>" for sample in samples)
        html += "<ul><li>[ ] in Liste</li></ul><table><tr><td>a|b [[c]]</td></tr></table>"
        body = convert(html)
        visible = prose_text(body)
        self.assertIsNone(WIKILINK_PATTERN.search(visible))
        self.assertIsNone(INLINE_TAG_PATTERN.search(visible))
        self.assertEqual([line for line in body.split("\n") if TODO_LINE_PATTERN.match(line)], [])
        for line in body.split("\n\n"):
            self.assertNotRegex(line, r"^(#|>|```|~~~|---$|1\. |1\) )")
        for expected in ("\\*stern\\* und \\*\\*zwei\\*\\*", "1\\. keine Liste", "\\_unter\\_", "- \\[ ] in Liste", "a\\|b", "\\| a | b |"):
            self.assertIn(expected, body)
        self.assertEqual(convert("<p>snake_case, 2 * 3 und C:\\Users</p>"), "snake_case, 2 * 3 und C:\\Users")

    def test_escaped_backtick_opens_no_code(self) -> None:
        # Otherwise a link between two literal backticks would be skipped as code.
        self.assertIn("[[x]]", prose_text("a \\`[[x]]\\` b"))
        self.assertNotIn("[[x]]", prose_text("a `[[x]]` b"))

    def test_nesting_is_limited(self) -> None:
        body = convert("<div>" * 5000 + "tief" + "</div>" * 5000 + "<p>danach</p>")
        self.assertEqual(body, "tief\n\ndanach")
        node, depth = parse_html("<ul><li>" * 2000), 0
        while node.elements():
            node, depth = node.elements()[0], depth + 1
        self.assertLessEqual(depth, MAX_DEPTH + 1)

    def test_large_or_hostile_input_stays_linear(self) -> None:
        for fragment in ("<div>x", "</div>", "<a href=", "<!--", "<![CDATA[", "&#", "**_[[{tag:`~", "< a ", "<p>a</p>", "[](", "<b>x</b>"):
            durations = []
            for size in (40_000, 160_000):
                html = "<p>" + fragment * (size // len(fragment))
                start = time.perf_counter()
                convert(html)
                durations.append(time.perf_counter() - start)
            # Four times the input: quadratic work would take about sixteen times as long.
            self.assertLess(durations[1], max(durations[0] * 9, 0.5), f"{fragment!r}: {durations}")


if __name__ == "__main__":
    unittest.main()
