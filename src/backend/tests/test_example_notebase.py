from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from src.backend.application_services import BackendApiService
from src.backend.commands import VaultCreateRequest
from src.backend.errors import DomainError
from src.backend.nicknotes_backend import example_notebase


class ExampleNoteBaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.service = BackendApiService()

    def tearDown(self) -> None:
        self.service.state.dispose_session()
        self.temp.cleanup()

    def create(self, name: str = 'Beispiel', example: bool = True) -> dict:
        return self.service.create_vault(VaultCreateRequest(parentPath=str(self.root), name=name, example=example))

    def test_example_opens_with_linked_notes_known_tags_and_upcoming_tasks(self) -> None:
        self.create()
        vault, indexer = self.service.require_loaded()
        self.assertTrue((vault.vault_path / example_notebase.START_NOTE).is_file())
        self.assertEqual(sum(not row.get('is_task') and row['title'] in {'Start hier', 'Gartenfest', 'Kartoffelsalat'} for row in indexer.search_notes('')), 3)
        due = sorted(row['due_date'] for row in indexer.list_tasks())
        self.assertEqual(due, [(date.today() + timedelta(days=days)).isoformat() for days in (1, 5, 9)])
        self.assertEqual({f"{row['category']}:{row['slug']}" for row in indexer.get_all_tags()}, {'projekt:gartenfest', 'thema:rezept'})
        # Every wiki link in the example has a target.
        titles = {path.stem for path in vault.vault_path.rglob('*.md')}
        import re
        for path in vault.vault_path.rglob('*.md'):
            for target in re.findall(r'\[\[([^\]|]+)\]\]', path.read_text(encoding='utf-8')):
                self.assertIn(target, titles, path.name)

    def test_existing_folder_with_files_is_never_filled(self) -> None:
        folder = self.root / 'Beispiel'
        folder.mkdir()
        (folder / 'Eigenes.md').write_text('meins', encoding='utf-8')
        with self.assertRaises(DomainError) as caught:
            self.create()
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual([path.name for path in folder.iterdir()], ['Eigenes.md'])

    def test_failed_example_can_be_tried_again(self) -> None:
        with patch.object(example_notebase, 'dump_markdown', side_effect=OSError('full')), self.assertRaises(DomainError):
            self.create()
        self.create()

    def test_a_normal_notebase_stays_empty(self) -> None:
        self.create('Leer', example=False)
        _vault, indexer = self.service.require_loaded()
        self.assertEqual(indexer.search_notes(''), [])


if __name__ == '__main__':
    unittest.main()
