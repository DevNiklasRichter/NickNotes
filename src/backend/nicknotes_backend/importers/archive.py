"""Sicheres Lesen nicht vertrauenswuerdiger Importquellen. Schreibt nichts in die NoteBase und entpackt nie auf Pfade."""
from __future__ import annotations

import os
import re
import tempfile
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from xml.etree import ElementTree as ET
from xml.parsers import expat

from .model import ImportValidationError
from ...config import (
    IMPORT_MAX_ARCHIVE_BYTES,
    IMPORT_MAX_ARCHIVE_ENTRIES,
    IMPORT_MAX_SOURCE_FILE_BYTES,
    IMPORT_MAX_SOURCE_FILES,
    IMPORT_MAX_SOURCE_PATH_LENGTH,
)

_CHUNK_BYTES = 1024 * 1024
_SPOOL_BYTES = 64 * 1024 * 1024
_UTF8_FLAG = 0x800


def resolve_source_paths(
    source_paths: list[str],
    *,
    vault_path: Path,
    extensions: set[str],
    file_hint: str,
    allow_directories: bool = False,
    max_sources: int = IMPORT_MAX_SOURCE_FILES,
    max_bytes: int = IMPORT_MAX_SOURCE_FILE_BYTES,
) -> list[Path]:
    """Prueft die ausgewaehlten Quellen und gibt sie aufgeloest und ohne Doppelte zurueck."""
    if len(source_paths) > max_sources:
        raise ImportValidationError(
            "import.too_many_sources",
            f"Zu viele Quellen ausgewählt: max. {max_sources} erlaubt.",
            details={"maxSources": max_sources, "provided": len(source_paths)},
        )

    vault_root = vault_path.resolve()
    paths: list[Path] = []
    seen: set[str] = set()
    for source_index, raw_path in enumerate(source_paths, start=1):
        clean = str(raw_path or "").strip().strip('"')
        if not clean:
            raise ImportValidationError("import.empty_source", "Leerer Dateipfad wurde übergeben.", details={"index": source_index})
        raw = Path(clean).expanduser()
        if raw.is_symlink() or raw.is_junction():
            raise ImportValidationError(
                "import.source_not_supported", f"Symbolische Links sind nicht erlaubt: {raw}", details={"path": str(raw)}
            )
        path = raw.resolve()
        key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)

        if len(str(path)) > IMPORT_MAX_SOURCE_PATH_LENGTH:
            raise ImportValidationError(
                "import.path_too_long",
                f"Ein Quellpfad ist zu lang: {path}",
                details={"maxLength": IMPORT_MAX_SOURCE_PATH_LENGTH, "pathLength": len(str(path))},
            )
        if not path.exists():
            raise ImportValidationError("import.source_not_found", f"Quelle nicht gefunden: {path}", details={"path": str(path)})
        if path.is_relative_to(vault_root) or (path.is_dir() and vault_root.is_relative_to(path)):
            raise ImportValidationError(
                "import.source_in_notebase",
                f"Die Quelle darf nicht in der geöffneten NoteBase liegen oder sie enthalten: {path}",
                details={"path": str(path)},
            )
        if path.is_dir():
            if not allow_directories:
                raise ImportValidationError(
                    "import.source_is_directory",
                    f"Bitte einzelne {file_hint} auswählen, keine ganzen Ordner: {path}.",
                    details={"path": str(path)},
                )
            paths.append(path)
            continue
        if path.suffix.lower() not in extensions:
            raise ImportValidationError(
                "import.invalid_extension",
                f"Bitte nur {file_hint} auswählen: {path}",
                details={"path": str(path), "extension": path.suffix.lower()},
            )
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ImportValidationError(
                "import.source_not_accessible", f"Quelle konnte nicht gelesen werden: {path}", details={"path": str(path), "reason": str(exc)}
            ) from exc
        if size <= 0:
            raise ImportValidationError("import.source_empty_file", f"Quelldatei ist leer: {path}", details={"path": str(path)})
        if size > max_bytes:
            raise ImportValidationError(
                "import.source_too_large",
                f"Quelldatei ist zu groß: {path}",
                details={"path": str(path), "sizeBytes": size, "maxBytes": max_bytes},
            )
        paths.append(path)

    if not paths:
        raise ImportValidationError("import.no_sources", f"Bitte mindestens eine Quelle auswählen ({file_hint}).")
    return paths


@dataclass(frozen=True)
class SourceEntry:
    name: str  # relativ, mit "/" getrennt, ohne ".."
    open: Callable[[], BinaryIO]  # ungezaehlt; wer alles lesen will, nimmt SourceReader.read
    created: float | None = None  # nur bei Ordnern bekannt
    modified: float | None = None


