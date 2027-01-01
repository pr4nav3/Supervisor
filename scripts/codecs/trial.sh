#!/bin/bash
# Freeze the worker as the release does with the OpenCV now installed, and look at the result.
#   trial.sh NAME OUT MODELS PICTURE...     (from the folder that holds app/, the checkout of main)
set -u
name=$1; out=$2; models=$3; shift 3; here=$(cd "$(dirname "$0")" && pwd); mkdir -p "$out"
say() { echo "== $name: $*"; }
limit() { perl -e 'alarm shift; exec @ARGV' "$@"; }
{
python -c 'import cv2;print(cv2.getBuildInformation())' > "$out/$name-opencv.txt" || say "import cv2 FAILED"
python "$here/same_numbers.py" make "$out/$name.npz" "$models" "$@"
start=$(date +%s)
(cd app && python scripts/build_webcam_runtime.py) > "$out/$name-build.txt" 2>&1; say "build and both self-tests ended with $?, $(($(date +%s)-start)) s"
grep -E 'self_test|^staged|failed|error' "$out/$name-build.txt" | tail -4
rm -rf "/tmp/$name"; cp -R app/build/webcam "/tmp/$name"; w=/tmp/$name/worker
(cd "$w" && find . -type f -exec stat -f '%z %N' {} + | sort -k2) > "$out/$name-files.txt"
say "$(awk '{s+=$1}END{printf "%.0f MB", s/1e6}' "$out/$name-files.txt"), $(grep -c dylib "$out/$name-files.txt") dylibs"
(cd app/build/webcam_pyinstaller/dist && say "as PyInstaller leaves it: $(find . -type l | wc -l) links, $(find . -type f -exec stat -f %z {} + | awk '{s+=$1}END{printf "%.0f MB", s/1e6}')")
say "what cv2 needs from beside it:"; otool -L "$w"/_internal/cv2/cv2*.so | grep -v '/System/\|/usr/lib' | tail -n +2
say "AVFoundation linked: $(otool -L "$w"/_internal/cv2/cv2*.so | grep -c AVFoundation)"; vtool -show-build "$w"/_internal/cv2/cv2*.so | grep -E 'minos|sdk'
say "files that name the GPL or x264/x265 (binaries read with strings):"
find "$w" -type f | while read -r f; do hit=$(strings -a "$f" 2>/dev/null | grep -oE 'libx26[45]|--enable-gpl|GPL version [23] or later|x26[45] - ' | sort -u | tr '\n' ';'); [ -n "$hit" ] && echo "   ${f#"$w"/_internal/}: $hit"; done | sort
say "the camera, on a Mac without one:"; limit 40 "$w/supervisor-webcam-worker" --models "/tmp/$name/models" --device cpu 2>&1 | tail -4 | cut -c1-300; echo "   ended with ${PIPESTATUS[0]}"
rm -rf "/tmp/$name-picture"; cp -R "/tmp/$name" "/tmp/$name-picture"; p=/tmp/$name-picture
config=$(find "$p/worker" -path '*cv2/config-3*.py' | head -1); cp "$1" "$(dirname "$config")/picture.png"; cat "$here/pictures.py" >> "$config"
for device in cpu gpu; do
  limit 25 "$p/worker/supervisor-webcam-worker" --models "$p/models" --device $device --preview > "$out/$name-$device.jsonl" 2> "$out/$name-$device-err.txt"
  say "$device, 25 s on a picture, ended with $? (142 is my own stop):"
  python - "$out/$name-$device.jsonl" <<'PY'
import base64, collections, json, sys
seen, n, jpeg = collections.Counter(), 0, None
for line in open(sys.argv[1]):
    try: row = json.loads(line)
    except ValueError: continue
    jpeg = row.pop("jpeg", jpeg); n += row.pop("detected", False); seen[json.dumps(row)[:200]] += 1
print("   ", n, "detections;", seen.most_common(3))
if jpeg: open(sys.argv[1].replace(".jsonl", ".jpg"), "wb").write(base64.b64decode(jpeg))
open(sys.argv[1], "w").write("\n".join(f"{c} {r}" for r, c in seen.items()))
PY
done
} 2>&1 | tee "$out/$name.txt"
