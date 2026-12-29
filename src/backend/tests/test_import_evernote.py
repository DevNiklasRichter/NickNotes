"""Evernote-Import (ENEX). Alle Dateien entstehen im Test, die Inhalte sind erfunden."""
from __future__ import annotations

import base64
import hashlib
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from src.backend.commands import ImportRequest
from src.backend.nicknotes_backend.importers import create_reader, evernote
from src.backend.nicknotes_backend.importers.model import ImportValidationError
from src.backend.nicknotes_backend.importers.writer import ImportWriter
from src.backend.nicknotes_backend.indexer import VaultIndexer
from src.backend.nicknotes_backend.markdown_io import parse_markdown_text
from src.backend.nicknotes_backend.vault import VaultManager

PNG = b"\x89PNG demo image"
PDF = b"%PDF demo"
DOCTYPE = '<!DOCTYPE en-export SYSTEM "http://xml.evernote.com/pub/evernote-export4.dtd">'
ENML_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="no"?><!DOCTYPE en-note SYSTEM "http://xml.evernote.com/pub/enml2.dtd">'


def md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def resource(data: bytes, mime: str, name: str = "", raw: str | None = None) -> str:
    encoded = raw if raw is not None else base64.encodebytes(data).decode()
    attributes = f"<resource-attributes><file-name>{name}</file-name></resource-attributes>" if name else ""
    return f'<resource><data encoding="base64">\n{encoded}</data><mime>{mime}</mime>{attributes}</resource>'


def note(title: str, body: str = "", *, created: str = "20240105T140000Z", updated: str = "", extra: str = "") -> str:
    updated_tag = f"<updated>{updated}</updated>" if updated else ""
    return (
        f"<note><title>{title}</title><created>{created}</created>{updated_tag}"
        f"<content><![CDATA[{ENML_HEAD}<en-note>{body}</en-note>]]></content>{extra}</note>\n"
    )


def enex(*notes: str, doctype: str = DOCTYPE) -> str:
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{doctype}\n<en-export export-date="20240101T000000Z" application="Evernote">\n{"".join(notes)}</en-export>\n'


class EvernoteImportTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.notebase = self.root / "notebase"
        self.notebase.mkdir()
        self.vault = VaultManager(self.notebase)
        self.vault.ensure_structure()
        self.sources: list[Path] = []

    def add(self, name: str, content: str) -> Path:
        path = self.root / f"{name}.enex"
        path.write_text(content, encoding="utf-8")
        self.sources.append(path)
        return path

    def reader(self):
        return create_reader("evernote", [str(path) for path in self.sources], ImportRequest(kind="evernote").options, self.vault)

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
        return meta, body.strip()

    def files(self) -> list[str]:
        folder = self.notebase / "Ziel"
        return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*.md"))

    def test_notebooks_metadata_and_tags(self) -> None:
        extra = (
            "<tag>Büro Ideen</tag><tag>日本</tag><note-attributes><author>Erika Beispiel</author>"
            "<source-url>https://example.org/seite?a=1&amp;b=2</source-url></note-attributes>"
        )
        self.add("Stapel@@@Heft", enex(note("Erste", "<div>Text</div>", updated="20240307T080000Z", extra=extra)))
        preview = self.preview()
        self.assertEqual((preview["sourceName"], preview["notes"], preview["attachments"], preview["tags"]), ("Evernote", 1, 0, 1))
        self.assertIn("alle Notizbücher", preview["warnings"][-1])
        self.run_import()
        self.assertEqual(self.files(), ["Stapel/Heft/Erste.md"])
        meta, body = self.note("Stapel/Heft/Erste")
        self.assertEqual(body, "Text")
        self.assertEqual(meta["tags"], ["topic:buero-ideen"])
        self.assertEqual(meta["evernote_tags"], ["日本"])
        self.assertEqual(meta["evernote_source_url"], "https://example.org/seite?a=1&b=2")
        self.assertEqual(meta["evernote_author"], "Erika Beispiel")
        self.assertEqual(datetime.fromisoformat(meta["created_at"]), datetime(2024, 1, 5, 14, 0, tzinfo=timezone.utc))
        self.assertEqual(datetime.fromisoformat(meta["updated_at"]), datetime(2024, 3, 7, 8, 0, tzinfo=timezone.utc))
        indexer = VaultIndexer(self.vault.db_path)
        self.addCleanup(indexer.close)
        indexer.reindex_vault(self.notebase)

    def test_unreadable_times_are_not_guessed(self) -> None:
        self.add("Heft", enex(note("A", created="2024-01-05", updated="20241340T000000Z")))
        result = self.run_import()
        meta, _body = self.note("Heft/A")
        self.assertEqual((meta["evernote_created"], meta["evernote_updated"]), ("2024-01-05", "20241340T000000Z"))
        self.assertEqual(sum("nicht lesbar" in item for item in result["warnings"]), 2)

    def test_todos_tasks_code_and_text(self) -> None:
        body = (
            '<div><en-todo checked="true"/>alt fertig</div><div><en-todo/>alt offen<br/><en-todo checked="false"/>zweite</div>'
            '<div><span><en-todo checked="true"/>in Span</span></div>'
            '<ul style="--en-todo:true;"><li style="--en-checked:true;"><div>neu fertig</div></li>'
            '<li style="--en-checked:false;"><div>neu offen</div></li></ul>'
            '<ul><li><div><en-todo/>in Liste</div></li></ul>'
            '<div style="--en-task-group:true; --en-id:g1;"><br/></div>'
            '<div style="box-sizing: border-box; -en-codeblock:true;"><div>if a:</div><div><br/></div><div>    b = "**x**"</div></div>'
            "<div>*kein* [[Link]] # {tag:a/b}</div><div># keine Überschrift</div>"
        )
        tasks = (
            "<task><title>Zweite *Aufgabe*</title><taskStatus>completed</taskStatus><sortWeight>C</sortWeight>"
            "<taskGroupNoteLevelID>g1</taskGroupNoteLevelID></task>"
            "<task><title>Erste</title><taskStatus>open</taskStatus><dueDate>20240601T120000Z</dueDate><sortWeight>B</sortWeight>"
            "<taskGroupNoteLevelID>g1</taskGroupNoteLevelID></task>"
            "<task><title>Ohne Platz</title><taskStatus>open</taskStatus><dueDate>bald</dueDate><taskGroupNoteLevelID>weg</taskGroupNoteLevelID></task>"
        )
        self.add("Heft", enex(note("A", body, extra=tasks)))
        self.run_import()
        _meta, text = self.note("Heft/A")
        self.assertEqual(
            text,
            "- [x] alt fertig\n- [ ] alt offen\n- [ ] zweite\n- [x] in Span\n- [x] neu fertig\n- [ ] neu offen\n- [ ] in Liste\n"
            "- [ ] Erste @2024-06-01\n- [x] Zweite \\*Aufgabe\\*\n\n"
            '```\nif a:\n\n    b = "**x**"\n```\n\n'
            "\\*kein\\* \\[\\[Link]] # {tag\\:a/b}\n\\# keine Überschrift\n\n- [ ] Ohne Platz (fällig: bald)",
        )

    def test_lines_stay_together_and_empty_lines_separate(self) -> None:
        body = (
            "<div>Musterweg 1</div><div>12345 Ort</div><div><br/></div><div>Neuer <b>Absatz</b></div><h2>Titel</h2><div>danach</div>"
            "<ul><li><div>Punkt</div></li></ul>"
            '<div style="--en-codeblock:true;--en-codeblockLanguage:python;"><div>x = 1</div></div>'
        )
        self.add("Heft", enex(note("A", body)))
        self.run_import()
        self.assertEqual(
            self.note("Heft/A")[1],
            "Musterweg 1\n12345 Ort\n\nNeuer **Absatz**\n\n## Titel\n\ndanach\n\n- Punkt\n\n```python\nx = 1\n```",
        )

    def test_web_clip_image_names(self) -> None:
        body = f'<div><en-media hash="{md5(PNG)}" type="image/png"/></div>'
        self.add("Heft", enex(note("A", body, extra=resource(PNG, "image/png", "/logo.png?width=120&amp;fit=crop"))))
        self.run_import()
        self.assertEqual(self.note("Heft/A")[1], "![logo.png](/.media/Ziel/Heft/A/logo.png)")

    def test_many_checkboxes_stay_linear(self) -> None:
        durations = []
        for count in (4_000, 16_000):
            document = evernote.parse_html("<en-note><div>" + "<span><en-todo/>x</span>" * count + "</div></en-note>")
            start = time.perf_counter()
            evernote._prepare(document)
            durations.append(time.perf_counter() - start)
        self.assertLess(durations[1], max(durations[0] * 9, 0.5), str(durations))

    def test_attachments(self) -> None:
        body = (
            f'<div><en-media hash="{md5(PNG)}" type="image/png"/></div><div><en-media hash="{md5(PNG)}" type="image/png"/></div>'
            f'<div><en-media hash="{md5(b"gibt es nicht")}" type="image/png"/></div>'
            f'<div><img src="data:image/png;base64,{base64.b64encode(b"inline").decode()}" alt="Klein"/></div>'
        )
        resources = (
            resource(PNG, "image/png")
            + resource(PNG, "image/png", "doppelt.png")
            + resource(PDF, "application/pdf", "plan.pdf")
            + resource(b"other", "application/pdf", "plan.pdf")
            + resource(b"", "application/pdf", "kaputt.pdf", raw="abc!def=")
            + resource(b"x" * 2000, "application/pdf", "riesig.pdf")
        )
        self.add("Heft", enex(note("A", body, extra=resources)))
        self.assertEqual(self.preview()["attachments"], 6)
        with patch.object(evernote, "IMPORT_MAX_ATTACHMENT_BYTES", 1000), patch(
            "src.backend.nicknotes_backend.importers.writer.IMPORT_MAX_ATTACHMENT_BYTES", 1000
        ):
            result = self.run_import()
        _meta, text = self.note("Heft/A")
        media = self.notebase / ".media" / "Ziel" / "Heft" / "A"
        self.assertEqual(sorted(path.name for path in media.iterdir()), ["Bild.png", "Klein.png", "plan.pdf", "plan_2.pdf"])
        self.assertEqual(text.count("](/.media/Ziel/Heft/A/Bild.png)"), 2)
        self.assertIn("*(Anhang fehlt: Anhang)*", text)
        self.assertIn("![Klein](/.media/Ziel/Heft/A/Klein.png)", text)
        # Unreferenced files follow at the end.
        self.assertTrue(text.index("plan.pdf](") > text.index("Klein.png"))
        self.assertIn("*(Anhang fehlt: riesig.pdf)*", text)
        self.assertTrue(any("„riesig.pdf“ ist größer als" in item for item in result["warnings"]))
        self.assertTrue(any("„kaputt.pdf“ ist beschädigt" in item for item in result["warnings"]))
        self.assertEqual(result["importedNotes"], 1)

    def test_note_links_only_by_unique_title(self) -> None:
        link = lambda label: f'<a href="evernote:///view/1/s1/abc/abc/">{label}</a>'
        self.add("Eins", enex(note("Start", f"<div>{link('Ziel')} {link('Doppelt')} {link('Weg')} "
                                           '<a href="https://www.evernote.com/shard/s1/nl/1/abc">geteilt</a></div>')))
        self.add("Zwei", enex(note("Ziel"), note("Doppelt"), note("Doppelt", created="20240106T000000Z")))
        result = self.run_import()
        _meta, text = self.note("Eins/Start")
        self.assertEqual(text, "[[Ziel/Zwei/Ziel|Ziel]] Doppelt Weg [geteilt](https://www.evernote.com/shard/s1/nl/1/abc)".replace("|Ziel]]", "]]"))
        self.assertEqual(sum("nicht eindeutig zuordnen" in item for item in result["warnings"]), 2)

    def test_encrypted_text_never_reaches_the_note(self) -> None:
        hidden = "Q0lQSEVSVEVYVA=="
        crypt = f'<en-crypt hint="geheimer Hinweis" cipher="AES" length="128">{hidden}</en-crypt>'
        self.add("Heft", enex(note("A", f"<div>vor {crypt} nach</div><pre>{crypt}</pre><h1><a href='#'>{crypt}</a></h1>"
                                       f'<div style="-en-codeblock:true;"><div>{crypt}</div></div>')))
        result = self.run_import()
        everything = "".join(path.read_text(encoding="utf-8") for path in self.notebase.rglob("*") if path.is_file() and path.suffix in {".md", ".json"})
        self.assertNotIn(hidden, everything + str(result))
        self.assertNotIn("geheimer Hinweis", everything)
        self.assertIn("Verschlüsselter Abschnitt", self.note("Heft/A")[1])
        self.assertTrue(any("verschlüsselter Abschnitt" in item for item in result["warnings"]))

    def test_second_import_and_ids_do_not_depend_on_selection_order(self) -> None:
        first = self.add("Heft", enex(note("Gleich", "<div>a</div>"), note("Gleich", "<div>b</div>")))
        second = self.add("Anderes", enex(note("Gleich", "<div>c</div>")))
        self.assertEqual(self.run_import()["importedNotes"], 3)
        before = self.files()
        self.sources = [second, first]
        again = self.run_import()
        self.assertEqual((again["importedNotes"], again["skippedDuplicates"]), (0, 3))
        self.assertEqual(self.files(), before)
        for path in (first, second):
            path.unlink()  # nothing is held open

    def test_hostile_xml(self) -> None:
        hidden = self.root / "outside.txt"
        hidden.write_text("streng geheim", encoding="utf-8")
        bomb = '<!DOCTYPE en-export [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
        external = f'<!DOCTYPE en-export [<!ENTITY x SYSTEM "{hidden.as_uri()}">]>'
        for doctype in (bomb, external):
            self.sources = []
            path = self.add("Boese", enex("<note><title>&b;&x;</title><content/></note>", doctype=doctype))
            for action in (self.preview, self.run_import):
                with self.assertRaises(ImportValidationError) as caught:
                    action()
                self.assertEqual(caught.exception.code, "import.xml_entities")
            path.unlink()
        # A normal external DTD is named but never fetched.
        self.sources = []
        self.add("Gut", enex(note("A", "<div>ok</div>"), doctype=f'<!DOCTYPE en-export SYSTEM "{hidden.as_uri()}">'))
        self.run_import()
        self.assertEqual(self.note("Gut/A")[1], "ok")

    def test_broken_note_and_truncated_file(self) -> None:
        broken = "<note><title>Kaputt</title><content>\x0b</content></note>\n"
        full = enex(note("Eins"), broken, note("Zwei"), note("Drei"))
        self.add("Heft", full[: full.index("Drei") + 40])
        preview = self.preview()
        self.assertEqual(preview["notes"], 2)
        self.assertTrue(any("„Kaputt“ ist beschädigt" in item for item in preview["warnings"]))
        self.assertTrue(any("unvollständig" in item and "2 Notizen davor werden" in item for item in preview["warnings"]))
        result = self.run_import()
        self.assertEqual(self.files(), ["Heft/Eins.md", "Heft/Zwei.md"])
        self.assertTrue(any("unvollständig" in item for item in result["warnings"]))
        self.sources[0].unlink()

    def test_positions_across_chunks(self) -> None:
        notes = [note(f"Notiz {n} ü", f"<div>Inhalt {n} äöü</div>", extra=resource(bytes([n]) * 500, "image/png")) for n in range(40)]
        path = self.add("Heft", "\ufeff" + enex(*notes))
        with patch.object(evernote, "_CHUNK_BYTES", 97):
            result = self.run_import()
        self.assertEqual((result["importedNotes"], result["mediaFiles"]), (40, 40))
        self.assertTrue(self.note("Heft/Notiz_39_ü")[1].startswith("Inhalt 39 äöü"))
        path.unlink()

    def test_not_an_export_and_temporary_files(self) -> None:
        self.add("Falsch", "<html><body/></html>")
        with self.assertRaises(ImportValidationError):
            self.preview()
        self.sources = []
        self.add("Heft", enex(note("A", extra=resource(PNG, "image/png"))))
        reader = self.reader()
        loaded = reader.load(next(reader.notes()))
        with loaded.assets[0].open() as stream:
            self.assertEqual(stream.read(), PNG)
        folder = Path(reader._temp.name)
        reader.close()
        self.assertFalse(folder.exists())


if __name__ == "__main__":
    unittest.main()
