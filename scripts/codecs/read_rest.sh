#!/bin/bash
# The voice engine downloads and the app's own libraries: who made them, under which licence.   read_rest.sh OUT
set -u
out=$1; mkdir -p "$out"; work=$(mktemp -d)
for s in macos-arm64 windows-x64; do
  z=supervisor-voice-runtime-$s.zip; curl -fsSL -o "$work/$z" "https://github.com/pr4nav3/Supervisor/releases/download/voice-runtime/$z"; sha256sum "$work/$z"
  mkdir "$work/$s"; (cd "$work/$s" && 7z x -y "../$z" > /dev/null 2>&1); echo "## $s: $(find "$work/$s" -type f | wc -l) files, $(du -sm "$work/$s" | cut -f1) MB"
  find "$work/$s" -type f -printf '%s %P\n' | sort -k2 > "$out/voice-$s-files.txt"
  find "$work/$s" -path '*.dist-info/METADATA' | sort | while read -r m; do
    printf '%s | %s | %s\n' "$(grep -m1 '^Name:' "$m" | cut -c7-)" "$(grep -m1 '^Version:' "$m" | cut -c10-)" "$(grep -E '^(License-Expression|License|Classifier: License)' "$m" | tr -d '\r' | cut -c1-90 | sort -u | tr '\n' ';')"; done | tr -d '\r' > "$out/voice-$s-packages.txt"
  grep -iE '(licen[cs]e|copying|notice)[^/]*$' "$out/voice-$s-files.txt" | cut -d' ' -f2- > "$out/voice-$s-licence-files.txt"
  find "$work/$s" -type f \( -name '*.dll' -o -name '*.pyd' -o -name '*.dylib' -o -name '*.so' -o -name '*.so.*' \) | sort | while read -r f; do
    hit=$(strings -a "$f" | grep -oE 'libx26[45]|--enable-gpl|GPL version [23] or later|GNU (Lesser |Library )?General Public License|libsndfile-[0-9.]+|lavc|LAME[0-9.]+|mpg123' | sort -u | head -6 | tr '\n' ';')
    echo "$(stat -c %s "$f") ${f#"$work/$s/"} ${hit:+=> $hit}"; done > "$out/voice-$s-libraries.txt"
done
cd app/src-tauri || exit 1
for t in aarch64-apple-darwin x86_64-pc-windows-msvc; do
  cargo tree --locked --target $t -e normal --prefix none -f '{l} | {p}' 2> "$out/cargo-$t.err" | sed 's/ (\*)$//; s/ (proc-macro)//' | sort -u > "$out/crates-$t.txt"
  echo "## $t: $(wc -l < "$out/crates-$t.txt") crates"; cut -d'|' -f1 "$out/crates-$t.txt" | sort | uniq -c | sort -rn
done
