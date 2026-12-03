"""R478: worker accounts (brickyard.accounts), the Claude adapter's use of them, and the per-account plan
readings in the registry. No agent process is started; the accounts file is a temp file ($AB_ACCOUNTS)."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, 'src'))
sys.path.insert(0, os.path.join(REPO, 'adapters', 'claude_code'))

from brickyard import accounts, adapters  # noqa: E402
from brickyard.daemon.registry import plan_limit_current, plan_usage_of  # noqa: E402


class AccountsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'cfg', 'accounts.json')
        self.old = os.environ.get('AB_ACCOUNTS')
        os.environ['AB_ACCOUNTS'] = self.path

    def tearDown(self):
        if self.old is None:
            os.environ.pop('AB_ACCOUNTS', None)
        else:
            os.environ['AB_ACCOUNTS'] = self.old
        self.tmp.cleanup()


class AccountsFileTests(AccountsBase):
    def test_empty_until_an_account_is_added(self):
        self.assertEqual(accounts.load(), {'current': None, 'accounts': {}})
        self.assertIsNone(accounts.current())
        self.assertFalse(os.path.exists(self.path))          # reading never creates the file

    def test_add_use_remove(self):
        accounts.add('second', ' tok-2 ')
        self.assertEqual(accounts.names(), ['second'])
        self.assertIsNone(accounts.current())                 # add alone does not switch
        self.assertEqual(accounts.use('second'), 'second')
        self.assertEqual((accounts.current(), accounts.token('second')), ('second', 'tok-2'))
        self.assertIsNone(accounts.use('default'))            # back to the CLI's own login
        self.assertIsNone(accounts.current())
        accounts.use('second')
        accounts.remove('second')
        self.assertEqual((accounts.current(), accounts.names()), (None, []))
        self.assertEqual(json.load(open(self.path, encoding='utf-8')), {'current': None, 'accounts': {}})

    def test_bad_input_is_refused(self):
        for name, tok in (('', 't'), ('default', 't'), ('a b', 't'), ('ok', ''), ('ok', 'two words')):
            with self.assertRaises(accounts.AccountError):
                accounts.add(name, tok)
        with self.assertRaises(accounts.AccountError):
            accounts.use('nobody')
        with self.assertRaises(accounts.AccountError):
            accounts.remove('nobody')

    def test_off_means_no_accounts(self):
        os.environ['AB_ACCOUNTS'] = 'off'
        self.assertIsNone(accounts.path())
        self.assertIsNone(accounts.current())
        with self.assertRaises(accounts.AccountError):
            accounts.add('x', 't')

    def test_current_naming_a_missing_account_is_the_default(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, 'w', encoding='utf-8') as fh:
            json.dump({'current': 'gone', 'accounts': {'a': {'token': 't'}}}, fh)
        self.assertIsNone(accounts.current())


class AdapterTests(AccountsBase):
    def rt(self, **kw):
        import runtime_claude
        return runtime_claude.ClaudeCode(dry_run=True, exe='claude', **kw)

    def test_manifest_declares_accounts(self):
        self.assertTrue(adapters.supports_accounts('adapters/claude_code/runtime_claude.py:ClaudeCode'))
        self.assertFalse(adapters.supports_accounts('fake'))
        self.assertIsNone(adapters.current_account('fake'))

    def test_selected_account_token_goes_to_the_worker(self):
        old = os.environ.pop('CLAUDE_CODE_OAUTH_TOKEN', None)
        try:
            for mode in ('per_turn', 'resident'):
                rt = self.rt(mode=mode)
                cli = getattr(rt, 'cli', rt)
                accounts.use(None) if accounts.names() else None
                self.assertIsNone(rt.account())
                self.assertNotIn('CLAUDE_CODE_OAUTH_TOKEN', cli.child_env({}))     # the CLI's own login
                accounts.use(accounts.add('second', 'tok-2'))                      # switched: no new runtime
                self.assertEqual(rt.account(), 'second')
                self.assertEqual(cli.child_env({})['CLAUDE_CODE_OAUTH_TOKEN'], 'tok-2')
                self.assertEqual(adapters.current_account('adapters/claude_code/runtime_claude.py:ClaudeCode'),
                                 'second')
                self.assertNotIn('tok-2', cli.render(['claude'], self.tmp.name, None, cli.child_env({})))
        finally:
            if old is not None:
                os.environ['CLAUDE_CODE_OAUTH_TOKEN'] = old

    def test_instance_keeps_its_own_account_after_a_switch(self):   # R1336: AB_ACCOUNT from the daemon
        old = os.environ.pop('CLAUDE_CODE_OAUTH_TOKEN', None)
        try:
            cli = self.rt(mode='per_turn')
            accounts.add('first', 'tok-1')
            accounts.use(accounts.add('second', 'tok-2'))
            self.assertEqual(cli.account_names(), ['first', 'second'])
            self.assertEqual(cli.child_env({'AB_ACCOUNT': 'first'})['CLAUDE_CODE_OAUTH_TOKEN'], 'tok-1')
            self.assertNotIn('CLAUDE_CODE_OAUTH_TOKEN', cli.child_env({'AB_ACCOUNT': 'default'}))
            self.assertEqual(cli.child_env({'AB_ACCOUNT': 'removed'})['CLAUDE_CODE_OAUTH_TOKEN'], 'tok-2')
            self.assertEqual(cli.child_env({})['CLAUDE_CODE_OAUTH_TOKEN'], 'tok-2')
        finally:
            if old is not None:
                os.environ['CLAUDE_CODE_OAUTH_TOKEN'] = old

    def test_refused_model_is_flagged_in_telemetry(self):   # R1336: the text of CLI 2.1.330
        import runtime_claude
        msg = ("There's an issue with the selected model (m-x). It may not exist or you may not have access "
               'to it. Run --model to pick a different model.')
        tele = runtime_claude.telemetry_from_events([{'type': 'result', 'is_error': True, 'result': msg}])
        self.assertTrue(tele.get('model_unavailable'))
        tele = runtime_claude.telemetry_from_events([{'type': 'result', 'is_error': True, 'result': 'boom'}])
        self.assertFalse(tele.get('model_unavailable'))

    def test_result_saved_before_the_flag_is_flagged_when_read(self):   # R1358: an older supervisor's result
        import json
        import tempfile
        import runtime_claude
        msg = "There's an issue with the selected model (m-x). It may not exist or you may not have access to it."
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'turn-2.result.json'), 'w', encoding='utf-8') as fh:
                json.dump({'ended': True, 'ok': False, 'error': 'success: ' + msg, 'result': msg}, fh)
            with open(os.path.join(d, 'turn-1.result.json'), 'w', encoding='utf-8') as fh:
                json.dump({'ended': True, 'ok': False, 'error': 'boom', 'result': 'boom'}, fh)
            rt = runtime_claude.ClaudeResidentRuntime(log_dir=d)
            self.assertTrue(rt.telemetry({'dir': d, 'turn': 2}).get('model_unavailable'))
            self.assertFalse(rt.telemetry({'dir': d, 'turn': 1}).get('model_unavailable'))


class RegistryTests(unittest.TestCase):
    def test_plan_limit_belongs_to_its_account(self):
        hold = {'since': 1, 'until': 100, 'account': 'a'}
        self.assertIs(plan_limit_current(hold, 50), hold)                 # no filter: as before
        self.assertIs(plan_limit_current(hold, 50, 'a'), hold)
        self.assertIsNone(plan_limit_current(hold, 50, 'b'))
        self.assertIsNone(plan_limit_current(hold, 50, None))
        self.assertIsNone(plan_limit_current(hold, 100, 'a'))             # reset
        old = {'since': 1, 'until': 100}                                   # stored before R478: the CLI's login
        self.assertIs(plan_limit_current(old, 50, None), old)
        self.assertIsNone(plan_limit_current(old, 50, 'a'))

    def test_plan_usage_of_picks_the_accounts_reading(self):
        a, b = {'pct': 90.0, 't': 5, 'account': 'a'}, {'pct': 10.0, 't': 9, 'account': 'b'}
        data = {'plan_usage': b, 'plan_usage_by': {'a': a, 'b': b}}
        self.assertIs(plan_usage_of(data, 'a'), a)
        self.assertIs(plan_usage_of(data, 'b'), b)
        self.assertIsNone(plan_usage_of(data, None))
        old = {'plan_usage': {'pct': 42.0, 't': 5}}                        # stored before R478
        self.assertEqual(plan_usage_of(old, None)['pct'], 42.0)
        self.assertIsNone(plan_usage_of(old, 'a'))


if __name__ == '__main__':
    unittest.main()
