#!/bin/bash
# Behaviour tests that need NO Accessibility grant and never post a real event.
# Every posting request is either dry-run, KILL-refused, or sent only when `check` says untrusted.
# usage: test.sh <path-to-jarvis-input> [path-to-disclaim]
#   With disclaim (built from disclaim.c), every call runs as its own TCC-responsible process,
#   so the result does not depend on the caller's (terminal's) Accessibility grant.
set -uo pipefail
bin="${1:?usage: test.sh <jarvis-input binary> [disclaim helper]}"
wrap=()
[[ -n "${2:-}" ]] && wrap=("$2")
J() { if [[ ${#wrap[@]} -gt 0 ]]; then "${wrap[@]}" "$bin" "$@"; else "$bin" "$@"; fi; }  # bash 3.2: empty array + set -u
state="$(mktemp -d "${TMPDIR:-/tmp}/jarvis-input-test.XXXXXX")"
export JARVIS_WM_STATE="$state"
fail=0
pass=0
ok()   { pass=$((pass+1)); echo "PASS $1"; }
bad()  { fail=$((fail+1)); echo "FAIL $1 :: $2"; }
expect() { # name want_exit want_substring cmd...
  local name="$1" want="$2" sub="$3"; shift 3
  local out; out="$("$@" 2>&1)"; local rc=$?
  if [[ $rc -eq $want && "$out" == *"$sub"* ]]; then ok "$name"; else bad "$name" "rc=$rc out=$out"; fi
}

# 1. check: untrusted -> prints false, exit 1
out="$(J check)"; rc=$?
echo "check -> $out (exit $rc)"
if [[ $rc -eq 1 && "$out" == *"AXIsProcessTrusted=false"* ]]; then ok "check untrusted exit 1"; trusted=0
elif [[ $rc -eq 0 ]]; then echo "NOTE trusted here: skipping not_trusted tests so nothing real is posted"; trusted=1
else bad "check" "$out"; trusted=0; fi

# 2. CLI parsing (dry-run never posts)
expect "dry click default"      0 '"button":"left"'        J --dry-run click
expect "dry click right xy"     0 '"button":"right"'       J --dry-run click right 10 20
expect "dry scroll"             0 '"dy":-3'                J --dry-run scroll -3
expect "dry scroll dx"          0 '"dx":2'                 J --dry-run scroll 1 2
expect "dry move"               0 '"cmd":"move"'           J --dry-run move 5 6
expect "dry key ctrl+tab"       0 '"keycode":48'           J --dry-run key ctrl+tab
expect "dry key cmd+shift+]"    0 '"keycode":30'           J --dry-run key 'cmd+shift+]'
expect "bad modifier"           2 'unknown modifier'       J --dry-run key hyper+a
expect "bad key"                2 'unknown key'            J --dry-run key ctrl+nope
expect "refuse cmd+q"           2 'refused'                J --dry-run key cmd+q
expect "refuse cmd+shift+w"     2 'refused'                J --dry-run key cmd+shift+w
expect "refuse cmd+opt+esc"     2 'refused'                J --dry-run key cmd+opt+escape
expect "click one coord"        2 'usage: click'           J --dry-run click 10
expect "scroll huge"            2 'integer in -1000'       J --dry-run scroll 5000
expect "unknown command"        2 'unknown command'        J --dry-run launch

# 3. untrusted refusal (only when untrusted, so this cannot post)
if [[ $trusted -eq 0 ]]; then
  expect "not_trusted click"    4 'not_trusted'            J click
  expect "not_trusted key"      4 'not_trusted'            J key ctrl+tab
fi

# 4. KILL refuses everything, even dry-run
touch "$state/KILL"
expect "KILL click"             3 '"error":"killed"'       J click
expect "KILL dry scroll"        3 '"error":"killed"'       J --dry-run scroll 1
expect "KILL key"               3 '"error":"killed"'       J key ctrl+tab
rm -f "$state/KILL"
expect "after KILL removed"     0 '"ok":true'              J --dry-run move 1 1

# 5. socket: 0600, newline JSON, one reply per line
sock="$state/input.sock"
J serve --socket "$sock" 2>"$state/serve.err" &
spid=$!
for _ in $(seq 50); do [[ -S "$sock" ]] && break; sleep 0.1; done
mode="$(stat -f '%Lp' "$sock" 2>/dev/null)"
[[ "$mode" == "600" ]] && ok "socket mode 0600" || bad "socket mode" "mode=$mode"
reqs='{"cmd":"ping"}
{"cmd":"check"}
{"cmd":"click","button":"right","x":10,"y":20,"dry_run":true}
{"cmd":"scroll","dy":-2,"dry_run":true}
{"cmd":"key","combo":"cmd+shift+]","dry_run":true}
not json
{"cmd":"click","x":1,"dry_run":true}
{"cmd":"key","combo":"hyper+a","dry_run":true}
{"cmd":"warp","dry_run":true}'
if [[ $trusted -eq 0 ]]; then reqs="$reqs"$'\n''{"cmd":"key","combo":"ctrl+tab"}'; fi
replies="$(printf '%s\n' "$reqs" | nc -U -w 2 "$sock")"
echo "--- socket replies"; echo "$replies"; echo "---"
n_req=$(printf '%s\n' "$reqs" | wc -l | tr -d ' ')
n_rep=$(printf '%s\n' "$replies" | grep -c .)
[[ $n_req -eq $n_rep ]] && ok "one reply per line ($n_rep)" || bad "reply count" "$n_req req vs $n_rep rep"
line() { printf '%s\n' "$replies" | sed -n "${1}p"; }
[[ "$(line 1)" == *'"pong":true'* ]] && ok "sock ping" || bad "sock ping" "$(line 1)"
[[ "$(line 2)" == *'"trusted":'* ]] && ok "sock check" || bad "sock check" "$(line 2)"
[[ "$(line 3)" == *'"dry_run":true'*'"button":"right"'* || "$(line 3)" == *'"button":"right"'*'"dry_run":true'* ]] && ok "sock dry click" || bad "sock dry click" "$(line 3)"
[[ "$(line 4)" == *'"dy":-2'* ]] && ok "sock dry scroll" || bad "sock dry scroll" "$(line 4)"
[[ "$(line 5)" == *'"keycode":30'* ]] && ok "sock dry key" || bad "sock dry key" "$(line 5)"
[[ "$(line 6)" == *'not a JSON object'* ]] && ok "sock bad json" || bad "sock bad json" "$(line 6)"
[[ "$(line 7)" == *'both x and y'* ]] && ok "sock half coords" || bad "sock half coords" "$(line 7)"
[[ "$(line 8)" == *'unknown modifier'* ]] && ok "sock bad modifier" || bad "sock bad modifier" "$(line 8)"
[[ "$(line 9)" == *"unknown cmd"* ]] && ok "sock unknown cmd" || bad "sock unknown cmd" "$(line 9)"
if [[ $trusted -eq 0 ]]; then [[ "$(line 10)" == *'not_trusted'* ]] && ok "sock not_trusted" || bad "sock not_trusted" "$(line 10)"; fi

# 5b. JSON 0/1 are numbers, true/false are not; dry_run must be a real boolean.
# All numeric cases are dry_run:true. Malformed dry_run cases are sent only while untrusted,
# so even a regression that ignored dry_run could not post a real event.
reqs2='{"cmd":"scroll","dy":1,"dry_run":true}
{"cmd":"scroll","dy":0,"dx":1,"dry_run":true}
{"cmd":"move","x":1,"y":0,"dry_run":true}
{"cmd":"click","x":0,"y":1,"dry_run":true}
{"cmd":"scroll","dy":true,"dry_run":true}
{"cmd":"move","x":false,"y":1,"dry_run":true}'
if [[ $trusted -eq 0 ]]; then reqs2="$reqs2"$'\n''{"cmd":"move","x":5,"y":5,"dry_run":"yes"}
{"cmd":"move","x":5,"y":5,"dry_run":1}
{"cmd":"move","x":5,"y":5,"dry_run":0}
{"cmd":"move","x":5,"y":5,"dry_run":null}
{"cmd":"scroll","dy":1,"dry_run":false}'; fi
replies2="$(printf '%s\n' "$reqs2" | nc -U -w 2 "$sock")"
echo "--- socket replies (numbers / dry_run)"; echo "$replies2"; echo "---"
n_req2=$(printf '%s\n' "$reqs2" | wc -l | tr -d ' ')
n_rep2=$(printf '%s\n' "$replies2" | grep -c .)
[[ $n_req2 -eq $n_rep2 ]] && ok "numeric/dry_run: one reply per line ($n_rep2)" || bad "reply count 2" "$n_req2 req vs $n_rep2 rep"
l2() { printf '%s\n' "$replies2" | sed -n "${1}p"; }
[[ "$(l2 1)" == *'"ok":true'*'"dy":1'* || "$(l2 1)" == *'"dy":1'*'"ok":true'* ]] && ok "sock dy=1 is a number" || bad "sock dy=1" "$(l2 1)"
[[ "$(l2 2)" == *'"dx":1'* && "$(l2 2)" == *'"dy":0'* && "$(l2 2)" == *'"ok":true'* ]] && ok "sock dy=0 dx=1 are numbers" || bad "sock dy=0 dx=1" "$(l2 2)"
[[ "$(l2 3)" == *'"cmd":"move"'* && "$(l2 3)" == *'"ok":true'* ]] && ok "sock move x=1 y=0" || bad "sock move 1 0" "$(l2 3)"
[[ "$(l2 4)" == *'"cmd":"click"'* && "$(l2 4)" == *'"ok":true'* ]] && ok "sock click x=0 y=1" || bad "sock click 0 1" "$(l2 4)"
[[ "$(l2 5)" == *"'dy' must be a number"* ]] && ok "sock dy=true rejected" || bad "sock dy=true" "$(l2 5)"
[[ "$(l2 6)" == *"'x' must be a number"* ]] && ok "sock x=false rejected" || bad "sock x=false" "$(l2 6)"
if [[ $trusted -eq 0 ]]; then
  for i in 7 8 9 10; do
    [[ "$(l2 $i)" == *'"error":"bad_request"'* && "$(l2 $i)" == *"'dry_run' must be true or false"* ]] && ok "sock malformed dry_run #$i rejected" || bad "sock malformed dry_run #$i" "$(l2 $i)"
  done
  [[ "$(l2 11)" == *'not_trusted'* ]] && ok "sock dry_run=false reaches trust gate" || bad "sock dry_run=false" "$(l2 11)"
fi
touch "$state/KILL"
kr="$(printf '{"cmd":"ping"}\n' | nc -U -w 2 "$sock")"
[[ "$kr" == *'"error":"killed"'* ]] && ok "sock KILL refuses" || bad "sock KILL" "$kr"
rm -f "$state/KILL"
pkill -P "$spid" 2>/dev/null; kill "$spid" 2>/dev/null; wait "$spid" 2>/dev/null   # disclaim forks the server: stop both

# 6. log: every request logged with a timestamp
# 20 CLI + 1 serve_start + 9 socket + 6 numeric socket + 1 socket KILL = 37;
# untrusted adds 2 CLI + 1 socket + 5 dry_run socket.
want=$((37 + (1 - trusted) * 8))
nlog=$(grep -c '"ts":"20' "$state/input.log")
[[ $nlog -eq $want ]] && ok "input.log has $nlog timestamped records" || bad "log" "only $nlog records"
grep -q '"error":"killed"' "$state/input.log" && ok "log records KILL refusals" || bad "log kill" "missing"
echo "--- last 3 log lines"; tail -3 "$state/input.log"

echo "RESULT pass=$pass fail=$fail"
[[ $fail -eq 0 ]]
