from __future__ import annotations

import errno
import tempfile
import threading
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from src.backend.application_services import BackendApiService
from src.backend.commands import NoteCreateRequest, NoteBaseBackupRequest, VaultCreateRequest, VaultOpenRequest
from src.backend.errors import DomainError
from src.backend.nicknotes_backend import backup
from src.backend.nicknotes_backend.backup import automatic_due, backups, create_backup, prune_automatic

NOW = datetime(2026, 12, 29, 9, 15, 30)


class BackupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'Meine Notizen'
        self.target = Path(self.temp.name) / 'Sicherungen'
        self.target.mkdir()
        self.write('Notiz.md', 'Hällo')
        self.write('.system/tag_groups.json', '{}')
        self.write('.media/bild.png', 'png')
        self.write('Ordner/Datei.txt', 'frei')

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_zip_holds_the_whole_folder_and_unpacks_to_the_same_files(self) -> None:
        self.write('.Notiz.md.abc.tmp', 'halb geschrieben')
        result = create_backup(self.root, self.target, now=NOW)
        self.assertEqual(result.path.name, 'Meine Notizen 2026-12-29 09-15-30.zip')
        self.assertEqual((result.files, result.skipped), (4, []))
        restored = Path(self.temp.name) / 'restored'
        with zipfile.ZipFile(result.path) as archive:
            archive.extractall(restored)
        for name in ('Notiz.md', '.system/tag_groups.json', '.media/bild.png', 'Ordner/Datei.txt'):
            self.assertEqual((restored / 'Meine Notizen' / name).read_bytes(), (self.root / name).read_bytes())
        self.assertFalse((restored / 'Meine Notizen' / '.Notiz.md.abc.tmp').exists())
        self.assertEqual([path.name for path in self.target.iterdir()], [result.path.name])

    def test_unreadable_file_is_named_and_the_rest_is_saved(self) -> None:
        original = Path.open

        def locked(path: Path, *args, **kwargs):
            if path.name == 'Datei.txt':
                raise PermissionError(errno.EACCES, 'locked')
            return original(path, *args, **kwargs)

        with patch.object(Path, 'open', locked):
            result = create_backup(self.root, self.target, now=NOW)
        self.assertEqual((result.files, result.skipped), (3, ['Ordner/Datei.txt']))

    def test_a_move_during_the_backup_repeats_it_from_one_moment(self) -> None:
        original, calls = backup._add, []

        def moving(archive, root, files, result):
            calls.append(len(files))
            if len(calls) == 2:
                (self.root / '.media/bild.png').rename(self.root / '.media/neu.png')
            return original(archive, root, files, result)

        with patch.object(backup, '_add', moving):
            result = create_backup(self.root, self.target, now=NOW)
        self.assertEqual(len(calls), 3)
        with zipfile.ZipFile(result.path) as archive:
            self.assertIn('Meine Notizen/.media/neu.png', archive.namelist())
            self.assertEqual(len(archive.namelist()), 4)

    def test_failed_backup_leaves_nothing_behind(self) -> None:
        with patch.object(backup.os, 'fsync', side_effect=OSError(errno.ENOSPC, 'full')), self.assertRaises(OSError):
            create_backup(self.root, self.target, now=NOW)
        self.assertEqual(list(self.target.iterdir()), [])

    def test_weekly_rhythm_and_retention_leave_manual_backups_alone(self) -> None:
        self.assertTrue(automatic_due(self.target, NOW))
        manual = create_backup(self.root, self.target, now=NOW - timedelta(days=200)).path
        for week in range(10, 0, -1):
            create_backup(self.root, self.target, now=NOW - timedelta(weeks=week), automatic=True)
        foreign = self.target / 'Urlaub (automatisch).zip'
        foreign.write_bytes(b'')
        prune_automatic(self.target)
        self.assertEqual(sum(automatic for _stamp, automatic, _path in backups(self.target)), 8)
        self.assertTrue(manual.exists() and foreign.exists())
        self.assertTrue(automatic_due(self.target, NOW))
        self.assertFalse(automatic_due(self.target, NOW - timedelta(days=1)))
        create_backup(self.root, self.target, now=NOW + timedelta(days=30))
        self.assertTrue(automatic_due(self.target, NOW))


class BackupServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.target = self.root / 'Sicherungen'
        self.target.mkdir()
        self.service = BackendApiService()
        self.service.create_vault(VaultCreateRequest(parentPath=str(self.root), name='Quelle'))
        self.note = Path(self.service.add_note(NoteCreateRequest(groupKey='', title='Wichtig'))['notePath'])

    def tearDown(self) -> None:
        self.service.state.dispose_session()
        self.temp.cleanup()

    def request(self, folder: Path | str, automatic: bool = False) -> dict:
        return self.service.backup_notebase(NoteBaseBackupRequest(folder=str(folder), automatic=automatic))

    def test_unpacked_backup_opens_as_a_notebase(self) -> None:
        saved = self.request(self.target)
        self.assertTrue(saved['created'])
        with zipfile.ZipFile(saved['path']) as archive:
            archive.extractall(self.root / 'zurueck')
        self.service.open_vault(VaultOpenRequest(path=str(self.root / 'zurueck' / 'Quelle')))
        _vault, indexer = self.service.require_loaded()
        self.assertEqual([row['title'] for row in indexer.search_notes('Wichtig')], ['Wichtig'])

    def test_automatic_backup_runs_once_a_week(self) -> None:
        self.assertTrue(self.request(self.target, automatic=True)['created'])
        self.assertFalse(self.request(self.target, automatic=True)['created'])
        self.assertTrue(self.request(self.target)['created'])

    def test_unsuitable_folders_are_refused(self) -> None:
        for folder in ('', 'relativ', self.root / 'fehlt', self.root / 'Quelle', self.root / 'Quelle' / 'tasks'):
            with self.subTest(folder=folder), self.assertRaises(DomainError) as caught:
                self.request(folder)
            self.assertLess(caught.exception.status_code, 500)  # the reason stays visible

    def test_editing_goes_on_while_images_are_copied(self) -> None:
        original, reached, release, seen = backup._add, threading.Event(), threading.Event(), []

        def slow(archive, root, files, result):
            seen.append(files)
            if len(seen) == 2:
                reached.set()
                release.wait(10)
            return original(archive, root, files, result)

        with patch.object(backup, '_add', slow):
            worker = threading.Thread(target=self.request, args=(self.target,))
            worker.start()
            self.assertTrue(reached.wait(10))
            free = self.service.state.operation_lock.acquire(timeout=2)
            if free:
                self.service.state.operation_lock.release()
            release.set()
            worker.join(20)
        self.assertTrue(free)


if __name__ == '__main__':
    unittest.main()
