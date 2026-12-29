from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.backend import use_cases
from src.backend.nicknotes_backend.importers import writer as writer_module
from src.backend.nicknotes_backend.importers.model import (
    ImportedAsset,
    ImportedNote,
    ImportPreview,
    ImportValidationError,
    LinkPlaceholders,
    NoteHead,
    tag_token,
)
from src.backend.nicknotes_backend.importers.writer import ImportWriter
from src.backend.nicknotes_backend.indexer import VaultIndexer
from src.backend.nicknotes_backend.markdown_io import parse_markdown_text
from src.backend.nicknotes_backend.vault import VaultManager


class FakeReader:
    """A source made of plain dicts: source_id -> note fields."""

    kind = source = "probe"
    label = "Probe"
    noun = "Notiz"
    plural = "Notizen"

    def __init__(self, notes: dict[str, dict]):
        self.notes_by_id = notes
        self.links = LinkPlaceholders()
        self.warnings: list[str] = []
        self.closed = False

    def check_ready(self) -> None:
        pass

    def preview(self) -> ImportPreview:
        return ImportPreview(sources=[])

    def notes(self):
        for source_id, fields in self.notes_by_id.items():
            yield NoteHead(source_id, fields.get("title", source_id), tuple(fields.get("folder", ())))

    def load(self, head: NoteHead) -> ImportedNote:
        fields = self.notes_by_id[head.source_id]
        body = fields.get("body", "Text")
        return ImportedNote(
            source_id=head.source_id,
            title=head.title,
            folder=head.folder,
            body=body(self.links) if callable(body) else body,
            tags=fields.get("tags", []),
            extra=fields.get("extra", {}),
            assets=fields.get("assets", []),
        )

    def close(self) -> None:
        self.closed = True


class ImportWriterTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "vault"
        self.root.mkdir()
        self.vault = VaultManager(self.root)
        self.vault.ensure_structure()

    def run_import(self, notes: dict[str, dict], target: str = "Ziel") -> dict:
        reader = FakeReader(notes)
        self.writer = ImportWriter(self.vault, reader)
        result = self.writer.run([], target)
        self.assertTrue(reader.closed)
        return result

    def read(self, relative: str) -> tuple[dict, str]:
        return parse_markdown_text((self.root / relative).read_text(encoding="utf-8"))

    def test_same_name_in_one_folder_and_same_title_in_different_folders(self) -> None:
        result = self.run_import(
            {
                "a": {"title": "Plan", "folder": ["Eins"]},
                "b": {"title": "Plan", "folder": ["Eins"]},
                "c": {"title": "Plan", "folder": ["Zwei"], "body": lambda links: links.note(["b"], "Plan")},
            }
        )
        self.assertEqual(result["createdNotes"], ["Ziel/Eins/Plan.md", "Ziel/Eins/Plan_2.md", "Ziel/Zwei/Plan.md"])
        self.assertEqual(result["targetFolder"], "Ziel")
        self.assertIn("[[Ziel/Eins/Plan_2|Plan]]", self.read("Ziel/Zwei/Plan.md")[1])

    def test_umlauts_stay_in_paths_and_become_plain_tags(self) -> None:
        self.run_import({"a": {"title": "Über Büroräume", "folder": ["Ärger"], "tags": [("Büro", "Café Straße", "Café Straße")]}})
        meta, _body = self.read("Ziel/Ärger/Über_Büroräume.md")
        self.assertEqual(meta["tags"], ["buero:cafe-strasse"])
        self.assertEqual(
            self.writer.tag_entries(), [("buero", "Büro", "cafe-strasse", "Café Straße")]
        )
        self.assertEqual(tag_token("日本"), "")

    def test_tag_without_latin_characters_is_reported(self) -> None:
        result = self.run_import({"a": {"tags": [("topic", "日本", "日本")]}})
        self.assertNotIn("tags: [topic", (self.root / "Ziel/a.md").read_text(encoding="utf-8"))
        self.assertTrue(any("kein Tag" in warning for warning in result["warnings"]))

    def test_too_long_path_is_shortened(self) -> None:
        with mock.patch.object(writer_module, "MAX_NOTE_PATH_LENGTH", len(str(self.root)) + 60):
            result = self.run_import({"a": {"title": "T" * 60, "folder": ["Oben" * 5, "Mitte" * 5, "Unten" * 5]}})
        relative = result["createdNotes"][0]
        self.assertEqual(relative.split("/")[:3], ["Ziel", "Oben" * 5, "Unten" * 5])
        self.assertLess(len(relative.rsplit("/", 1)[-1]), 40)
        self.assertTrue((self.root / relative).is_file())

    def test_missing_link_target_becomes_plain_text(self) -> None:
        result = self.run_import({"a": {"body": lambda links: f"Siehe {links.note(['weg'], 'Alte Notiz')}."}})
        self.assertIn("Siehe Alte Notiz.", self.read("Ziel/a.md")[1])
        self.assertTrue(any("nicht im Import enthalten" in warning for warning in result["warnings"]))

    def test_link_in_table_has_no_alias(self) -> None:
        self.run_import(
            {
                "a": {"body": lambda links: f"| {links.note(['b'], 'Text', anchor='Teil')} |\n| --- |\n\n{links.note(['b'], 'Text', anchor='Teil')}"},
                "b": {},
            }
        )
        body = self.read("Ziel/a.md")[1]
        self.assertIn("| [[Ziel/b#Teil]] |", body)
        self.assertIn("[[Ziel/b#Teil|Text]]", body)

    def test_placeholders_in_code_blocks_stay_untouched(self) -> None:
        holder: list[str] = []

        def body(links: LinkPlaceholders) -> str:
            holder.append(links.note(["a"], "x"))
            return f"```\n{holder[0]}\n```\n\n`{holder[0]}`"

        self.run_import({"a": {"body": body}})
        self.assertEqual(self.read("Ziel/a.md")[1].count(holder[0]), 2)

    def test_media_are_written_and_missing_ones_marked(self) -> None:
        def body(links: LinkPlaceholders) -> str:
            return "\n".join(
                [links.asset("bild", "Foto", image=True), links.asset("doc", "Plan.pdf", image=False), links.asset("kaputt", "weg.zip", image=False)]
            )

        def broken():
            raise OSError("gone")

        assets = [
            ImportedAsset("bild", "Foto.JPEG", lambda: io.BytesIO(b"jpg")),
            ImportedAsset("doc", "../../Plan.pdf", lambda: io.BytesIO(b"pdf")),
            ImportedAsset("kaputt", "weg.zip", broken),
        ]
        result = self.run_import({"a": {"body": body, "assets": assets}})
        text = self.read("Ziel/a.md")[1]
        self.assertIn("![Foto](/.media/Ziel/a/Foto.jpg)", text)
        self.assertIn("[Plan.pdf](/.media/Ziel/a/Plan.pdf)", text)
        self.assertIn("*(Anhang fehlt: weg.zip)*", text)
        self.assertEqual(result["mediaFiles"], 2)
        self.assertTrue(any("fehlen" in warning for warning in result["warnings"]))

    def test_foreign_frontmatter_never_takes_over_own_fields(self) -> None:
        self.run_import({"a": {"extra": {"id": 5, "type": "task", "status": "done", "import_id": "x", "aliases": ["A"]}}})
        meta, _body = self.read("Ziel/a.md")
        self.assertEqual(meta["type"], "note")
        self.assertTrue(meta["id"].startswith("nt_"))
        self.assertEqual((meta["probe_id"], meta["probe_type"], meta["probe_status"], meta["probe_import_id"]), (5, "task", "done", "x"))
        self.assertEqual((meta["import_source"], meta["import_id"], meta["aliases"]), ("probe", "a", ["A"]))

    def test_oversized_attachment_names_the_reason(self) -> None:
        body = lambda links: links.asset("big", "video.mp4", image=False)
        assets = [ImportedAsset("big", "video.mp4", lambda: io.BytesIO(b"x" * 2_000_000))]
        with mock.patch.object(writer_module, "IMPORT_MAX_ATTACHMENT_BYTES", 1024 * 1024):
            result = self.run_import({"a": {"body": body, "assets": assets}})
        self.assertIn("*(Anhang fehlt: video.mp4)*", self.read("Ziel/a.md")[1])
        self.assertTrue(any("video.mp4“ ist größer als 1 MB" in warning for warning in result["warnings"]))

    def test_reader_is_closed_when_the_import_cannot_start(self) -> None:
        for target, check_ready in (("../weg", None), ("Ziel", ValueError("nicht bereit"))):
            reader = FakeReader({})
            if check_ready:
                reader.check_ready = mock.Mock(side_effect=check_ready)
            with self.subTest(target=target), self.assertRaises((ValueError, ImportValidationError)):
                ImportWriter(self.vault, reader).run([], target)
            self.assertTrue(reader.closed)

    def test_preview_closes_its_reader(self) -> None:
        reader = FakeReader({})
        service = mock.Mock()
        service.require_loaded.return_value = (self.vault, None)
        with mock.patch.object(use_cases, "create_reader", return_value=reader):
            use_cases.PreviewImportUseCase().execute(service, mock.Mock())
        self.assertTrue(reader.closed)

    def test_one_broken_note_does_not_stop_the_import(self) -> None:
        def body(_links: LinkPlaceholders) -> str:
            raise ValueError("kaputt")

        result = self.run_import({"a": {"body": body}, "b": {}})
        self.assertEqual((result["importedNotes"], result["skippedNotes"]), (1, 1))

    def test_second_import_creates_no_files(self) -> None:
        notes = {"Ordner/Notiz mit Umlaut ä und sehr langem Namen " + "x" * 150: {"title": "Lang"}, "b": {}}
        self.run_import(notes)
        before = sorted(path for path in self.root.rglob("*.md"))
        result = self.run_import(notes)
        self.assertEqual((result["importedNotes"], result["skippedDuplicates"]), (0, 2))
        self.assertEqual(sorted(path for path in self.root.rglob("*.md")), before)

    def test_tags_are_registered_once_and_keep_existing_names(self) -> None:
        indexer = VaultIndexer(self.vault.db_path)
        self.vault.register_tags([("topic", "Themen", "idee", "Meine Idee")], indexer)
        with mock.patch.object(self.vault, "rebuild_all_tag_pages", wraps=self.vault.rebuild_all_tag_pages) as rebuild:
            groups = self.vault.register_tags([("topic", "topic", "idee", "idee"), ("topic", "topic", "neu", "Neu")], indexer)
        self.assertEqual(rebuild.call_count, 1)
        topic = next(group for group in groups if group["id"] == "topic")
        self.assertEqual(topic["displayName"], "Themen")
        self.assertEqual({tag["id"]: tag["displayName"] for tag in topic["tags"]}, {"idee": "Meine Idee", "neu": "Neu"})


if __name__ == "__main__":
    unittest.main()
