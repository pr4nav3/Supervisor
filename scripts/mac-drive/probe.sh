#!/bin/bash
# What a hosted Mac can show: run once per runner label, by hand, when the images change.
# Writes facts.txt and numbered screenshots to $OUT. It reports; it does not judge, so a
# step that fails is written down and the next one runs. Runners only (see grant.py).
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=${OUT:?set OUT to a folder}
mkdir -p "$OUT"
cd "$OUT" || exit 1
exec > >(tee facts.txt) 2>&1

say() { printf '\n== %s\n' "$*"; }
# A command with its exit code, and a limit: a system dialog can hang one forever.
try() { printf '$ %s\n' "$*"; perl -e 'alarm shift; exec @ARGV' "${LIMIT:-20}" "$@"; printf '   exit %s\n' $?; }
N=0
shot() { N=$((N + 1)); try screencapture -x "$(printf '%02d' $N)-$1.png"; }
script() { try osascript -e "$1"; }

say machine
try sw_vers
try sysctl -n hw.model hw.ncpu hw.memsize machdep.cpu.brand_string kern.hv_vmm_present
try df -h /
try csrutil status
try spctl --status
try id -un
try launchctl managername
try pmset -g
try pmset -g assertions
for app in Safari "Google Chrome" Firefox "Microsoft Edge"; do
  printf '%s: ' "$app"
  defaults read "/Applications/$app.app/Contents/Info" CFBundleShortVersionString 2>/dev/null || echo absent
done

say driver
try clang -O -fobjc-arc -framework Cocoa -framework ApplicationServices -o look "$HERE/look.m"
LOOK="$OUT/look"
try "$LOOK" session
try "$LOOK" screens
try "$LOOK" front
try "$LOOK" trusted
try "$LOOK" windows
shot desktop

say permission lists
SYSTEM_DB="/Library/Application Support/com.apple.TCC/TCC.db"
USER_DB="$HOME/Library/Application Support/com.apple.TCC/TCC.db"
for db in "$SYSTEM_DB" "$USER_DB"; do
  try sudo ls -lO "$db"
  try sudo sqlite3 "$db" ".schema access"
  try sudo sqlite3 "$db" "select service, client, client_type, auth_value, auth_reason, length(csreq), indirect_object_identifier from access order by 1, 2"
  try sudo sqlite3 -cmd ".timeout 10000" "$db" "begin immediate; update access set flags = flags where 0; commit; select 'writable'"
done

# A tiny app of our own, started by `open` as a user would start it, so the answer is its own
# and not the shell's.
bundle() { # path, identifier
  rm -rf "$1" && mkdir -p "$1/Contents/MacOS" && cp "$LOOK" "$1/Contents/MacOS/look"
  /usr/libexec/PlistBuddy -c "Add :CFBundleIdentifier string $2" -c "Add :CFBundleExecutable string look" \
    -c "Add :CFBundlePackageType string APPL" -c "Add :CFBundleName string Probe" "$1/Contents/Info.plist" >/dev/null
  LIMIT=60 try sh "$HERE/sign.sh" "$1"
}
ask() { # label, app, extra word
  rm -f "answer-$1.json"
  try open -n -W "$2" --args trusted-out "$OUT/answer-$1.json" ${3:-}
  printf '%s: ' "$1"; cat "answer-$1.json" 2>/dev/null || echo "no answer"; echo
}
say an app of our own
bundle Probe.app test.macdrive.probe
ask 1-no-row Probe.app
"$LOOK" trusted > shell.json; printf 'the shell itself: '; cat shell.json
printf 'started by the shell, not by open: '; Probe.app/Contents/MacOS/look trusted
try python3 "$HERE/grant.py" Probe.app Accessibility
ask 2-row Probe.app
echo "same certificate, different program:"
clang -O0 -fobjc-arc -framework Cocoa -framework ApplicationServices -o Probe.app/Contents/MacOS/look "$HERE/look.m"
try sh "$HERE/sign.sh" Probe.app
ask 3-rebuilt-same-certificate Probe.app
echo "same identifier, signed without the certificate:"
codesign --force --sign - Probe.app
ask 4-other-signature Probe.app
bundle Other.app test.macdrive.other
ask 5-other-app-no-row Other.app
LIMIT=30 ask 6-prompt Other.app prompt &
sleep 5; shot permission-prompt; try "$LOOK" windows; wait

say full screen
"$LOOK" stage "Neutral window" 60 & STAGE=$!
sleep 4; shot plain-window; try "$LOOK" front
kill $STAGE
"$LOOK" stage "Neutral full screen" 40 full & STAGE=$!
sleep 6; shot full-screen; try "$LOOK" windows; try "$LOOK" front
kill $STAGE; sleep 3

say browsers
mkdir -p site && printf '<title>Stand-in page</title><h1>Stand-in page</h1><p>Served by the runner.' > site/index.html
(cd site && exec python3 -c "import http.server as h, socketserver
h.HTTPServer.server_bind = socketserver.TCPServer.server_bind  # looking up its own name raises a dialog
h.HTTPServer(('127.0.0.1', 8765), h.SimpleHTTPRequestHandler).serve_forever()" >/dev/null 2>&1) & SITE=$!
sleep 1
for app in Safari "Google Chrome"; do
  try open -a "$app" http://127.0.0.1:8765/
  for wait in 5 5 5; do
    sleep $wait
    pid=$(pgrep -x "$app" | head -1)
    try "$LOOK" read "${pid:-0}"
  done
  shot "browser-${app// /-}"
  try "$LOOK" front
done

say full-screen browser and a second desktop
script 'tell application "System Events" to tell process "Safari" to set frontmost to true'
script 'tell application "System Events" to tell process "Safari" to set value of attribute "AXFullScreen" of window 1 to true'
sleep 4; shot safari-full-screen; try "$LOOK" windows
script 'tell application "System Events" to tell process "Safari" to set value of attribute "AXFullScreen" of window 1 to false'
sleep 3
try open -a "Mission Control"; sleep 3; shot mission-control
script 'tell application "System Events" to tell process "Dock" to get entire contents of group "Mission Control"'
script 'tell application "System Events" to tell process "Dock" to click button 1 of group "Spaces Bar" of group 1 of group "Mission Control"'
sleep 2; shot second-desktop
try "$LOOK" key 53; sleep 2
try "$LOOK" key 124 ctrl; sleep 3; shot after-control-right; try "$LOOK" windows
try "$LOOK" key 123 ctrl; sleep 3

say display asleep
try pmset displaysleepnow; sleep 4
try "$LOOK" screens; try "$LOOK" session; shot display-asleep
try caffeinate -u -t 3; sleep 2; try "$LOOK" screens; shot display-awake

# Last: nothing here can type the runner's password, so the screen may stay locked.
say lock
try "$LOOK" key 12 cmd ctrl; sleep 6
try "$LOOK" session; try "$LOOK" front; shot locked
kill $SITE
rm -rf Probe.app Other.app site look
exit 0
