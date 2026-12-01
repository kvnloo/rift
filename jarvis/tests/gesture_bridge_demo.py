import gesture_bridge as g
for p in [{"gesture": "pinch_drag_right", "command": "move window right"},
          {"gesture": "swipe_left", "command": "focus left"},
          {"gesture": "point_left", "command": "focus left"},
          {"gesture": "bogus", "command": "close all windows"}]:
    r = g.handle(p, live=False)
    ms = r.get("ms", {})
    print(f"{p['gesture']:18} -> {' '.join(r.get('would_run') or []) or r.get('why')} | {r.get('result')} | observe {ms.get('observe')} ms, tier0 {ms.get('tier0')} ms, total {ms.get('decide_total')} ms")
