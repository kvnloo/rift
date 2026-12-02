# jarvis-input

The one narrow input sender for the jarvis gesture layer. It posts CGEvents (click, scroll,
move, key), so only one small binary needs the macOS Accessibility grant.

```
jarvis-input check                         # prints AXIsProcessTrusted; exit 0 trusted, 1 not
jarvis-input [--dry-run] click [left|right] [x y]
jarvis-input [--dry-run] scroll <dy> [dx]  # lines; -1000..1000
jarvis-input [--dry-run] move <x> <y>
jarvis-input [--dry-run] key <combo>       # ctrl+tab, cmd+shift+], cmd+1, alt+left ...
jarvis-input serve [--socket PATH]         # default $JARVIS_WM_STATE/input.sock, mode 0600
```

Socket protocol: one JSON object per line in, one JSON reply per line out.
`{"cmd":"click","button":"left","x":100,"y":200}`, `{"cmd":"scroll","dy":-3}`,
`{"cmd":"move","x":1,"y":2}`, `{"cmd":"key","combo":"ctrl+tab"}`, `{"cmd":"check"}`,
`{"cmd":"ping"}`. Add `"dry_run":true` to validate and log without posting.
Replies: `{"ok":true,...}` or `{"ok":false,"error":"killed|not_trusted|bad_request","detail":...}`.
The server rejects peers with a different uid. CLI exit codes: 0 ok, 2 bad request, 3 killed, 4 not trusted.

Gates on every request, in order:
1. **KILL**: while `$JARVIS_WM_STATE/KILL` exists (the same file `jarvisctl --kill` writes),
   everything is refused, including dry runs.
2. **parse**: unknown commands, modifiers, keys or bad numbers are rejected, and so are Cmd+Q, Cmd+W (with any modifiers) and Cmd+Opt+Esc: gestures never quit apps or close windows.
3. **trust**: nothing is posted unless `AXIsProcessTrusted()` is true. It never prompts.

Every request and its outcome is appended to `$JARVIS_WM_STATE/input.log` (JSON lines, ISO
timestamp). `JARVIS_WM_STATE` defaults to `~/.local/state/jarvis-wm`.

## Why a LaunchAgent

TCC charges Accessibility to the *responsible* process. A helper started from a terminal or an
agent inherits that parent's grant, or lack of one. Started by launchd
(`com.kvn.jarvis-input.plist.template`, rendered by `install.sh`), the helper is responsible for itself, so the grant is for exactly
the path in `JARVIS_INPUT_BIN` (default `~/.local/share/jarvis-wm/bin/jarvis-input`; set it in `.env.local`; identifier `com.kvn.jarvis-input`).

## Build, test, install

```
bash jarvis/input-helper/build.sh [OUT]          # swiftc + codesign -s - -i com.kvn.jarvis-input
clang -o /tmp/disclaim jarvis/input-helper/disclaim.c
bash jarvis/input-helper/test.sh OUT /tmp/disclaim   # no grant needed, never posts a real event
bash jarvis/input-helper/install.sh              # Studio only: bin-local + LaunchAgent bootstrap
```

`disclaim` runs each call as its own TCC-responsible process (the same mechanism Terminal uses),
so the tests see the untrusted state even when the calling terminal has Accessibility.

## Signing and the Accessibility grant

A plain ad-hoc signature's designated requirement is its cdhash, which changes on every rebuild
and silently drops the Accessibility grant. `build.sh` therefore signs ad-hoc with an explicit
identifier-only requirement:

```
codesign -s - -i com.kvn.jarvis-input -r='designated => identifier "com.kvn.jarvis-input"' -f OUT
codesign -dv -r- OUT    # ... designated => identifier "com.kvn.jarvis-input"
```

A rebuilt binary at the same path keeps the grant. Trade-off: no signer is bound, so any binary
signed with that identifier at that path would match. The path is user-writable only by you. For
signer binding, use a cert (e.g. a self-signed "Code Signing" cert in the login keychain:
`codesign -s "jarvis-local" -i com.kvn.jarvis-input -f`), which makes the requirement
identifier + certificate.

Socket JSON is strict: numeric fields accept JSON numbers (including 0 and 1) and reject
`true`/`false`; `dry_run`, when present, must be a JSON boolean (`"yes"`, `1`, `null` are
`bad_request`, never a real post).
