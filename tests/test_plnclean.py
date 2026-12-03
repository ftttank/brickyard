"""R1169: an ending instance's pln registry/pointer files are removed (only its own, only naming its plan).
Temp dirs stand in for ~ and the project; no real home file is touched."""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.daemon import plnclean  # noqa: E402
from test_daemon import Base  # noqa: E402

A = '11111111-aaaa-4bbb-8ccc-000000000001'
A_OLD = '11111111-aaaa-4bbb-8ccc-000000000000'   # an earlier id of the same conversation (after a resume)
OTHER = '22222222-aaaa-4bbb-8ccc-000000000002'


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(text)


class ClearTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, 'home')
        self.proj = os.path.join(self.tmp.name, 'proj')
        self.plan = os.path.join(self.proj, '.planning', 'fam')
        os.makedirs(self.plan)
        self.reg = os.path.join(self.home, 'pln_registry')   # home = the runtime's plan_pointer_home()
        self.ptr = os.path.join(self.proj, '.planning', '_pointers')
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def chain(self, sid, home):
        self.calls.append(sid)
        return [sid, A_OLD] if sid == A else [sid]

    def arm(self, sid, plan=None, name=None):
        put(os.path.join(self.reg, sid), (plan or self.plan).replace('\\', '/'))   # as `pwd -W` writes it
        put(os.path.join(self.ptr, sid), name or 'fam')

    def test_removes_own_files_under_every_chain_id(self):
        self.arm(A)
        self.arm(A_OLD)
        self.arm(OTHER)
        gone = plnclean.clear({'id': A, 'handle': {}}, self.plan, self.home, self.chain)
        self.assertEqual(len(gone), 4)
        for sid in (A, A_OLD):
            self.assertFalse(os.path.exists(os.path.join(self.reg, sid)))
            self.assertFalse(os.path.exists(os.path.join(self.ptr, sid)))
        self.assertTrue(os.path.exists(os.path.join(self.reg, OTHER)))      # another session's: kept
        self.assertTrue(os.path.exists(os.path.join(self.ptr, OTHER)))

    def test_keeps_files_naming_another_plan(self):
        self.arm(A, plan=os.path.join(self.proj, '.planning', 'elsewhere'), name='elsewhere')
        self.assertEqual(plnclean.clear({'id': A}, self.plan, self.home, self.chain), [])
        self.assertTrue(os.path.exists(os.path.join(self.reg, A)))
        self.assertTrue(os.path.exists(os.path.join(self.ptr, A)))

    def test_nothing_armed_is_a_quiet_noop_without_chain_lookup(self):
        self.assertEqual(plnclean.clear({'id': A}, self.plan, self.home, self.chain), [])
        self.assertEqual(self.calls, [])
        self.assertEqual(plnclean.clear({'id': A}, None, self.home, self.chain), [])

    def test_runtime_without_pointer_home_clears_nothing(self):
        self.arm(A)
        self.assertEqual(plnclean.clear({'id': A}, self.plan, None, self.chain), [])
        self.assertTrue(os.path.exists(os.path.join(self.reg, A)))

    def test_reported_session_id_counts_and_bad_ids_are_ignored(self):
        self.arm(OTHER)
        rec = {'id': 'not a/valid id', 'handle': {'session': OTHER}}
        self.assertEqual(len(plnclean.clear(rec, self.plan, self.home, self.chain)), 2)

    def test_chain_falls_back_to_the_id_without_the_script(self):
        self.assertEqual(plnclean.chain(A, self.home), [A])


class DaemonFinishTests(Base):
    rows = ('| scripts | long | ai | running | 1 | | |', '| oneoff | long | ai | running | 2 | | |')

    def test_ended_instance_pointer_files_are_removed(self):
        plan = os.path.join(self.root, '.planning', 'fam--oneoff')
        os.makedirs(plan)
        home = os.path.join(self.tmp.name, 'home')
        real = plnclean.clear
        self.write_policy()   # an instance whose turn ends with no claim held stops (one task per instance)
        task = self.board.post('request', 'oneoff', 'user', 'compare runs', 'compare A and B')['id']
        with mock.patch.object(plnclean, 'clear',
                               lambda rec, pd, h, c: real(rec, pd, home, lambda s, _h: [s])):
            self.tick()
            inst = [c for c in self.rt.started() if c['workload'] == 'oneoff'][0]['instance']
            reg = os.path.join(home, 'pln_registry', inst)
            ptr = os.path.join(self.root, '.planning', '_pointers', inst)
            put(reg, plan)
            put(ptr, 'fam--oneoff')
            keep = os.path.join(self.root, '.planning', '_pointers', OTHER)
            put(keep, 'fam--oneoff')
            self.board.done(task, inst, result='compared')   # R7216: it started holding the task; done, it holds none
            self.rt.finish(inst, cost_usd=0.1)
            acts = self.tick()
        self.assertEqual(self.reg().data['instances'][inst]['state'], 'stopped')
        self.assertFalse(os.path.exists(reg))
        self.assertFalse(os.path.exists(ptr))
        self.assertTrue(os.path.exists(keep))
        self.assertIn('pln_clear', self.kinds(acts))


if __name__ == '__main__':
    unittest.main()
