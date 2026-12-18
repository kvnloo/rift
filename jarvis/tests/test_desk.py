import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from test_window_move import actions, jarvisctl, tracker, make_hand


class DeskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for mod, key, value in [(actions, 'LOG', self.root/'actions.jsonl'),
                                (actions, 'STATE', self.root), (jarvisctl, 'STATE', self.root),
                                (jarvisctl, 'ARM', self.root/'armed'), (jarvisctl, 'KILL', self.root/'KILL')]:
            p = patch.object(mod, key, value)
            p.start()
            self.addCleanup(p.stop)
        actions.arm()

    @patch.object(actions, 'dispatch')
    def test_no_os_release_after_focus_loss(self, dispatch):
        c = tracker.Classifier()
        now = time.time()
        (self.root/'desk.lease').write_text('a'*32)
        for i in range(12):
            c.push([make_hand(.5, .5, 'pinch' if i < 8 else 'open')], now+i*.04)
            if i == 3:
                self.assertEqual(c.desk, 'a'*32)
                (self.root/'desk.lease').unlink()
        dispatch.assert_not_called()
        self.assertFalse(c.desk)
        for i in range(12):
            c.push([make_hand(.5, .5, 'pinch' if i < 7 else 'open')], now+1+i*.04)
        dispatch.assert_called_once()

    @patch.object(jarvisctl, 'rift', return_value=(0, '', 0))
    def test_command_gate(self, cli):
        import desk
        self.assertTrue(desk.action('move', 'left')['ok'])
        cli.assert_called_once_with('execute', 'layout', 'move-node', 'left')
        self.assertFalse(desk.action('move', 'close')['ok'])
        jarvisctl.KILL.touch()
        self.assertFalse(desk.action('move', 'left')['ok'])
        jarvisctl.KILL.unlink()
        actions.disarm()
        self.assertFalse(desk.action('move', 'left')['ok'])
        self.assertEqual(cli.call_count, 1)
        self.assertGreaterEqual(len(actions.LOG.read_text().splitlines()), 4)
    def test_single_frame_dropout_does_not_convert_desk_pinch_to_click(self):
        with patch.object(actions, 'dispatch') as dispatch:
            c = tracker.Classifier()
            lease = self.root/'desk.lease'
            lease.write_text('b'*32)
            now = time.time()
            for i in range(16):
                if i == 4:
                    lease.unlink()
                c.push([] if i == 4 else [make_hand(.5, .5, 'pinch' if i < 12 else 'open')], now+i*.04)
            dispatch.assert_not_called()

    def test_stage_checks_identity_before_switch_and_kill_before_focus(self):
        import desk
        w = dict(id=dict(pid=42, idx=1), is_focused=True)
        space = dict(id='dev', index=2, is_focused=True, windows=[w])
        def run(verb, *args, **kwargs):
            import json
            if verb == 'query':
                return 0, json.dumps([space] if args[0]=='workspaces' else [w]), 0
            jarvisctl.KILL.touch()
            return 0, '', 0
        with patch.object(jarvisctl, 'rift', side_effect=run) as cli:
            self.assertTrue(desk.action('save', 'dev')['ok'])
            space['windows'] = []
            self.assertFalse(desk.action('restore', 'dev')['ok'])
            space['windows'] = [w]
            self.assertFalse(desk.action('restore', 'dev')['ok'])
            self.assertEqual([c.args for c in cli.call_args_list if c.args[0]=='execute'],
                             [('execute', 'workspace', 'switch', '2')])
    def test_move_selected_window_requires_confirmed_focus(self):
        import desk, json
        win = dict(id=dict(pid=8, idx=2), is_focused=False)
        def run(verb, *args, **kwargs):
            return 0, json.dumps([win]), 0
        with patch.object(jarvisctl, 'rift', side_effect=run) as cli:
            self.assertFalse(desk.action('move-right', '8:2')['ok'])
            self.assertNotIn(('execute','layout','move-node','right'), [c.args for c in cli.call_args_list])
            win['is_focused'] = True
            self.assertTrue(desk.action('move-right', '8:2')['ok'])
            self.assertEqual(cli.call_args.args, ('execute','layout','move-node','right'))
