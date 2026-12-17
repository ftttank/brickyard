"""R242: `ab post` reminds the poster to hang tasks that need a user's answer on the question with --after."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard.cli import ask_dep_hint  # noqa: E402
from brickyard.daemon import briefs  # noqa: E402


ITEMS = {
    'R199': {'to': 'user', 'from': 'cse', 'state': 'open'},
    'R150': {'to': 'cse', 'from': 'user', 'state': 'claimed'},
    'R170': {'to': 'user', 'from': 'cse', 'state': 'done'},
    'R171': {'to': 'user', 'from': 'other', 'state': 'open'},
}


def test_question_to_user_reminds_after():
    h = ask_dep_hint(ITEMS, 'R200', 'user', 'cse', 'which LLM?', '', [])
    assert '--after R200' in h


def test_question_card_of_a_plan_card_is_told_to_cancel_and_ask_in_the_result():
    # R12670-3 (R12704): a Plan card asks in its result; a question card it opened anyway gets no wait/authorize lines
    items = dict(ITEMS, R201={'to': 'user', 'from': 'cse', 'state': 'open', 'kind': 'request', 'discuss': True})
    h = ask_dep_hint(items, 'R201', 'user', 'cse', 'which?', '', [])
    assert 'ab cancel R201' in h and "result's `explain`" in h
    assert '--after R201' not in h and 'Allow changes' not in h
    plain = ask_dep_hint(ITEMS, 'R200', 'user', 'cse', 'which?', '', [])
    assert 'ab cancel' not in plain and 'Allow changes' in plain


def test_unauthorized_asker_is_told_to_propose_a_change_as_a_checklist():   # R17955
    def hint(modify, marked=False):
        items = dict(ITEMS, R150={'to': 'cse', 'from': 'user', 'state': 'claimed', 'instance': 'c1', 'modify': modify},
                     R202={'to': 'user', 'from': 'cse', 'state': 'open', 'kind': 'request', 'poster': 'c1',
                           'needs_changes': marked or None})
        return ask_dep_hint(items, 'R202', 'user', 'cse', 'which?', '', [])
    assert 'proposed in the result' in hint(False)
    assert 'proposed in the result' not in hint(False, marked=True)   # already marked
    assert 'proposed in the result' not in hint(True)                 # the asker may change code already
    for modify in (False, True):    # R18102: an answer without the tick: the change goes in the checklist, not in a new question
        assert 'in your result\'s `checklist`, not in another question' in hint(modify)


def test_task_naming_open_question_without_after_is_flagged():
    h = ask_dep_hint(ITEMS, 'R198', 'cse', 'cse', 'run Jev + LLM', 'needs the answer to R199', [])
    assert 'R199' in h and '--after R199' in h


def test_no_hint_when_after_given_or_question_closed_or_not_ours():
    assert ask_dep_hint(ITEMS, 'R198', 'cse', 'cse', 'run', 'needs R199', ['R199']) == ''
    assert ask_dep_hint(ITEMS, 'R198', 'cse', 'cse', 'run', 'see R170 and R150', []) == ''
    assert ask_dep_hint(ITEMS, 'R198', 'cse', 'cse', 'run', 'see R171', []) == ''


def test_question_to_user_refs_the_item_its_poster_holds(tmp_path):
    # R1130: without refs the console hung R826 on every task id its body cited as evidence
    from brickyard.board import Board
    from brickyard.cli import main
    root = str(tmp_path / '_board')
    b = Board(root)
    b.ensure()
    tid = b.post('request', 'cse', 'user', 'reflect', '', instance='ui')['id']
    b.claim(tid, 'cse', 'i1')
    base = ['--board', root, '--as', 'cse', '--instance', 'i1', 'post', '--to', 'user', '--title', 'which?']
    assert main(base + ['--body', 'evidence: R1, R2']) == 0     # R5556: an instance's first question is not held
    base2 = base[:-1] + ['a different question']   # R6513: the same title for the same card is held once
    assert main(base2 + ['--ref', 'R1']) == 0
    assert main(['--board', root, '--as', 'cse', '--instance', 'i1', 'post', '--to', 'user', '--kind', 'notice',
                 '--title', 'fyi']) == 0
    qs = sorted((i for i in b.fold().values() if i['to'] == 'user'), key=lambda i: i['seq'])
    assert [q['refs'] for q in qs] == [[tid], ['R1'], []]


def test_post_to_another_family_is_refused_and_unknown_workload_warned(tmp_path, capsys):
    # R1218: yhmud posted `--to brickyard` on its own board; the item was never claimed and nobody was told
    from brickyard.board import Board
    from brickyard.cli import main
    fam = tmp_path / 'yhmud'
    fam.mkdir()
    (fam / 'task_plan.md').write_text(
        '# p\n\n## Workloads\n| Workload | Kind | Executor | Desired | Max | Owns | Notes |\n|---|---|---|---|---|---|---|\n'
        '| yhmud | long | ai | running | 1 | | |\n', encoding='utf-8')
    (tmp_path / 'brickyard' / '_board').mkdir(parents=True)
    root = str(fam / '_board')
    b = Board(root)
    b.ensure()
    base = ['--board', root, '--as', 'yhmud', 'post', '--title', 't']
    assert main(base + ['--to', 'brickyard']) != 0
    err = capsys.readouterr().err
    assert 'another plan family' in err and os.path.join(str(tmp_path), 'brickyard', '_board') in err
    assert not [i for i in b.fold().values() if i['to'] == 'brickyard']
    assert main(base + ['--to', 'nobody']) == 0
    assert 'not a workload' in capsys.readouterr().err
    assert main(base + ['--to', 'yhmud']) == 0 and main(base + ['--to', 'user']) == 0
    assert 'not a workload' not in capsys.readouterr().err


def test_rule_reaches_every_instance():
    # R574: the rule is printed by `ab post --to user` and `ab rules ask`; R1853: so the brief no longer names it
    from brickyard import actionrules
    assert actionrules.pointer() in briefs.headless_must()
    assert actionrules.pointer() in briefs.peer_brief({}, {'ab': 'ab', 'handoff': 'hb'}, [], 'fam', 'w', '/b', None)
    assert '`ask` (' not in actionrules.pointer()
    assert 'post every task that needs this answer with `--after {new-id}`' in actionrules.text('ask')
    # R2187: the reminder for a task that names an open question is a line of the same file
    h = ask_dep_hint(ITEMS, 'R198', 'cse', 'cse', 'run', 'needs R199 and R199, R201', [])
    line, = [ln for ln in actionrules.RULES['ask']['body'].split('\n') if ln.startswith('{if unanswered}')]
    assert h == line[len('{if unanswered}'):-len('{end}')].replace('{new-id}', 'R198').replace(
        '{questions}', 'R199').replace('{after-ids}', 'R199')
