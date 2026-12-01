// Replays synthetic MediaPipe-shaped hand frames through GestureClassifier and prints the
// emitted semantic commands with classifier latency. Used as the gesture -> command proof
// until a live S22 session can be recorded (needs the :5180 game and the S22 feed).
import { GestureClassifier } from '../gestures/GestureClassifier.js';

// Build a 21-point hand centred at (cx, cy). shape: 'open' | 'pinch' | 'point'
function hand(cx, cy, shape, pointDir = 'right') {
  const pts = Array.from({ length: 21 }, () => [cx, cy, 0]);
  pts[0] = [cx, cy + 0.12, 0];                 // wrist
  pts[9] = [cx, cy, 0];                        // middle MCP
  const finger = (tip, pip, dx, ext) => { pts[pip] = [cx + dx, cy - 0.03, 0]; pts[tip] = ext ? [cx + dx, cy - 0.10, 0] : [cx + dx, cy + 0.02, 0]; };
  finger(8, 6, -0.03, shape !== 'pinch');
  finger(12, 10, 0.0, shape === 'open');
  finger(16, 14, 0.03, shape === 'open');
  finger(20, 18, 0.06, shape === 'open');
  pts[4] = [cx - 0.07, cy - 0.01, 0];          // thumb tip
  if (shape === 'pinch') pts[4] = [pts[8][0] + 0.005, pts[8][1], 0];
  if (shape === 'point') {
    const s = pointDir === 'left' ? -1 : 1;
    pts[6] = [cx, cy - 0.03, 0]; pts[8] = [cx + 0.09 * s, cy - 0.03, 0];
    pts[4] = [cx - 0.06 * s, cy + 0.04, 0];   // thumb tucked away from the index tip (not a pinch)
  }
  return [{ side: 'Right', points: pts }];
}

const c = new GestureClassifier();
const frames = [];
let t = 0;
const step = (h) => frames.push({ h, at: (t += 33) });
// 1) open-palm swipe left (wrist moves 0.30 across 10 frames)
for (let i = 0; i < 10; i++) step(hand(0.70 - i * 0.03, 0.5, 'open'));
t += 1200;
// 2) pinch, drag right 0.25, release
for (let i = 0; i < 8; i++) step(hand(0.30 + i * 0.035, 0.5, 'pinch'));
step(hand(0.58, 0.5, 'open'));
t += 1200;
// 3) point left held
for (let i = 0; i < 4; i++) step(hand(0.5, 0.5, 'point', 'left'));
t += 1200;
// 4) tracking lost mid-pinch -> must NOT fire
for (let i = 0; i < 4; i++) step(hand(0.3 + i * 0.05, 0.5, 'pinch'));
frames.push({ h: [], at: (t += 33) });
step(hand(0.6, 0.5, 'open'));

const out = [];
for (const { h, at } of frames) {
  const t0 = performance.now();
  const ev = c.push(h, at);
  const us = (performance.now() - t0) * 1000;
  if (ev) out.push({ ...ev, classify_us: Math.round(us) });
}
console.log(JSON.stringify(out, null, 1));
