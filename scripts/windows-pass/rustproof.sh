#!/bin/bash
# TESTING BRANCH ONLY. The test of a hanging GPU start must fail where such a worker counts for nothing, as in main, and pass with the repair.
set -eu
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "only on GitHub's machines"; exit 1; }
mkdir -p dist; [ -f dist/index.html ] || echo "<html></html>" > dist/index.html
cd src-tauri
cp src/webcam.rs "$RUNNER_TEMP/webcam.rs"
sed -i 's/^        self\.on_gpu\.load(Ordering::SeqCst)\r\?$/        false/' src/webcam.rs
git diff --stat -- src/webcam.rs; grep -n '^        false' src/webcam.rs
if cargo test --lib a_gpu_worker_replaced > "$RUNNER_TEMP/red.txt" 2>&1; then echo "it passes without the repair"; exit 1; fi
grep -E "panicked|assertion|test result|^error" -A1 "$RUNNER_TEMP/red.txt"
grep -q "test result: FAILED" "$RUNNER_TEMP/red.txt"
cp "$RUNNER_TEMP/webcam.rs" src/webcam.rs; touch src/webcam.rs
cargo test --lib a_gpu_worker_replaced 2>&1 | grep -E "^test |test result"
