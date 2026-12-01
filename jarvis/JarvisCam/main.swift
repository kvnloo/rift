// JarvisCam: pinned camera panels + the gesture layer's OS hands.
//
//  * One always-on-top, non-activating, draggable panel per camera (S22, S25), shown on every
//    Space and over full-screen apps. Frames come from camhub (http://127.0.0.1:18790/<cam>).
//    Positions persist (frame autosave), so they survive restarts.
//  * HUD from the gesture tracker (http://127.0.0.1:18791/state): border green = armed,
//    grey = disarmed, red = KILL; hand skeleton drawn over the S22 view.
//  * Global kill switch hotkey Ctrl+Opt+Cmd+K toggles ~/.local/state/jarvis-wm/KILL (no permission needed).
//  * Loopback executor on 127.0.0.1:18792 (token in ~/.local/state/jarvis-wm/input.token):
//      GET  /status                        -> {ax, front, screen, kill}
//      POST /input {op: move|click|scroll|key|activate-next|activate-prev|activate, ...}
//    move/click/scroll/key post CGEvents and need Accessibility for THIS app. activate-* uses
//    NSWorkspace (no permission). Every op refuses while KILL exists.
import AppKit
import ApplicationServices
import Carbon.HIToolbox
import Foundation
import Network

let home = FileManager.default.homeDirectoryForCurrentUser
let stateDir = home.appendingPathComponent(".local/state/jarvis-wm")
let killFile = stateDir.appendingPathComponent("KILL")
let tokenFile = stateDir.appendingPathComponent("input.token")
let logFile = stateDir.appendingPathComponent("jarviscam.jsonl")
let hubBase = ProcessInfo.processInfo.environment["CAMHUB"] ?? "http://127.0.0.1:18790"
let trackerState = ProcessInfo.processInfo.environment["TRACKER_STATE"] ?? "http://127.0.0.1:18791/state"

func killEngaged() -> Bool { FileManager.default.fileExists(atPath: killFile.path) }

func logLine(_ d: [String: Any]) {
    var d = d
    d["t"] = Date().timeIntervalSince1970
    d["ts"] = ISO8601DateFormatter().string(from: Date())
    guard let j = try? JSONSerialization.data(withJSONObject: d), var s = String(data: j, encoding: .utf8) else { return }
    s += "\n"
    if let h = try? FileHandle(forWritingTo: logFile) { h.seekToEndOfFile(); h.write(s.data(using: .utf8)!); try? h.close() }
    else { try? s.write(to: logFile, atomically: true, encoding: .utf8) }
}

// MARK: - tracker HUD state

final class HUD {
    static let shared = HUD()
    var armed = false, armedLeft = 0.0, gesture = "", mode = "", fps = 0.0, trackerUp = false
    var hands: [[CGPoint]] = []
    var lastAction = ""
    func poll() {
        guard let url = URL(string: trackerState) else { return }
        var req = URLRequest(url: url); req.timeoutInterval = 0.5
        URLSession.shared.dataTask(with: req) { data, _, err in
            var up = false
            if err == nil, let data, let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                up = true
                let hs = (o["hands"] as? [[[Double]]] ?? []).map { $0.map { CGPoint(x: $0[0], y: $0[1]) } }
                DispatchQueue.main.async {
                    self.armed = o["armed"] as? Bool ?? false
                    self.armedLeft = o["armed_left"] as? Double ?? 0
                    self.gesture = o["pose"] as? String ?? ""
                    self.mode = o["mode"] as? String ?? ""
                    self.fps = o["fps"] as? Double ?? 0
                    self.lastAction = o["last_action"] as? String ?? ""
                    self.hands = hs
                }
            }
            DispatchQueue.main.async { self.trackerUp = up }
        }.resume()
    }
}

// MARK: - MJPEG view

