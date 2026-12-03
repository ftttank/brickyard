"""Router fallback: unmatched console tasks go to the family's top workload (user decision, option A)."""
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


class FallbackTests(unittest.TestCase):
    def test_unprefixed_goes_to_top_workload(self):
        r = router.route('随便问一句', SPEC, (), fallback='fam')
        self.assertEqual((r['how'], r['workload']), ('fallback', 'fam'))
        # R2837: an Owns path in the text no longer pulls it to that workload
        self.assertEqual(router.route('改一下 脚本/mirror.py', SPEC, (), fallback='fam')['workload'], 'fam')

    def test_prefix_wins(self):
        self.assertEqual(router.route('@scripts hi', SPEC, (), fallback='fam')['how'], 'prefix')

    def test_no_fallback_when_top_is_not_a_target(self):
        r = router.route('随便问一句', SPEC, (), fallback='not-in-spec')
        self.assertEqual(r['how'], 'unrouted')

    def test_single_workload_gets_everything(self):
        one = parse_spec('## Workloads\n| Workload | Kind | Executor | Desired | Max |\n|---|---|---|---|---|\n'
                         '| solo | long | ai | running | 1 |\n')
        r = router.route('随便问一句', one, ())
        self.assertEqual((r['how'], r['workload']), ('fallback', 'solo'))

    def test_unknown_prefix_is_not_silently_rerouted(self):
        r = router.route('@nobody hi', SPEC, (), fallback='fam')
        self.assertEqual(r['how'], 'unrouted')


if __name__ == '__main__':
    unittest.main()
