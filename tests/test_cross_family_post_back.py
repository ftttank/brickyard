"""R3350: a card posted on another family's board records its origin card, and its result (done, cancel, or
settled by the board) is noted back on that card as a child result `<family>:<id>`; nothing wakes there."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard.board import HUMAN, Board  # noqa: E402
from brickyard.cli import main  # noqa: E402


def _boards(tmp_path):
    own = Board(str(tmp_path / 'fe' / '_board'))
    other = Board(str(tmp_path / 'brickyard' / '_board'))
    own.ensure()
    other.ensure()
    task = own.post('request', 'fe', 'user', 'user task', '')['id']
    own.claim(task, 'fe', 'i1')
    return own, other, task


def _post(other, *extra):
    return main(['--board', other.root, '--as', 'fe', '--instance', 'i1', 'post', '--to', 'brickyard',
                 '--title', 'please fix', *extra])


def test_post_records_origin_and_done_notes_back(tmp_path):
    own, other, task = _boards(tmp_path)
    assert _post(other) == 0
    cid, = [i for i, it in other.fold().items() if it['to'] == 'brickyard']
    assert other.fold()[cid]['origin'] == {'family': 'fe', 'id': task}
    other.claim(cid, 'brickyard', 'w1')
    other.done(cid, 'w1', 'fixed it\nsecond line')
    r, = own.fold()[task]['child_results']
    assert r['child'] == f'brickyard:{cid}' and r['text'] == f'brickyard:{cid} done: fixed it\nsecond line'
    assert own.fold()[task]['notes'] == []          # R5923: the origin is the user's task: noted once, not twice
    assert r['from'] == 'brickyard' and r['from'] not in HUMAN     # a note by the user would wake a worker
    assert own.fold()[task]['state'] == 'claimed'                     # only a note: nothing else changes


def test_posted_back_result_names_its_cards_with_their_family(tmp_path):
    """R13077 (R13074): ids are each board's own sequence; the result's bare ids are cards of the board it was
    written on, so they arrive as `brickyard:R..`; a card of the receiving family loses its prefix, a third
    family's stays; `ab show <family>:<id>` reads that family's board."""
    own, other, task = _boards(tmp_path)
    assert _post(other) == 0
    cid, = [i for i, it in other.fold().items() if it['to'] == 'brickyard']
    other.claim(cid, 'brickyard', 'w1')
    other.done(cid, 'w1', f'see {cid} and R1, fe:{task}, yhmud:R3, x.py#R4, /R5')
    r, = own.fold()[task]['child_results']
    assert r['text'] == (f'brickyard:{cid} done: see brickyard:{cid} and brickyard:R1, {task}, yhmud:R3, '
                         'x.py#R4, /R5')


def test_show_reads_another_familys_board(tmp_path, capsys):
    own, other, task = _boards(tmp_path)
    far = other.post('request', 'brickyard', 'fe', 'far card', '')['id']
    assert far == task                                                 # the same id on both boards
    assert main(['--board', own.root, '--as', 'fe', 'show', f'brickyard:{far}']) == 0
    assert 'title: far card' in capsys.readouterr().out
    assert main(['--board', own.root, '--as', 'fe', 'show', far]) == 0
    assert 'title: user task' in capsys.readouterr().out
    assert main(['--board', own.root, '--as', 'fe', 'show', f'nosuch:{far}']) != 0


def test_cancel_notes_reason_back(tmp_path):
    own, other, task = _boards(tmp_path)
    assert _post(other) == 0
    cid, = [i for i, it in other.fold().items() if it['to'] == 'brickyard']
    other.cancel(cid, 'w1', 'duplicate of R5')
    r, = own.fold()[task]['child_results']
    assert r['text'] == f'brickyard:{cid} cancelled: duplicate of brickyard:R5'   # R13077: R5 is brickyard's


def test_settled_close_notes_back(tmp_path):
    own, other, task = _boards(tmp_path)
    assert _post(other) == 0
    cid, = [i for i, it in other.fold().items() if it['to'] == 'brickyard']
    dep = other.post('request', 'brickyard', 'brickyard', 'dep', '')['id']
    other.claim(cid, 'brickyard', 'w1')
    other.wait(cid, 'w1', [f'after:{dep}'], 'merged; see commit abc')
    assert not own.fold()[task]['child_results']
    other.claim(dep, 'brickyard', 'w2')
    other.done(dep, 'w2', 'ok')                                        # settle() closes cid by itself
    assert other.fold()[cid]['state'] == 'done'
    r, = own.fold()[task]['child_results']
    assert r['child'] == f'brickyard:{cid}' and 'merged; see commit abc' in r['text']


def test_origin_flag_and_no_origin_cases(tmp_path):
    own, other, task = _boards(tmp_path)
    t2 = own.post('request', 'fe', 'user', 'another', '')['id']
    assert _post(other, '--origin', t2) == 0
    assert _post(other, '--origin', 'R999') != 0                       # no such card on fe's board
    # an instance holding nothing on its own board: no origin, closing is quiet
    assert main(['--board', other.root, '--as', 'fe', '--instance', 'i9', 'post', '--to', 'brickyard',
                 '--title', 'x']) == 0
    its = sorted((it for it in other.fold().values() if it['to'] == 'brickyard'), key=lambda it: it['seq'])
    assert [it['origin'] for it in its] == [{'family': 'fe', 'id': t2}, None]
    # a post on one's own board gets no origin
    assert main(['--board', own.root, '--as', 'fe', '--instance', 'i1', 'post', '--to', 'fe', '--title', 'y']) == 0
    assert all(it.get('origin') is None for it in own.fold().values())


def test_cross_family_card_is_modify_yes(tmp_path):
    """R4165 / R4168: a card another family posts asks for a fix, so it is written modify:yes, even when the
    poster's own card is modify:no; a post on one's own board still inherits."""
    own, other, task = _boards(tmp_path)
    t2 = own.post('request', 'fe', 'user', 'read only', '', modify=False)['id']
    own.claim(t2, 'fe', 'i2')
    assert _post(other) == 0
    assert main(['--board', other.root, '--as', 'fe', '--instance', 'i2', 'post', '--to', 'brickyard',
                 '--title', 'from a no-modify card']) == 0
    assert main(['--board', other.root, '--as', 'fe', '--instance', 'i9', 'post', '--to', 'brickyard',
                 '--title', 'holding nothing']) == 0
    assert [it.get('modify') for it in other.fold().values() if it['to'] == 'brickyard'] == [True] * 3
    assert main(['--board', own.root, '--as', 'fe', '--instance', 'i2', 'post', '--to', 'fe', '--title', 'y']) == 0
    mine, = [it for it in own.fold().values() if it['title'] == 'y']
    assert mine['modify'] is False


def test_note_child_flag_backfills_by_hand(tmp_path):
    own, other, task = _boards(tmp_path)
    assert main(['--board', own.root, '--as', 'brickyard', 'note', task, '--child', 'brickyard:R7',
                 '--text', 'the result']) == 0
    r, = own.fold()[task]['child_results']
    assert (r['child'], r['text'], r['from']) == ('brickyard:R7', 'the result', 'brickyard')


def test_missing_origin_board_does_not_fail_close(tmp_path):
    other = Board(str(tmp_path / 'brickyard' / '_board'))
    other.ensure()
    cid = other.post('request', 'brickyard', 'gone', 't', '', origin={'family': 'gone', 'id': 'R1'})['id']
    other.claim(cid, 'brickyard', 'w1')
    other.done(cid, 'w1', 'done anyway')
    assert other.fold()[cid]['state'] == 'done'
    assert not os.path.exists(str(tmp_path / 'gone'))


def test_result_on_a_sub_card_also_reaches_the_users_task(tmp_path):
    """R5923 (b): the origin is a worker's sub-card of the user's task: the result lands on the sub-card as a
    child result, and the user's task gets a plain note (relay) and is unread again; nobody is woken."""
    own, other, task = _boards(tmp_path)
    sub = own.post('request', 'fe', 'fe', 'part', parent=task)['id']
    own.claim(sub, 'fe', 'i2')
    assert main(['--board', other.root, '--as', 'fe', '--instance', 'i2', 'post', '--to', 'brickyard',
                 '--title', 'please fix']) == 0
    cid, = [i for i, it in other.fold().items() if it['to'] == 'brickyard']
    own.done(task, 'i1', 'handed on', force=True)
    own.read(task, 'user')
    other.claim(cid, 'brickyard', 'w1')
    other.done(cid, 'w1', 'fixed')
    items = own.fold()
    r, = items[sub]['child_results']
    assert r['child'] == f'brickyard:{cid}' and r['text'] == f'brickyard:{cid} done: fixed'
    n, = items[task]['notes']
    assert f'brickyard:{cid}' in n['text'] and 'fixed' in n['text'] and n['from'] == 'brickyard'
    assert 'user' not in items[task]['readers']
    assert items[task]['child_results'] == []          # the relay is a plain note, not a second child result
    assert items[sub]['state'] == 'claimed'             # only notes: nothing else changes