final class CamView: NSView {
    let name: String
    let mirror: Bool
    var image: NSImage?
    var lastFrame = Date.distantPast
    var status = "connecting"
    init(name: String, mirror: Bool) { self.name = name; self.mirror = mirror; super.init(frame: .zero); wantsLayer = true }
    required init?(coder: NSCoder) { fatalError() }
    override var mouseDownCanMoveWindow: Bool { true }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.black.setFill(); bounds.fill()
        var imgRect = bounds
        if let image {
            let s = image.size, b = bounds.size
            let k = min(b.width / max(s.width, 1), b.height / max(s.height, 1))
            imgRect = NSRect(x: (b.width - s.width * k) / 2, y: (b.height - s.height * k) / 2, width: s.width * k, height: s.height * k)
            NSGraphicsContext.saveGraphicsState()
            if mirror {
                let t = NSAffineTransform(); t.translateX(by: bounds.width, yBy: 0); t.scaleX(by: -1, yBy: 1); t.concat()
            }
            image.draw(in: imgRect)
            NSGraphicsContext.restoreGraphicsState()
        }
        let hud = HUD.shared
        if name == "s22" && image != nil {
            // landmarks are normalized raw-image coords (y down); mirror x when the view is mirrored
            NSColor.systemGreen.withAlphaComponent(0.9).setFill()
            for hand in hud.hands {
                for p in hand {
                    let x = mirror ? 1 - p.x : p.x
                    let pt = NSPoint(x: imgRect.minX + x * imgRect.width, y: imgRect.maxY - p.y * imgRect.height)
                    NSBezierPath(ovalIn: NSRect(x: pt.x - 2.5, y: pt.y - 2.5, width: 5, height: 5)).fill()
                }
            }
        }
        // border = gesture state
        let killed = killEngaged()
        let color: NSColor = killed ? .systemRed : (hud.armed ? .systemGreen : .systemGray)
        color.setStroke()
        let border = NSBezierPath(rect: bounds.insetBy(dx: 1.5, dy: 1.5)); border.lineWidth = 3; border.stroke()
        // caption
        let age = Date().timeIntervalSince(lastFrame)
        var cap = name.uppercased()
        if age > 2 { cap += "  · \(status)" }
        if name == "s22" {
            cap += killed ? "  · KILL" : (hud.armed ? String(format: "  · ARMED %.0fs", hud.armedLeft) : (hud.trackerUp ? "  · disarmed" : "  · tracker off"))
            if !hud.gesture.isEmpty { cap += "  · \(hud.gesture)" }
        }
        let attrs: [NSAttributedString.Key: Any] = [.font: NSFont.monospacedSystemFont(ofSize: 10, weight: .semibold),
                                                    .foregroundColor: NSColor.white, .backgroundColor: NSColor.black.withAlphaComponent(0.55)]
        (cap as NSString).draw(at: NSPoint(x: 6, y: bounds.height - 16), withAttributes: attrs)
        if name == "s22" && !hud.lastAction.isEmpty {
            (hud.lastAction as NSString).draw(at: NSPoint(x: 6, y: 5), withAttributes: attrs)
        }
    }
}

final class MJPEGStream: NSObject, URLSessionDataDelegate {
    let url: URL
    weak var view: CamView?
    var buf = Data()
    var session: URLSession!
    var lastDraw = Date.distantPast
    init(url: URL, view: CamView) {
        self.url = url; self.view = view; super.init()
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 10; cfg.timeoutIntervalForResource = .infinity
        let q = OperationQueue(); q.maxConcurrentOperationCount = 1   // serial: one buffer, no races
        session = URLSession(configuration: cfg, delegate: self, delegateQueue: q)
        start()
    }
    func start() { buf = Data(); session.dataTask(with: url).resume() }
    func urlSession(_ s: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        buf.append(data)
        while true {
            guard let a = buf.range(of: Data([0xFF, 0xD8])) else { buf = Data(); return }
            guard let b = buf.range(of: Data([0xFF, 0xD9]), in: a.upperBound..<buf.endIndex) else {
                if a.lowerBound > buf.startIndex { buf = Data(buf[a.lowerBound...]) }
                if buf.count > 8 << 20 { buf = Data() }
                return
            }
            let jpg = Data(buf[a.lowerBound..<b.upperBound])
            buf = Data(buf[b.upperBound...])
            let now = Date()
            if now.timeIntervalSince(lastDraw) < 1.0 / 30 { continue }
            lastDraw = now
            if let img = NSImage(data: jpg) {
                DispatchQueue.main.async { [weak self] in
                    guard let v = self?.view else { return }
                    v.image = img; v.lastFrame = now; v.status = "live"; v.needsDisplay = true
                }
            }
        }
    }
    func urlSession(_ s: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        DispatchQueue.main.async { self.view?.status = "reconnecting"; self.view?.needsDisplay = true }
        DispatchQueue.global().asyncAfter(deadline: .now() + 1.0) { [weak self] in
            guard let self else { return }
            self.session.delegateQueue.addOperation { self.start() }
        }
    }
}

final class CamPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

