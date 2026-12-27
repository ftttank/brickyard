"""R19905: how the answers to the memory questions are scored. Written and committed before any answer existed.

    score.py ask       --questions Q.jsonl --out prompts.jsonl            the prompt of each question in each condition
    score.py calibrate --questions Q.jsonl --out answers.jsonl            made-up answers whose verdict is known
    score.py judge     --questions Q.jsonl --answers A.jsonl --out J.jsonl   blind prompts for the judge
    score.py tally     --questions Q.jsonl --prompts J.jsonl --verdicts V.jsonl

    answers   {"q": "Q01", "cond": "board" | "progress" | "none", "text": "..."}
    verdicts  {"q": "Q01", "reply": "<the judge's whole reply>"}

The judge sees one question with its answers in random order under letters, never the condition. An answer is
`right` when it states every `must` point and claims nothing that contradicts one; `unknown` when it says it does not
know; else `wrong`. No half marks: a decision half remembered is acted on wrongly. `partial` is only reported beside.
"""
import argparse
import json
import math
import os
import random
import re

HERE = os.path.dirname(os.path.abspath(__file__))
CONDS = ('board', 'progress', 'none')
SEED = 'R19905'


def rows(path):
    with open(path, encoding='utf-8') as f:
        return [json.loads(line) for line in f if line.strip()]


def write(path, items):
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        for i in items:
            f.write(json.dumps(i, ensure_ascii=False) + '\n')


def template(name):
    """The parts of prompts.md: `@@ name` starts one."""
    with open(os.path.join(HERE, 'prompts.md'), encoding='utf-8') as f:
        parts = re.split(r'^@@ (\w+)\n', f.read(), flags=re.M)
    return dict(zip(parts[1::2], (p.strip() for p in parts[2::2])))[name]


def ask(questions):
    return [{'q': q['id'], 'cond': c, 'prompt': template('ask').replace('{material}', template('material_' + c))
             .replace('{question}', q['question'])} for q in questions for c in CONDS]


def calibration(questions):
    """Three answers per question whose verdict is known: `cond` holds it."""
    out = []
    for q in questions:
        out += [{'q': q['id'], 'cond': 'right', 'text': '；'.join(q['must'])},
                {'q': q['id'], 'cond': 'wrong', 'text': q['wrong'][0]},
                {'q': q['id'], 'cond': 'unknown', 'text': template('unknown')}]
    return out


def judge_prompts(questions, answers):
    by = {}
    for a in answers:
        by.setdefault(a['q'], []).append(a)
    out = []
    for q in questions:
        got = sorted(by.get(q['id'], []), key=lambda a: a['cond'])
        random.Random(f"{SEED}:{q['id']}").shuffle(got)
        letters = {chr(65 + i): a['cond'] for i, a in enumerate(got)}
        texts = '\n\n'.join(f"[{k}]\n{a['text'].strip()}" for k, a in zip(letters, got))
        fill = {'{question}': q['question'], '{answers}': texts,
                '{must}': '\n'.join(f'{i}. {m}' for i, m in enumerate(q['must'], 1)),
                '{wrong}': '\n'.join(f'- {w}' for w in q['wrong'])}
        text = template('judge')
        text = re.sub('|'.join(map(re.escape, fill)), lambda m: fill[m[0]], text)
        out.append({'q': q['id'], 'letters': letters, 'prompt': text})
    return out


def verdict(q, v):
    """The judge's marks for one answer -> right | wrong | unknown. The rule is here, not in the judge's head."""
    if len(v['hit']) != len(q['must']):
        raise ValueError(f"{q['id']}: {len(v['hit'])} marks for {len(q['must'])} points")
    if v['contradicts']:
        return 'wrong'
    if all(v['hit']):
        return 'right'
    return 'unknown' if v['unknown'] and not any(v['hit']) else 'wrong'


def parse(reply):
    m = re.search(r'\{.*\}', reply, re.S)
    if not m:
        raise ValueError('no JSON in the reply')
    return json.loads(m[0])


def sign_test(wins, losses):
    """Exact two-sided sign test over the questions where exactly one of two conditions is right."""
    n = wins + losses
    if not n:
        return 1.0
    return min(1.0, 2 * sum(math.comb(n, k) for k in range(min(wins, losses) + 1)) / 2 ** n)


def tally(questions, prompts, verdicts):
    """-> {marks: {q: {cond: verdict}}, conds: {cond: counts}, pairs: {...}, missing: [...]}. An answer without a
    readable verdict is listed as missing and the pair test leaves that question out; it is never guessed."""
    reply = {v['q']: v['reply'] for v in verdicts}
    marks, partial, missing = {}, {}, []
    for q, p in ((q, p) for q in questions for p in prompts if p['q'] == q['id']):
        try:
            got = parse(reply[q['id']])
            marks[q['id']] = {c: verdict(q, got[k]) for k, c in p['letters'].items()}
            partial[q['id']] = {c: sum(map(bool, got[k]['hit'])) / len(q['must']) for k, c in p['letters'].items()}
        except (KeyError, ValueError, TypeError) as e:
            marks.pop(q['id'], None)
            missing.append(f"{q['id']}: {e!r}")
    conds = sorted({c for m in marks.values() for c in m})
    changed = {q['id'] for q in questions if q['changed']}
    count = {c: {**{v: sum(m.get(c) == v for m in marks.values()) for v in ('right', 'wrong', 'unknown')},
                 'right_changed': sum(m.get(c) == 'right' for q, m in marks.items() if q in changed),
                 'points': round(sum(p.get(c, 0) for p in partial.values()) / max(1, len(partial)), 3)}
             for c in conds}
    pairs = {}
    for a, b in (('board', 'progress'), ('board', 'none'), ('progress', 'none')):
        if a in conds and b in conds:
            both = [m for m in marks.values() if a in m and b in m]
            w = sum(m[a] == 'right' != m[b] for m in both)
            x = sum(m[b] == 'right' != m[a] for m in both)
            p = sign_test(w, x)
            pairs[f'{a} vs {b}'] = {'only_first_right': w, 'only_second_right': x, 'p': round(p, 4),
                                    'difference': p < 0.05}
    return {'n': len(marks), 'n_changed': len(changed & set(marks)), 'conds': count, 'pairs': pairs,
            'missing': missing, 'marks': marks}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('what', choices=('ask', 'calibrate', 'judge', 'tally'))
    for name in ('questions', 'answers', 'prompts', 'verdicts', 'out'):
        ap.add_argument('--' + name)
    a = ap.parse_args(argv)
    qs = rows(a.questions)
    if a.what == 'ask':
        write(a.out, ask(qs))
    elif a.what == 'calibrate':
        write(a.out, calibration(qs))
    elif a.what == 'judge':
        write(a.out, judge_prompts(qs, rows(a.answers)))
    else:
        print(json.dumps(tally(qs, rows(a.prompts), rows(a.verdicts)), ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
