"""Notion-Import (HTML-Export). Alle ZIPs entstehen im Test, die Inhalte sind erfunden."""
from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from pydantic import ValidationError

from src.backend.commands import ImportRequest
from src.backend.nicknotes_backend.importers import create_reader
from src.backend.nicknotes_backend.importers.model import ImportValidationError
from src.backend.nicknotes_backend.importers.writer import ImportWriter
from src.backend.nicknotes_backend.indexer import VaultIndexer
from src.backend.nicknotes_backend.markdown_io import parse_markdown_text
from src.backend.nicknotes_backend.vault import VaultManager

HOME, TRIP, TWIN_A, TWIN_B, DB, ROW, GONE = (digit * 32 for digit in "1234567")


def dashed(page_id: str) -> str:
    return f"{page_id[:8]}-{page_id[8:12]}-{page_id[12:16]}-{page_id[16:20]}-{page_id[20:]}"


def page(page_id: str, title: str, body: str = "", properties: str = "") -> str:
    table = f'<table class="properties"><tbody>{properties}</tbody></table>' if properties else ""
    return (
        f"<html><head><meta charset='utf-8'><title>{title}</title><style>p{{}}</style></head><body>"
        f'<article id="{dashed(page_id)}" class="page sans"><header><h1 class="page-title">{title}</h1>'
        f'<p class="page-description"></p>{table}</header><div class="page-body">{body}</div></article></body></html>'
    )


def prop(kind: str, name: str, value: str) -> str:
    return f'<tr class="property-row property-row-{kind}"><th><span class="icon"><svg/></span>{name}</th><td>{value}</td></tr>'


def select(*values: str) -> str:
    return "".join(f'<span class="selected-value select-value-color-blue">{value}</span>' for value in values)


def link(target: str, label: str) -> str:
    return f'<a href="{quote(target)}">{label}</a>'


