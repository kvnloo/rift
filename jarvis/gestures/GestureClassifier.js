// Gesture classifier for the Avatar game's HandSource output (MediaPipe hand landmarker).
// Input per frame: hands = [{ side, points: [[x,y,z] x21] }], at = ms timestamp (see
// AvatarCastingAbilitiesThreeJS src/force/sources/hand.worker.js). Coordinates are
// normalized to the camera frame; the S22 feed is mirrored, so "left" is the user's left.
//
// Output: semantic intents only ({ gesture, command }), never pointer/keyboard events.
// The command strings go to jarvisctl.py's grammar (same path as typed/voice), which
// enforces dry-run / arming / kill switch.

const TIP = { thumb: 4, index: 8, middle: 12, ring: 16, pinky: 20 };
const PIP = { index: 6, middle: 10, ring: 14, pinky: 18 };
const WRIST = 0, MIDDLE_MCP = 9;

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

export class GestureClassifier {
  constructor({ pinchRatio = 0.35, swipeDx = 0.22, swipeMs = 450, cooldownMs = 900, holdFrames = 3 } = {}) {
    Object.assign(this, { pinchRatio, swipeDx, swipeMs, cooldownMs, holdFrames });
    this.trail = [];          // [{at, x, y, open}]
    this.pinch = null;        // {startX, startY, at}
    this.lastFire = -Infinity;
    this.pointRun = { dir: null, n: 0 };
  }

  #fire(at, gesture, command, extra = {}) {
    if (at - this.lastFire < this.cooldownMs) return null;
    this.lastFire = at;
    this.trail = [];
    return { at, gesture, command, ...extra };
  }

  push(hands, at) {
    const h = hands?.[0];
    if (!h || h.points?.length !== 21) {     // tracking lost -> cancel any grab (guardrail)
      this.pinch = null; this.trail = []; this.pointRun = { dir: null, n: 0 };
      return null;
    }
    const p = h.points;
    const size = dist(p[WRIST], p[MIDDLE_MCP]) || 1e-6;
    const extended = (f) => dist(p[TIP[f]], p[WRIST]) > dist(p[PIP[f]], p[WRIST]) * 1.15;
    const open = ['index', 'middle', 'ring', 'pinky'].every(extended);
    const pinching = dist(p[TIP.thumb], p[TIP.index]) / size < this.pinchRatio;

    // 1. pinch-and-drag: grab on pinch, release decides direction (hold-to-grab).
    if (pinching) {
      if (!this.pinch) this.pinch = { startX: p[TIP.index][0], startY: p[TIP.index][1], at };
      return null;
    }
    if (this.pinch) {
      const dx = p[TIP.index][0] - this.pinch.startX, dy = p[TIP.index][1] - this.pinch.startY;
      this.pinch = null;
      if (Math.max(Math.abs(dx), Math.abs(dy)) > this.swipeDx * 0.6) {
        const dir = Math.abs(dx) >= Math.abs(dy) ? (dx < 0 ? 'left' : 'right') : (dy < 0 ? 'up' : 'down');
        return this.#fire(at, `pinch_drag_${dir}`, `move window ${dir}`, { dx, dy });
      }
      return null;
    }

    // 2. open-palm swipe: wrist travels > swipeDx within swipeMs -> focus that way.
    this.trail.push({ at, x: p[WRIST][0], open });
    this.trail = this.trail.filter((s) => at - s.at <= this.swipeMs);
    if (open && this.trail.length >= 3 && this.trail.every((s) => s.open)) {
      const dx = this.trail.at(-1).x - this.trail[0].x;
      if (Math.abs(dx) > this.swipeDx) {
        const dir = dx < 0 ? 'left' : 'right';
        return this.#fire(at, `swipe_${dir}`, `focus ${dir}`, { dx });
      }
    }

    // 3. point: only index extended, held N frames -> focus in pointed direction.
    const pointing = extended('index') && !['middle', 'ring', 'pinky'].some(extended);
    if (pointing) {
      const vx = p[TIP.index][0] - p[PIP.index][0], vy = p[TIP.index][1] - p[PIP.index][1];
      const dir = Math.abs(vx) >= Math.abs(vy) ? (vx < 0 ? 'left' : 'right') : (vy < 0 ? 'up' : 'down');
      this.pointRun = this.pointRun.dir === dir ? { dir, n: this.pointRun.n + 1 } : { dir, n: 1 };
      if (this.pointRun.n === this.holdFrames) return this.#fire(at, `point_${dir}`, `focus ${dir}`);
    } else {
      this.pointRun = { dir: null, n: 0 };
    }
    return null;
  }
}
