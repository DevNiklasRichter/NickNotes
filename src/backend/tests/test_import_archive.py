from __future__ import annotations

import io
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

from src.backend.nicknotes_backend.importers.archive import SourceReader, parse_xml, resolve_source_paths
from src.backend.nicknotes_backend.importers.model import ImportValidationError


def zip_bytes(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


class SourceReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def zip_file(self, data: bytes) -> Path:
        path = self.root / "quelle.zip"
        path.write_bytes(data)
        return path

    def test_entries_that_leave_the_source_are_dropped(self) -> None:
        names = ["../oben.md", "a/../../b.md", "/absolut.md", "C:/laufwerk.md", "ok/gut.md"]
        with SourceReader() as reader:
            reader.add_zip(self.zip_file(zip_bytes({name: b"x" for name in names})))
            self.assertEqual([entry.name for entry in reader.entries], ["ok/gut.md"])
            self.assertEqual(len(reader.rejected), 4)

    def test_size_is_counted_while_reading_even_with_a_false_header(self) -> None:
        data = bytearray(zip_bytes({"gross.md": b"a" * 100_000}))
        # Claim 10 bytes in both ZIP headers; offsets 22 (local) and 24 (central directory) hold the size.
        for signature, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
            position = data.index(signature) + offset
            data[position : position + 4] = struct.pack("<I", 10)
        with SourceReader() as reader:
            reader.add_zip(self.zip_file(bytes(data)))
            # zipfile stops at the declared size; the checksum mismatch must surface as an import error.
            with self.assertRaises(ImportValidationError):
                reader.read(reader.entries[0], 1000)

    def test_entry_and_total_limits(self) -> None:
        path = self.zip_file(zip_bytes({"a.md": b"a" * 600, "b.md": b"b" * 600}))
        with SourceReader() as reader:
            reader.add_zip(path)
            with self.assertRaises(ImportValidationError) as caught:
                reader.read(reader.entries[0], 500)
            self.assertEqual(caught.exception.code, "import.entry_too_large")
        with SourceReader(max_total_bytes=1000) as reader:
            reader.add_zip(path)
            reader.read(reader.entries[0], 700)
            reader.read(reader.entries[0], 700)  # reading twice does not count twice
            with self.assertRaises(ImportValidationError) as caught:
                reader.read(reader.entries[1], 700)
            self.assertEqual(caught.exception.code, "import.archive_too_large")
        with self.assertRaises(ImportValidationError), SourceReader(max_entries=1) as reader:
            reader.add_zip(path)

    def test_utf8_names_without_flag_are_repaired(self) -> None:
        # zipfile sets the UTF-8 flag for non-ASCII names, so write ASCII placeholders and patch the bytes.
        name = "Übersicht.md".encode("utf-8")
        data = zip_bytes({"X" * len(name): b"x"}).replace(b"X" * len(name), name)
        with SourceReader() as reader:
            reader.add_zip(self.zip_file(data))
            self.assertEqual(reader.entries[0].name, "Übersicht.md")

    def test_nested_zip_is_opened_one_level_deep(self) -> None:
        deep = zip_bytes({"tief.md": b"t"})
        part = zip_bytes({"seite.md": b"inhalt", "innen.zip": deep})
        with SourceReader() as reader:
            reader.add_zip(self.zip_file(zip_bytes({"Part-1.zip": part, "ordner/anhang.zip": deep})))
            entries = {entry.name: entry for entry in reader.entries}
            self.assertEqual(sorted(entries), ["innen.zip", "ordner/anhang.zip", "seite.md"])
            self.assertEqual(reader.read(entries["seite.md"], 100), b"inhalt")

    def test_folder_entries(self) -> None:
        (self.root / "quelle" / "a").mkdir(parents=True)
        (self.root / "quelle" / "a" / "b.md").write_bytes(b"b")
        with SourceReader() as reader:
            reader.add_folder(self.root / "quelle")
            self.assertEqual([entry.name for entry in reader.entries], ["a/b.md"])
            self.assertEqual(reader.read(reader.entries[0], 10), b"b")

    def test_broken_zip_is_a_validation_error(self) -> None:
        with self.assertRaises(ImportValidationError), SourceReader() as reader:
            reader.add_zip(self.zip_file(b"kein zip"))

    def test_xml_allows_a_doctype_but_no_entities(self) -> None:
        enex = b'<?xml version="1.0"?><!DOCTYPE en-export SYSTEM "http://xml.evernote.com/pub/evernote-export4.dtd"><en-export><note/></en-export>'
        self.assertEqual(parse_xml(enex).tag, "en-export")
        bomb = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'
        for data in (bomb.encode("utf-8"), bomb.replace('"1.0"', '"1.0" encoding="UTF-16"').encode("utf-16")):
            with self.assertRaises(ImportValidationError) as caught:
                parse_xml(data)
            self.assertEqual(caught.exception.code, "import.xml_entities")

    def test_sources_inside_or_around_the_notebase_are_refused(self) -> None:
        vault = self.root / "daten" / "vault"
        vault.mkdir(parents=True)
        (vault / "a.zip").write_bytes(b"x")
        for source in (vault / "a.zip", vault, vault.parent):
            with self.subTest(source=source.name), self.assertRaises(ImportValidationError) as caught:
                resolve_source_paths([str(source)], vault_path=vault, extensions={".zip"}, file_hint="ZIP-Dateien", allow_directories=True)
            self.assertEqual(caught.exception.code, "import.source_in_notebase")


if __name__ == "__main__":
    unittest.main()
