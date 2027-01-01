# Testing branch only. The voice cards measured, then every picture with the page as it was
# (950216d) and as it is now.
U=http://127.0.0.1:1420/scripts/mac-ui-check/mock.html
mkdir -p "$OUT/before" "$OUT/after" "$OUT/look-before" "$OUT/look-after"
(npx vite --host 127.0.0.1 --port 1420 --strictPort >"$OUT/vite.log" 2>&1 &)
for i in $(seq 1 150); do curl -sf -o /dev/null $U && break; sleep 0.2; done
$RUN $U 1540 960 scripts/mac-ui-check/cards.js > "$OUT/cards.txt"
tail -1 "$OUT/cards.txt" | python3 -c "import json,sys; print('\n'.join(json.load(sys.stdin)))" || cat "$OUT/cards.txt"
sh scripts/mac-ui-check/look.sh > "$OUT/look.js"
for at in before after; do
  git checkout -q $([ $at = before ] && echo 950216d || echo HEAD) -- src; sleep 4
  echo "== $at"
  SNAP_DIR="$OUT/look-$at" W=920 H=760 $RUN "$U#only=voice,voice-hello,voice-after-hello,voice-five" ${VIEW_W:-920} ${VIEW_H:-760} "$OUT/look.js" | tail -1 | grep -o '"error":"[^"]*"'
  for size in $SIZES; do
    w=${size%x*}; h=${size#*x}
    SNAP_DIR="$OUT/$at" W=$w H=$h $RUN "$U$ONLY" ${VIEW_W:-$w} ${VIEW_H:-$h} scripts/mac-ui-check/states.js | tail -1 > "$OUT/s.json"
    python3 scripts/mac-ui-check/assert.py "$OUT/s.json" || true
  done
done
python3 -m venv "$OUT/../py" && "$OUT/../py/bin/pip" -q install pillow
"$OUT/../py/bin/python" scripts/mac-ui-check/cmp.py "$OUT/before" "$OUT/after" "$OUT/differ"
