// jarvis-input: the narrow input sender for the jarvis gesture layer.
//
// One small binary that posts CGEvents (click, scroll, move, key) so that exactly one
// path needs the macOS Accessibility grant. Gates, in order, on every request:
//   1. KILL  : while $JARVIS_WM_STATE/KILL exists, refuse everything (same file as jarvisctl).
//   2. parse : reject unknown commands or bad arguments.
//   3. trust : refuse to post unless AXIsProcessTrusted() is true. It never prompts.
// Every request and its outcome goes to $JARVIS_WM_STATE/input.log with an ISO timestamp.
// "dry_run" (JSON) or --dry-run (CLI) runs gates 1-2 and logs, without posting.
//
// Usage:
//   jarvis-input check
//   jarvis-input [--dry-run] click [left|right] [x y]
//   jarvis-input [--dry-run] scroll <dy> [dx]
//   jarvis-input [--dry-run] move <x> <y>
//   jarvis-input [--dry-run] key <combo>          e.g. ctrl+tab, cmd+shift+], cmd+1
//   jarvis-input serve [--socket PATH]            newline JSON, one reply line per request
//
// Socket requests: {"cmd":"click","button":"left","x":100,"y":200}
//                  {"cmd":"scroll","dy":-3,"dx":0} {"cmd":"move","x":1,"y":2}
//                  {"cmd":"key","combo":"ctrl+tab"} {"cmd":"check"} {"cmd":"ping"}
// Replies:         {"ok":true,...} or {"ok":false,"error":"killed|not_trusted|bad_request","detail":...}

import ApplicationServices
import Foundation

// MARK: - State paths

let stateDir: String = {
    if let s = ProcessInfo.processInfo.environment["JARVIS_WM_STATE"], !s.isEmpty { return s }
    return NSHomeDirectory() + "/.local/state/jarvis-wm"
}()
let killPath = stateDir + "/KILL"
let logPath = stateDir + "/input.log"

func killed() -> Bool { FileManager.default.fileExists(atPath: killPath) }

func trusted() -> Bool {
    // Plain AXIsProcessTrusted never shows a prompt (unlike ...WithOptions + prompt=true).
    AXIsProcessTrusted()
}

let isoFormatter: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return f
}()

func log(_ fields: [String: Any]) {
    var rec = fields
    rec["ts"] = isoFormatter.string(from: Date())
    rec["pid"] = Int(getpid())
    guard let data = try? JSONSerialization.data(withJSONObject: rec, options: [.sortedKeys]) else { return }
    try? FileManager.default.createDirectory(atPath: stateDir, withIntermediateDirectories: true)
    if !FileManager.default.fileExists(atPath: logPath) {
        FileManager.default.createFile(atPath: logPath, contents: nil, attributes: [.posixPermissions: 0o600])
    }
    guard let h = FileHandle(forWritingAtPath: logPath) else { return }
    h.seekToEndOfFile()
    h.write(data)
    h.write(Data("\n".utf8))
    h.closeFile()
}

// MARK: - Commands

enum Button: String { case left, right }

enum Command {
    case click(Button, CGPoint?)
    case scroll(dy: Int32, dx: Int32)
    case move(CGPoint)
    case key(code: CGKeyCode, flags: CGEventFlags, combo: String)
    case check
    case ping

    var name: String {
        switch self {
        case .click: return "click"
        case .scroll: return "scroll"
        case .move: return "move"
        case .key: return "key"
        case .check: return "check"
        case .ping: return "ping"
        }
    }
    var postsEvents: Bool {
        switch self {
        case .check, .ping: return false
        default: return true
        }
    }
}

struct BadRequest: Error { let detail: String }

// ANSI virtual key codes (HIToolbox Events.h).
let keyCodes: [String: CGKeyCode] = [
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26,
    "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35,
    "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45,
    "m": 46, ".": 47, "`": 50,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53, "forwarddelete": 117, "home": 115, "end": 119,
    "pageup": 116, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "plus": 24, "minus": 27,
]

let modifierFlags: [String: CGEventFlags] = [
    "cmd": .maskCommand, "command": .maskCommand,
    "ctrl": .maskControl, "control": .maskControl,
    "shift": .maskShift,
    "alt": .maskAlternate, "opt": .maskAlternate, "option": .maskAlternate,
    "fn": .maskSecondaryFn,
]

