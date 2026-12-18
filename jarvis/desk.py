"""One local Ripple request on stdin. No shell, fallback executor or arming verb."""
import fcntl
import json
import re
import sys

import actions
import jarvisctl as wm


def query(kind):
    rc, text, _ = wm.rift('query', kind, timeout=.65)
    if rc:
        raise ValueError('Rift unavailable')
    rows = json.loads(text)
    if isinstance(rows, dict):
        rows = rows.get(kind)
    if not isinstance(rows, list):
        raise ValueError('Invalid query')
    return rows


def require_arm():
    if not wm.armed()[0] or not 0 < actions.arm_left() <= actions.ARM_SECONDS + 1:
        raise ValueError('Disarmed')


def execute(*args):
    actions.log(dict(src='ripple', command=list(args), result='requested'))
    require_arm()
    if wm.rift('execute', *args)[0]:
        raise ValueError('Rift refused command')


def focus(target):
    if not re.fullmatch(r'[0-9]+:[0-9]+', target):
        raise ValueError('Invalid id')
    pid, idx = map(int, target.split(':'))
    key = dict(pid=pid, idx=idx)
    if not any(w['id'] == key for w in query('windows')):
        raise ValueError('Missing window')
    execute('window', 'focus', '--window-id', json.dumps(key))
    return key


def select_window(target):
    import time
    key = focus(target)
    for _ in range(5):
        require_arm()
        if any(w['id'] == key and w['is_focused'] for w in query('windows')):
            return
        time.sleep(.04)
    raise ValueError('Focus changed')


def stage(op, name):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,48}', name):
        raise ValueError('Invalid name')
    path = wm.STATE / ('stage-' + name + '.json')
    spaces = query('workspaces')
    if op == 'save':
        active = next(s for s in spaces if s['is_focused'])
        win = next((w['id'] for w in query('windows') if w['is_focused']), None)
        tmp = path.with_suffix('.tmp')
        require_arm()
        tmp.write_text(json.dumps(dict(workspace=active['id'], window=win)))
        tmp.replace(path)
    else:
        saved = json.loads(path.read_text())
        space = next(s for s in spaces if s['id'] == saved['workspace'])
        win = saved['window']
        if win and not any(w['id'] == win for w in space['windows']):
            raise ValueError('Missing staged window')
        execute('workspace', 'switch', str(int(space['index'])))
        if win:
            focus(f"{win['pid']}:{win['idx']}")


def action(op, arg):
    ok = False
    try:
        require_arm()
        if op == 'move' and arg in ('left', 'right', 'up', 'down'):
            execute('layout', 'move-node', arg)
        elif op in ('move-left', 'move-right', 'move-up', 'move-down'):
            select_window(arg)
            execute('layout', 'move-node', op[5:])
        elif op in ('toggle-float', 'toggle-fullscreen'):
            if arg:
                select_window(arg)
            execute('window', op)
        elif op == 'focus':
            focus(arg)
        elif op == 'switch' and re.fullmatch(r'[0-9]{1,5}', arg):
            if not any(s['index'] == int(arg) for s in query('workspaces')):
                raise ValueError('Unknown workspace')
            execute('workspace', 'switch', arg)
        elif op in ('save', 'restore'):
            stage(op, arg)
        else:
            raise ValueError('Unsupported action')
        ok = True
    except (StopIteration, KeyError, OSError, ValueError, TypeError):
        pass
    actions.log(dict(src='ripple', command=op, target=arg, result='sent' if ok else 'refused'))
    return dict(ok=ok)


def main():
    req = json.load(sys.stdin)
    if req is None:
        try:
            return dict(ok=True, windows=query('windows'), workspaces=query('workspaces'), armed=wm.armed()[0])
        except (ValueError, OSError):
            return dict(ok=False, windows=[], workspaces=[], armed=False)
    wm.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (wm.STATE / 'desk.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return action(*req)


if __name__ == '__main__':
    print(json.dumps(main()))
