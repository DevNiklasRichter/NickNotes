from __future__ import annotations

import sys
import unittest
from unittest import mock

from src.backend import startup_task


class StartupTaskHelperTests(unittest.TestCase):
    def test_state_becomes_exit_code(self) -> None:
        with mock.patch.object(startup_task, 'run', return_value=2) as run:
            self.assertEqual(startup_task.main(['backend', '--startup-task', 'enable']), startup_task.EXIT_STATE_BASE + 2)
        run.assert_called_once_with('enable')

    def test_unknown_action_fails_without_touching_windows(self) -> None:
        with mock.patch.object(startup_task, 'run') as run:
            self.assertEqual(startup_task.main(['backend', '--startup-task']), startup_task.EXIT_FAILURE)
            self.assertEqual(startup_task.main(['backend', '--startup-task', 'remove']), startup_task.EXIT_FAILURE)
        run.assert_not_called()

    @unittest.skipUnless(sys.platform == 'win32', 'WinRT exists only on Windows')
    def test_without_package_identity_windows_reports_a_failure(self) -> None:
        # Tests run unpackaged, so Windows cannot find the task; the helper must fail cleanly, not crash.
        with mock.patch('sys.stderr'):
            self.assertEqual(startup_task.main(['backend', '--startup-task', 'state']), startup_task.EXIT_FAILURE)


if __name__ == '__main__':
    unittest.main()