func parseCombo(_ combo: String) throws -> Command {
    let raw = combo.lowercased().trimmingCharacters(in: .whitespaces)
    guard !raw.isEmpty else { throw BadRequest(detail: "empty key combo") }
    // Split on "+" but allow a literal "+" key at the end ("cmd++").
    var parts = raw.components(separatedBy: "+")
    if raw.hasSuffix("++") { parts = Array(parts.dropLast(2)) + ["plus"] }
    guard let keyName = parts.last, !keyName.isEmpty else { throw BadRequest(detail: "no key in combo '\(combo)'") }
    var flags: CGEventFlags = []
    for m in parts.dropLast() {
        guard let f = modifierFlags[m] else { throw BadRequest(detail: "unknown modifier '\(m)' in '\(combo)'") }
        flags.insert(f)
    }
    guard let code = keyCodes[keyName] else { throw BadRequest(detail: "unknown key '\(keyName)' in '\(combo)'") }
    // Never quit apps or close windows: Cmd+Q / Cmd+W (with any other modifiers) and Cmd+Opt+Esc
    // (Force Quit). Kevin's game window (Bending Game Chrome, CDP 9333) must stay up; gestures switch
    // tabs and windows, they don't close them.
    if flags.contains(.maskCommand) && (keyName == "q" || keyName == "w" ||
        ((keyName == "escape" || keyName == "esc") && flags.contains(.maskAlternate))) {
        throw BadRequest(detail: "refused: '\(combo)' quits an app or closes a window")
    }
    return .key(code: code, flags: flags, combo: raw)
}

/// JSON booleans and numbers both bridge to NSNumber, and `any is Bool` is true for NSNumber 0/1,
/// so tell them apart by CoreFoundation type: CFBoolean is a boolean, everything else a number.
func isJSONBool(_ any: Any?) -> Bool {
    guard let n = any as? NSNumber else { return false }
    return CFGetTypeID(n) == CFBooleanGetTypeID()
}

func num(_ any: Any?, _ field: String) throws -> Double {
    if let n = any as? NSNumber, !isJSONBool(n) { return n.doubleValue }
    throw BadRequest(detail: "'\(field)' must be a number")
}

/// "dry_run" absent -> false. Present -> must be a real JSON boolean; anything else ("yes", 1, null)
/// is a bad request, never a silent fallback to a real post.
func dryRunFlag(_ obj: [String: Any]?) -> Result<Bool, BadRequest> {
    guard let obj = obj, let v = obj["dry_run"] else { return .success(false) }
    if let n = v as? NSNumber, isJSONBool(n) { return .success(n.boolValue) }
    return .failure(BadRequest(detail: "'dry_run' must be true or false"))
}

func parseJSON(_ obj: [String: Any]) throws -> Command {
    guard let cmd = obj["cmd"] as? String else { throw BadRequest(detail: "missing string field 'cmd'") }
    switch cmd {
    case "click":
        let bname = (obj["button"] as? String) ?? "left"
        guard let b = Button(rawValue: bname) else { throw BadRequest(detail: "button must be left|right") }
        let hasX = obj["x"] != nil, hasY = obj["y"] != nil
        if hasX != hasY { throw BadRequest(detail: "click needs both x and y, or neither") }
        if hasX { return .click(b, CGPoint(x: try num(obj["x"], "x"), y: try num(obj["y"], "y"))) }
        return .click(b, nil)
    case "scroll":
        let dy = try num(obj["dy"], "dy")
        let dx = obj["dx"] == nil ? 0 : try num(obj["dx"], "dx")
        return .scroll(dy: try clampInt(dy, "dy"), dx: try clampInt(dx, "dx"))
    case "move":
        return .move(CGPoint(x: try num(obj["x"], "x"), y: try num(obj["y"], "y")))
    case "key":
        guard let c = obj["combo"] as? String else { throw BadRequest(detail: "key needs string 'combo'") }
        return try parseCombo(c)
    case "check": return .check
    case "ping": return .ping
    default: throw BadRequest(detail: "unknown cmd '\(cmd)'")
    }
}

func clampInt(_ v: Double, _ field: String) throws -> Int32 {
    guard v.isFinite, abs(v) <= 1000, v == v.rounded() else { throw BadRequest(detail: "'\(field)' must be an integer in -1000...1000") }
    return Int32(v)
}

func parseArgs(_ args: [String]) throws -> Command {
    guard let cmd = args.first else { throw BadRequest(detail: "no command") }
    let rest = Array(args.dropFirst())
    func d(_ s: String, _ f: String) throws -> Double {
        guard let v = Double(s) else { throw BadRequest(detail: "'\(f)' must be a number, got '\(s)'") }
        return v
    }
    switch cmd {
    case "click":
        var r = rest
        var b = Button.left
        if let first = r.first, let bb = Button(rawValue: first) { b = bb; r.removeFirst() }
        switch r.count {
        case 0: return .click(b, nil)
        case 2: return .click(b, CGPoint(x: try d(r[0], "x"), y: try d(r[1], "y")))
        default: throw BadRequest(detail: "usage: click [left|right] [x y]")
        }
    case "scroll":
        guard rest.count == 1 || rest.count == 2 else { throw BadRequest(detail: "usage: scroll <dy> [dx]") }
        let dy = try clampInt(try d(rest[0], "dy"), "dy")
        let dx = rest.count == 2 ? try clampInt(try d(rest[1], "dx"), "dx") : 0
        return .scroll(dy: dy, dx: dx)
    case "move":
        guard rest.count == 2 else { throw BadRequest(detail: "usage: move <x> <y>") }
        return .move(CGPoint(x: try d(rest[0], "x"), y: try d(rest[1], "y")))
    case "key":
        guard rest.count == 1 else { throw BadRequest(detail: "usage: key <combo>") }
        return try parseCombo(rest[0])
    case "check": return .check
    default: throw BadRequest(detail: "unknown command '\(cmd)'")
    }
}

