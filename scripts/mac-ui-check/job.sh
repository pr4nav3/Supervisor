# Testing branch only. The Settings cure proved and pictured, and the Voice cards under several rules.
set -u
U=http://127.0.0.1:1420/scripts/mac-ui-check/mock.html
show() { tail -1 "$1" | python3 -c "import json,sys; print('\n'.join(json.load(sys.stdin)))" || cat "$1"; }
mkdir -p "$OUT/before" "$OUT/after"
(npx vite --host 127.0.0.1 --port 1420 --strictPort >"$OUT/vite.log" 2>&1 &)
for i in $(seq 1 150); do curl -sf -o /dev/null $U && break; sleep 0.2; done
$RUN $U 1540 960 scripts/mac-ui-check/cards.js > "$OUT/cards.txt"; show "$OUT/cards.txt"
for at in $STYLES; do
  git checkout -q "$at" -- src/styles; sleep 3
  echo "== styles of $at"
  $RUN "$U#only=settings,settings-dark,settings-rule-editor,settings-delete-all" 1540 960 scripts/mac-ui-check/resize.js > "$OUT/r.txt"; show "$OUT/r.txt" | cut -c1-200
  for size in $SIZES; do
    SNAP_DIR="$OUT/$([ "$at" = HEAD ] && echo after || echo before)" W=${size%x*} H=${size#*x} $RUN "$U$ONLY" $VIEW_W$([ "$VIEW_W" ] || echo ${size%x*}) $VIEW_H$([ "$VIEW_H" ] || echo ${size#*x}) scripts/mac-ui-check/states.js | tail -1 > "$OUT/s.json"
    python3 scripts/mac-ui-check/assert.py "$OUT/s.json" || true
  done
done
python3 -m venv "$OUT/../py" && "$OUT/../py/bin/pip" -q install pillow
"$OUT/../py/bin/python" scripts/mac-ui-check/cmp.py "$OUT/before" "$OUT/after" "$OUT/differ"
