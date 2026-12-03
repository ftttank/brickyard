import collections, glob, json, os, sys
sys.stdout.reconfigure(encoding='utf-8')
proj = sys.argv[1]
msgs = collections.Counter(); notes = collections.Counter(); active = collections.defaultdict(set)
for f in glob.glob(os.path.join(proj, '*.jsonl')):
    sid = os.path.basename(f)[:8]
    for line in open(f, encoding='utf-8', errors='replace'):
        try: o = json.loads(line)
        except ValueError: continue
        if o.get('isSidechain'): continue
        ts = (o.get('timestamp') or '')[:10]
        if not ts: continue
        if o.get('type') == 'assistant': active[ts].add(sid)
        if o.get('type') != 'user': continue
        c = (o.get('message') or {}).get('content')
        text = c if isinstance(c, str) else ' '.join(b.get('text', '') for b in (c or []) if isinstance(b, dict) and b.get('type') == 'text')
        if 'Another Claude session sent a message' in text or '<cross-session-message' in text: msgs[ts] += 1
        elif '<task-notification' in text: notes[ts] += 1
days = sorted(set(msgs) | set(notes) | set(active))
print('date        msgs notes active_sessions')
for d in days: print(d, f'{msgs[d]:5d} {notes[d]:5d} {len(active[d]):4d}')
nd = len([d for d in days if active[d]])
print(f'TOTAL msgs {sum(msgs.values())} notes {sum(notes.values())} over {nd} active days; per active day: msgs {sum(msgs.values())/nd:.1f}, notes {sum(notes.values())/nd:.1f}; per session-day: msgs {sum(msgs.values())/sum(len(v) for v in active.values()):.2f}')