// MARK: - Posting

func currentMouse() -> CGPoint { CGEvent(source: nil)?.location ?? .zero }

func post(_ c: Command) {
    let src = CGEventSource(stateID: .hidSystemState)
    let tap = CGEventTapLocation.cghidEventTap
    switch c {
    case let .click(b, p):
        let at = p ?? currentMouse()
        let (down, up, mb): (CGEventType, CGEventType, CGMouseButton) =
            b == .left ? (.leftMouseDown, .leftMouseUp, .left) : (.rightMouseDown, .rightMouseUp, .right)
        if p != nil { CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: at, mouseButton: mb)?.post(tap: tap) }
        CGEvent(mouseEventSource: src, mouseType: down, mouseCursorPosition: at, mouseButton: mb)?.post(tap: tap)
        CGEvent(mouseEventSource: src, mouseType: up, mouseCursorPosition: at, mouseButton: mb)?.post(tap: tap)
    case let .scroll(dy, dx):
        CGEvent(scrollWheelEvent2Source: src, units: .line, wheelCount: 2, wheel1: dy, wheel2: dx, wheel3: 0)?.post(tap: tap)
    case let .move(p):
        CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left)?.post(tap: tap)
    case let .key(code, flags, _):
        for down in [true, false] {
            let e = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: down)
            e?.flags = flags
            e?.post(tap: tap)
        }
    case .check, .ping:
        break
    }
}

func describe(_ c: Command) -> [String: Any] {
    switch c {
    case let .click(b, p):
        var d: [String: Any] = ["cmd": "click", "button": b.rawValue]
        if let p = p { d["x"] = p.x; d["y"] = p.y }
        return d
    case let .scroll(dy, dx): return ["cmd": "scroll", "dy": Int(dy), "dx": Int(dx)]
    case let .move(p): return ["cmd": "move", "x": p.x, "y": p.y]
    case let .key(code, flags, combo): return ["cmd": "key", "combo": combo, "keycode": Int(code), "flags": Int(flags.rawValue)]
    case .check: return ["cmd": "check"]
    case .ping: return ["cmd": "ping"]
    }
}

/// Runs the gates and (maybe) posts. Returns the reply object. Logs every call.
func handle(parse: () throws -> Command, dryRun: Bool, via: String, raw: String) -> [String: Any] {
    var reply: [String: Any]
    var logRec: [String: Any] = ["via": via, "dry_run": dryRun]
    if killed() {
        reply = ["ok": false, "error": "killed", "detail": "kill switch present: \(killPath)"]
        logRec["request"] = raw
    } else {
        do {
            let c = try parse()
            logRec.merge(describe(c)) { a, _ in a }
            switch c {
            case .ping:
                reply = ["ok": true, "pong": true]
            case .check:
                reply = ["ok": true, "trusted": trusted()]
            default:
                if dryRun {
                    reply = ["ok": true, "dry_run": true, "parsed": describe(c)]
                } else if !trusted() {
                    reply = ["ok": false, "error": "not_trusted", "detail": "Accessibility not granted to \(CommandLine.arguments[0])"]
                } else {
                    post(c)
                    reply = ["ok": true, "posted": describe(c)]
                }
            }
        } catch let e as BadRequest {
            reply = ["ok": false, "error": "bad_request", "detail": e.detail]
            logRec["request"] = raw
        } catch {
            reply = ["ok": false, "error": "bad_request", "detail": "\(error)"]
            logRec["request"] = raw
        }
    }
    logRec["ok"] = reply["ok"]
    if let e = reply["error"] { logRec["error"] = e }
    log(logRec)
    return reply
}

func jsonLine(_ obj: [String: Any]) -> String {
    let data = (try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])) ?? Data("{\"ok\":false}".utf8)
    return String(decoding: data, as: UTF8.self)
}

// MARK: - Socket server

