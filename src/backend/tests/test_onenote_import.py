"""OneNote-Import. Die Umwandlung wird mit erfundenem JSON des Lesers getestet, der Leser-Prozess mit
leeren und beschaedigten Eingaben. Es liegt keine OneNote-Datei im Repo."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from src.backend import api as backend_api
from src.backend import config
from src.backend.commands import ImportRequest
from src.backend.errors import DomainError
from src.backend.nicknotes_backend.importers import create_reader
from src.backend.nicknotes_backend.importers import onenote as importer_module
from src.backend.nicknotes_backend.importers.model import ImportValidationError, LinkPlaceholders, safe_path_token
from src.backend.nicknotes_backend.importers.onenote import (
    _LinkResolver,
    _PageConverter,
    _onenote_wiki_target_from_href,
)
from src.backend.nicknotes_backend.importers.writer import ImportWriter
from src.backend.nicknotes_backend.indexer import VaultIndexer
from src.backend.nicknotes_backend.markdown_io import parse_markdown_text
from src.backend.nicknotes_backend.todos import extract_todos_from_body
from src.backend.nicknotes_backend.vault import VaultManager

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
MAIN_PAGE_ID = "{11111111-0000-0000-0000-000000000001}"
SECOND_PAGE_ID = "{22222222-2222-2222-2222-22222222222A}"


def seconds(*parts: int) -> int:
    return int(datetime(*parts, tzinfo=timezone.utc).timestamp())


def text(*runs: str | dict) -> dict:
    return {"type": "text", "runs": [{"text": run} if isinstance(run, str) else run for run in runs]}


def element(*contents, style: str = "p", numbered: int | None = None, bullet: bool = False, tags=(), children=()) -> dict:
    entry = None
    if numbered is not None:
        entry = {"numbered": True, "start": numbered or None}
    elif bullet:
        entry = {"numbered": False, "start": None}
    return {
        "style": style,
        "list": entry,
        "tags": list(tags),
        "contents": [text(item) if isinstance(item, str) else item for item in contents],
        "children": list(children),
    }


def tag(label: str, *, checkbox: bool = False, done: bool = False, completed: int | None = None) -> dict:
    return {"label": label, "checkbox": checkbox, "done": done, "completed": completed}


def page(page_id: str, title: str, *objects: dict, level: int = 1) -> dict:
    return {
        "id": page_id,
        "title": title,
        "level": level,
        "created": seconds(2021, 3, 1, 9, 30),
        "updated": seconds(2022, 5, 2, 10, 0),
        "objects": list(objects),
    }


def outline(y: float, *elements: dict) -> dict:
    return {"x": 36.0, "y": y, "elements": list(elements)}


def onenote_link(title: str, page_id: str | None = None) -> str:
    target = f"page-id={page_id.lower()}&" if page_id else ""
    return f"onenote:#{title}&section-id={{33333333-3333-3333-3333-333333333333}}&{target}end"


MAIN_PAGE = page(
    MAIN_PAGE_ID,
    "Projekt Alpha",
    outline(400, element("Unten auf der Seite")),
    {"x": 10.0, "y": 600.0, "elements": [element({"type": "ink"})]},
    outline(
        86,
        element("Überblick", style="h1"),
        element(text({"text": "Fett ", "bold": True}, "und ", {"text": "kursiv\nzweite", "italic": True}, " Zeile")),
        element("# kein Titel"),
        element("Dritter Punkt", numbered=3, children=[element("Unterpunkt", bullet=True)]),
        element("Vierter Punkt", numbered=0),
        element("Angebot senden", tags=[tag("Aufgaben", checkbox=True, done=True, completed=seconds(2021, 3, 2, 12, 0))]),
        element("Rechnung prüfen", tags=[tag("Aufgaben", checkbox=True)]),
        element("Budget klären", tags=[tag("Für später")]),
        element(
            text(
                "Siehe ",
                {"text": "die andere Seite", "link": onenote_link("Zweite%20Seite", SECOND_PAGE_ID)},
                ", ",
                {"text": "den Abschnitt", "link": onenote_link("Abschnitt.one").replace("#Abschnitt.one&", "#")},
                ", ",
                {"text": "nichts", "link": "javascript:alert(1)"},
                " und https://example.org/info.",
            )
        ),
        element("print(1)", style="code"),
        element("    print(2)", style="code"),
        element("Zitat", style="blockquote"),
        element(text({"text": "x = 1", "font": "Consolas"})),
        element(
            {
                "type": "table",
                "rows": [
                    [[element("Spalte|A")], [element("B")]],
                    [[element("In Zelle", tags=[tag("Aufgaben", checkbox=True)])]],
                ],
            }
        ),
        element({"type": "image", "file": "m00001.bin", "alt": "Computergenerierter Alternativtext: Ein Bild", "name": ""}),
        element({"type": "image", "file": None, "alt": "", "name": ""}),
        element({"type": "file", "file": "m00002.bin", "name": "Vertrag 2021.pdf", "tooLarge": False}),
        element({"type": "file", "file": None, "name": "Film.mp4", "tooLarge": True}),
    ),
)
SECOND_PAGE = page(SECOND_PAGE_ID, "Zweite Seite", outline(0, element("Zurück zu [[Projekt Alpha]]")), level=2)


def write_media(folder: Path) -> None:
    (folder / "m00001.bin").write_bytes(PNG_BYTES)
    (folder / "m00002.bin").write_bytes(b"%PDF-1.4 fake")


class OneNoteConverterTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.media = Path(temp.name)
        write_media(self.media)

    def test_converts_structure_formatting_todos_and_tags(self) -> None:
        links = LinkPlaceholders()
        converted = _PageConverter(MAIN_PAGE, self.media, _LinkResolver(links, {})).convert()
        body = converted.body
        # Reading order follows the position on the page, not the stored order.
        self.assertLess(body.index("# Überblick"), body.index("Unten auf der Seite"))
        self.assertIn("**Fett** und *kursiv*\n*zweite* Zeile", body)
        self.assertIn("\\# kein Titel", body)
        self.assertIn("3. Dritter Punkt\n   - Unterpunkt\n4. Vierter Punkt", body)
        self.assertRegex(body, r"- \[x\] Angebot senden <!-- nn:todo created=2021-03-01T\S+ completed=2021-03-02T\S+ --> \^nn-todo_[0-9a-f]{16}")
        self.assertRegex(body, r"- \[ \] Rechnung prüfen <!-- nn:todo created=2021-03-01T\S+ --> \^nn-todo_[0-9a-f]{16}")
        self.assertIn("Budget klären {tag:onenote/fuer-spaeter}", body)
        self.assertEqual(converted.tags, {"fuer-spaeter": "Für später"})
        self.assertIn(links.note([SECOND_PAGE_ID.lower()], "die andere Seite", fallback="[[Zweite Seite|die andere Seite]]"), body)
        self.assertIn(", den Abschnitt, nichts und [https://example.org/info](https://example.org/info).", body)
        self.assertNotIn("javascript", body)
        self.assertIn("```\nprint(1)\n    print(2)\n```", body)
        self.assertIn("> Zitat", body)
        self.assertIn("`x = 1`", body)
        self.assertIn("| Spalte\\|A | B |\n| --- | --- |\n| [ ] In Zelle |  |", body)
        self.assertIn(links.asset("image-1", "Bild", image=True), body)
        self.assertIn("_[Bild aus OneNote nicht übernommen]_", body)
        self.assertIn(links.asset("file-m00002", "Vertrag 2021.pdf", image=False), body)
        self.assertEqual([asset.name for asset in converted.assets], ["image_001.png", "Vertrag 2021.pdf"])
        self.assertEqual(converted.missing_media, 2)
        messages = " ".join(converted.messages)
        self.assertIn("1 Freihandelement", messages)
        self.assertIn("„Film.mp4“ ist größer als 50 MB", messages)
        self.assertEqual(converted.created.isoformat()[:4], "2021")
        self.assertEqual(converted.updated.isoformat()[:4], "2022")
        todos = extract_todos_from_body(body, "note")
        self.assertEqual([(todo.raw_text, todo.checked) for todo in todos], [("Angebot senden", True), ("Rechnung prüfen", False)])
        self.assertTrue(todos[0].created_at.startswith("2021-03-01"))
        self.assertTrue((todos[0].completed_at or "").startswith("2021-03-02"))

    def test_media_names_from_outside_are_not_taken(self) -> None:
        (self.media.parent / "fremd.bin").unlink(missing_ok=True)
        content = {"type": "file", "file": "..\\section.json", "name": "a.txt"}
        (self.media / "section.json").write_text("{}", encoding="utf-8")
        converted = _PageConverter(page("", "A", outline(0, element(content))), self.media).convert()
        self.assertEqual((converted.assets, converted.missing_media), ([], 1))

    def test_formulas_become_readable_text_with_a_message(self) -> None:
        content = text({"text": "\ufdd0a\ufdeeb\ufdef=c"})
        converted = _PageConverter(page("", "A", outline(0, element(content))), self.media).convert()
        self.assertEqual(converted.body.strip(), "(a; b)=c")
        self.assertTrue(any("Formeln" in message for message in converted.messages))

    def test_section_links_are_not_turned_into_page_links(self) -> None:
        self.assertEqual(_onenote_wiki_target_from_href("onenote:Abschnitt.one#section-id={1-2}&end"), "")
        self.assertEqual(_onenote_wiki_target_from_href("onenote:https://d.docs.live.net/x/Notizbuch/A.one#C%2B%2B%20Tipps&section-id={1}&page-id={2}&end"), "C++ Tipps")


class OneNoteImportTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.test_root = Path(temp.name).resolve()
        self.vault_path = self.test_root / "vault"
        self.vault_path.mkdir()
        self.vault = VaultManager(self.vault_path)
        self.vault.ensure_structure()
        # What the fake reader answers per section file (by name without extension).
        self.sections: dict[str, list[dict]] = {"Abschnitt": [MAIN_PAGE], "Weiteres": [SECOND_PAGE]}
        self.package = self.zip("Notizbuch.zip", ["Gruppe/Abschnitt.one", "Weiteres.one", "Open.onetoc2", "OneNote_RecycleBin/Alt.one"])
        self.calls: list[str] = []
        reader = self.test_root / "onenote-reader.exe"
        reader.write_bytes(b"MZ")
        patcher = mock.patch.object(config, "ONENOTE_READER", reader)
        patcher.start()
        self.addCleanup(patcher.stop)

    def zip(self, name: str, entries: list[str]) -> Path:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for entry in entries:
                archive.writestr(entry, b"content")
        path = self.test_root / name
        path.write_bytes(buffer.getvalue())
        return path

    def fake_reader(self, command, output_dir, *_args, **_kwargs):
        """Stands in for the reader process: writes what it would write."""
        _exe, mode, source, output = command
        self.calls.append(f"{mode} {Path(source).name}")
        pages = self.sections.get(Path(source).stem)
        if pages is None:
            return subprocess.CompletedProcess(command, 1, b"", b"cannot read section")
        write_media(Path(output))
        (Path(output) / "section.json").write_text(json.dumps({"pages": pages, "unreadable": 0}), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    def reader(self, source: Path | None = None):
        return create_reader("onenote", [str(source or self.package)], None, self.vault)

    def run_import(self, source: Path | None = None, target_folder: str = "Import") -> dict:
        with mock.patch.object(importer_module, "bounded_export", side_effect=self.fake_reader):
            return ImportWriter(self.vault, self.reader(source)).run([str(source or self.package)], target_folder)

    def note(self, relative: str) -> tuple[dict, str]:
        return parse_markdown_text((self.vault_path / "Import" / f"{relative}.md").read_text(encoding="utf-8"))

    def test_import_writes_notes_media_metadata_and_report(self) -> None:
        result = self.run_import()

        self.assertEqual((result["importedNotes"], result["mediaFiles"]), (2, 2), result["warnings"])
        self.assertEqual(self.calls, ["read Abschnitt.one", "read Weiteres.one"], "the recycle bin is left out")
        meta, body = self.note("Notizbuch/Gruppe/Abschnitt/Projekt_Alpha")
        self.assertEqual(meta["title"], "Projekt Alpha")
        self.assertTrue(meta["created_at"].startswith("2021-03-01"))
        self.assertTrue(meta["updated_at"].startswith("2022-05-02"))
        self.assertTrue(meta["id"].startswith("nt_20210301_"))
        self.assertEqual((meta["onenote_notebook"], meta["onenote_section"]), ("Notizbuch", "Gruppe/Abschnitt"))
        self.assertIn("onenote:fuer-spaeter", meta["tags_auto"])
        self.assertIn("[[Import/Notizbuch/Weiteres/Zweite_Seite|die andere Seite]]", body)
        media = "/.media/Import/Notizbuch/Gruppe/Abschnitt/Projekt_Alpha"
        self.assertIn(f"![Bild]({media}/image_001.png)", body)
        self.assertIn(f"[Vertrag 2021.pdf]({media}/Vertrag_2021.pdf)", body)
        self.assertEqual((self.vault_path / media.lstrip("/") / "image_001.png").read_bytes(), PNG_BYTES)
        self.assertEqual((meta["import_source"], meta["import_id"], meta["onenote_page_id"]), ("onenote", MAIN_PAGE_ID, MAIN_PAGE_ID))

        second_meta, second_body = self.note("Notizbuch/Weiteres/Zweite_Seite")
        self.assertEqual((second_meta["onenote_page_id"], second_meta["onenote_page_level"]), (SECOND_PAGE_ID, 2))
        self.assertIn("[[Import/Notizbuch/Gruppe/Abschnitt/Projekt_Alpha|Projekt Alpha]]", second_body)
        self.assertTrue(any("Freihandelement" in warning for warning in result["warnings"]))
        report = json.loads((self.vault_path / result["reportPath"]).read_text(encoding="utf-8"))
        self.assertEqual(report["result"]["importedNotes"], 2)

    def test_links_find_a_page_by_the_shortened_title_onenote_writes(self) -> None:
        title = "Tipps: Bäume für besonders eindrucksvolle Aufnahmen in der Landschaft?"
        unknown_id = "{44444444-4444-4444-4444-444444444444}"
        link = {"text": "Tipps", "link": onenote_link(title.replace(":", "").replace("?", ""), unknown_id)}
        self.sections["Weiteres"] = [page(SECOND_PAGE_ID, title), page("{55555555-5555-5555-5555-555555555555}", "Start", outline(0, element(text(link))))]
        self.run_import()
        _meta, body = self.note("Notizbuch/Weiteres/Start")
        self.assertIn("[[Import/Notizbuch/Weiteres/Tipps", body)

    def test_reimport_skips_pages_that_are_already_in_the_notebase(self) -> None:
        self.run_import()
        second = self.run_import()
        self.assertEqual((second["importedNotes"], second["skippedDuplicates"]), (0, 2))

    def test_pages_imported_through_onenote_desktop_are_recognized(self) -> None:
        # The old way wrote the page id as OneNote gave it, partly without import_source and import_id.
        folder = self.vault_path / "Alt"
        folder.mkdir()
        (folder / "Projekt.md").write_text(f"---\nid: nt_1\nonenote_page_id: '{MAIN_PAGE_ID}'\n---\nx\n", encoding="utf-8")
        (folder / "Zweite.md").write_text(
            f"---\nid: nt_2\nimport_source: onenote\nimport_id: '{SECOND_PAGE_ID.lower()}'\n---\nx\n", encoding="utf-8"
        )
        result = self.run_import()
        self.assertEqual((result["importedNotes"], result["skippedDuplicates"]), (0, 2))

    def test_a_broken_section_costs_only_this_section(self) -> None:
        del self.sections["Weiteres"]
        result = self.run_import()
        self.assertEqual(result["importedNotes"], 1)
        self.assertTrue(any("Weiteres" in warning and "übersprungen" in warning for warning in result["warnings"]), result["warnings"])

    def test_locked_and_empty_sections_are_reported(self) -> None:
        self.sections["Weiteres"] = []

        def locked(command, output_dir, *args, **kwargs):
            if Path(command[2]).stem == "Abschnitt":
                return subprocess.CompletedProcess(command, 1, b"", b"cannot read section: data is encrypted")
            return self.fake_reader(command, output_dir, *args, **kwargs)

        with mock.patch.object(importer_module, "bounded_export", side_effect=locked):
            with self.assertRaises(ImportValidationError) as caught:
                self.reader().preview()
        self.assertEqual(caught.exception.code, "import.no_pages")
        self.assertIn("ist kennwortgeschützt", caught.exception.message)

    def test_limits_of_the_reader_skip_the_section(self) -> None:
        def stopped(command, output_dir, *args, **kwargs):
            if Path(command[2]).stem == "Weiteres":
                raise ValueError("limit")
            return self.fake_reader(command, output_dir, *args, **kwargs)

        with mock.patch.object(importer_module, "bounded_export", side_effect=stopped):
            preview = self.reader().preview().as_dict()
        self.assertEqual((preview["notes"], preview["attachments"], preview["tags"]), (1, 2, 1))
        self.assertTrue(any("Weiteres" in warning for warning in preview["warnings"]))

    def test_notebook_name_comes_from_the_folder_of_a_download(self) -> None:
        download = self.zip("OneDrive_1.zip", ["Mein Buch/Abschnitt.one", "Mein Buch/Open.onetoc2"])
        self.run_import(download)
        meta, _body = self.note("Mein_Buch/Abschnitt/Projekt_Alpha")
        self.assertEqual(meta["onenote_notebook"], "Mein Buch")

    def test_single_section_file(self) -> None:
        section = self.test_root / "Abschnitt.one"
        section.write_bytes(b"content")
        self.run_import(section)
        meta, _body = self.note("Abschnitt/Projekt_Alpha")
        self.assertNotIn("onenote_notebook", meta)
        self.assertEqual(meta["onenote_section"], "Abschnitt")

    def test_missing_reader_is_explained(self) -> None:
        with mock.patch.object(config, "ONENOTE_READER", self.test_root / "fehlt.exe"):
            for action in (lambda: self.reader().preview(), self.run_import):
                with self.assertRaises(ImportValidationError) as caught:
                    action()
                self.assertEqual(caught.exception.code, "import.onenote_reader_missing")
        self.assertEqual(self.calls, [])

    def test_target_folder_must_stay_a_regular_notebase_folder(self) -> None:
        writer = ImportWriter(self.vault, self.reader())
        for target in ("../außen", "Import/../x", ".system", "C:/Temp"):
            with self.subTest(target=target), self.assertRaises(ImportValidationError):
                writer.resolve_target_base(target)
        self.assertEqual(writer.resolve_target_base("Import/OneNote Alt"), (self.vault_path / "Import" / "OneNote_Alt").resolve())
        self.assertEqual(safe_path_token(self.vault, "con", "OneNote"), "con_")


class OneNoteImportUseCaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.helper = OneNoteImportTests("test_import_writes_notes_media_metadata_and_report")
        self.helper.setUp()
        self.addCleanup(self.helper.doCleanups)
        indexer = VaultIndexer(self.helper.vault.db_path)
        backend_api.state.start_session(vault=self.helper.vault, indexer=indexer)
        self.addCleanup(backend_api.state.dispose_session)

    def test_import_registers_onenote_tags_and_reindexes(self) -> None:
        with mock.patch.object(importer_module, "bounded_export", side_effect=self.helper.fake_reader):
            response = backend_api.start_import(ImportRequest(kind="onenote", sourcePaths=[str(self.helper.package)], targetFolder=""))

        self.assertEqual(response["import"]["importedNotes"], 2)
        groups = {group["id"]: group for group in self.helper.vault.read_tag_groups()}
        self.assertEqual([(item["id"], item["displayName"]) for item in groups["onenote"]["tags"]], [("fuer-spaeter", "Für später")])
        self.assertGreaterEqual(response["counts"]["notes"], 2)

    def test_invalid_target_is_a_validation_error(self) -> None:
        with self.assertRaises(DomainError) as caught:
            backend_api.start_import(ImportRequest(kind="onenote", sourcePaths=[str(self.helper.package)], targetFolder="../x"))
        self.assertEqual(caught.exception.status_code, 400)


class OneNoteReaderProcessTests(unittest.TestCase):
    """The built reader itself. Locally it may be missing; the CI has to build it first."""

    def setUp(self) -> None:
        if not config.ONENOTE_READER.is_file():
            if os.environ.get("CI"):
                self.fail("The CI must build the OneNote reader before the tests (npm run build:onenote-reader).")
            self.skipTest("OneNote-Leser ist nicht gebaut (npm run build:onenote-reader)")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Ordner mit Leerzeichen und Ümlaut"
        (self.root / "vault").mkdir(parents=True)
        self.vault = VaultManager(self.root / "vault")
        self.vault.ensure_structure()

    def preview_error(self, path: Path) -> ImportValidationError:
        reader = create_reader("onenote", [str(path)], None, self.vault)
        self.addCleanup(reader.close)
        with self.assertRaises(ImportValidationError) as caught:
            reader.preview()
        return caught.exception

    def test_damaged_and_empty_files_end_as_messages(self) -> None:
        for name, content in (("Kaputt ü.one", bytes(range(256)) * 64), ("Paket ü.onepkg", b"MSCF nonsense"), ("Buch.zip", b"PK nonsense")):
            path = self.root / name
            path.write_bytes(content)
            error = self.preview_error(path)
            self.assertEqual(error.code, "import.no_pages", name)
            self.assertIn(name, error.message)
            self.assertNotIn(str(self.root), error.message)

    @unittest.skipUnless(shutil.which("makecab"), "makecab gibt es nur unter Windows")
    def test_unpacks_a_package_and_reads_each_section(self) -> None:
        section = self.root / "Abschnitt ä.one"
        section.write_bytes(b"not a section" * 100)
        package = self.root / "Büro.onepkg"
        subprocess.run(["makecab", str(section), str(package)], check=True, capture_output=True, cwd=self.root)
        error = self.preview_error(package)
        self.assertIn("Abschnitt „Abschnitt", error.message)


if __name__ == "__main__":
    unittest.main()