func makePanel(name: String, mirror: Bool, defaultOrigin: NSPoint) -> (CamPanel, CamView, MJPEGStream) {
    let rect = NSRect(origin: defaultOrigin, size: NSSize(width: 288, height: 216))
    let p = CamPanel(contentRect: rect, styleMask: [.borderless, .nonactivatingPanel, .resizable], backing: .buffered, defer: false)
    p.level = .statusBar                  // above normal + floating windows, incl. kiosk/full-screen Chrome
    p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
    p.isMovableByWindowBackground = true  // drag anywhere on the video
    p.hidesOnDeactivate = false
    p.isFloatingPanel = true
    p.hasShadow = true
    p.minSize = NSSize(width: 120, height: 90)
    p.backgroundColor = .black
    let v = CamView(name: name, mirror: mirror)
    p.contentView = v
    p.setFrameAutosaveName("JarvisCam.\(name)")   // remembers drag/resize across restarts
    p.orderFrontRegardless()
    let s = MJPEGStream(url: URL(string: "\(hubBase)/\(name)")!, view: v)
    return (p, v, s)
}

// MARK: - OS executor (CGEvent needs Accessibility; activation does not)

enum Exec {
    static func cursor() -> CGPoint { CGEvent(source: nil)?.location ?? .zero }
    static func move(_ x: Double, _ y: Double) {
        CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: CGPoint(x: x, y: y), mouseButton: .left)?.post(tap: .cghidEventTap)
    }
    static func click() {
        let p = cursor()
        CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
        usleep(30_000)
        CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
    }
    static func scroll(_ dy: Int32, _ dx: Int32) {
        CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: dy, wheel2: dx, wheel3: 0)?.post(tap: .cghidEventTap)
    }
    static func key(_ code: CGKeyCode, ctrl: Bool, shift: Bool, cmd: Bool, opt: Bool) {
        var f = CGEventFlags()
        if ctrl { f.insert(.maskControl) }; if shift { f.insert(.maskShift) }; if cmd { f.insert(.maskCommand) }; if opt { f.insert(.maskAlternate) }
        for down in [true, false] {
            let e = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down); e?.flags = f; e?.post(tap: .cghidEventTap)
        }
    }
    static func regularApps() -> [NSRunningApplication] {
        NSWorkspace.shared.runningApplications
            .filter { $0.activationPolicy == .regular && !$0.isTerminated && $0.bundleURL != nil && $0.bundleIdentifier != Bundle.main.bundleIdentifier }
            .sorted { ($0.localizedName ?? "") < ($1.localizedName ?? "") }
    }
    static func activate(_ app: NSRunningApplication) {
        let cfg = NSWorkspace.OpenConfiguration(); cfg.activates = true
        NSWorkspace.shared.openApplication(at: app.bundleURL!, configuration: cfg) { _, _ in }
    }
    static func activateStep(_ step: Int) -> String {
        let apps = regularApps()
        guard !apps.isEmpty else { return "no apps" }
        let front = NSWorkspace.shared.frontmostApplication
        let i = apps.firstIndex { $0.processIdentifier == front?.processIdentifier } ?? -1
        let next = apps[((i + step) % apps.count + apps.count) % apps.count]
        activate(next)
        return next.localizedName ?? next.bundleIdentifier ?? "?"
    }
}

func statusDict() -> [String: Any] {
    let f = NSWorkspace.shared.frontmostApplication
    let scr = NSScreen.main?.frame ?? .zero
    return ["ax": AXIsProcessTrusted(), "kill": killEngaged(), "pid": getpid(),
            "front": ["name": f?.localizedName ?? "", "bundle": f?.bundleIdentifier ?? "", "pid": f?.processIdentifier ?? 0],
            "screen": ["w": scr.width, "h": scr.height],
            "apps": Exec.regularApps().map { $0.localizedName ?? "" }]
}

var panels: [(String, CamPanel, CamView)] = []