class SourceReader:
    """Eintraege eines ZIPs oder Ordners mit gemeinsamen Grenzen.

    Gezaehlt wird beim Lesen; Groessenangaben im ZIP-Kopf gelten nichts.
    """

    def __init__(self, max_entries: int = IMPORT_MAX_ARCHIVE_ENTRIES, max_total_bytes: int = IMPORT_MAX_ARCHIVE_BYTES) -> None:
        self.max_entries = max_entries
        self.max_total_bytes = max_total_bytes
        self.entries: list[SourceEntry] = []
        self.rejected: list[str] = []
        self._read: dict[int, int] = {}  # id(entry) -> bytes already counted
        self._total = 0
        self._closers: list[Callable[[], None]] = []

    def __enter__(self) -> "SourceReader":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        while self._closers:
            self._closers.pop()()

    def add_zip(self, path: Path) -> None:
        self._add_zip_stream(path.open("rb"), path.name, nested=False)

    def add_folder(self, root: Path, *, skip: Callable[[str, bool], bool] = lambda _name, _is_dir: False) -> None:
        """`skip(name, is_dir)` leaves files and whole subfolders out."""
        root = root.resolve()
        pending = [root]
        while pending:
            directory = pending.pop()
            with os.scandir(directory) as children:
                for child in sorted(children, key=lambda item: item.name):
                    path = Path(child.path)
                    # Verknuepfungen koennten aus der Quelle herausfuehren.
                    if child.is_symlink() or path.is_junction():
                        continue
                    is_dir = child.is_dir(follow_symlinks=False)
                    if skip(child.name, is_dir):
                        continue
                    if is_dir:
                        pending.append(path)
                        continue
                    info = child.stat(follow_symlinks=False)
                    created = getattr(info, "st_birthtime", info.st_ctime)
                    self._add(path.relative_to(root).as_posix(), lambda path=path: path.open("rb"), created, info.st_mtime)

    def read(self, entry: SourceEntry, max_bytes: int) -> bytes:
        """Liest hoechstens `max_bytes`; ein groesserer Eintrag ist ein Fehler."""
        key = id(entry)
        others = self._total - self._read.get(key, 0)
        chunks: list[bytes] = []
        size = 0
        try:
            with entry.open() as stream:
                while chunk := stream.read(min(_CHUNK_BYTES, max_bytes - size + 1)):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ImportValidationError("import.entry_too_large", f"Eintrag ist zu groß: {entry.name}")
                    self._check_total(others + size)
                    chunks.append(chunk)
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError) as exc:
            if isinstance(exc, ImportValidationError):
                raise
            raise ImportValidationError("import.invalid_archive", f"Eintrag ist beschädigt oder verschlüsselt: {entry.name}") from exc
        self._read[key] = size
        self._total = others + size
        return b"".join(chunks)

    def _check_total(self, total: int) -> None:
        if total > self.max_total_bytes:
            raise ImportValidationError("import.archive_too_large", "Die entpackte Quelle ist zu groß.")

    def _add(self, name: str, opener: Callable[[], BinaryIO], created: float | None = None, modified: float | None = None) -> None:
        parts = [part for part in name.split("/") if part not in {"", "."}]
        if not parts or name.startswith("/") or ".." in parts or "\\" in name or re.match(r"^[A-Za-z]:", parts[0]):
            self.rejected.append(name)
            return
        if len(self.entries) >= self.max_entries:
            raise ImportValidationError("import.too_many_entries", f"Die Quelle enthält mehr als {self.max_entries} Einträge.")
        self.entries.append(SourceEntry("/".join(parts), opener, created, modified))

    def _add_zip_stream(self, stream: BinaryIO, label: str, *, nested: bool) -> None:
        self._closers.append(stream.close)
        try:
            archive = zipfile.ZipFile(stream)
        except (zipfile.BadZipFile, OSError, ValueError) as exc:
            raise ImportValidationError("import.invalid_archive", f"Keine lesbare ZIP-Datei: {label}") from exc
        self._closers.append(archive.close)
        infos = archive.infolist()
        if len(infos) > self.max_entries:
            raise ImportValidationError("import.too_many_entries", f"Die Quelle enthält mehr als {self.max_entries} Einträge.")
        for info in infos:
            if info.is_dir():
                continue
            name = _entry_name(info)
            # Verschachtelte ZIPs (Notion-Teile) nur auf oberster Ebene und eine Stufe tief.
            if not nested and "/" not in name and name.lower().endswith(".zip"):
                inner = tempfile.SpooledTemporaryFile(max_size=_SPOOL_BYTES)
                entry = SourceEntry(name, lambda info=info: archive.open(info))
                self._spool(entry, inner)
                self._add_zip_stream(inner, name, nested=True)
                continue
            self._add(name, lambda info=info: archive.open(info))

    def _spool(self, entry: SourceEntry, target: BinaryIO) -> None:
        used = self._total
        try:
            with entry.open() as source:
                while chunk := source.read(_CHUNK_BYTES):
                    used += len(chunk)
                    self._check_total(used)
                    target.write(chunk)
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError) as exc:
            if isinstance(exc, ImportValidationError):
                raise
            raise ImportValidationError("import.invalid_archive", f"Eintrag ist beschädigt oder verschlüsselt: {entry.name}") from exc
        self._total = used
        target.seek(0)


def _entry_name(info: zipfile.ZipInfo) -> str:
    """ZIPs ohne UTF-8-Kennzeichen liest zipfile als cp437; Notion schreibt trotzdem UTF-8."""
    if info.flag_bits & _UTF8_FLAG:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("utf-8")
    except UnicodeError:
        return info.filename


def parse_xml(data: bytes) -> ET.Element:
    """XML ohne eigene Entities: eine DOCTYPE-Zeile ist erlaubt, `<!ENTITY` nicht."""
    checker = expat.ParserCreate()

    def reject(*_args: object) -> None:
        raise ImportValidationError("import.xml_entities", "Die XML-Datei definiert eigene Entities und wird nicht gelesen.")

    checker.EntityDeclHandler = reject
    try:
        checker.Parse(data, True)
        return ET.fromstring(data)
    except (expat.ExpatError, ET.ParseError) as exc:
        raise ImportValidationError("import.invalid_xml", f"Die XML-Datei ist nicht lesbar: {exc}") from exc
