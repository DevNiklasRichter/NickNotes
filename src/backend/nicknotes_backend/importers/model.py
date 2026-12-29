"""Neutrale Datensaetze zwischen den Lesern und dem einen Schreiber."""
from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, BinaryIO, Protocol
from urllib.parse import quote, unquote

from ..task_domain import normalize_tag_id

MAX_REPORTED_WARNINGS = 200

_UMLAUT_TRANSLATION = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})
_WINDOWS_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))}

_QUOTE_PREFIX = re.compile(r"^(?:[ \t]*>)*[ \t]*")
_TABLE_DELIMITER = re.compile(r"^\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")

ProgressCallback = Callable[[str, int, int, "str | None"], None]


class ImportSourceError(RuntimeError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None, is_validation: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details: dict[str, Any] = details or {}
        self.is_validation = is_validation

    def payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            payload["details"] = self.details
        return payload


class ImportValidationError(ImportSourceError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(code, message, details=details, is_validation=True)


class ImportExecutionError(ImportSourceError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(code, message, details=details, is_validation=False)


@dataclass
class ImportedAsset:
    key: str  # eindeutig innerhalb der Notiz
    name: str  # Originalname, nicht vertrauenswuerdig
    open: Callable[[], BinaryIO]  # erst beim Schreiben lesen


@dataclass(frozen=True)
class NoteHead:
    source_id: str  # stabil ueber Wiederholungen
    title: str
    folder: tuple[str, ...]  # Originalnamen, der Schreiber bereinigt
    # False: die Quelle kennt keine stabile ID, die Notiz wird nie als Dublette erkannt.
    persistent: bool = True


@dataclass
class ImportedNote:
    source_id: str
    title: str
    folder: tuple[str, ...]
    body: str  # Markdown mit Platzhaltern (LinkPlaceholders)
    created: datetime | None = None
    updated: datetime | None = None
    tags: list[tuple[str, str, str]] = field(default_factory=list)  # (Gruppe, Tag, Anzeigename), roh; landet in `tags`
    body_tags: list[tuple[str, str, str]] = field(default_factory=list)  # schon als {tag:...} im Text, nur registrieren
    extra: dict[str, Any] = field(default_factory=dict)  # quellenspezifisches Frontmatter
    assets: list[ImportedAsset] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing_media: int = 0


@dataclass
class ImportPreview:
    sources: list[str]
    notes: int | None = None  # None: erst beim Import bekannt
    attachments: int | None = None
    tags: int | None = None
    warnings: list[str] = field(default_factory=list)
    source_name: str = ""  # erkannte Quelle, z. B. "Obsidian"

    def as_dict(self) -> dict[str, Any]:
        return {"sourceName": self.source_name, "sources": self.sources, "notes": self.notes, "attachments": self.attachments, "tags": self.tags, "warnings": self.warnings}


@dataclass
class ImportResult:
    imported_notes: int = 0
    skipped_notes: int = 0
    skipped_duplicates: int = 0
    media_files: int = 0
    warnings: list[str] = field(default_factory=list)
    created_notes: list[str] = field(default_factory=list)
    report_path: str = ""
    target_folder: str = ""
    suppressed_warnings: int = 0

    def add_warning(self, message: str) -> None:
        clean = str(message or "").strip()
        if not clean:
            return
        if len(self.warnings) >= MAX_REPORTED_WARNINGS:
            self.suppressed_warnings += 1
            return
        self.warnings.append(clean)

    def as_dict(self) -> dict[str, Any]:
        warnings = list(self.warnings)
        if self.suppressed_warnings:
            warnings.append(f"... und {self.suppressed_warnings} weitere Hinweise.")
        return {
            "importedNotes": self.imported_notes,
            "skippedNotes": self.skipped_notes,
            "skippedDuplicates": self.skipped_duplicates,
            "mediaFiles": self.media_files,
            "warnings": warnings,
            "createdNotes": self.created_notes,
            "reportPath": self.report_path,
            "targetFolder": self.target_folder,
        }


class LinkPlaceholders:
    """Platzhalter fuer Notiz- und Medienlinks, deren Ziel erst der Schreiber kennt.

    Ein Zufalls-Token pro Lauf schliesst Treffer im Quelltext aus. Alle Werte sind URL-kodiert,
    damit weder `|` noch Klammern oder Leerzeichen die Umwandlung davor zerbrechen.
    """

    def __init__(self) -> None:
        self.token = f"nnimp{uuid.uuid4().hex}"
        self.end = f"{self.token}end"
        self.pattern = re.compile(rf"{self.token}(t?)(note|asset);([^\s]*?){self.end}")

    def note(self, source_ids: list[str], text: str, *, anchor: str = "", fallback: str | None = None) -> str:
        """`source_ids` in Suchreihenfolge. `fallback` (Markdown) ersetzt den Standard "Klartext + Hinweis"."""
        ids = ",".join(quote(source_id, safe="") for source_id in source_ids)
        encoded_fallback = "" if fallback is None else f"={quote(fallback, safe='')}"
        return f"{self.token}note;{ids};{quote(anchor, safe='')};{quote(text, safe='')};{encoded_fallback}{self.end}"

    def asset(self, key: str, text: str, *, image: bool) -> str:
        return f"{self.token}asset;{quote(key, safe='')};{quote(text, safe='')};{int(image)}{self.end}"

    def mark_table_rows(self, body: str) -> str:
        """Markiert Platzhalter in Tabellenzeilen, dort darf der Ersatz kein `|` enthalten."""
        lines = body.split("\n")
        bare = [_QUOTE_PREFIX.sub("", line) for line in lines]
        rows = {index for index, line in enumerate(bare) if line.startswith("|")}
        # Tables without a leading pipe are recognised by their delimiter row.
        for index, line in enumerate(bare):
            if index and "|" in line and _TABLE_DELIMITER.match(line) and "|" in bare[index - 1]:
                rows.add(index - 1)
                for row in range(index, len(bare)):
                    if "|" not in bare[row]:
                        break
                    rows.add(row)
        for index in rows:
            lines[index] = lines[index].replace(f"{self.token}note;", f"{self.token}tnote;").replace(f"{self.token}asset;", f"{self.token}tasset;")
        return "\n".join(lines)

    @staticmethod
    def decode(payload: str) -> list[str]:
        return payload.split(";")

    @staticmethod
    def value(encoded: str) -> str:
        return unquote(encoded)


class ImportReader(Protocol):
    """Liest eine Quelle. Schreibt nie in die NoteBase."""

    kind: str  # Kennung in der API und Ordner des Berichts
    source: str  # Wert von `import_source`
    label: str  # Anzeigename
    noun: str  # "Seite" oder "Notiz" in Meldungen
    plural: str
    links: LinkPlaceholders
    warnings: list[str]  # Hinweise zur Quelle als Ganzes

    def check_ready(self) -> None: ...

    def preview(self) -> ImportPreview: ...

    def notes(self) -> Iterator[NoteHead]: ...  # Durchgang 1: ohne body

    def load(self, head: NoteHead) -> ImportedNote: ...  # Durchgang 2: eine Notiz

    def close(self) -> None: ...


def tag_token(value: str) -> str:
    """Tag-ID aus einem Namen der Quelle; leer, wenn kein lateinisches Zeichen uebrig bleibt."""
    decomposed = unicodedata.normalize("NFKD", str(value or "").translate(_UMLAUT_TRANSLATION))
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return normalize_tag_id(plain)[:60].strip("-")


def safe_path_token(vault: Any, value: str, fallback: str) -> str:
    token = vault._safe_entry_name(" ".join(str(value or "").split()))
    if not token:
        return fallback
    if token.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        token = f"{token}_"
    return token


def wikilink(target: str, label: str, anchor: str = "") -> str:
    clean_target = re.sub(r"[\[\]|\n]", " ", target).strip()
    clean_anchor = re.sub(r"[\[\]|\n#]", " ", anchor).strip()
    clean_label = " ".join(re.sub(r"[\[\]\n]", " ", label.replace("|", "/").replace("**", "").replace("~~", "").replace("`", "")).split())
    normalized_label = normalize_wiki_compare(clean_label)
    full_target = f"{clean_target}#{clean_anchor}" if clean_anchor else clean_target
    if (
        not clean_label
        or normalized_label == normalize_wiki_compare(clean_target)
        or normalized_label == normalize_wiki_compare(clean_target.rsplit("/", 1)[-1])
    ):
        return f"[[{full_target}]]"
    return f"[[{full_target}|{clean_label}]]"


def normalize_wiki_compare(value: str | None) -> str:
    clean = str(value or "").strip().replace("\\", "/")
    clean = clean[:-3] if clean.lower().endswith(".md") else clean
    return clean.lower()


def escape_link_label(label: str) -> str:
    return label.replace("[", "\\[").replace("]", "\\]")