/// App capture (no Screen Recording): render each panel's own view to PNG, plus window-server
/// metadata (owner, layer, bounds; no titles/pixels of other apps) proving the panels sit on top.
func snapshot() -> [String: Any] {
    let dir = stateDir.appendingPathComponent("snapshots")
    try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    let stamp = ISO8601DateFormatter().string(from: Date()).replacingOccurrences(of: ":", with: "")
    var files: [String] = [], ps: [[String: Any]] = []
    for (name, p, v) in panels {
        if let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) {
            v.cacheDisplay(in: v.bounds, to: rep)
            let f = dir.appendingPathComponent("\(stamp)-\(name).png")
            if let png = rep.representation(using: .png, properties: [:]), (try? png.write(to: f)) != nil { files.append(f.path) }
        }
        ps.append(["name": name, "window_number": p.windowNumber, "frame": NSStringFromRect(p.frame), "level": p.level.rawValue,
                   "visible": p.isVisible, "on_active_space": p.isOnActiveSpace,
                   "last_frame_age_s": Date().timeIntervalSince(v.lastFrame), "status": v.status])
    }
    let info = (CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]) ?? []
    let wins = info.prefix(14).map { w -> [String: Any] in
        ["owner": w[kCGWindowOwnerName as String] ?? "", "layer": w[kCGWindowLayer as String] ?? 0,
         "number": w[kCGWindowNumber as String] ?? 0, "bounds": w[kCGWindowBounds as String] ?? [:]]
    }
    return ["files": files, "panels": ps, "window_stack_front_to_back": wins, "ts": ISO8601DateFormatter().string(from: Date())]
}

func handleInput(_ o: [String: Any]) -> (Int, [String: Any]) {
    if killEngaged() { return (423, ["ok": false, "why": "kill switch engaged"]) }
    let op = o["op"] as? String ?? ""
    let needsAX: Set<String> = ["move", "click", "scroll", "key"]
    if needsAX.contains(op) && !AXIsProcessTrusted() {
        return (403, ["ok": false, "why": "accessibility not granted to \(Bundle.main.bundlePath)"])
    }
    var res: [String: Any] = ["ok": true, "op": op]
    switch op {
    case "move": Exec.move(o["x"] as? Double ?? 0, o["y"] as? Double ?? 0)
    case "click": Exec.click(); res["at"] = ["x": Exec.cursor().x, "y": Exec.cursor().y]
    case "scroll": Exec.scroll(Int32(o["dy"] as? Double ?? 0), Int32(o["dx"] as? Double ?? 0))
    case "key":
        Exec.key(CGKeyCode(o["code"] as? Int ?? 0), ctrl: o["ctrl"] as? Bool ?? false, shift: o["shift"] as? Bool ?? false,
                 cmd: o["cmd"] as? Bool ?? false, opt: o["opt"] as? Bool ?? false)
    case "activate-next": res["activated"] = DispatchQueue.main.sync { Exec.activateStep(1) }
    case "activate-prev": res["activated"] = DispatchQueue.main.sync { Exec.activateStep(-1) }
    case "activate":
        let want = (o["name"] as? String ?? "").lowercased()
        if let app = Exec.regularApps().first(where: { ($0.localizedName ?? "").lowercased().contains(want) || ($0.bundleIdentifier ?? "").lowercased() == want }) {
            DispatchQueue.main.sync { Exec.activate(app) }; res["activated"] = app.localizedName ?? ""
        } else { return (404, ["ok": false, "why": "no running app matches \(want)"]) }
    default: return (400, ["ok": false, "why": "unknown op \(op)"])
    }
    logLine(["src": "executor", "op": op, "req": o.filter { $0.key != "token" }, "res": res])
    return (200, res)
}

// MARK: - tiny loopback HTTP server

