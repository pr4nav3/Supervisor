# Testing only: the voice engine's packages and the branch licence-texts-five, in voice/.
[ "$GITHUB_ACTIONS" = true ] || exit 1
set -euo pipefail
python -m pip install -q -r voice/voice_worker/build-requirements.txt -r voice/voice_worker/requirements.txt
cd voice && python -m unittest -v scripts/test_licences.py
cd scripts
python -c 'from licences import copy_licences; from pathlib import Path; copy_licences(Path("../../out"), ["pykakasi"])'
head -1 ../../out/{ffmpy,gradio_client,resemble-perth,safetensors,tokenizers}-*/LICENSE
grep -iE '^(ffmpy|gradio_client|resemble-perth|safetensors|tokenizers) ' ../../out/PACKAGES.txt
echo "packages: $(wc -l < ../../out/PACKAGES.txt), folders: $(ls -d ../../out/*/ | wc -l)"
mv licence-texts/ffmpy /tmp/ && if python -c 'from licences import copy_licences; from pathlib import Path; copy_licences(Path("../../out2"), ["pykakasi"])'; then echo "NOT STOPPED"; exit 1; else echo "stopped, as it should"; fi
