"""R16637 (plan item R16088-2, the user's R16611-1): text a member wrote, marked as theirs wherever it goes into
what an instance reads: the brief and `ab show` (itemview, thread_context), the inbox, an answer handed on, a card
the board writes itself with another card's result in it.

The owner's instances run as the owner and read every family on the machine, so a member's words in their brief
must not read like the owner's. Who wrote a text is read from the board, never from the text:
- a card's own words: its poster (`m.<member>.*`) or, posted from the console, `trigger.member` (posted_by);
- a round of its result: the instance that handed it in, a member's console answer (`done_trigger.member`), or,
  settled by the board, the instance whose wait it was (round_authors);
- a note / child result: the note's `member` (Board.fold: written with it, else its instance), else the child card.

The mark is a prefix on every line (mark), not a pair of start / end lines: whatever the text holds (a fake end
mark, a `=== …` heading) stays behind the prefix, so it cannot pose as text outside the block.

`viewer`: the member whose own instance reads it (None = the owner's side): their own words are not marked, their
card's body is their task. R16744: a card this machine works for a member (board_base.host_member) is worked on
their word: its result counts as theirs for every other reader, and its instance reads as that member. Text with no member in it comes back unchanged, character for character."""
from .board_base import AUTO, HUMAN, _safe, host_member, member_of_instance
from .board_text import conclusions, item_rounds
from .prompttext import texts

TEXT = texts(__file__)
PREFIX = '┃ '


def foreign(member, viewer=None):
    """-> `member`'s name as shown when a reader on `viewer`'s side must see its text marked, else None."""
    m = _safe(str(member)) if member else None
    return None if not m or (viewer and m == _safe(str(viewer))) else m


def mark(text, member, viewer=None):
    """`text` as a block from `member`: the head line, then each line behind PREFIX. Unchanged when it is nobody's."""
    m = foreign(member, viewer)
    if not m or not (text or '').strip():
        return text
    return '\n'.join([TEXT('head').format(m=m)] + [PREFIX + ln for ln in text.strip().splitlines()])


def inline(text, member, viewer=None):
    """The same for a text shown within a line (a title, a conclusion): one line, in brackets it cannot close."""
    m = foreign(member, viewer)
    if not m or not str(text or '').strip():
        return text
    words = ' '.join(str(text).split()).replace('「', '‹').replace('」', '›')
    return TEXT('inline', m=m, words=words)


def posted_by(it):
    """-> the member who wrote card `it`'s title, body and options, or None."""
    return member_of_instance(it.get('poster')) or (it.get('trigger') or {}).get('member') or None


def _closed_by(it):
    m = member_of_instance(it.get('done_instance')) or (it.get('done_trigger') or {}).get('member')
    if not m and it.get('done_instance') == AUTO:       # settled by the board: the words are the wait's
        m = member_of_instance((it.get('waited') or {}).get('instance'))
    return m or host_member(it)


def round_authors(it):
    """-> the member who wrote each round of `it`'s result (None: the owner's side), along board_text.item_rounds."""
    out = [g.get('member') or host_member(it) for g in it.get('given') or ()]
    w = it.get('waiting') if it.get('state') == 'claimed' else None
    if w:
        out.append(member_of_instance(w.get('instance')) or host_member(it))
    elif it.get('state') == 'done':
        out.append(_closed_by(it))
    return out


def authored_rounds(it):
    """-> [(fields, member)] of each round of `it`'s result, oldest first."""
    return list(zip(item_rounds(it), round_authors(it)))


def result_by(it):
    """-> the member with words of their own in `it`'s result (or cancel reason) as a whole, or None."""
    if it.get('state') == 'cancelled':
        return member_of_instance(it.get('cancel_by'))
    return next((m for m in round_authors(it) if m), None)


def rec_by(r, items=None):
    """-> the member who wrote note / child result `r`; a child result the board passed on before its note said so:
    by the child card."""
    if r.get('member'):
        return r['member']
    child = (items or {}).get(r.get('child')) if r.get('child') else None
    return result_by(child) if child else None


def carried_by(it, items=None):
    """-> the member whose words the one text another card gets of `it`'s result holds (Board._deliver_result, a ref
    row): result_by, or, for a result without a conclusion (passed on whole), a member child's inside it."""
    if result_by(it) or conclusions(it):
        return result_by(it)
    res = it.get('result') or ''
    return next((m for r in it.get('child_results') or () for m in [rec_by(r, items)]
                 if m and (r.get('text') or '').strip().split('\n')[0] in res), None)


def result_marked(text, it, items=None, viewer=None, whole=True):
    """`text` = `it`'s result as one text, marked: all of it when a member wrote any round of it (`whole`), else the
    member child results a settled card's text holds (board_waits.settled_result), each on its own."""
    m = foreign(result_by(it), viewer) if whole else None
    if m:
        return mark(text, m)
    for r in it.get('child_results') or ():
        m, words = foreign(rec_by(r, items), viewer), (r.get('text') or '').strip()
        if not m or not words:
            continue
        if words in (text or ''):
            text = text.replace(words, mark(words, m), 1)
        elif words.splitlines()[0] in (text or ''):      # there, but cut up by the fields it was read into
            return mark(text, m)
    for c in (items or {}).values() if 'settled by the board' in (text or '') else ():
        m = foreign(posted_by(c), viewer) if c.get('parent') == it['id'] else None
        ln = f'{c["id"]} 已读: {c.get("title") or ""}'.rstrip()
        if m and ln in text:
            text = text.replace(ln, f'{c["id"]} 已读: {inline(c.get("title"), m)}', 1)
    return text


def task_of_reader(it):
    """Is card `it` being worked by an instance on the owner's side right now? Then its body is that instance's task,
    whoever posted it: the board gave it out (Board.claim: never a card assigned to a member)."""
    return (it.get('state') == 'claimed' and not it.get('waiting') and it.get('to') not in HUMAN
            and not member_of_instance(it.get('instance')) and not host_member(it))