final class Server {
    let token: String
    var listener: NWListener!
    init(port: UInt16, token: String) throws {
        self.token = token
        let params = NWParameters.tcp
        params.requiredLocalEndpoint = NWEndpoint.hostPort(host: "127.0.0.1", port: NWEndpoint.Port(rawValue: port)!)
        params.allowLocalEndpointReuse = true
        listener = try NWListener(using: params)
        listener.newConnectionHandler = { [weak self] c in self?.serve(c) }
        listener.start(queue: DispatchQueue(label: "jarviscam.http"))
    }
    func serve(_ c: NWConnection) {
        c.start(queue: DispatchQueue(label: "jarviscam.conn"))
        var acc = Data()
        func readMore() {
            c.receive(minimumIncompleteLength: 1, maximumLength: 65536) { data, _, done, err in
                if let data { acc.append(data) }
                if let hdrEnd = acc.range(of: Data("\r\n\r\n".utf8)) {
                    let head = String(data: acc.subdata(in: acc.startIndex..<hdrEnd.lowerBound), encoding: .utf8) ?? ""
                    let len = head.split(separator: "\r\n").first { $0.lowercased().hasPrefix("content-length:") }
                        .flatMap { Int($0.split(separator: ":")[1].trimmingCharacters(in: .whitespaces)) } ?? 0
                    if acc.count - hdrEnd.upperBound >= len {
                        let body = acc.subdata(in: hdrEnd.upperBound..<(hdrEnd.upperBound + len))
                        self.respond(c, head: head, body: body); return
                    }
                }
                if done || err != nil || acc.count > 1 << 20 { c.cancel(); return }
                readMore()
            }
        }
        readMore()
    }
    func respond(_ c: NWConnection, head: String, body: Data) {
        let line = head.split(separator: "\r\n").first.map(String.init) ?? ""
        let parts = line.split(separator: " ")
        let method = parts.first.map(String.init) ?? "", path = parts.count > 1 ? String(parts[1]) : "/"
        var code = 404, out: [String: Any] = ["ok": false]
        if method == "GET" && path == "/status" {
            code = 200; out = DispatchQueue.main.sync { statusDict() }
        } else if method == "GET" && path == "/snapshot" {
            code = 200; out = DispatchQueue.main.sync { snapshot() }
        } else if method == "POST" && path == "/input" {
            let o = (try? JSONSerialization.jsonObject(with: body) as? [String: Any]) ?? [:]
            if (o["token"] as? String) != token { code = 401; out = ["ok": false, "why": "bad token"] }
            else { (code, out) = handleInput(o) }
        }
        let js = (try? JSONSerialization.data(withJSONObject: out)) ?? Data()
        var resp = Data("HTTP/1.1 \(code) X\r\nContent-Type: application/json\r\nContent-Length: \(js.count)\r\nConnection: close\r\n\r\n".utf8)
        resp.append(js)
        c.send(content: resp, completion: .contentProcessed { _ in c.cancel() })
    }
}

// MARK: - kill hotkey (Carbon, no permission)

var hotKeyRef: EventHotKeyRef?
func installKillHotkey() {
    var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
    InstallEventHandler(GetApplicationEventTarget(), { _, _, _ in
        if killEngaged() { try? FileManager.default.removeItem(at: killFile); logLine(["src": "hotkey", "kill": false]) }
        else {
            try? "\(Date().timeIntervalSince1970)".write(to: killFile, atomically: true, encoding: .utf8)
            try? FileManager.default.removeItem(at: stateDir.appendingPathComponent("armed"))
            logLine(["src": "hotkey", "kill": true])
        }
        NSSound.beep()
        return noErr
    }, 1, &spec, nil, nil)
    let id = EventHotKeyID(signature: OSType(0x4A525653), id: 1)   // 'JRVS'
    RegisterEventHotKey(UInt32(kVK_ANSI_K), UInt32(controlKey | optionKey | cmdKey), id, GetApplicationEventTarget(), 0, &hotKeyRef)
}

// MARK: - main

final class AppDelegate: NSObject, NSApplicationDelegate {
    var keep: [Any] = []
    func applicationDidFinishLaunching(_ n: Notification) {
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: tokenFile.path) {
            let t = (0..<32).map { _ in String(format: "%02x", UInt8.random(in: 0...255)) }.joined()
            FileManager.default.createFile(atPath: tokenFile.path, contents: Data(t.utf8), attributes: [.posixPermissions: 0o600])
        }
        let token = (try? String(contentsOf: tokenFile, encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let vf = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let a = makePanel(name: "s22", mirror: true, defaultOrigin: NSPoint(x: vf.maxX - 300, y: vf.maxY - 228))
        let b = makePanel(name: "s25", mirror: false, defaultOrigin: NSPoint(x: vf.maxX - 300, y: vf.maxY - 456))
        keep = [a.0, a.1, a.2, b.0, b.1, b.2]
        panels = [("s22", a.0, a.1), ("s25", b.0, b.1)]
        do { keep.append(try Server(port: 18792, token: token)) } catch { logLine(["src": "server", "error": "\(error)"]) }
        installKillHotkey()
        Timer.scheduledTimer(withTimeInterval: 1.0 / 15, repeats: true) { _ in
            HUD.shared.poll()
            a.1.needsDisplay = true; b.1.needsDisplay = true
            // re-assert pinning (some full-screen transitions demote panels)
            for p in [a.0, b.0] where !p.isVisible || p.level != .statusBar { p.level = .statusBar; p.orderFrontRegardless() }
        }
        logLine(["src": "start", "ax": AXIsProcessTrusted(), "bundle": Bundle.main.bundlePath])
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)   // no Dock icon, never steals focus
let delegate = AppDelegate()
app.delegate = delegate
app.run()
