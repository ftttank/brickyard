"""brickyard.ui.router (was test_router_fallback.py + test_router_triage.py).

Fallback: unmatched console tasks go to the family's top workload (user decision, option A).

R2007: the router no longer marks a task type=triage (R370's text rule: several questions / numbered parts /
long text -> "only split, do not implement"). It was rarely followed (R1991); the worker who claims a task
splits it (brief split step, `ab post`'s split hint)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard.control.spec import parse_spec  # noqa: E402
from brickyard.ui import router  # noqa: E402

SPEC = parse_spec("""## Workloads
| Workload | Kind | Executor | Desired | Max | Owns | Notes |
|---|---|---|---|---|---|---|
| fam | long | ai | running | 1 | | top plan |
| scripts | long | ai | running | 1 | 脚本/ | shared scripts |
| boss | long | human | running | 1 | | the user |
""")


def route(text):
    return router.route(text, SPEC, (), fallback='fam')


class FallbackTests(unittest.TestCase):
    def test_unprefixed_goes_to_top_workload(self):
        r = route('随便问一句')
        self.assertEqual((r['how'], r['workload']), ('fallback', 'fam'))
        # R2837: an Owns path in the text no longer pulls it to that workload
        self.assertEqual(route('改一下 脚本/mirror.py')['workload'], 'fam')

    def test_prefix_wins(self):
        self.assertEqual(route('@scripts hi')['how'], 'prefix')

    def test_no_fallback_when_top_is_not_a_target(self):
        r = router.route('随便问一句', SPEC, (), fallback='not-in-spec')
        self.assertEqual(r['how'], 'unrouted')

    def test_single_workload_gets_everything(self):
        one = parse_spec('## Workloads\n| Workload | Kind | Executor | Desired | Max |\n|---|---|---|---|---|\n'
                         '| solo | long | ai | running | 1 |\n')
        r = router.route('随便问一句', one, ())
        self.assertEqual((r['how'], r['workload']), ('fallback', 'solo'))

    def test_unknown_prefix_is_not_silently_rerouted(self):
        r = route('@nobody hi')
        self.assertEqual(r['how'], 'unrouted')


class NoTriageTests(unittest.TestCase):
    def test_questions_parts_and_long_text_keep_no_type(self):
        for t in ('为什么我要自己选择session？不是自动分配吗？', '要改两处：\n1. 路由\n2. brief', 'x' * 2000):
            r = route(t)
            self.assertIsNone(r['type'], t[:20])
            self.assertNotIn('triage', r)
        self.assertFalse(hasattr(router, 'triage'))

    def test_explicit_type_and_prefix_still_route(self):
        self.assertEqual(route('#fix 这个为什么？那个为什么？')['type'], 'fix')
        r = route('@scripts 这个为什么？那个为什么？')
        self.assertEqual((r['workload'], r['how'], r['type']), ('scripts', 'prefix', None))


if __name__ == '__main__':
    unittest.main()