func serve(socketPath: String) -> Int32 {
    let dir = (socketPath as NSString).deletingLastPathComponent
    try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
    unlink(socketPath)
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    guard fd >= 0 else { perror("socket"); return 2 }
    var addr = sockaddr_un()
    addr.sun_family = sa_family_t(AF_UNIX)
    let maxLen = MemoryLayout.size(ofValue: addr.sun_path)
    guard socketPath.utf8.count < maxLen else { fputs("socket path too long\n", stderr); return 2 }
    withUnsafeMutablePointer(to: &addr.sun_path) { p in
        p.withMemoryRebound(to: CChar.self, capacity: maxLen) { _ = strncpy($0, socketPath, maxLen - 1) }
    }
    let old = umask(0o177)  // socket file created 0600
    let rc = withUnsafePointer(to: &addr) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
    }
    umask(old)
    guard rc == 0 else { perror("bind"); return 2 }
    chmod(socketPath, 0o600)
    guard listen(fd, 8) == 0 else { perror("listen"); return 2 }
    signal(SIGPIPE, SIG_IGN)
    log(["event": "serve_start", "socket": socketPath, "trusted": trusted(), "binary": CommandLine.arguments[0]])
    fputs("jarvis-input serving on \(socketPath) (trusted=\(trusted()))\n", stderr)
    let myUID = getuid()
    while true {
        let c = accept(fd, nil, nil)
        if c < 0 { if errno == EINTR { continue }; perror("accept"); continue }
        var euid: uid_t = 0, egid: gid_t = 0
        if getpeereid(c, &euid, &egid) != 0 || euid != myUID {
            log(["event": "reject_peer", "peer_uid": Int(euid)])
            close(c); continue
        }
        // One client at a time keeps ordering strict; gestures are low-rate.
        serveClient(c)
        close(c)
    }
}

func serveClient(_ c: Int32) {
    var buf = Data()
    var chunk = [UInt8](repeating: 0, count: 4096)
    while true {
        let n = read(c, &chunk, chunk.count)
        if n <= 0 { return }
        buf.append(contentsOf: chunk[0..<n])
        if buf.count > 65536 { _ = writeLine(c, jsonLine(["ok": false, "error": "bad_request", "detail": "line too long"])); return }
        while let nl = buf.firstIndex(of: 0x0A) {
            let lineData = buf[buf.startIndex..<nl]
            buf.removeSubrange(buf.startIndex...nl)
            let line = String(decoding: lineData, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
            if line.isEmpty { continue }
            let obj = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any]
            let dryFlag = dryRunFlag(obj)
            // An invalid dry_run is treated as dry (fail safe) and the parse step rejects it.
            let dry: Bool = { if case .success(let b) = dryFlag { return b }; return true }()
            let reply = handle(parse: {
                guard let obj = obj else { throw BadRequest(detail: "not a JSON object") }
                if case .failure(let e) = dryFlag { throw e }
                return try parseJSON(obj)
            }, dryRun: dry, via: "socket", raw: line)
            if !writeLine(c, jsonLine(reply)) { return }
        }
    }
}

func writeLine(_ c: Int32, _ s: String) -> Bool {
    let bytes = Array((s + "\n").utf8)
    var off = 0
    while off < bytes.count {
        let n = bytes[off...].withUnsafeBufferPointer { write(c, $0.baseAddress, $0.count) }
        if n <= 0 { return false }
        off += n
    }
    return true
}

// MARK: - Main

func usage() -> Never {
    fputs("""
    usage: jarvis-input check
           jarvis-input [--dry-run] click [left|right] [x y]
           jarvis-input [--dry-run] scroll <dy> [dx]
           jarvis-input [--dry-run] move <x> <y>
           jarvis-input [--dry-run] key <combo>
           jarvis-input serve [--socket PATH]
    state dir: \(stateDir) (override with JARVIS_WM_STATE)

    """, stderr)
    exit(64)
}

var args = Array(CommandLine.arguments.dropFirst())
if args.isEmpty || args.first == "-h" || args.first == "--help" { usage() }

if args.first == "check" {
    let t = trusted()
    let k = killed()
    print("AXIsProcessTrusted=\(t) kill=\(k) binary=\(CommandLine.arguments[0])")
    log(["via": "cli", "cmd": "check", "trusted": t, "ok": true])
    exit(t ? 0 : 1)
}

if args.first == "serve" {
    var path = stateDir + "/input.sock"
    if args.count == 3, args[1] == "--socket" { path = (args[2] as NSString).expandingTildeInPath }
    else if args.count != 1 { usage() }
    exit(serve(socketPath: path))
}

var dryRun = false
if args.first == "--dry-run" { dryRun = true; args.removeFirst() }
let reply = handle(parse: { try parseArgs(args) }, dryRun: dryRun, via: "cli", raw: args.joined(separator: " "))
print(jsonLine(reply))
if reply["ok"] as? Bool == true { exit(0) }
switch reply["error"] as? String {
case "killed": exit(3)
case "not_trusted": exit(4)
default: exit(2)
}
