# Testing branch only. The Voice cards under several rules, then the first one that is fully right in
# the real page: every picture with the styles as they are and with it.
U=http://127.0.0.1:1420/scripts/mac-ui-check/mock.html
mkdir -p "$OUT/before" "$OUT/after"
(npx vite --host 127.0.0.1 --port 1420 --strictPort >"$OUT/vite.log" 2>&1 &)
for i in $(seq 1 150); do curl -sf -o /dev/null $U && break; sleep 0.2; done
$RUN $U 1540 960 scripts/mac-ui-check/cards.js > "$OUT/cards.txt"
tail -1 "$OUT/cards.txt" | python3 -c "
import json, sys
lines = json.load(sys.stdin)
print('\n'.join(lines))
won = json.loads(lines[-1][len('WINNER '):])
open('$OUT/winner.css', 'w').write('\n' + won[1] + '\n' if won else '')
" || cat "$OUT/cards.txt"
for at in before after; do
  [ $at = after ] && { [ -s "$OUT/winner.css" ] || { echo "no rule is fully right"; break; }; cat "$OUT/winner.css" >> src/styles/voice.css; sleep 3; }
  echo "== $at"
  mkdir -p "$OUT/look-$at"; sh scripts/mac-ui-check/look.sh > "$OUT/look.js"
  SNAP_DIR="$OUT/look-$at" W=920 H=760 $RUN "$U#only=voice,voice-hello,voice-after-hello,voice-five" ${VIEW_W:-920} ${VIEW_H:-760} "$OUT/look.js" | tail -1 | cut -c1-300
  for size in $SIZES; do
    w=${size%x*}; h=${size#*x}
    SNAP_DIR="$OUT/$at" W=$w H=$h $RUN "$U$ONLY" ${VIEW_W:-$w} ${VIEW_H:-$h} scripts/mac-ui-check/states.js | tail -1 > "$OUT/s.json"
    python3 scripts/mac-ui-check/assert.py "$OUT/s.json" || true
  done
done
[ -s "$OUT/winner.css" ] || exit 0
python3 -m venv "$OUT/../py" && "$OUT/../py/bin/pip" -q install pillow
"$OUT/../py/bin/python" scripts/mac-ui-check/cmp.py "$OUT/before" "$OUT/after" "$OUT/differ"
