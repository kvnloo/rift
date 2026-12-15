// JarvisHandOverlay: Apple Vision Pro–style translucent, click-through full-screen hand HUD.
//
// Reads live 30 fps 21-point MediaPipe hand landmarks from tracker.py (http://127.0.0.1:18791/state)
// and renders luminous skeletal hands directly on screen ONLY while hands are actively detected
// (smooth fade-in/fade-out, 60 fps EMA smoothing, zero permissions required, never steals focus).

import AppKit
import CoreGraphics
import Foundation

let trackerURL = URL(string: ProcessInfo.processInfo.environment["TRACKER_STATE"] ?? "http://127.0.0.1:18791/state")!
let marginX: CGFloat = 0.08
let marginY: CGFloat = 0.08

// MediaPipe 21-landmark hand bone pairs
let handBones: [(Int, Int)] = [
    // Thumb
    (0, 1), (1, 2), (2, 3), (3, 4),
    // Index
    (0, 5), (5, 6), (6, 7), (7, 8),
    // Middle
    (0, 9), (9, 10), (10, 11), (11, 12),
    // Ring
    (0, 13), (13, 14), (14, 15), (15, 16),
    // Pinky
    (0, 17), (17, 18), (18, 19), (19, 20),
    // Palm arch
    (5, 9), (9, 13), (13, 17),
]
let palmPolygonIndices = [0, 1, 5, 9, 13, 17]
let fingertipIndices: Set<Int> = [4, 8, 12, 16, 20]

struct TrackerSnapshot {
    var hands: [[CGPoint]] = []
    var armed = false
    var armedLeft: Double = 0
    var armProgress: Double = 0
    var kill = false
    var pose = ""
    var lastAction = ""
    var pinchOrigin: CGPoint? = nil
    var handSize: CGFloat = 0.08
    var mirror = true
    var updatedAt = Date.distantPast
}

final class HandHUDView: NSView {
    var snapshot = TrackerSnapshot()
    var smoothedHands: [[CGPoint]] = []
    var visibilityAlpha: CGFloat = 0.0
    var lastActionAlpha: CGFloat = 0.0
    var lastShownAction = ""
    var lastActionAt = Date.distantPast

    override var isOpaque: Bool { false }
    override var isFlipped: Bool { true }   // top-left origin matches normalized camera y-down

    func mapNormalized(_ pt: CGPoint, mirror: Bool) -> CGPoint {
        let nx = mirror ? (1.0 - pt.x) : pt.x
        let ny = pt.y
        let sx = min(max((nx - marginX) / (1.0 - 2 * marginX), -0.05), 1.05) * bounds.width
        let sy = min(max((ny - marginY) / (1.0 - 2 * marginY), -0.05), 1.05) * bounds.height
        return CGPoint(x: sx, y: sy)
    }

    func mapMirrored(_ pt: CGPoint) -> CGPoint {
        let sx = min(max((pt.x - marginX) / (1.0 - 2 * marginX), -0.05), 1.05) * bounds.width
        let sy = min(max((pt.y - marginY) / (1.0 - 2 * marginY), -0.05), 1.05) * bounds.height
        return CGPoint(x: sx, y: sy)
    }

    func tick(dt: CGFloat) {
        let fresh = Date().timeIntervalSince(snapshot.updatedAt) < 0.65
        let hasHands = fresh && !snapshot.hands.isEmpty

        if hasHands {
            visibilityAlpha = min(1.0, visibilityAlpha + dt * 7.5)   // ~130ms snappy fade-in
            let mapped = snapshot.hands.map { h in h.map { mapNormalized($0, mirror: snapshot.mirror) } }
            if smoothedHands.count == mapped.count {
                let lerp = min(1.0, dt * 24.0)
                for hi in 0..<mapped.count {
                    if smoothedHands[hi].count == mapped[hi].count {
                        for pi in 0..<mapped[hi].count {
                            let cur = smoothedHands[hi][pi]
                            let dst = mapped[hi][pi]
                            smoothedHands[hi][pi] = CGPoint(x: cur.x + (dst.x - cur.x) * lerp,
                                                            y: cur.y + (dst.y - cur.y) * lerp)
                        }
                    } else {
                        smoothedHands[hi] = mapped[hi]
                    }
                }
            } else {
                smoothedHands = mapped
            }
        } else {
            visibilityAlpha = max(0.0, visibilityAlpha - dt * 3.2)   // ~310ms graceful fade-out
            if visibilityAlpha <= 0.001 {
                smoothedHands = []
            }
        }

        if !snapshot.lastAction.isEmpty && snapshot.lastAction != lastShownAction {
            lastShownAction = snapshot.lastAction
            lastActionAt = Date()
        }
        let actionAge = Date().timeIntervalSince(lastActionAt)
        lastActionAlpha = actionAge < 2.2 ? min(1.0, CGFloat(max(0, (2.2 - actionAge) / 0.5))) : 0.0

        if visibilityAlpha > 0.001 || lastActionAlpha > 0.001 {
            needsDisplay = true
        }
    }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        ctx.clear(bounds)
        guard visibilityAlpha > 0.001 || lastActionAlpha > 0.001 else { return }

