#!/bin/bash
# TESTING BRANCH ONLY. The control: 1.0's last Windows source (07a1ae2) under the same test name, with the hook that reads the page.
set -eu
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "only on GitHub's machines"; exit 1; }
git -c core.autocrlf=false worktree add -q old-tree 07a1ae2
cd old-tree
for what in '#\[cfg\(debug_assertions\)\]\n(fn start_automation)' '#\[cfg\(debug_assertions\)\]\n( +start_automation\()'; do
  perl -0pi -e "s/$what/\$1/ or die 'not found'" src-tauri/src/lib.rs
done
perl -0pi -e 's/    if !cfg!\(debug_assertions\) \{\n        return Err\("automation is off"\.to_string\(\)\);\n    \}\n// or die "not found"' src-tauri/src/lib.rs
mkdir -p build/webcam && echo "no camera worker in this test" > build/webcam/version.txt
npm ci
npx tauri build --bundles nsis --config src-tauri/tauri.bundle.conf.json --config '{"productName":"Supervisor Pass Test","identifier":"app.supervisor.passtest","plugins":{"updater":{"endpoints":["http://127.0.0.1:9/latest.json"],"dangerousInsecureTransportProtocol":true}},"bundle":{"createUpdaterArtifacts":false}}'
mkdir -p ../old && cp "src-tauri/target/release/bundle/nsis/Supervisor Pass Test_1.0.0_x64-setup.exe" ../old/setup-old.exe
