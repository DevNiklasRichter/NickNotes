"""Der eine Schreiber aller Importe: Pfadplanung, Links, Tags, Medien, Frontmatter und Bericht."""
from __future__ import annotations

import json
import os
import re
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .model import (
    ImportedNote,
    ImportReader,
    ImportResult,
    ImportSourceError,
    ImportValidationError,
    NoteHead,
    ProgressCallback,
    escape_link_label,
    safe_path_token,
    tag_token,
    wikilink,
)
from ..file_io import atomic_write_bytes, atomic_write_text
from ..markdown_io import dump_markdown, parse_markdown_text
from ..markdown_syntax import transform_prose
from ..parser import make_note_id
from ..source_journal import SourceJournal
from ..vault import NOTE_FRONTMATTER_KEYS, VaultManager
from ...config import IMPORT_MAX_ATTACHMENT_BYTES, IMPORT_MAX_NOTE_BYTES

# Leaves room for the media folder (".media/<note>/image_001.jpeg") below the classic Windows path limit.
MAX_NOTE_PATH_LENGTH = 220

# Felder, die in NickNotes eine eigene Bedeutung haben; gleichnamige Felder der Quelle bekommen ein Praefix.
RESERVED_FRONTMATTER_KEYS = NOTE_FRONTMATTER_KEYS | {
    "repeat",
    "repeat_from",
    "repeat_next",
    "repeat_previous",
    "remind_at",
    "mit_ids",
    "import_source",
    "import_id",
}

_FRONTMATTER_ID_PATTERN = re.compile(r"^id:\s*['\"]?([A-Za-z0-9_-]+)", re.MULTILINE)
# Altbestand: OneNote-Importe vor `import_source`/`import_id`.
_ONENOTE_PAGE_ID_PATTERN = re.compile(r"^onenote_page_id:\s*['\"]?(\{[0-9A-Fa-f-]+\})", re.MULTILINE)
_SCAN_HEAD_CHARS = 8192