        let alpha = visibilityAlpha
        let accent: NSColor = snapshot.kill
            ? NSColor(calibratedRed: 1.0, green: 0.32, blue: 0.36, alpha: 1.0)
            : (snapshot.armed
               ? NSColor(calibratedRed: 0.36, green: 0.96, blue: 0.84, alpha: 1.0)
               : NSColor(calibratedRed: 0.84, green: 0.92, blue: 1.0, alpha: 1.0))

        // Draw each tracked hand
        for (idx, hand) in smoothedHands.enumerated() where hand.count == 21 && alpha > 0.001 {
            drawVisionHand(ctx: ctx, hand: hand, accent: accent, alpha: alpha, isPrimary: idx == 0)
        }

        // Subtle glass action toast at bottom-center when an action fires
        if lastActionAlpha > 0.01 && !lastShownAction.isEmpty {
            drawGlassPill(ctx: ctx, text: lastShownAction,
                          center: CGPoint(x: bounds.midX, y: bounds.height - 72),
                          accent: accent, alpha: lastActionAlpha * 0.92)
        }
    }

    private func drawVisionHand(ctx: CGContext, hand: [CGPoint], accent: NSColor, alpha: CGFloat, isPrimary: Bool) {
        ctx.saveGState()
        ctx.setLineCap(.round)
        ctx.setLineJoin(.round)

        // 1. Soft Vision Pro translucent palm glass fill
        let palmPath = CGMutablePath()
        for (i, idx) in palmPolygonIndices.enumerated() {
            let p = hand[idx]
            if i == 0 { palmPath.move(to: p) } else { palmPath.addLine(to: p) }
        }
        palmPath.closeSubpath()
        ctx.addPath(palmPath)
        ctx.setFillColor(accent.withAlphaComponent(0.10 * alpha).cgColor)
        ctx.fillPath()

        // 2. Outer luminous glow pass for skeleton bones
        ctx.saveGState()
        ctx.setShadow(offset: .zero, blur: 16, color: accent.withAlphaComponent(0.55 * alpha).cgColor)
        ctx.setStrokeColor(accent.withAlphaComponent(0.32 * alpha).cgColor)
        ctx.setLineWidth(6.0)
        for (a, b) in handBones {
            ctx.move(to: hand[a])
            ctx.addLine(to: hand[b])
        }
        ctx.strokePath()
        ctx.restoreGState()

        // 3. Crisp inner frosted white/glass bone filament
        ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.78 * alpha).cgColor)
        ctx.setLineWidth(2.2)
        for (a, b) in handBones {
            ctx.move(to: hand[a])
            ctx.addLine(to: hand[b])
        }
        ctx.strokePath()

        // 4. Joint beads & luminous fingertips
        for i in 0..<hand.count {
            let p = hand[i]
            let isTip = fingertipIndices.contains(i)
            let r: CGFloat = isTip ? 5.5 : 3.0
            if isTip {
                ctx.setFillColor(accent.withAlphaComponent(0.28 * alpha).cgColor)
                ctx.fillEllipse(in: CGRect(x: p.x - r * 2.1, y: p.y - r * 2.1, width: r * 4.2, height: r * 4.2))
            }
            ctx.setFillColor(NSColor.white.withAlphaComponent((isTip ? 0.95 : 0.72) * alpha).cgColor)
            ctx.fillEllipse(in: CGRect(x: p.x - r, y: p.y - r, width: r * 2, height: r * 2))
        }

        // 5. Dynamic thumb-index pinch bloom ring
        let thumbTip = hand[4], indexTip = hand[8]
        let wrist = hand[0], midMcp = hand[9]
        let handSpan = max(hypot(wrist.x - midMcp.x, wrist.y - midMcp.y), 24)
        let pinchDist = hypot(thumbTip.x - indexTip.x, thumbTip.y - indexTip.y)
        let pinchRatio = pinchDist / handSpan
        if pinchRatio < 0.75 {
            let strength = max(0, min(1, (0.75 - pinchRatio) / 0.42))
            let mid = CGPoint(x: (thumbTip.x + indexTip.x) / 2, y: (thumbTip.y + indexTip.y) / 2)
            let ringR: CGFloat = 10 + (1 - strength) * 18
            ctx.saveGState()
            ctx.setShadow(offset: .zero, blur: 18, color: accent.withAlphaComponent(0.85 * strength * alpha).cgColor)
            ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.95 * strength * alpha).cgColor)
            ctx.setLineWidth(2.0 + strength * 2.0)
            ctx.strokeEllipse(in: CGRect(x: mid.x - ringR, y: mid.y - ringR, width: ringR * 2, height: ringR * 2))
            if snapshot.pose == "pinch" {
                ctx.setFillColor(accent.withAlphaComponent(0.32 * alpha).cgColor)
                ctx.fillEllipse(in: CGRect(x: mid.x - ringR, y: mid.y - ringR, width: ringR * 2, height: ringR * 2))
            }
            ctx.restoreGState()
        }

        // 6. Arming progress halo around palm while holding raised open palm
        if isPrimary && snapshot.armProgress > 0.02 && !snapshot.armed {
            let center = CGPoint(x: (wrist.x + midMcp.x) / 2, y: (wrist.y + midMcp.y) / 2)
            let rad = max(handSpan * 0.75, 36)
            ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.22 * alpha).cgColor)
            ctx.setLineWidth(4.0)
            ctx.strokeEllipse(in: CGRect(x: center.x - rad, y: center.y - rad, width: rad * 2, height: rad * 2))

            let startAngle = -CGFloat.pi / 2
            let endAngle = startAngle + CGFloat(snapshot.armProgress) * 2 * .pi
            ctx.saveGState()
            ctx.setShadow(offset: .zero, blur: 12, color: NSColor.systemTeal.withAlphaComponent(0.8 * alpha).cgColor)
            ctx.setStrokeColor(NSColor(calibratedRed: 0.36, green: 0.96, blue: 0.84, alpha: 0.95 * alpha).cgColor)
            ctx.setLineWidth(4.5)
            ctx.addArc(center: center, radius: rad, startAngle: startAngle, endAngle: endAngle, clockwise: false)
            ctx.strokePath()
            ctx.restoreGState()
        }

        // 7. Pinch-drag vector tether + directional window-move indicator
        if isPrimary && snapshot.armed, let originNorm = snapshot.pinchOrigin {
            let origin = mapMirrored(originNorm)
            let tip = indexTip
            let dx = tip.x - origin.x
            let dy = tip.y - origin.y
            let dist = hypot(dx, dy)
            ctx.saveGState()
            ctx.setStrokeColor(accent.withAlphaComponent(0.85 * alpha).cgColor)
            ctx.setLineWidth(3.0)
            ctx.setLineDash(phase: 0, lengths: [8, 6])
            ctx.move(to: origin)
            ctx.addLine(to: tip)
            ctx.strokePath()
            ctx.setLineDash(phase: 0, lengths: [])
            ctx.setFillColor(accent.withAlphaComponent(0.85 * alpha).cgColor)
            ctx.fillEllipse(in: CGRect(x: origin.x - 5, y: origin.y - 5, width: 10, height: 10))
            ctx.restoreGState()

            let threshPx = max(handSpan * 1.1, 48)
            if dist > threshPx {
                let dirLabel: String
                if abs(dx) >= abs(dy) {
                    dirLabel = dx > 0 ? "MOVE WINDOW →" : "MOVE WINDOW ←"
                } else {
                    dirLabel = dy > 0 ? "MOVE WINDOW ↓" : "MOVE WINDOW ↑"
                }
                drawGlassPill(ctx: ctx, text: dirLabel,
                              center: CGPoint(x: tip.x, y: max(36, tip.y - 36)),
                              accent: accent, alpha: alpha)
            }
        }

        // 8. Minimal spatial badge below wrist for primary hand
        if isPrimary {
            let label: String
            if snapshot.kill {
                label = "KILL SWITCH ON"
            } else if snapshot.armed {
                let poseText = snapshot.pose.isEmpty ? "READY" : snapshot.pose.uppercased()
                label = String(format: "ARMED %.0fs · %@", snapshot.armedLeft, poseText)
            } else if snapshot.armProgress > 0.05 {
                label = String(format: "ARMING %d%%", Int(snapshot.armProgress * 100))
            } else {
                label = "RAISE OPEN PALM TO ARM"
            }
            let pillPos = CGPoint(x: wrist.x, y: min(bounds.height - 32, wrist.y + 34))
            drawGlassPill(ctx: ctx, text: label, center: pillPos, accent: accent, alpha: alpha * 0.9)
        }

        ctx.restoreGState()
    }

    private func drawGlassPill(ctx: CGContext, text: String, center: CGPoint, accent: NSColor, alpha: CGFloat) {
        let font = NSFont.systemFont(ofSize: 12, weight: .semibold)
        let attrs: [NSAttributedString.Key: Any] = [
            .font: font,
            .foregroundColor: NSColor.white.withAlphaComponent(0.95 * alpha),
        ]
        let ns = text as NSString
        let sz = ns.size(withAttributes: attrs)
        let padX: CGFloat = 12, padY: CGFloat = 6
        let rect = CGRect(x: center.x - sz.width / 2 - padX, y: center.y - sz.height / 2 - padY,
                          width: sz.width + padX * 2, height: sz.height + padY * 2)
        let path = CGPath(roundedRect: rect, cornerWidth: rect.height / 2, cornerHeight: rect.height / 2, transform: nil)
        ctx.saveGState()
        ctx.addPath(path)
        ctx.setFillColor(NSColor(calibratedWhite: 0.07, alpha: 0.62 * alpha).cgColor)
        ctx.fillPath()
        ctx.addPath(path)
        ctx.setStrokeColor(accent.withAlphaComponent(0.55 * alpha).cgColor)
        ctx.setLineWidth(1.2)
        ctx.strokePath()
        ctx.restoreGState()
        ns.draw(at: NSPoint(x: rect.minX + padX, y: rect.minY + padY - 1), withAttributes: attrs)
    }
}

