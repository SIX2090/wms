"""Hook installation evidence must refer to this checkout and its actual index."""
import subprocess
import unittest
from unittest.mock import patch

from scripts import check_hooks_installed as checker


class TestHookIdentity(unittest.TestCase):
    def check(self, configured, mode='100755'):
        files = [f'{mode} {"a"*40} 0\t.githooks/pre-commit',
                 f'100755 {"b"*40} 0\t.githooks/pre-push']
        listing = subprocess.CompletedProcess([], 0, '\n'.join(files), '')
        with patch.object(checker, 'in_git_repo', return_value=True), \
                patch.object(checker, 'get_current_hooks_path', return_value=configured), \
                patch.object(checker.subprocess, 'run', return_value=listing), \
                patch.object(checker.os, 'access', return_value=True):
            return checker.main()

    def test_other_repository_is_not_this_checkout(self):
        self.assertEqual(self.check(str(checker.REPO_ROOT.parent / 'other' / '.githooks')), 1)

    def test_unexecutable_index_even_if_installer_ran_chmod(self):
        self.assertEqual(self.check('.githooks', '100644'), 1)

    def test_repository_hook_directory(self):
        self.assertEqual(self.check('./.githooks'), 0)
        self.assertEqual(self.check(str(checker.REPO_ROOT / '.githooks')), 0)


    def test_git_paths_ignore_legacy_console_encoding(self):
        path = 'C:/工程债验收/.githooks'

        def git(args, **kwargs):
            raw = (path if 'config' in args else 'C:/工程债验收').encode('utf-8')
            value = raw.decode(kwargs.get('encoding') or 'gbk') if kwargs.get('text') or kwargs.get('encoding') else raw
            return subprocess.CompletedProcess(args, 0, value, '')

        with patch.object(checker.subprocess, 'run', side_effect=git):
            self.assertTrue(checker.in_git_repo())
            self.assertEqual(checker.get_current_hooks_path(), path)