def zipped(files: dict[str, str | bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class NotionImportTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.notebase = self.root / "notebase"
        self.notebase.mkdir()
        self.vault = VaultManager(self.notebase)
        self.vault.ensure_structure()
        self.zips: list[Path] = []

    def export(self, *parts: dict[str, str | bytes], name: str = "export.zip") -> Path:
        """Wraps the parts like Notion does: one ZIP holding `Export-...-Part-n.zip`, each with a root folder."""
        inner = {
            f"Export-abcd1234-Part-{number}.zip": zipped({f"Export-abcd1234-ef/{key}": value for key, value in files.items()})
            for number, files in enumerate(parts, start=1)
        }
        path = self.root / name
        path.write_bytes(zipped(inner))
        self.zips.append(path)
        return path

    def reader(self, **options):
        return create_reader("notion", [str(path) for path in self.zips], ImportRequest(kind="notion", options=options).options, self.vault)

    def run_import(self, **options) -> dict:
        reader = self.reader(**options)
        self.writer = ImportWriter(self.vault, reader)
        return self.writer.run([str(path) for path in self.zips], "Ziel")

    def preview(self, **options) -> dict:
        reader = self.reader(**options)
        try:
            return reader.preview().as_dict()
        finally:
            reader.close()

    def note(self, relative: str) -> tuple[dict, str]:
        return parse_markdown_text((self.notebase / "Ziel" / f"{relative}.md").read_text(encoding="utf-8"))

    def body(self, relative: str) -> str:
        return self.note(relative)[1].strip()

    def files(self) -> list[str]:
        folder = self.notebase / "Ziel"
        return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*.md"))

    def workspace(self) -> None:
        home = f"Start {HOME}"
        trip = f"{home}/Reise nach Köl {TRIP}"  # Notion shortens file names
        self.export(
            {
                "index.html": "<html></html>",
                f"{home}.html": page(
                    HOME,
                    "Start",
                    f'<figure class="link-to-page">{link(f"Start {HOME}/Reise nach Köl {TRIP}.html", "Reise")}</figure>'
                    f"<p>{link(f'Start {HOME}/Notiz {TWIN_A}.html', 'erste')} und {link(f'Start {HOME}/Notiz {TWIN_B}.html', 'zweite')}, "
                    f'<a href="https://www.notion.so/Reise-{TRIP}">per Adresse</a>, <a href="https://www.notion.so/Weg-{GONE}">fremd</a>, '
                    f"{link(f'Weg {GONE}.html', 'fehlt')}</p>",
                ),
                f"{trip}.html": page(TRIP, "Reise nach Köln: Übersicht", "<p>Domstadt</p>"),
                f"{home}/Notiz {TWIN_A}.html": page(TWIN_A, "Notiz", "<p>A</p>"),
            },
            {f"{home}/Notiz {TWIN_B}.html": page(TWIN_B, "Notiz", "<p>B</p>")},
        )

    def test_pages_are_linked_by_id_across_parts(self) -> None:
        self.workspace()
        preview = self.preview()
        self.assertEqual((preview["sourceName"], preview["notes"]), ("Notion", 4))
        result = self.run_import()
        self.assertEqual(result["importedNotes"], 4)
        trip = next(name[:-3] for name in self.files() if "Reise" in name)
        self.assertEqual(self.files(), sorted(["Start.md", "Start/Notiz.md", "Start/Notiz_2.md", f"{trip}.md"]))
        self.assertTrue(trip.startswith("Start/"))
        self.assertEqual(self.note(trip)[0]["title"], "Reise nach Köln: Übersicht")
        body = self.body("Start")
        self.assertIn(f"[[Ziel/{trip}|Reise]]", body)
        self.assertIn(f"[[Ziel/{trip}|per Adresse]]", body)
        self.assertIn("[[Ziel/Start/Notiz|erste]] und [[Ziel/Start/Notiz_2|zweite]]", body)
        self.assertIn(f"[fremd](https://www.notion.so/Weg-{GONE})", body)
        self.assertIn(" fehlt", body)
        self.assertTrue(any("nicht im Import enthalten: „fehlt“" in item for item in result["warnings"]))
        for name in self.files():
            meta, text = self.note(name[:-3])
            self.assertNotRegex(f"{name} {meta['title']}", r"[0-9a-f]{32}")
            self.assertNotRegex(text, r"[0-9a-f]{32}(?!\))")
        self.assertEqual(self.note("Start")[0]["import_id"], HOME)

    def test_folders_without_ids_and_database_rows(self) -> None:
        table = (
            '<table class="collection-content"><thead><tr><th><span class="icon"><svg/></span>Name</th><th>Status</th><th>Fertig</th><th>Art</th></tr></thead>'
            f'<tbody><tr><td class="cell-title">{link(f"Liste/Aufgabe {ROW}.html", "Aufgabe")}</td>'
            f'<td><span class="status-value">Offen</span></td><td><div class="checkbox checkbox-on"></div></td><td>{select("a", "b")}</td></tr></tbody></table>'
        )
        properties = (
            prop("status", "Status", '<span class="status-value">Offen</span>')
            + prop("relation", "Gehört zu", link(f"../Liste {DB}.html", "Liste"))
            + prop("select", "Ort", select("Büro"))
            + prop("multi_select", "Tags", select("alpha/eins", "beta"))
            + prop("created_time", "Erstellt", "<time>@January 5, 2024 3:04 PM</time>")
            + prop("last_edited_time", "Geändert", "<time>@7. März 2024 09:00</time>")
            + prop("checkbox", "Wichtig", '<div class="checkbox checkbox-off"></div>')
            + prop("number", "Anzahl", "3")
            + prop("date", "Fällig", "<time>@03/04/2024</time>")
            + prop("date", "Zeitraum", "<time>@May 2, 2024 → May 4, 2024</time>")
            + prop("text", "id", "fremd")
        )
        self.export(
            {
                f"Liste {DB}.html": page(DB, "Liste", table),
                f"Liste/Aufgabe {ROW}.html": page(ROW, "Aufgabe", "<p>Inhalt</p>", properties),
            }
        )
        result = self.run_import()
        self.assertEqual(self.files(), ["Liste.md", "Liste/Aufgabe.md"])
        self.assertEqual(
            self.body("Liste"),
            "| Name | Status | Fertig | Art |\n| --- | --- | --- | --- |\n| [[Ziel/Liste/Aufgabe]] | Offen | x | a, b |",
        )
        meta, body = self.note("Liste/Aufgabe")
        self.assertEqual(body.strip(), "Inhalt\n\n## Verknüpfungen\n\n- Gehört zu: [[Ziel/Liste]]")
        self.assertEqual(meta["type"], "note")
        self.assertEqual(meta["tags"], ["ort:buero", "topic:alpha-eins", "topic:beta"])
        self.assertEqual(datetime.fromisoformat(meta["created_at"]).replace(tzinfo=None), datetime(2024, 1, 5, 15, 4))
        self.assertEqual(datetime.fromisoformat(meta["updated_at"]).replace(tzinfo=None), datetime(2024, 3, 7, 9, 0))
        self.assertEqual(
            {key: meta[key] for key in meta if key.startswith("notion_")},
            {"notion_Status": "Offen", "notion_Wichtig": False, "notion_Anzahl": 3, "notion_Fällig": "03/04/2024", "notion_Zeitraum": "2024-05-02 - 2024-05-04", "notion_id": "fremd"},
        )
        self.assertEqual(result["importedNotes"], 2)
        indexer = VaultIndexer(self.vault.db_path)
        self.addCleanup(indexer.close)
        indexer.reindex_vault(self.notebase)

    def test_select_tags_can_be_switched_off(self) -> None:
        self.export({f"A {HOME}.html": page(HOME, "A", "", prop("select", "Ort", select("Büro")))})
        self.assertEqual(self.preview()["tags"], 1)
        self.assertEqual(self.preview(tagsFromSelects=False)["tags"], 0)
        self.run_import(tagsFromSelects=False)
        meta, _body = self.note("A")
        self.assertEqual(meta["tags"], [])
        self.assertEqual(meta["notion_Ort"], "Büro")

    def test_values_without_a_tag_and_full_addresses_are_kept(self) -> None:
        properties = (
            prop("multi_select", "Tags", select("Rot", "日本"))
            + prop("select", "Land", select("日本"))
            + prop("url", "Quelle", '<a href="https://example.org/a_b?c=1">example.org</a>')
        )
        self.export({f"A {HOME}.html": page(HOME, "A", "", properties)})
        self.assertEqual(self.preview()["tags"], 1)
        self.run_import()
        meta, _body = self.note("A")
        self.assertEqual(meta["tags"], ["topic:rot"])
        self.assertEqual(
            {key: meta[key] for key in meta if key.startswith("notion_")},
            {"notion_Tags": ["日本"], "notion_Land": "日本", "notion_Quelle": "https://example.org/a_b?c=1"},
        )

    def test_neighbouring_quotes_stay_apart_and_the_contents_list_is_left_out(self) -> None:
        body = (
            '<nav class="block-color-gray table_of_contents"><div class="table_of_contents-item"><a href="#x">Kapitel</a></div></nav>'
            '<h1>Kapitel</h1><blockquote>Zitat</blockquote><figure class="callout"><div>Hinweis</div></figure>'
        )
        self.export({f"A {HOME}.html": page(HOME, "A", body)})
        self.run_import()
        self.assertEqual(self.body("A"), "# Kapitel\n\n> Zitat\n\n> Hinweis")

    def test_options_are_validated_per_kind(self) -> None:
        for kind, options in (("notion", {"unbekannt": 1}), ("markdown", {"tagsFromSelects": False}), ("onenote", {"x": 1})):
            with self.assertRaises(ValidationError):
                ImportRequest(kind=kind, options=options)
        self.assertTrue(ImportRequest(kind="notion").options.tags_from_selects)

    def test_blocks_of_a_page(self) -> None:
        body = (
            '<ul class="to-do-list"><li><div class="checkbox checkbox-on"></div> <span class="to-do-children-checked">fertig</span>'
            '<div class="indented"><ul class="to-do-list"><li><div class="checkbox checkbox-off"></div> <span>darunter</span></li></ul></div></li></ul>'
            '<ul class="toggle"><li><details open=""><summary>Mehr</summary><p>versteckt</p></details></li></ul>'
            '<details><summary style="font-size:1.5em">Klappe</summary><div class="indented"><p>innen</p></div></details>'
            '<figure class="callout"><div style="font-size:1.5em"><span class="icon">💡</span></div><div style="width:100%">Merke<p>zweitens</p></div></figure>'
            '<figure><a href="https://example.org/x" class="bookmark source"><div class="bookmark-info"><div class="bookmark-title">Titel</div>'
            '<div class="bookmark-description">lang</div></div></a></figure>'
            '<figure class="equation"><style>x{}</style><div><span class="katex"><math><semantics><mrow>q</mrow>'
            '<annotation encoding="application/x-tex">a^2</annotation></semantics></math></span></div></figure>'
            '<p>Inline <span class="notion-text-equation-token"><span class="katex"><math><annotation>b_1</annotation></math></span></span> '
            '<time>@January 5, 2024</time></p>'
            '<pre class="code"><code class="language-Python">if a:\n    b = "[[x]] *y*"</code></pre>'
            "<p>Zeile eins\nZeile zwei</p>"
        )
        self.export({f"A {HOME}.html": page(HOME, "A", body)})
        self.run_import()
        self.assertEqual(
            self.body("A"),
            "- [x] fertig\n  - [ ] darunter\n\n**Mehr**\n\nversteckt\n\n## Klappe\n\ninnen\n\n> 💡 Merke\n>\n> zweitens\n\n"
            "[Titel](https://example.org/x)\n\n$$a^2$$\n\nInline $b_1$ January 5, 2024\n\n"
            '```Python\nif a:\n    b = "[[x]] *y*"\n```\n\nZeile eins\nZeile zwei',
        )

    def test_images_and_files(self) -> None:
        folder = f"A {HOME}"
        body = (
            f'<figure class="image"><a href="{quote(folder)}/Bild%201.png"><img style="width:1px" src="{quote(folder)}/Bild%201.png"></a></figure>'
            f'<figure><div class="source">{link(f"{folder}/plan.pdf", "plan.pdf")}</div></figure>'
            f'<figure><div class="source">{link(f"{folder}/weg.pdf", "weg.pdf")}</div></figure>'
            '<figure class="image"><img src="https://example.org/fern.png"></figure>'
        )
        self.export({f"{folder}.html": page(HOME, "A", body), f"{folder}/Bild 1.png": b"png", f"{folder}/plan.pdf": b"pdf"})
        self.assertEqual(self.preview()["attachments"], 2)
        result = self.run_import()
        text = self.body("A")
        self.assertRegex(text, r"!\[Bild 1\.png\]\(/\.media/Ziel/A/Bild_1\.png\)")
        self.assertIn("[plan.pdf](/.media/Ziel/A/plan.pdf)", text)
        self.assertIn("Anhang fehlt: weg.pdf", text)
        self.assertIn("[Bild](https://example.org/fern.png)", text)
        self.assertEqual(result["mediaFiles"], 2)

    def test_markdown_export_is_refused_in_the_preview(self) -> None:
        self.export({f"Seite {HOME}.md": "# Seite", f"Daten {DB}.csv": "a,b"})
        for action in (self.preview, self.run_import):
            with self.assertRaises(ImportValidationError) as caught:
                action()
            self.assertEqual(caught.exception.code, "import.notion.markdown_export")
            self.assertIn("als HTML exportieren", caught.exception.message)
        self.zips[0].unlink()  # closed again, also after the error

    def test_one_broken_page_does_not_stop_the_import(self) -> None:
        self.export(
            {
                f"Gut {HOME}.html": page(HOME, "Gut", "<p>ok</p>"),
                f"Kaputt {TRIP}.html": b"\x00\xff nothing useful",
                "fremd.html": "<html><body>keine Notion-Seite</body></html>",
            }
        )
        result = self.run_import()
        self.assertEqual(result["importedNotes"], 1)
        self.assertTrue(any("Kaputt" in item for item in result["warnings"]))
        self.assertFalse(any(TRIP in item for item in result["warnings"] if "konnte" in item))

    def test_second_import_creates_nothing_and_zips_are_closed(self) -> None:
        self.workspace()
        original = self.zips[0].read_bytes()
        self.preview()
        self.assertEqual(self.run_import()["importedNotes"], 4)
        before = self.files()
        second = self.run_import()
        self.assertEqual((second["importedNotes"], second["skippedDuplicates"], second["mediaFiles"]), (0, 4, 0))
        self.assertEqual(self.files(), before)
        self.assertEqual(self.zips[0].read_bytes(), original)
        # An import that is abandoned half way releases the file as well.
        reader = self.reader()
        next(reader.notes())
        reader.close()
        self.zips[0].unlink()


if __name__ == "__main__":
    unittest.main()
