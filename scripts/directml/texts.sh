# Testing only: one worker's real packages and the branch licence-texts-five, in voice/.  texts.sh <webcam|voice> [older package...]
[ "$GITHUB_ACTIONS" = true ] || exit 1
set -euo pipefail
worker=$1; shift
python -m venv fresh; if [ -f fresh/bin/python ]; then PY=$PWD/fresh/bin/python; else PY=$PWD/fresh/Scripts/python.exe; fi
"$PY" -m pip install -q -r voice/${worker}_worker/build-requirements.txt -r voice/${worker}_worker/requirements.txt
look() {
  (cd voice && CI=true "$PY" -m unittest scripts/test_licences.py)
  rm -rf out; (cd voice/scripts && "$PY" -c 'from licences import copy_licences; from pathlib import Path; copy_licences(Path("../../out"), ["pykakasi"])')
  echo "$1: packages $(wc -l < out/PACKAGES.txt), folders with a text $(for d in out/*/; do find "$d" -type f | head -1; done | wc -l)"
}
look "$worker, newest"; cat out/PACKAGES.txt
if [ $# -gt 0 ]; then "$PY" -m pip install -q "$@"; look "$worker, with $*"; fi
for p in voice/scripts/licence-texts/*/; do n=$(basename "$p"); for d in out/"$n"-*; do [ -d "$d" ] || continue; if diff -rq "$p" "$d" > /dev/null; then echo "ours: $d"; else echo "its own: $d"; fi; done; done
# a stray package without a text: a developer's Python stays green, CI does not
mkdir -p stray/stray_thing-1.0.dist-info; printf 'Metadata-Version: 2.1\nName: stray-thing\nVersion: 1.0\n' > stray/stray_thing-1.0.dist-info/METADATA; touch stray/stray_thing-1.0.dist-info/RECORD
S=$("$PY" -c 'import os; print(os.path.abspath("stray"))')
(cd voice && env -u CI PYTHONPATH="$S" "$PY" -m unittest scripts/test_licences.py) && echo "developer's Python: green"
if (cd voice && CI=true PYTHONPATH="$S" "$PY" -m unittest scripts/test_licences.py) 2> stray.txt; then echo "NOT STRICT"; exit 1; fi; grep 'stray-thing' stray.txt | tail -1
