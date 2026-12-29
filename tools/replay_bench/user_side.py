"""What the user does on a trial board, through the console's own functions. Runs in a process of its own with the trial
family's environment (arms.Board.env) on the pinned brickyard; prints JSON.

    user_side.py <family dir> init <workers> | state | submit <text file> | quote <id> <text file> | answer <id> <text>
    user_side.py <family dir> restarted <id> ...      the daemon and the console now run what these cards merged"""
import json
import os
import sys


def main(argv):
    sys.stdout.reconfigure(encoding='utf-8')
    fdir, cmd, *rest = argv
    if cmd == 'init':
        from brickyard import planinit
        planinit.setup(fdir, 'init', workload='rb', goal='按卡片的要求修改仓库 rb，每张卡都带测试。', say=lambda m: None)
        p = os.path.join(fdir, 'task_plan.md')
        with open(p, encoding='utf-8') as fh:
            text = fh.read()
        row = [ln for ln in text.splitlines() if ln.startswith('| rb |')]
        if len(row) != 1:
            raise SystemExit(f'no single workload row in {p}')
        text = text.replace(row[0], f'| rb | long | ai | running | {int(rest[0])} |  |  |')
        with open(p, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)
        print('{}')
        return 0
    from brickyard.ui import actions
    if cmd == 'state':
        items = actions._snap(fdir, None).items
        keep = ('id', 'kind', 'to', 'from', 'state', 'title', 'parent', 'refs', 'waiting', 'merge', 'instance')
        print(json.dumps([{k: it.get(k) for k in keep} for it in items.values()], ensure_ascii=False, default=str))
        return 0

    if cmd == 'restarted':
        from brickyard.daemon.boardport import owner_port
        port = owner_port(fdir)

        def on_trunk(it):
            return it['id'] in rest and (it.get('merge') or {}).get('state') == 'merged'
        # started at 0: a wait with no branch to judge by would otherwise be met by its time alone
        print(json.dumps({p: port.resolve_restarts(p, 0, loaded=on_trunk) for p in ('daemon', 'console')}))
        return 0

    def text(path):
        with open(path, encoding='utf-8') as fh:
            return fh.read()
    if cmd == 'submit':
        r = actions.submit(fdir, text(rest[0]), to='rb', modify=True)
    elif cmd == 'quote':
        r = actions.quote(fdir, rest[0], text(rest[1]), modify=True)
    elif cmd == 'answer':
        r = actions.answer(fdir, rest[0], rest[1], modify=True)
    else:
        raise SystemExit(f'unknown command {cmd}')
    print(json.dumps(r, ensure_ascii=False, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
