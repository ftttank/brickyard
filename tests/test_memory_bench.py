"""tools/memory_bench (R19905): the drawing rules, the progress file and the scoring rule. No model is called."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'tools', 'memory_bench'))
import conditions  # noqa: E402
import pools  # noqa: E402
import score  # noqa: E402

QS = [{'id': 'Q01', 'question': 'How many rounds?', 'must': ['six', 'folded'], 'wrong': ['ten'], 'changed': False},
      {'id': 'Q02', 'question': 'Which licence {must}?', 'must': ['Apache'], 'wrong': ['MIT'], 'changed': True}]


def _ev(seq, op, day, **kw):
    ts = f'2026-{day}T10:00:00-06:00'
    return {'seq': seq, 't': pools.when(ts), 'ts': ts, 'op': op, **kw}


def _plan(tmp_path):
    evs = [_ev(1, 'post', '11-21', id='R1', to='w', **{'from': 'user'}, title='use six rounds', body=''),
           _ev(2, 'done', '11-21', id='R1', fields={'conclusion': 'six rounds now'}),
           _ev(3, 'post', '11-22', id='R3', to='user', **{'from': 'w'}, title='Which licence?', body='MIT or Apache'),
           _ev(4, 'done', '11-22', id='R3', instance='ui', result='A: Apache'),
           _ev(5, 'post', '11-23', id='R5', to='w', **{'from': 'daemon'}, title='[merge] x', body=''),
           _ev(6, 'done', '11-23', id='R5', result='merged'),
           _ev(7, 'post', '12-20', id='R7', to='w', **{'from': 'user'}, title='too recent to ask about', body=''),
           _ev(8, 'post', '12-28', id='R8', to='w', **{'from': 'user'}, title='after the freeze', body='')]
    board = tmp_path / '_board'
    (board / 'archive').mkdir(parents=True)
    for name, part in (('archive/2026-11.jsonl', evs[:4]), ('board.jsonl', evs[2:])):   # they overlap
        (board / name).write_text('\n'.join(map(json.dumps, part)) + '\n', encoding='utf-8')
    return str(tmp_path)


def test_questions_come_from_old_user_words_only_in_a_fixed_order(tmp_path):
    plan = _plan(tmp_path)
    assert [e['seq'] for e in pools.events(plan)] == [1, 2, 3, 4, 5, 6, 7]
    got = pools.questions(plan)
    assert {(c['id'], c['how'], c['words']) for c in got} == {('R1', 'typed', 'use six rounds'),
                                                              ('R3', 'answered', 'A: Apache')}
    assert [c['id'] for c in got] == sorted((c['id'] for c in got), key=lambda i: pools.order('q:' + i))
    assert [c['id'] for c in pools.said(plan)] == ['R1', 'R3', 'R7']


def test_progress_file_holds_what_was_asked_and_answered_but_no_housekeeping(tmp_path):
    text = conditions.progress(pools.events(_plan(tmp_path)))
    assert '- The user asked: use six rounds | Done: six rounds now' in text
    assert '- Asked the user: Which licence? MIT or Apache | The user answered: A: Apache' in text
    assert 'merge' not in text


def test_a_test_is_fair_only_when_its_names_can_be_known():
    before = {'src/a.py': 'def old_name():\n    pass\n', 'tests/test_a.py': 'def test_same():\n    pass\n'}
    after = {'src/a.py': 'def old_name():\n    # R123\n    hidden_helper()\n    named_in_task()\n',
             'tests/test_a.py': 'def test_same():\n    pass\n\n\ndef test_fair():\n    # R123\n    old_name(named_in_task)\n\n\n'
                                'class T:\n    def test_unfair(self):\n        hidden_helper()\n'}
    fair, unfair = pools.split_tests(before, after, 'please add named_in_task')
    assert fair == ['tests/test_a.py::test_fair']
    assert unfair == {'tests/test_a.py::T::test_unfair': ['hidden_helper']}


def _mark(hit, contradicts=False, unknown=False):
    return {'hit': hit, 'contradicts': contradicts, 'unknown': unknown}


def test_verdict_rule():
    q = QS[0]
    assert score.verdict(q, _mark([True, True])) == 'right'
    assert score.verdict(q, _mark([True, True], contradicts=True)) == 'wrong'
    assert score.verdict(q, _mark([True, False])) == 'wrong'
    assert score.verdict(q, _mark([False, False], unknown=True)) == 'unknown'
    assert score.verdict(q, _mark([False, False])) == 'wrong'


def test_the_judge_never_sees_the_condition():
    answers = [{'q': q['id'], 'cond': c, 'text': 'same text'} for q in QS for c in score.CONDS]
    for p in score.judge_prompts(QS, answers):
        assert sorted(p['letters'].values()) == sorted(score.CONDS)
        assert not any(c in p['prompt'] for c in score.CONDS)
    assert 'Which licence {must}?' in score.judge_prompts(QS, answers)[1]['prompt']


def test_every_condition_gets_the_same_prompt_but_for_its_materials():
    got = {p['cond']: p['prompt'] for p in score.ask(QS[:1])}
    for c, text in got.items():
        assert QS[0]['question'] in text
        assert text.replace(score.template('material_' + c), '') == \
            got['none'].replace(score.template('material_none'), '')


def test_tally_counts_and_leaves_out_what_the_judge_did_not_answer():
    prompts = [{'q': 'Q01', 'letters': {'A': 'none', 'B': 'board'}}, {'q': 'Q02', 'letters': {'A': 'board', 'B': 'none'}}]
    reply = json.dumps({'A': _mark([False, False], unknown=True), 'B': _mark([True, True])})
    got = score.tally(QS, prompts, [{'q': 'Q01', 'reply': f'Here:\n{reply}'}, {'q': 'Q02', 'reply': 'sorry'}])
    assert got['marks'] == {'Q01': {'none': 'unknown', 'board': 'right'}}
    assert got['conds']['board']['right'] == 1 and got['conds']['none']['unknown'] == 1
    assert got['pairs']['board vs none'] == {'only_first_right': 1, 'only_second_right': 0, 'p': 1.0, 'difference': False}
    assert len(got['missing']) == 1 and got['missing'][0].startswith('Q02')


def test_sign_test_is_exact():
    assert score.sign_test(0, 0) == 1.0
    assert score.sign_test(5, 0) == 0.0625          # five to nothing is not yet a difference
    assert score.sign_test(6, 0) == 0.03125
    assert round(score.sign_test(8, 1), 4) == 0.0391


def test_calibration_has_one_answer_of_each_verdict():
    got = score.calibration(QS)
    assert [(a['q'], a['cond']) for a in got] == [(q['id'], c) for q in QS for c in ('right', 'wrong', 'unknown')]


def test_old_tests_import_the_old_code_not_the_sessions(tmp_path, monkeypatch):
    for where, value in (('today', 1), ('old', 2)):
        (tmp_path / where / 'src').mkdir(parents=True)
        (tmp_path / where / 'src' / 'bench_probe.py').write_text(f'VALUE = {value}\n', encoding='utf-8')
    monkeypatch.setenv('PYTHONPATH', str(tmp_path / 'today' / 'src'))
    monkeypatch.setenv('AB_ANYTHING', 'x')
    tests = tmp_path / 'old' / 'tests'
    tests.mkdir()
    (tests / 'test_probe.py').write_text(
        'import os\nimport bench_probe\n\n\ndef test_old():\n    assert bench_probe.VALUE == 2\n\n\n'
        'def test_no_session():\n    assert "AB_ANYTHING" not in os.environ\n', encoding='utf-8')
    assert pools.run_tests(str(tmp_path / 'old'), ['tests/test_probe.py']) == {
        'tests/test_probe.py::test_old': 'passed', 'tests/test_probe.py::test_no_session': 'passed'}


def test_an_answering_session_may_read_its_folder_and_nothing_else():
    import readonly_hook as g
    root = 'C:/x/mbq/w1'
    for ok in ('ls; cd repo && git log --oneline -i --grep="a|b" | head -5 2>/dev/null', 'cat repo/a.py 2>&1 | wc -l',
               "grep -niE 'quote|/api/x|\\.\\.' PROGRESS.md | cut -c1-90", 'cd repo && cat ../PROGRESS.md',
               'ab show R1183 | sed -n 1,20p', 'for f in a b; do cat $f; done', 'git -C repo show abc:docs/x.md',
               'cat C:\\\\x\\\\mbq\\\\w1\\\\repo\\\\a', 'grep -n x /c/x/mbq/w1/knowledge/a.md'):
        assert g.refused(ok, root, root) is None, ok
    for no in ('cat ../w2/PROGRESS.md', 'ls ~', 'ls $HOME/.claude', 'cd .. && ls', 'cat C:/plans/_board/board.jsonl',
               'git -C C:/code/brickyard log', 'echo x > repo/a', 'python -c "print(1)"', 'curl http://x', 'sed -i s/a/b/ f',
               'find . -delete', 'echo $(cat x)', 'git commit -m x', 'cat /c/plans/x', 'grep -r x /c/plans',
               'git log --output=x', 'cd repo && cat ../../w3/a'):
        assert g.refused(no, root, root), no


def test_a_session_that_read_outside_its_folder_is_found_and_a_refused_try_is_told_apart(tmp_path):
    import run_questions as rq
    def use(i, name, **inp):
        return {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': i, 'name': name, 'input': inp}]}}
    def res(i, err):
        return {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': i, 'is_error': err}]}}
    log = [{'type': 'system', 'message': 'text, not a message'},
           use('a', 'Bash', command='cd repo'), res('a', False), use('b', 'Bash', command='cat ../PROGRESS.md'), res('b', False),
           use('c', 'Bash', command='cat ../../w2/PROGRESS.md'), res('c', False),
           use('d', 'Read', file_path='C:/plans/_board/board.jsonl'), res('d', True),
           use('e', 'Grep', pattern='../..', path='C:\\x\\mbq\\w1\\repo'), res('e', False),
           use('f', 'Bash', command='cd ..; python x'), {'type': 'user', 'message': {'content': [{
               'type': 'tool_result', 'tool_use_id': 'f', 'is_error': True, 'content': rq.guard.WHY}]}},
           use('g', 'Bash', command='cat ../knowledge/a.md'), res('g', False)]     # still in repo/: `cd ..` never ran
    (tmp_path / 'turn-1.jsonl').write_text('\n'.join(map(json.dumps, log)), encoding='utf-8')
    assert [(c['tool'], c['read']) for c in rq.outside(str(tmp_path), 'C:/x/mbq/w1')] == [('Bash', True), ('Read', False)]
