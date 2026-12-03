import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import orca_worktrees as orca
from pages import page_worktrees


class OrcaWorktreesTests(unittest.TestCase):
    def test_empty_and_failed_connections_differ(self):
        with patch.object(orca, 'call', return_value={'worktrees': []}), patch('hook_agents._scan', return_value=[]):
            self.assertEqual(orca.collect(), [])
        for error in (ValueError(), subprocess.TimeoutExpired('orca', 20)):
            with patch.object(orca, 'call', side_effect=error):
                self.assertIsNone(orca.collect())
        self.assertEqual(page_worktrees([], None, None)[0].title, '없음')
        self.assertEqual(page_worktrees(None, None, None)[0].sub, '워크트리 조회 실패')

    def test_filters_main_and_remote_and_keeps_local_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            linked, main = Path(tmp, 'linked'), Path(tmp, 'main')
            linked.mkdir(); main.mkdir()
            (linked / '.git').write_text('gitdir: dummy')
            (main / '.git').mkdir()
            rows = [dict(id='repo::'+str(p), path=str(p), branch='task', hostId=host)
                    for p, host in [(linked, 'local'), (main, 'local'), (linked, 'ssh:other')]]
            def git(path, *args):
                return {'status': ' M file\0R  new\0old\0', 'log': '1700000000',
                        'rev-parse': '/tmp/project/.git'}[args[0]]
            records = [{'cwd': str(linked / 'src'), 'status': 'working'},
                       {'cwd': str(linked)+'-other', 'status': 'working'}]
            with patch.object(orca, 'call', return_value={'worktrees': rows}), patch.object(orca, 'git', side_effect=git), patch('hook_agents._scan', return_value=records):
                items = orca.collect()
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0].dirty, 2)
            self.assertEqual(len(items[0].agents), 1)
            self.assertEqual(items[0].state, '작업')
            self.assertFalse(items[0].can_remove)
            self.assertEqual(items[0].selector, 'id:repo::'+str(linked))

    def test_error_envelope_even_with_zero_exit(self):
        with patch.object(orca.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, json.dumps({'ok': False, 'error': {'code': 'runtime_access_denied'}}))):
            with self.assertRaises(ValueError):
                orca.call('worktree', 'list')

    def test_truncation_is_not_empty_and_activation_uses_exact_selector(self):
        with patch.object(orca, 'call', return_value={'worktrees': [], 'truncated': True}):
            self.assertIsNone(orca.collect())
        with patch.object(orca, 'call', return_value={}) as call:
            self.assertTrue(orca.activate('id:repo::/tmp/a b'))
            call.assert_called_once_with('worktree', 'activate', '--worktree', 'id:repo::/tmp/a b')