final class OverlayPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    var panel: OverlayPanel!
    var hudView: HandHUDView!
    var lastTick = Date()
    var inFlight = false
    let session: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 0.4
        return URLSession(configuration: cfg)
    }()

    func applicationDidFinishLaunching(_ n: Notification) {
        let scr = NSScreen.main ?? NSScreen.screens.first!
        let frame = scr.frame
        panel = OverlayPanel(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true   // 100% click-through
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.hidesOnDeactivate = false
        panel.isFloatingPanel = true

        hudView = HandHUDView(frame: NSRect(origin: .zero, size: frame.size))
        hudView.autoresizingMask = [.width, .height]
        panel.contentView = hudView
        panel.orderFrontRegardless()

        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in
            guard let self, let scr = NSScreen.main else { return }
            self.panel.setFrame(scr.frame, display: true)
        }

        // Poll tracker /state at 30 Hz
        Timer.scheduledTimer(withTimeInterval: 1.0 / 30.0, repeats: true) { [weak self] _ in
            self?.pollTracker()
        }
        // Smooth 60 fps interpolation & fade tick
        Timer.scheduledTimer(withTimeInterval: 1.0 / 60.0, repeats: true) { [weak self] _ in
            guard let self else { return }
            let now = Date()
            let dt = CGFloat(min(max(now.timeIntervalSince(self.lastTick), 0.001), 0.1))
            self.lastTick = now
            self.hudView.tick(dt: dt)
            if !self.panel.isVisible || self.panel.level != .statusBar {
                self.panel.level = .statusBar
                self.panel.orderFrontRegardless()
            }
        }
    }

    private func pollTracker() {
        guard !inFlight else { return }
        inFlight = true
        session.dataTask(with: trackerURL) { [weak self] data, _, err in
            defer { DispatchQueue.main.async { self?.inFlight = false } }
            guard err == nil, let data,
                  let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
            let rawHands = o["hands"] as? [[[Double]]] ?? []
            let hands = rawHands.map { $0.map { CGPoint(x: $0[0], y: $0[1]) } }
            let po = (o["pinch_origin"] as? [Double]).flatMap { $0.count == 2 ? CGPoint(x: $0[0], y: $0[1]) : nil }
            let snap = TrackerSnapshot(
                hands: hands,
                armed: o["armed"] as? Bool ?? false,
                armedLeft: o["armed_left"] as? Double ?? 0,
                armProgress: o["arm_progress"] as? Double ?? 0,
                kill: o["kill"] as? Bool ?? false,
                pose: o["pose"] as? String ?? "",
                lastAction: o["last_action"] as? String ?? "",
                pinchOrigin: po,
                handSize: CGFloat(o["hand_size"] as? Double ?? 0.08),
                mirror: o["mirror"] as? Bool ?? true,
                updatedAt: Date()
            )
            DispatchQueue.main.async {
                self?.hudView.snapshot = snap
            }
        }.resume()
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = AppDelegate()
app.delegate = delegate
app.run()