class ImportWriter:
    def __init__(self, vault: VaultManager, reader: ImportReader, progress_callback: ProgressCallback | None = None):
        self.vault = vault
        self.reader = reader
        self.progress_callback = progress_callback
        # (Gruppen-ID, Tag-ID) -> (Anzeigename Gruppe, Anzeigename Tag)
        self.tags: dict[tuple[str, str], tuple[str, str]] = {}
        self._used_note_ids: set[str] = set()

    def tag_entries(self) -> list[tuple[str, str, str, str]]:
        return [(group_id, names[0], tag_id, names[1]) for (group_id, tag_id), names in sorted(self.tags.items())]

    def run(self, source_paths: list[str], target_folder: str = "") -> dict[str, Any]:
        reader = self.reader
        try:
            reader.check_ready()
            target_base = self.resolve_target_base(target_folder)
            result = ImportResult(target_folder="" if target_base == self.vault.vault_path else self._relative(target_base))
            self._import_notes(target_base, result)
        finally:
            reader.close()

        self._progress("Importbericht wird geschrieben ...", result.imported_notes, max(result.imported_notes, 1), None)
        result.report_path = self._write_report(source_paths, target_folder, result)
        return result.as_dict()

    def _import_notes(self, target_base: Path, result: ImportResult) -> None:
        reader = self.reader
        heads = list(reader.notes())
        for warning in reader.warnings:
            result.add_warning(warning)
        if not heads:
            raise ImportValidationError("import.no_notes", f"In der Quelle wurde nichts Importierbares gefunden ({reader.label}).")

        existing = self._scan_existing_notes()
        new_heads: list[NoteHead] = []
        seen: set[str] = set()
        for head in heads:
            key = head.source_id.casefold()
            if head.persistent and (key in existing or key in seen):
                result.skipped_duplicates += 1
                continue
            seen.add(key)
            new_heads.append(head)
        if result.skipped_duplicates:
            result.add_warning(
                f"Bereits in dieser NoteBase importiert und übersprungen: {result.skipped_duplicates} {reader.noun if result.skipped_duplicates == 1 else reader.plural}."
            )

        planned = self._planned_note_paths(new_heads, target_base)
        targets = dict(existing)
        for head in new_heads:
            targets[head.source_id.casefold()] = self._wiki_target(planned[head.source_id])

        phase = f"{reader.label}-{reader.plural} werden importiert ..."
        total = len(new_heads)
        for head in new_heads:
            self._progress(phase, result.imported_notes, total, head.title)
            location = " / ".join([*head.folder, head.title])
            try:
                note = reader.load(head)
                with SourceJournal(self.vault, "import-page"):
                    note_path, media_count, warnings, tags = self._write_note(head, note, planned[head.source_id], targets, location)
            except (OSError, ValueError, UnicodeError, ET.ParseError, zipfile.BadZipFile, ImportSourceError) as exc:
                result.skipped_notes += 1
                result.add_warning(f"{reader.noun} „{location}“ konnte nicht importiert werden: {exc}")
                continue
            self.tags.update(tags)
            result.imported_notes += 1
            result.media_files += media_count
            result.created_notes.append(self._relative(note_path))
            for warning in warnings:
                result.add_warning(warning)
            self._progress(phase, result.imported_notes, total, head.title)

    def resolve_target_base(self, target_folder: str) -> Path:
        clean = str(target_folder or "").replace("\\", "/").strip().strip("/")
        if not clean:
            return self.vault.vault_path
        raw_parts = [part.strip() for part in clean.split("/") if part.strip()]
        if clean.startswith(".") or ":" in clean or any(part.startswith(".") for part in raw_parts):
            raise ImportValidationError(
                "import.invalid_target_folder",
                "Der Zielordner muss ein relativer Ordner innerhalb der NoteBase sein.",
                details={"targetFolder": target_folder},
            )
        parts = [safe_path_token(self.vault, part, self.reader.label) for part in raw_parts]
        if not parts:
            return self.vault.vault_path
        target = self.vault.vault_path.joinpath(*parts).resolve()
        if not target.is_relative_to(self.vault.vault_path.resolve()) or target.name in {self.vault.system_root_name, self.vault.media_root_name}:
            raise ImportValidationError(
                "import.reserved_target_folder",
                "System- und Medienordner können nicht als Importziel verwendet werden.",
                details={"targetFolder": target_folder},
            )
        if self.vault._is_creation_locked_path(target):
            raise ImportValidationError(
                "import.reserved_target_folder",
                "In daily-, tags- und tasks-Ordner kann nicht importiert werden.",
                details={"targetFolder": target_folder},
            )
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _planned_note_paths(self, heads: list[NoteHead], target_base: Path) -> dict[str, Path]:
        label = self.reader.label
        fallback_stem = f"{label}_{self.reader.noun}"
        planned: dict[str, Path] = {}
        reserved: set[str] = set()
        counters: dict[str, int] = {}
        for head in heads:
            folders = [safe_path_token(self.vault, part, label) for part in head.folder]
            # "daily", "tags" and "tasks" belong to NickNotes; tag pages are even rebuilt from scratch.
            if folders and self.vault._is_creation_locked_path(target_base / folders[0]):
                folders[0] = f"{folders[0]}_{self.reader.label}"
            note_dir = target_base.joinpath(*folders)
            if folders and len(str(note_dir)) > MAX_NOTE_PATH_LENGTH - 30:
                # Deep folder trees would exceed the Windows path limit; keep the note in its top folder.
                note_dir = target_base / folders[0] / folders[-1]
            note_stem = safe_path_token(self.vault, head.title, fallback_stem)
            room = MAX_NOTE_PATH_LENGTH - len(str(note_dir)) - len("/_99.md")
            if room < len(note_stem):
                note_stem = note_stem[: max(room, 12)].rstrip("_-") or fallback_stem
            note_path = self._next_available_path(note_dir, note_stem, ".md", reserved, counters)
            planned[head.source_id] = note_path
            reserved.add(str(note_path).lower())
        return planned

    def _scan_existing_notes(self) -> dict[str, str]:
        """Collects earlier imports of this source (import id -> wiki target) and all note ids already in use."""
        found: dict[str, str] = {}
        root = self.vault.vault_path
        source = self.reader.source
        source_line = re.compile(rf"^import_source:\s*['\"]?{re.escape(source)}['\"]?\s*$", re.MULTILINE)
        for directory, dir_names, file_names in os.walk(root):
            dir_names[:] = [name for name in dir_names if not name.startswith(".")]
            for file_name in file_names:
                if not file_name.lower().endswith(".md"):
                    continue
                path = Path(directory) / file_name
                try:
                    with path.open("r", encoding="utf-8", errors="ignore") as stream:
                        head = stream.read(_SCAN_HEAD_CHARS)
                        if not head.startswith("---"):
                            continue
                        import_id = ""
                        if source_line.search(head):
                            try:
                                meta, _body = parse_markdown_text(head + stream.read())
                                import_id = str(meta.get("import_id") or "")
                            except ValueError:
                                pass
                except OSError:
                    continue
                id_match = _FRONTMATTER_ID_PATTERN.search(head)
                if id_match:
                    self._used_note_ids.add(id_match.group(1))
                if not import_id and source == "onenote":
                    page_match = _ONENOTE_PAGE_ID_PATTERN.search(head)
                    import_id = page_match.group(1) if page_match else ""
                if import_id:
                    found[import_id.casefold()] = path.relative_to(root).with_suffix("").as_posix()
        return found

    def _write_note(
        self, head: NoteHead, note: ImportedNote, note_path: Path, targets: dict[str, str], location: str
    ) -> tuple[Path, int, list[str], dict[tuple[str, str], tuple[str, str]]]:
        noun = self.reader.noun
        if len(note.body.encode("utf-8")) > IMPORT_MAX_NOTE_BYTES:
            raise ValueError(f"Der Text ist größer als {IMPORT_MAX_NOTE_BYTES // (1024 * 1024)} MB.")
        warnings = list(note.warnings)
        media = self._write_assets(note, self.vault.note_media_directory(note_path), location, warnings)
        body, missing = self._resolve_links(note.body, targets, media, location, warnings)
        # A leading "---" would be read as a second frontmatter block; "***" is the same horizontal rule.
        body = re.sub(r"\A([\ufeff\n]*)---(?=\n)", r"\1***", body)

        now = datetime.now().astimezone()
        created = note.created or now
        updated = note.updated or created
        note_id = self._unique_note_id(created)
        frontmatter: dict[str, Any] = {
            "id": note_id,
            "node_id": note_id,
            "title": note.title,
            "type": "note",
            "created_at": created.isoformat(timespec="seconds"),
            "updated_at": updated.isoformat(timespec="seconds"),
        }
        tags: dict[tuple[str, str], tuple[str, str]] = {}
        manual_tags: list[str] = []
        for listed, entries in ((True, note.tags), (False, note.body_tags)):
            for group, tag, display_name in entries:
                group_id, tag_id = tag_token(group), tag_token(tag)
                if not group_id or not tag_id:
                    warnings.append(f"{noun} „{location}“: Aus „{display_name or tag}“ lässt sich kein Tag bilden.")
                    continue
                tags[(group_id, tag_id)] = (group, display_name)
                if listed:
                    manual_tags.append(f"{group_id}:{tag_id}")
        if manual_tags:
            frontmatter["tags"] = sorted(set(manual_tags))
        frontmatter["import_source"] = self.reader.source
        if head.persistent:
            frontmatter["import_id"] = head.source_id
        for key, value in note.extra.items():
            name = str(key)
            while name in RESERVED_FRONTMATTER_KEYS or name in frontmatter:
                name = f"{self.reader.source}_{name}"
            frontmatter[name] = value

        # The vault normalizer derives tags_auto/related_auto and fills the remaining default fields.
        document, _meta = self.vault.normalize_note_markdown_text(
            text=dump_markdown(frontmatter, body),
            path=note_path,
            touch_updated=False,
            previous_status="open",
        )
        atomic_write_text(note_path, document)

        missing += note.missing_media
        if missing:
            warnings.append(f"{noun} „{location}“: {missing} Bild(er) oder Anhang/Anhänge fehlen und sind in der Notiz markiert.")
        return note_path, len(media), warnings, tags

    def _write_assets(self, note: ImportedNote, media_dir: Path, location: str, warnings: list[str]) -> dict[str, str]:
        links: dict[str, str] = {}
        for asset in note.assets:
            try:
                with asset.open() as stream:
                    payload = stream.read(IMPORT_MAX_ATTACHMENT_BYTES + 1)
            except (OSError, ValueError, zipfile.BadZipFile, ImportSourceError):
                continue
            if len(payload) > IMPORT_MAX_ATTACHMENT_BYTES:
                limit = IMPORT_MAX_ATTACHMENT_BYTES // (1024 * 1024)
                warnings.append(f"{self.reader.noun} „{location}“: Anhang „{asset.name}“ ist größer als {limit} MB und wurde nicht übernommen.")
                continue
            original = Path(asset.name)
            suffix = original.suffix.lower()
            suffix = ".jpg" if suffix == ".jpeg" else suffix
            if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
                suffix = ".bin"
            stem = safe_path_token(self.vault, original.stem, "Anhang")
            target_path = self._next_available_path(media_dir, stem, suffix)
            atomic_write_bytes(target_path, payload)
            links[asset.key] = f"/{self._relative(target_path)}"
        return links

    def _resolve_links(
        self, body: str, targets: dict[str, str], media: dict[str, str], location: str, warnings: list[str]
    ) -> tuple[str, int]:
        links = self.reader.links
        missing = 0

        def replace(match: re.Match[str]) -> str:
            nonlocal missing
            in_table = bool(match.group(1))
            parts = links.decode(match.group(3))
            if match.group(2) == "asset":
                key, text, image = links.value(parts[0]), links.value(parts[1]), parts[2] == "1"
                source = media.get(key)
                if not source:
                    missing += 1
                    return f"*(Anhang fehlt: {text or key})*"
                label = escape_link_label(text.replace("|", "/") if in_table else text)
                return f"{'!' if image else ''}[{label}]({source})"

            source_ids = [links.value(item) for item in parts[0].split(",") if item]
            anchor, text, fallback = links.value(parts[1]), links.value(parts[2]), parts[3]
            target = next((targets[item.casefold()] for item in source_ids if item.casefold() in targets), None)
            if target:
                # Inside a table the alias separator would split the cell.
                return wikilink(target, "" if in_table else text, anchor)
            if fallback:
                value = links.value(fallback[1:])
                return re.sub(r"\[\[([^\[\]|]+)\|[^\[\]]*\]\]", r"[[\1]]", value) if in_table else value
            warnings.append(f"{self.reader.noun} „{location}“: Linkziel nicht im Import enthalten: „{text}“.")
            return text.replace("|", "/") if in_table else text

        return transform_prose(links.mark_table_rows(body), lambda part: links.pattern.sub(replace, part)), missing

    def _unique_note_id(self, created: datetime) -> str:
        for _attempt in range(64):
            candidate = make_note_id(created)
            if candidate not in self._used_note_ids:
                self._used_note_ids.add(candidate)
                return candidate
        candidate = f"nt_{created:%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}"
        self._used_note_ids.add(candidate)
        return candidate

    def _next_available_path(
        self,
        directory: Path,
        stem: str,
        suffix: str,
        reserved: set[str] | None = None,
        counters: dict[str, int] | None = None,
    ) -> Path:
        """`counters` remembers where the search ended, so that many equal names do not cost quadratic time."""
        candidate = directory / f"{stem}{suffix}"
        key = str(candidate).lower()
        counter = counters.get(key, 2) if counters is not None else 2
        reserved = reserved if reserved is not None else set()
        while str(candidate).lower() in reserved or candidate.exists():
            candidate = directory / f"{stem}_{counter}{suffix}"
            counter += 1
        if counters is not None:
            counters[key] = counter
        return candidate

    def _write_report(self, sources: list[str], target_folder: str, result: ImportResult) -> str:
        report_dir = self.vault.system_path / "imports" / self.reader.kind
        report_path = report_dir / f"import_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:4]}.json"
        payload = {
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "sources": sources,
            "target_folder": target_folder,
            "result": result.as_dict() | {"reportPath": ""},
        }
        atomic_write_text(report_path, json.dumps(payload, indent=2, ensure_ascii=False))
        return self._relative(report_path)

    def _relative(self, path: Path) -> str:
        return path.relative_to(self.vault.vault_path).as_posix()

    def _wiki_target(self, note_path: Path) -> str:
        return note_path.relative_to(self.vault.vault_path).with_suffix("").as_posix()

    def _progress(self, phase: str, processed: int, total: int, current_path: str | None) -> None:
        if self.progress_callback:
            self.progress_callback(phase, processed, total, current_path)
