#!/bin/sh
# What macOS says of the windows' places when a click on the wallpaper slides them aside.
#   sh wallpaper.sh OUT
mkdir -p "$1"
cd "$(dirname "$0")/../from-published" || exit 1
clang -O -fobjc-arc -framework Cocoa -framework ApplicationServices -o "$1/ui" ui.m || exit 1
say() { echo "== $1"; "$OUT/ui" 0 windows | grep -v 'layer 2[0-9]\|Window Server'; screencapture -x "$OUT/$2.png"; }
OUT=$1
{
    sw_vers
    echo "set by the user: $(defaults read com.apple.WindowManager EnableStandardClickToShowDesktop 2>&1)"
    pkill -TERM -f "/Applications/Supervisor Updater Test.app"; sleep 3  # nothing may lie over the wallpaper
    echo hello > "$OUT/note.txt"
    open -a TextEdit "$OUT/note.txt"; sleep 5
    say "before" 1-before
    "$OUT/ui" 0 screen 900 620; sleep 1
    say "1 s after a click on the wallpaper" 2-after-1s
    sleep 3
    say "4 s after it" 3-after-4s
    "$OUT/ui" 0 screen 900 620; sleep 3
    say "after a second click" 4-second-click
    osascript -e 'tell application "System Events" to key code 103' 2>&1; sleep 3
    say "after F11 (Show Desktop)" 5-f11
} > "$OUT/windows.txt" 2>&1
cat "$OUT/windows.txt"

