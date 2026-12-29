"""Markdown-/Obsidian-Import. Alle Vaults werden im Test erzeugt, die Inhalte sind erfunden."""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from src.backend.nicknotes_backend.importers import create_reader
from src.backend.nicknotes_backend.importers.model import ImportValidationError
from src.backend.nicknotes_backend.importers.writer import ImportWriter
from src.backend.nicknotes_backend.indexer import VaultIndexer
from src.backend.nicknotes_backend.markdown_io import parse_markdown_text
from src.backend.nicknotes_backend.vault import VaultManager


class MarkdownImportTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.source = root / "Quelle"
        self.source.mkdir()
        self.notebase = root / "notebase"
        self.notebase.mkdir()
        self.vault = VaultManager(self.notebase)
        self.vault.ensure_structure()

    def put(self, relative: str, content: str | bytes = "Text\n") -> Path:
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return path

    def run_import(self) -> dict:
        reader = create_reader("markdown", [str(self.source)], {}, self.vault)
        self.writer = ImportWriter(self.vault, reader)
        return self.writer.run([str(self.source)], "Ziel")

    def preview(self) -> dict:
        reader = create_reader("markdown", [str(self.source)], {}, self.vault)
        try:
            return reader.preview().as_dict()
        finally:
            reader.close()

    def note(self, relative: str) -> tuple[dict, str]:
        return parse_markdown_text((self.notebase / "Ziel" / relative).read_text(encoding="utf-8"))

    def body(self, relative: str) -> str:
        return self.note(relative)[1].strip()

    def convert(self, text: str, **others: str) -> str:
        """Imports `text` as `Start.md` next to the given other files and returns the new body."""
        self.put("Start.md", text)
        for name, content in others.items():
            self.put(f"{name}.md", content)
        self.run_import()
        return self.body("Start.md")

    # -- links -------------------------------------------------------------

    def test_note_links_in_every_spelling(self) -> None:
        self.put("Ordner/Ziel Notiz.md")
        self.put("Notiz A.md")
        body = self.convert(
            "[[Notiz A]]\n[[Ordner/Ziel Notiz|Text]]\n[[notiz a#Titel]]\n[Text](Notiz%20A.md)\n"
            "[Teil](<Ordner/Ziel Notiz.md#Kapitel>)\n[[Notiz A.md]]\n"
        )
        self.assertEqual(
            body.splitlines(),
            [
                "[[Ziel/Notiz_A|Notiz A]]",
                "[[Ziel/Ordner/Ziel_Notiz|Text]]",
                "[[Ziel/Notiz_A#Titel|notiz a]]",
                "[[Ziel/Notiz_A|Text]]",
                "[[Ziel/Ordner/Ziel_Notiz#Kapitel|Teil]]",
                "[[Ziel/Notiz_A|Notiz A]]",
            ],
        )

    def test_heading_block_and_note_embeds(self) -> None:
        body = self.convert("[[#Ein Titel]] [[#^abc|Stelle]] [[Andere#^abc123]] ![[Andere]]\n", Andere="x\n")
        self.assertEqual(body, "Ein Titel Stelle [[Ziel/Andere]] [[Ziel/Andere]]")

    def test_relative_suffix_and_alias_resolution(self) -> None:
        self.put("a/b/Start.md", "[[../Nachbar]] [[c/Tief]] [[Kuerzel]]\n")
        self.put("a/Nachbar.md")
        self.put("x/c/Tief.md")
        self.put("y/Voller Name.md", "---\naliases: [Kuerzel]\n---\n")
        self.run_import()
        self.assertEqual(
            self.body("a/b/Start.md"),
            "[[Ziel/a/Nachbar]] [[Ziel/x/c/Tief]] [[Ziel/y/Voller_Name|Kuerzel]]",
        )

    def test_ambiguous_links_stay_text_unless_the_same_folder_decides(self) -> None:
        self.put("eins/Plan.md")
        self.put("zwei/Plan.md")
        self.put("zwei/Start.md", "[[Plan]]\n")
        self.put("Start.md", "[[Plan]] [[Plan|der Plan]] [x](Plan.md) [[Fehlt]]\n")
        result = self.run_import()
        self.assertEqual(self.body("zwei/Start.md"), "[[Ziel/zwei/Plan]]")
        self.assertEqual(self.body("Start.md"), "Plan der Plan x Fehlt")
        self.assertEqual(sum("nicht eindeutig" in item for item in result["warnings"]), 3)
        self.assertTrue(any("nicht im Import enthalten: „Fehlt“" in item for item in result["warnings"]))

    def test_links_in_tables_have_no_alias(self) -> None:
        body = self.convert(
            "| A | B |\n| - | - |\n| [[Andere\\|Name]] | x |\n\nA | B\n--- | ---\n[[Andere]] | y\n\n> | c |\n> |---|\n> | [[Andere]] |\n",
            Andere="x\n",
        )
        self.assertEqual(body.count("[[Ziel/Andere]]"), 3)
        self.assertNotIn("\\|", body)

    def test_link_in_bold_text_web_links_and_code_stay_usable(self) -> None:
        untouched = (
            "[Web](https://example.org/a.md#teil) <https://example.org/#x> https://example.org/#anker\n"
            "`[[Andere]] #kein` ``a ` [[Andere]]``\n"
            "```md\n[[Andere]] #kein ![[bild.png]]\n- [/] bleibt\n```\n"
            "> [!note]\n> ~~~\n> [[Andere]] #kein\n> ~~~\n"
            "%% [[Andere]] #kein %%\n$$ a #b $$\n"
            '<span style="color: #fff">rot</span>'
        )
        body = self.convert(f"**[[Andere]]**\n{untouched}\n", Andere="x\n")
        self.assertEqual(body, f"**[[Ziel/Andere]]**\n{untouched}")

    # -- media -------------------------------------------------------------

    def media(self, note: str = "Start") -> list[str]:
        folder = self.notebase / ".media"
        return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())

    def test_images_and_attachments_are_copied_per_note_without_size(self) -> None:
        self.put("anhang/bild.png", b"png")
        self.put("anhang/zweites Bild.jpeg", b"jpg")
        self.put("anhang/datei.pdf", b"pdf")
        self.put("anhang/unbenutzt.png", b"weg")
        self.put("Eins.md", "![[bild.png|300]]\n![[datei.pdf]]\n![Foto|200x100](anhang/zweites%20Bild.jpeg)\n[[datei.pdf|PDF]]\n")
        self.put("sub/Zwei.md", "![](../anhang/bild.png)\n![[fehlt.png]]\n")
        result = self.run_import()
        eins = self.body("Eins.md").splitlines()
        self.assertRegex(eins[0], r"^!\[bild\.png\]\(/\.media/Ziel/Eins/bild\.png\)$")
        self.assertEqual(eins[1], "[datei.pdf](/.media/Ziel/Eins/datei.pdf)")
        self.assertRegex(eins[2], r"^!\[Foto\]\(/\.media/Ziel/Eins/zweites_Bild\.jpg\)$")
        self.assertEqual(eins[3], "[PDF](/.media/Ziel/Eins/datei.pdf)")
        zwei = self.body("sub/Zwei.md")
        self.assertIn("(/.media/Ziel/sub/Zwei/bild.png)", zwei)
        self.assertIn("Anhang fehlt", zwei)
        self.assertEqual(
            self.media(),
            ["Ziel/Eins/bild.png", "Ziel/Eins/datei.pdf", "Ziel/Eins/zweites_Bild.jpg", "Ziel/sub/Zwei/bild.png"],
        )
        self.assertTrue(any("1 Datei(en) werden von keiner Notiz verwendet" in item for item in result["warnings"]))

    # -- tags, tasks, other syntax ------------------------------------------

    def test_inline_and_frontmatter_tags(self) -> None:
        body = self.convert(
            "---\ntags: [projekt/alpha/teil 1, Büro]\ntag: '#eins, #zwei'\n---\n"
            "# Titel\n#idee und #Arbeit/Büro, #2024 a#b (#nein) [#x](https://example.org) #y-1\n"
        )
        self.assertEqual(
            body,
            "# Titel\n{tag:topic/idee} und {tag:arbeit/buero}, #2024 a#b (#nein) [#x](https://example.org) {tag:topic/y-1}",
        )
        meta, _body = self.note("Start.md")
        self.assertEqual(meta["tags"], ["projekt:alpha-teil-1", "topic:buero", "topic:eins", "topic:zwei"])
        names = {entry[3] for entry in self.writer.tag_entries()}
        self.assertLessEqual({"alpha/teil 1", "Büro", "idee"}, names)

    def test_tasks_dates_and_unchanged_syntax(self) -> None:
        unchanged = "%%privat%% ==wichtig== $x^2$\n> [!tip] Hinweis\n> Inhalt"
        body = self.convert(
            "- [ ] offen 📅 2026-01-31\n- [x] fertig 📅2026-02-01 ⏫\n- [/] halb\n* [-] weg\n1. [>] spaeter\n"
            f"Termin 📅 2026-03-03\n{unchanged}\n"
        )
        self.assertEqual(
            body,
            "- [ ] offen @2026-01-31\n- [x] fertig @2026-02-01 ⏫\n- [ ] / halb\n* [ ] - weg\n1. [ ] > spaeter\n"
            f"Termin 📅 2026-03-03\n{unchanged}",
        )

    # -- metadata ------------------------------------------------------------

    def test_title_dates_and_extra_properties(self) -> None:
        self.put(
            "datei.md",
            "---\ntitle: Schöner Titel\ncreated: 2021-01-31 10:00:00Z\nmodified: 2021-02-01\n"
            "aliases: [a]\ncssclasses: [breit]\nid: fremd\ntype: task\nimport_id: fremd\n---\n# Andere Überschrift\n",
        )
        plain = self.put("ohne.md")
        os.utime(plain, (1_600_000_000, 1_600_000_000))
        self.run_import()
        meta, _body = self.note("Schöner_Titel.md")
        self.assertEqual(meta["title"], "Schöner Titel")
        self.assertEqual(datetime.fromisoformat(meta["created_at"]), datetime(2021, 1, 31, 10, tzinfo=timezone.utc))
        self.assertTrue(meta["updated_at"].startswith("2021-02-01"))
        self.assertEqual((meta["aliases"], meta["cssclasses"]), (["a"], ["breit"]))
        self.assertEqual((meta["markdown_id"], meta["markdown_type"], meta["markdown_import_id"]), ("fremd", "task", "fremd"))
        self.assertNotEqual(meta["id"], "fremd")
        self.assertEqual(meta["type"], "note")
        self.assertEqual(meta["import_source"], "markdown")
        self.assertEqual(meta["import_id"], "Quelle/datei.md")
        meta, _body = self.note("ohne.md")
        self.assertEqual(meta["title"], "ohne")
        self.assertEqual(datetime.fromisoformat(meta["updated_at"]).timestamp(), 1_600_000_000)

    def test_broken_frontmatter_is_kept_as_code_block(self) -> None:
        for name, header in {"doppelt": "a: 1\na: 2", "vorlage": "title: {{title}}", "kaputt": "x: [\n```"}.items():
            self.put(f"{name}.md", f"---\n{header}\n---\nInhalt [[linie]]\n")
        self.put("linie.md", "---\n\nnur eine Linie\n")
        result = self.run_import()
        self.assertEqual(result["importedNotes"], 4)
        self.assertEqual(self.body("doppelt.md"), "```yaml\na: 1\na: 2\n```\n\nInhalt [[Ziel/linie]]")
        self.assertIn("````yaml\nx: [\n```\n````", self.body("kaputt.md"))
        self.assertIn("{{title}}", self.body("vorlage.md"))
        self.assertEqual(self.body("linie.md"), "***\n\nnur eine Linie")
        self.assertEqual(sum("nicht lesbar" in item for item in result["warnings"]), 3)

    def test_encodings_and_line_endings(self) -> None:
        self.put("bom.md", b"\xef\xbb\xbf---\r\ntitle: Bom\r\n---\r\nzeile\r\n")
        self.put("alt.md", "Grüße".encode("cp1252"))
        result = self.run_import()
        self.assertEqual(self.body("Bom.md"), "zeile")
        self.assertEqual(self.body("alt.md"), "Grüße")
        self.assertTrue(any("Windows-1252" in item for item in result["warnings"]))

    # -- source and run ------------------------------------------------------

    def test_hidden_folders_and_unsupported_files_are_left_out(self) -> None:
        for name in (".obsidian/plugins/x.md", ".trash/alt.md", "node_modules/p/readme.md", "b.excalidraw.md"):
            self.put(name)
        self.put("a.canvas", "{}")
        self.put("c.base", "x")
        self.put("Start.md")
        preview = self.preview()
        self.assertEqual((preview["sourceName"], preview["notes"], preview["attachments"]), ("Obsidian", 1, 0))
        self.assertEqual(len([item for item in preview["warnings"] if "nicht als Notiz übernommen" in item]), 3)
        self.assertEqual(self.run_import()["importedNotes"], 1)
        self.assertEqual(self.note("Start.md")[0]["import_source"], "obsidian")

    def test_preview_counts_and_writes_nothing(self) -> None:
        self.put("Start.md", "---\ntags: [a]\n---\n#b #a ![[x.png]] [[Zwei]]\n")
        self.put("Zwei.md", "#b\n")
        self.put("x.png", b"x")
        before = sorted(self.notebase.rglob("*"))
        preview = self.preview()
        self.assertEqual((preview["sourceName"], preview["notes"], preview["attachments"], preview["tags"]), ("Markdown", 2, 1, 2))
        self.assertEqual(sorted(self.notebase.rglob("*")), before)

    def test_preview_names_unreadable_properties(self) -> None:
        self.put("a.md", "---\ntitle: {{title}}\n---\n")
        self.assertTrue(any("nicht lesbar" in item for item in self.preview()["warnings"]))

    def test_second_import_creates_nothing_and_the_source_is_unchanged(self) -> None:
        self.put(".obsidian/app.json", "{}")
        self.put("Start.md", "[[Zwei]] ![[x.png]]\n")
        self.put("sub/Zwei.md")
        self.put("x.png", b"x")
        before = {path: path.read_bytes() for path in self.source.rglob("*") if path.is_file()}
        self.assertEqual(self.run_import()["importedNotes"], 2)
        files = sorted(path for path in self.notebase.rglob("*.md"))
        second = self.run_import()
        self.assertEqual((second["importedNotes"], second["skippedDuplicates"], second["mediaFiles"]), (0, 2, 0))
        self.assertEqual(sorted(self.notebase.rglob("*.md")), files)
        self.assertEqual({path: path.read_bytes() for path in self.source.rglob("*") if path.is_file()}, before)
        indexer = VaultIndexer(self.vault.db_path)
        self.addCleanup(indexer.close)
        indexer.reindex_vault(self.notebase)  # fails on duplicate or unreadable notes

    def test_reserved_folders_are_renamed(self) -> None:
        self.put("daily/2026-01-01.md", "#x\n")
        self.put("tags/y.md")
        self.put("Start.md", "[[2026-01-01]]\n")
        reader = create_reader("markdown", [str(self.source)], {}, self.vault)
        ImportWriter(self.vault, reader).run([str(self.source)], "")
        self.assertTrue((self.notebase / "daily_Markdown" / "2026-01-01.md").is_file())
        self.assertTrue((self.notebase / "tags_Markdown" / "y.md").is_file())

    def test_only_one_folder_outside_the_notebase(self) -> None:
        file = self.put("a.md")
        for paths in ([str(file)], [str(self.notebase)], [str(self.source), str(self.source.parent / "notebase")]):
            with self.assertRaises((ImportValidationError, ValueError), msg=str(paths)):
                reader = create_reader("markdown", paths, {}, self.vault)
                try:
                    reader.check_ready()
                finally:
                    reader.close()


if __name__ == "__main__":
    unittest.main()
