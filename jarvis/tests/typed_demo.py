import json, subprocess, sys
cmds = ["focus left", "move window right", "switch to workspace 2", "jarvis, move this window to desktop three",
        "make it float", "balance the windows", "focus safari", "what's the weather"]
for c in cmds:
    r = json.loads(subprocess.run([sys.executable, "jarvisctl.py", c], capture_output=True, text=True).stdout)
    run = " ".join(r.get("would_run") or []) or r["plan"].get("why")
    print(f"{c!r:46} -> {r['plan']['intent']:18} {run:48} decide={r['ms']['decide_total']:6.2f}ms tier0={r['ms']['tier0']:.3f}ms [{r['result']}]")
