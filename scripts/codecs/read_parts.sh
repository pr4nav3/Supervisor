#!/bin/bash
# Lists what the published app holds and what each library says of itself. Reads only.
#   read_parts.sh OUT
set -u
out=$1; mkdir -p "$out"; work=$(mktemp -d); otool=$(ls /usr/bin/llvm-otool* | head -1); nm=$(ls /usr/bin/llvm-nm* | head -1)
base=https://github.com/pr4nav3/Supervisor/releases/download/v1.0
curl -fsSL -o "$work/mac.zip" $base/Supervisor-macos-aarch64.zip
curl -fsSL -o "$work/win.exe" $base/Supervisor-windows-x64-setup.exe
sha256sum "$work"/mac.zip "$work"/win.exe
mkdir "$work/mac" "$work/win" "$work/wheels"
unzip -q "$work/mac.zip" -d "$work/mac"; 7z x -y -o"$work/win" "$work/win.exe" > /dev/null
for s in mac win; do (cd "$work/$s" && find . -printf '%y %s %p %l\n' | sort -k3) > "$out/$s-files.txt"; done
curl -fsSL https://pypi.org/pypi/opencv-python-headless/4.14.0.94/json > "$out/opencv-pypi.json"
jq -r '.urls[]|[.filename,.size]|@tsv' "$out/opencv-pypi.json"
jq -r '.urls[]|select(.filename|test("macosx.*arm64|win_amd64"))|.url' "$out/opencv-pypi.json" | while read -r url; do
  f=$work/wheels/$(basename "$url"); curl -fsSL -o "$f" "$url"; d=${f%.whl}; mkdir -p "$d"; unzip -q "$f" -d "$d"; name=$(basename "$d")
  (cd "$d" && find . -type f -printf '%s %p\n' | sort -k2) > "$out/wheel-$name.txt"
  find "$d" -iname '*LICENSE*' | while read -r l; do cp "$l" "$out/$name--$(basename "$l")"; done
done
mac=$(find "$work/mac" -type d -path '*webcam/worker*' -name _internal | head -1)
find "$mac" -type f \( -name '*.dylib' -o -name '*.so' \) | sort > "$work/libs"
while read -r f; do
  echo "=== ${f#$mac/} $(stat -c %s "$f") $(sha256sum "$f" | cut -c1-12)"; $otool -L "$f" | tail -n +2
done < "$work/libs" > "$out/mac-needs.txt"
while read -r f; do
  found=$(strings -n 6 "$f" | grep -aE -- '--enable-|--disable-|lib[a-z]+ license|General Public License|GPL version|^x26[45] ' | sort -u | cut -c1-2500 | head -12)
  [ -n "$found" ] && printf '=== %s\n%s\n' "${f#$mac/}" "$found"
done < "$work/libs" > "$out/mac-says.txt"
cv=$(find "$mac" -type f -name 'cv2*.so' | head -1)
$nm -u "$cv" | grep -E '_(av|sws|swr)' | sort -u > "$out/cv2-wants.txt"; wc -l < "$out/cv2-wants.txt"
strings "$cv" | grep -aE 'FFMPEG: |AVFoundation: |avcodec: |Parallel framework|JPEG: |To be built|Disabled:|Media I/O' | head -20
find "$work/win" "$work/mac" \( -iname '*licen*' -o -iname '*notice*' -o -iname '*COPYING*' -o -iname 'THIRD*' \) | sed "s#$work/##" > "$out/licence-files.txt"
find "$work/win" -type f \( -name '*.dll' -o -name '*.pyd' -o -name '*.exe' \) | sort | while read -r f; do
  printf '%s %s | %s\n' "$(stat -c %s "$f")" "${f#$work/win/}" "$(exiftool -s3 -FileDescription -CompanyName -LegalCopyright -ProductVersion "$f" 2>/dev/null | tr -d '\r' | tr '\n' '|')"
done > "$out/win-says.txt"
