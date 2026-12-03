import copy
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import hook_agents
from hooks import agent_hook as hook

spec = importlib.util.spec_from_file_location('install_hooks', Path(__file__).resolve().parents[1] / 'scripts/install-hooks.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class HookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch.object(hook, 'DIR', self.temp.name))
        self.enterContext(patch.object(hook, '_ps', return_value='agent'))
        self.enterContext(patch.object(hook, '_project', return_value='demo'))

    def emit(self, agent, event, statuses, **extra):
        payload = dict(session_id='test', hook_event_name=event, cwd='/tmp/demo', **extra)
        with patch('sys.stdin', io.StringIO(json.dumps(payload))):
            hook.lifecycle(agent, statuses)
        files = list(Path(self.temp.name).glob('*.json'))
        return json.loads(files[0].read_text()) if files else None

    def test_codex_transitions_and_session_cleanup(self):
        for event, status in [('SessionStart', 'idle'), ('UserPromptSubmit', 'working'),
                              ('PermissionRequest', 'blocked'), ('PostToolUse', 'working'),
                              ('Stop', 'done'), ('Interrupt', 'idle')]:
            self.assertEqual(self.emit('codex', event, hook.CLAUDE_STATUS)['status'], status)
        self.assertIsNone(self.emit('codex', 'SessionEnd', hook.CLAUDE_STATUS))

    def test_gemini_transitions(self):
        for event, status in [('BeforeAgent', 'working'), ('BeforeTool', 'working'),
                              ('AfterTool', 'working'), ('AfterAgent', 'done')]:
            self.assertEqual(self.emit('gemini', event, hook.GEMINI_STATUS)['status'], status)
        d = self.emit('gemini', 'Notification', hook.GEMINI_STATUS, notification_type='ToolPermission')
        self.assertEqual(d['status'], 'blocked')
        self.assertIsNone(self.emit('gemini', 'SessionEnd', hook.GEMINI_STATUS))

    def test_antigravity_camel_case(self):
        d = dict(conversationId='agy-session', hookEventName='PreInvocation', cwd='/tmp/demo')
        with patch('sys.stdin', io.StringIO(json.dumps(d))):
            hook.lifecycle('antigravity', {**hook.CLAUDE_STATUS, 'PreInvocation': 'working'})
        record = json.loads((Path(self.temp.name) / 'antigravity-agy-session.json').read_text())
        self.assertEqual(record['status'], 'working')

    def test_skips_shell_owner(self):
        def ps(pid, field):
            return {(100, 'comm'): '/bin/sh', (100, 'ppid'): '200', (200, 'comm'): 'codex'}.get((pid, field), '')
        with patch.object(hook.os, 'getppid', return_value=100), patch.object(hook, '_ps', side_effect=ps):
            self.assertEqual(hook._base('codex', 'test', '/tmp')['pid'], 200)

    def test_legacy_notify_keeps_lifecycle_owner_and_forwards(self):
        self.emit('codex', 'Stop', hook.CLAUDE_STATUS)
        path = Path(self.temp.name) / 'codex-test.json'
        before = json.loads(path.read_text())
        payload = json.dumps({'type': 'agent-turn-complete', 'thread-id': 'test'})
        with patch.object(hook.os, 'getppid', return_value=99999), patch.object(hook.subprocess, 'Popen') as forward:
            hook.codex(['--', 'original-notifier', payload])
            self.assertEqual(forward.call_args.args[0], ['original-notifier', payload])
        after = json.loads(path.read_text())
        self.assertEqual(after['pid'], before['pid'])
        self.assertEqual(after['status'], 'done')

    def test_dashboard_separates_sessions_in_same_project(self):
        records = [dict(id='codex-1', agent='codex', project='demo', status='working'),
                   dict(id='gemini-2', agent='gemini', project='demo', status='blocked')]
        with patch.object(hook_agents, '_scan', return_value=records):
            state = hook_agents.state([None])
        self.assertEqual(len(state.workspaces), 2)
        self.assertEqual([w.display_name for w in state.workspaces], ['demo', 'demo'])
        self.assertEqual({w.name for w in state.workspaces}, {'local:codex-1', 'local:gemini-2'})
        self.assertTrue(all(len(w.members) == 1 for w in state.workspaces))
        with patch.object(hook_agents, 'focus_session', return_value=True) as focus:
            for w in state.workspaces:
                hook_agents.focus(w)
                focus.assert_called_with(w.members[0].term)
        self.assertEqual((state.working, state.attention), (1, 1))

    def test_same_agent_sessions_keep_identity_and_independent_ack(self):
        from remote_herdr import apply_ack
        from pages import page_studio
        records = [dict(id='antigravity-' + sid, session=sid, agent='antigravity',
                        project='demo', status='done') for sid in ('first', 'second')]
        with patch.object(hook_agents, '_scan', return_value=records):
            state = hook_agents.state([None])
        acknowledged = apply_ack(state, {(state.workspaces[0].members[0].term, 'done')})
        self.assertEqual([w.done for w in acknowledged.workspaces], [0, 1])
        tiles = page_studio(acknowledged, False, acknowledged.workspaces)
        self.assertEqual((tiles[0].header, tiles[1].header), ('demo', 'demo'))
        self.assertEqual((tiles[0].sub, tiles[1].sub), ('AGY · first', 'AGY · second'))

    def test_scan_permission_error_does_not_delete_session(self):
        path = Path(self.temp.name) / 'alive.json'
        path.write_text(json.dumps(dict(id='codex-1', pid=1234, updated=__import__('time').time())))
        scan = hook_agents.SCAN.replace(hook_agents.AGENTS_DIR, self.temp.name)
        with patch('os.kill', side_effect=PermissionError), patch('sys.stdout', io.StringIO()):
            exec(scan, {})
        self.assertTrue(path.exists())
        with patch('os.kill', side_effect=ProcessLookupError), patch('sys.stdout', io.StringIO()):
            exec(scan, {})
        self.assertFalse(path.exists())


class InstallerTests(unittest.TestCase):
    def test_preserves_other_handlers_and_is_idempotent(self):
        other = {'type': 'command', 'command': 'existing-orca-hook'}
        old = {'hooks': {'Stop': [{'matcher': '*', 'hooks': [other, {'command': installer.command('codex-hook')}]}]},
               'other-setting': True}
        once = installer.merge_hooks(copy.deepcopy(old), 'codex-hook', installer.CODEX_EVENTS, True)
        twice = installer.merge_hooks(copy.deepcopy(once), 'codex-hook', installer.CODEX_EVENTS, True)
        self.assertEqual(once, twice)
        removed = installer.merge_hooks(copy.deepcopy(once), 'codex-hook', installer.CODEX_EVENTS, False)
        self.assertEqual(removed, {'hooks': {'Stop': [{'matcher': '*', 'hooks': [other]}]}, 'other-setting': True})

    def test_antigravity_preserves_orca(self):
        before = {'orca-status': {'Stop': [{'command': 'orca-hook'}]}}
        installed = installer.merge_antigravity(copy.deepcopy(before), True)
        self.assertEqual(installed['orca-status'], before['orca-status'])
        self.assertEqual(installer.merge_antigravity(installed, False), before)


if __name__ == '__main__':
    unittest.main()
