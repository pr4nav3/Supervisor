# Testing branch only. RUN is the command that runs a page script; OUT the folder for results;
# SETS the hashes to run, PLANTS the faults to put in first.
U=http://127.0.0.1:1420/scripts/mac-ui-check/mock.html
(npx vite --host 127.0.0.1 --port 1420 --strictPort >"$OUT/vite.log" 2>&1 &)
for i in $(seq 1 150); do curl -sf -o /dev/null $U && break; sleep 0.2; done
show() { tail -1 "$1" | python3 -c "import json,sys; print('\n'.join(json.load(sys.stdin)))" || cat "$1"; }
mkdir -p "$OUT/all"
for plant in $PLANTS; do
  $RUN "$U#only=voice-offline&plant=$plant" 1540 960 scripts/mac-ui-check/resize.js > "$OUT/plant-$plant.txt"; show "$OUT/plant-$plant.txt"
done
export SNAP_DIR="$OUT/all"
n=0
for set in ${SETS:-part=1/4 part=2/4 part=3/4 part=4/4}; do
  n=$((n + 1)); date; $RUN "$U#$set" 1540 960 scripts/mac-ui-check/resize.js > "$OUT/set-$n.txt"; show "$OUT/set-$n.txt"
done
date; ls "$OUT/all" | wc -l
python3 -m venv "$OUT/../py" && "$OUT/../py/bin/pip" -q install pillow
"$OUT/../py/bin/python" scripts/mac-ui-check/resize-cmp.py "$OUT/all" "$OUT/differ"
rm -r "$OUT/all"
