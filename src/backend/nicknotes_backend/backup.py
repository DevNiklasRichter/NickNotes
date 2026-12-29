"""Whole-NoteBase backups: one plain ZIP per run, readable without NickNotes."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import os
from pathlib import Path
import re
import tempfile
from typing import ContextManager
import zipfile

AUTOMATIC_INTERVAL = timedelta(days=7)
AUTOMATIC_KEPT = 8
_STAMP = '%Y-%m-%d %H-%M-%S'
_NAME = re.compile(r' (\d{4}-\d{2}-\d{2} \d{2}-\d{2}-\d{2})( \(automatisch\))?\.zip$')
# Already compressed; deflating them again only costs time.
_STORED = frozenset({'.png', '.jpg', '.jpeg', '.gif', '.webp', '.zip', '.pdf', '.mp4', '.mp3', '.docx', '.xlsx', '.pptx'})


@dataclass
class BackupResult:
    path: Path
    files: int = 0
    size: int = 0
    skipped: list[str] = field(default_factory=list)


class _FilesMoved(Exception):
    """Files vanished while the NoteBase stayed usable; the archive could miss their new place."""


def backups(folder: Path) -> list[tuple[datetime, bool, Path]]:
    """(time, automatic, path) of the backups in one folder, oldest first. Other files are ignored."""
    found = []
    if folder.is_dir():
        for path in folder.iterdir():
            match = _NAME.search(path.name)
            if match and path.is_file():
                try:
                    found.append((datetime.strptime(match[1], _STAMP), bool(match[2]), path))
                except ValueError:
                    continue
    return sorted(found)


def automatic_due(folder: Path, now: datetime) -> bool:
    """Any backup of the last week counts. One dated in the future (clock change) does not."""
    return not any(now - AUTOMATIC_INTERVAL < stamp <= now for stamp, _automatic, _path in backups(folder))


def prune_automatic(folder: Path) -> None:
    """Keep the newest automatic backups. Backups made by hand are never removed."""
    automatic = [path for _stamp, is_automatic, path in backups(folder) if is_automatic]
    for path in automatic[:-AUTOMATIC_KEPT]:
        try:
            path.unlink()
        except OSError:
            continue  # In use or protected; the next run tries again.


def _files(root: Path) -> list[Path]:
    """Every regular file below the NoteBase. Links are not followed: their targets are not part of it."""
    found, pending = [], [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_symlink() or entry.is_junction():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False) and not (entry.name.startswith('.') and entry.name.endswith('.tmp')):
                    found.append(Path(entry.path))
    return sorted(found)


def _add(archive: zipfile.ZipFile, root: Path, files: list[Path], result: BackupResult) -> bool:
    """Add files under the NoteBase name; False when one no longer exists."""
    complete = True
    for path in files:
        name = path.relative_to(root)
        try:
            # Opening first keeps an unreadable file from leaving a half-written entry.
            with path.open('rb') as source:
                info = zipfile.ZipInfo.from_file(path, (Path(root.name) / name).as_posix(), strict_timestamps=False)
                info.compress_type = zipfile.ZIP_STORED if path.suffix.lower() in _STORED else zipfile.ZIP_DEFLATED
                payload = source.read()
        except FileNotFoundError:
            complete = False
            continue
        except OSError:
            result.skipped.append(name.as_posix())
            continue
        archive.writestr(info, payload)
        result.files += 1
    return complete


def _write(root: Path, target: Path, lock: ContextManager, hold_lock: bool) -> BackupResult:
    result = BackupResult(target)
    handle, temporary = tempfile.mkstemp(prefix=f'.{target.name}.', suffix='.tmp', dir=target.parent)
    try:
        with os.fdopen(handle, 'w+b') as stream:
            with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as archive:
                with lock:
                    # Notes and settings belong together, so they come from one moment.
                    files = _files(root)
                    text = [path for path in files if path.suffix.lower() in {'.md', '.json'}]
                    other = [path for path in files if path.suffix.lower() not in {'.md', '.json'}]
                    complete = _add(archive, root, text + (other if hold_lock else []), result)
                if not hold_lock:
                    # Images can be large; notes stay editable meanwhile.
                    complete = _add(archive, root, other, result) and complete
            if not complete and not hold_lock:
                raise _FilesMoved
            stream.flush()
            os.fsync(stream.fileno())
        with zipfile.ZipFile(temporary) as archive:
            damaged = archive.testzip()
            if damaged is not None or len(archive.namelist()) != result.files:
                raise OSError('Die Sicherung ist beim Prüfen beschädigt.')
        os.replace(temporary, target)
        result.size = target.stat().st_size
        return result
    finally:
        Path(temporary).unlink(missing_ok=True)


def create_backup(root: Path, folder: Path, *, now: datetime, automatic: bool = False, lock: ContextManager | None = None) -> BackupResult:
    """Write one verified ZIP. A failed run leaves no file behind and older backups untouched."""
    folder.mkdir(parents=True, exist_ok=True)
    lock = lock if lock is not None else nullcontext()
    target = folder / f'{root.name} {now.strftime(_STAMP)}{" (automatisch)" if automatic else ""}.zip'
    try:
        result = _write(root, target, lock, hold_lock=False)
    except _FilesMoved:
        # Something was renamed or deleted meanwhile: once more, this time from one moment.
        result = _write(root, target, lock, hold_lock=True)
    if automatic:
        prune_automatic(folder)
    return result
