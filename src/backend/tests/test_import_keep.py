"""Google-Keep-Import aus Takeout-ZIPs. Alles entsteht im Test, Inhalte und Adressen sind erfunden."""
from __future__ import annotations

import io
import json
import logging
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from src.backend.commands import ImportRequest
from src.backend.nicknotes_backend.importers import create_reader
from src.backend.nicknotes_backend.importers.model import ImportValidationError
from src.backend.nicknotes_backend.importers.writer import ImportWriter
from src.backend.nicknotes_backend.indexer import VaultIndexer
from src.backend.nicknotes_backend.markdown_io import parse_markdown_text
from src.backend.nicknotes_backend.markdown_syntax import prose_text
from src.backend.nicknotes_backend.todos import TODO_LINE_PATTERN, WIKILINK_PATTERN
from src.backend.nicknotes_backend.vault import INLINE_TAG_PATTERN, VaultManager

CREATED = 1_704_463_200_000_000  # 2024-01-05 14:00 UTC
FRIEND = "freundin@example.org"


def keep(title: str = "", created: int = CREATED, **fields) -> str:
    return json.dumps({"title": title, "createdTimestampUsec": created, "userEditedTimestampUsec": created + 1_000_000, **fields}, ensure_ascii=False)


class KeepImportTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.notebase = self.root / "notebase"
        self.notebase.mkdir()
        self.vault = VaultManager(self.notebase)
        self.vault.ensure_structure()
        self.sources: list[Path] = []

    def zip(self, name: str, files: dict[str, str | bytes]) -> Path:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for entry, content in files.items():
                archive.writestr(entry, content)
        path = self.root / f"{name}.zip"
        path.write_bytes(buffer.getvalue())
        self.sources.append(path)
        return path

    def reader(self):
        return create_reader("keep", [str(path) for path in self.sources], ImportRequest(kind="keep").options, self.vault)

    def run_import(self) -> dict:
        return ImportWriter(self.vault, self.reader()).run([str(path) for path in self.sources], "Ziel")

    def preview(self) -> dict:
        reader = self.reader()
        try:
            return reader.preview().as_dict()
        finally:
            reader.close()

    def note(self, relative: str) -> tuple[dict, str]:
        meta, body = parse_markdown_text((self.notebase / "Ziel" / f"{relative}.md").read_text(encoding="utf-8"))
        return meta, body.strip("\n")

    def files(self) -> list[str]:
        folder = self.notebase / "Ziel"
        return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*.md"))

    def test_plain_text_stays_text_and_lines_stay_lines(self) -> None:
        text = (
            "erste Zeile\nzweite *mit* _Zeichen_\n\n\n# kein Titel\n- [ ] kein Todo\n* [x] auch nicht\n1. [ ] nein\n"
            "[[kein Link]] {tag:a/b}\n    eingerückt - [ ] x\n    - [ ] y\n---\n> kein Zitat\nPfad C:\\\nhttps://example.org/a_b"
        )
        self.zip("a", {"Takeout/Notizen/A.json": keep("A", textContent=text, textContentHtml="<p>erste Zeile</p>")})
        self.run_import()
        body = self.note("A")[1]
        self.assertEqual(
            body,
            "erste Zeile\nzweite \\*mit\\* \\_Zeichen\\_\n\n\n\\# kein Titel\n\\- [ ] kein Todo\n\\* [x] auch nicht\n1\\. [ ] nein\n"
            "\\[\\[kein Link]] {tag\\:a/b}\n\u00a0\u00a0\u00a0\u00a0eingerückt - [ ] x\n\u00a0\u00a0\u00a0\u00a0\\- [ ] y\n\\---\n\\> kein Zitat\n"
            "Pfad C:\\\\\nhttps://example.org/a_b",
        )
        visible = prose_text(body)
        self.assertIsNone(WIKILINK_PATTERN.search(visible))
        self.assertIsNone(INLINE_TAG_PATTERN.search(visible))
        self.assertEqual([line for line in body.split("\n") if TODO_LINE_PATTERN.match(line)], [])

    def test_html_is_used_only_when_nothing_gets_lost(self) -> None:
        html = (
            '<p dir="ltr"><span style="font-weight:700">fett</span><span style="font-weight:400"> normal</span></p><br />'
            '<h1><span>Kopf</span></h1><p><span style="font-style:italic">schräg</span> * Stern</p>'
        )
        lossy = '<p><b>nur die Hälfte</b></p>'
        self.zip(
            "a",
            {
                "Takeout/Keep/A.json": keep("A", textContent="fett normal\n\nKopf\nschräg * Stern", textContentHtml=html),
                "Takeout/Keep/B.json": keep("B", textContent="nur die Hälfte\n\nund der Rest", textContentHtml=lossy),
            },
        )
        self.run_import()
        self.assertEqual(self.note("A")[1], "**fett** normal\n\n# Kopf\n*schräg* * Stern")
        self.assertEqual(self.note("B")[1], "nur die Hälfte\n\nund der Rest")

    def test_lists_labels_and_properties(self) -> None:
        items = [
            {"text": "fertig", "isChecked": True},
            {"text": "offen *x*", "isChecked": False},
            {"text": "", "isChecked": False},
            {"text": "zwei\n\n- [ ] Zeilen", "isChecked": False},
            {"text": "fett", "textHtml": "<p><b>fett</b></p>", "isChecked": True},
        ]
        self.zip(
            "a",
            {
                "Takeout/Keep/A.json": keep(
                    "Liste", listContent=items, labels=[{"name": "Büro Ideen"}, {"name": "日本"}], isPinned=True, color="RED"
                ),
                "Takeout/Keep/B.json": keep("Alt", created=CREATED + 1, isArchived=True, textContent="x"),
                "Takeout/Keep/C.json": keep("Weg", created=CREATED + 2, isTrashed=True, textContent="geloescht"),
                "Takeout/Keep/A.html": "<html/>",
            },
        )
        preview = self.preview()
        self.assertEqual((preview["sourceName"], preview["notes"], preview["tags"]), ("Google Keep", 2, 1))
        self.assertIn("1 Notiz aus dem Papierkorb wird nicht importiert.", preview["warnings"])
        result = self.run_import()
        self.assertEqual(self.files(), ["Archiv/Alt.md", "Liste.md"])
        meta, body = self.note("Liste")
        self.assertEqual(body, "- [x] fertig\n- [ ] offen \\*x\\*\n- [ ]\n- [ ] zwei\n  \u00a0\n  \\- [ ] Zeilen\n- [x] **fett**")
        self.assertEqual(meta["tags"], ["topic:buero-ideen"])
        self.assertEqual((meta["keep_labels"], meta["keep_pinned"], meta["keep_color"]), (["日本"], True, "RED"))
        self.assertEqual(datetime.fromisoformat(meta["created_at"]).timestamp(), CREATED / 1_000_000)
        self.assertNotIn("geloescht", "".join(path.read_text(encoding="utf-8") for path in self.notebase.rglob("*.md")))
        self.assertTrue(any("Papierkorb" in item for item in result["warnings"]))
        indexer = VaultIndexer(self.vault.db_path)
        self.addCleanup(indexer.close)
        indexer.reindex_vault(self.notebase)

    def test_addresses_never_leave_the_export(self) -> None:
        sharees = [{"email": FRIEND, "isOwner": False, "type": "USER"}]
        self.zip(
            "a",
            {
                "Takeout/Keep/A.json": keep(sharees=sharees, textContent=f"{FRIEND}\nText", annotations=[{"url": f"mailto:{FRIEND}"}]),
                "Takeout/Keep/B.json": keep("B", created=CREATED + 1, sharees=sharees, attachments=[{"filePath": "weg.png", "mimetype": "image/png"}]),
                "Takeout/Keep/C.json": keep("C", created=CREATED + 2, sharees=sharees),
                f"Takeout/Keep/{FRIEND}.json": '{"createdTimestampUsec": "x", "userEditedTimestampUsec": 1}',
            },
        )
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger().debug("start")
            preview = self.preview()
            result = self.run_import()
        self.assertNotIn(FRIEND, json.dumps([preview, result]) + "\n".join(logs.output))
        for path in self.notebase.rglob("*"):
            if path.is_file() and path.suffix in {".md", ".json"} and path.name != "Text.md":
                self.assertNotIn(FRIEND, path.read_text(encoding="utf-8"), path.name)
        # The address the user wrote into the note itself stays in its text.
        self.assertIn(FRIEND, self.note("Text")[1])

    def test_titles_and_many_equal_names(self) -> None:
        files = {f"Takeout/Keep/n{n}.json": keep("Gleich", created=CREATED + n, textContent=str(n)) for n in range(120)}
        files["Takeout/Keep/leer.json"] = keep(created=CREATED + 500)
        files["Takeout/Keep/liste.json"] = keep(created=CREATED + 501, listContent=[{"text": "Milch " * 30, "isChecked": False}])
        self.zip("a", files)
        self.assertEqual(self.run_import()["importedNotes"], 122)
        names = self.files()
        self.assertIn("Gleich.md", names)
        self.assertIn("Gleich_120.md", names)
        self.assertIn("2024-01-05.md", names)
        self.assertTrue(any(name.startswith("Milch_Milch") and len(name) <= 63 for name in names), names)

    def test_attachments_across_parts_and_annotations(self) -> None:
        attachments = [
            {"filePath": "bild.jpeg", "mimetype": "image/jpeg"},
            {"filePath": "ton.3gp", "mimetype": "audio/3gpp"},
            {"filePath": "gross.png", "mimetype": "image/png"},
            {"filePath": "fehlt.png", "mimetype": "image/png"},
            {"filePath": "karte.jpeg", "mimetype": "image/png"},
        ]
        links = [
            {"url": "https://example.org/a b", "title": "Seite [1]"},
            {"url": "javascript:alert(1)", "title": "boese"},
        ]
        self.zip(
            "teil1",
            {
                "Takeout/Keep/A.json": keep("A", attachments=attachments, annotations=links),
                "Takeout/Keep/B.json": keep("B", created=CREATED + 1, attachments=attachments[:1]),
            },
        )
        self.zip("teil2", {"Takeout/Keep/bild.jpg": b"jpg", "Takeout/Keep/ton.3gp": b"ton", "Takeout/Keep/gross.png": b"x" * 2000, "Takeout/Keep/karte.png": b"png"})
        self.assertEqual(self.preview()["attachments"], 4)
        with patch("src.backend.nicknotes_backend.importers.writer.IMPORT_MAX_ATTACHMENT_BYTES", 1000):
            result = self.run_import()
        body = self.note("A")[1]
        self.assertIn("![bild.jpg](/.media/Ziel/A/bild.jpg)", body)
        self.assertIn("[ton.3gp](/.media/Ziel/A/ton.3gp)", body)
        self.assertIn("![karte.png](/.media/Ziel/A/karte.png)", body)
        self.assertIn("*(Anhang fehlt: gross.png)*", body)
        self.assertIn("*(Anhang fehlt: fehlt.png)*", body)
        self.assertIn("- [Seite \\[1\\]](https://example.org/a%20b)", body)
        self.assertNotIn("javascript", body)
        self.assertIn("/.media/Ziel/B/bild.jpg", self.note("B")[1])
        self.assertTrue(any("„gross.png“ ist größer als" in item for item in result["warnings"]))

    def test_attachment_from_another_service_is_not_taken(self) -> None:
        picture = [{"filePath": "urlaub.jpg", "mimetype": "image/jpeg"}]
        self.zip("a", {"Takeout/Keep/A.json": keep("A", attachments=picture), "Takeout/Fotos/urlaub.jpg": b"fremd"})
        self.assertEqual(self.preview()["attachments"], 0)
        self.run_import()
        self.assertIn("*(Anhang fehlt: urlaub.jpg)*", self.note("A")[1])

    def test_ids_do_not_depend_on_parts_language_or_order(self) -> None:
        one = keep("Eins", textContent="1")
        two = keep("Zwei", created=CREATED + 1, textContent="2")
        twin = keep("Zwilling", created=CREATED, textContent="anderes Konto")
        first = self.zip("a", {"Takeout/Keep/x.json": one, "Takeout/Keep/y.json": two})
        second = self.zip("b", {"Takeout/Google Notizen/x.json": twin})
        self.assertEqual(self.run_import()["importedNotes"], 3)
        before = self.files()
        # Exported again in another language and split differently.
        self.sources = []
        third = self.zip("c", {"Takeout/Notes/y.json": two, "Takeout/Notes/x.json": twin})
        fourth = self.zip("d", {"Takeout/Keep/x.json": one, "Takeout/Keep/y.json": two})
        again = self.run_import()
        self.assertEqual((again["importedNotes"], again["skippedDuplicates"]), (0, 3))
        self.assertEqual(self.files(), before)
        for path in (first, second, third, fourth):
            path.unlink()

    def test_broken_files_and_foreign_json(self) -> None:
        path = self.zip(
            "a",
            {
                "Takeout/Keep/gut.json": keep("Gut", textContent="ok"),
                "Takeout/Keep/kaputt.json": '{"title": ',
                "Takeout/Keep/tief.json": "[" * 100_000,
                "Takeout/Keep/typ.json": keep("Typ", created=CREATED + 1, listContent="kein Array"),
                "Takeout/Keep/zahl.json": keep("Zahl", created=CREATED + 2, textContent=5),
                "Takeout/Kalender/anderes.json": '{"events": []}',
                "Takeout/Fotos/defekt.json": "{",
            },
        )
        preview = self.preview()
        self.assertEqual(preview["notes"], 1)
        text = " ".join(preview["warnings"])
        for name in ("kaputt.json", "tief.json", "typ.json", "zahl.json"):
            self.assertIn(name, text)
        self.assertNotIn("defekt.json", text)
        self.assertEqual(self.run_import()["importedNotes"], 1)
        with patch("src.backend.nicknotes_backend.importers.keep.IMPORT_MAX_NOTE_BYTES", 50):
            self.assertIn("zu groß", " ".join(self.preview_or_error()))
        path.unlink()

    def preview_or_error(self) -> list[str]:
        try:
            return self.preview()["warnings"]
        except ImportValidationError:
            return ["zu groß"]

    def test_selection_without_keep_notes(self) -> None:
        path = self.zip("a", {"Takeout/Kalender/anderes.json": '{"events": []}', "Takeout/Drive/brief.txt": "x"})
        for action in (self.preview, self.run_import):
            with self.assertRaises(ImportValidationError) as caught:
                action()
            self.assertEqual(caught.exception.code, "import.keep.no_notes")
        path.unlink()
        self.sources = []
        other = self.zip("b", {"Takeout/Keep/A.json": keep("A"), "Takeout/Keep/B.json": keep("B", created=CREATED + 1)})
        reader = self.reader()
        next(reader.notes())
        reader.close()
        other.unlink()


if __name__ == "__main__":
    unittest.main()
