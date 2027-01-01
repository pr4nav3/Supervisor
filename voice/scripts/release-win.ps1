# Build a Windows release: freeze the webcam worker (its Python environment and models:
# webcam_worker/README.md), then the installer under its release name with its .sig and .sha256 (the
# install line), and latest.json (the updater). Run on Windows from the repo root, with the updater
# key in the environment (the key or its path; TAURI_SIGNING_PRIVATE_KEY_PASSWORD only if it has one):
#   $env:TAURI_SIGNING_PRIVATE_KEY = "..."; powershell -File scripts/release-win.ps1 -Tag v1.0
# Upload the four files in build/release/ to the release tagged -Tag, then run
# scripts/release-mac.sh, which adds the Mac entry to that release's latest.json.
param([Parameter(Mandatory)][string]$Tag)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot)
# The updater refuses anything its key did not sign, and the build fails late without the key.
if (-not $env:TAURI_SIGNING_PRIVATE_KEY) { throw "set TAURI_SIGNING_PRIVATE_KEY to the updater key (notes/plans/mac-handoff.md)" }
$version = (Get-Content src-tauri/tauri.conf.json -Raw | ConvertFrom-Json).version
# The installer takes whatever is in build/webcam/, so it is made fresh every time.
if (-not (Test-Path .venv-webcam)) { throw "no .venv-webcam to build the webcam worker with; set it up first (webcam_worker/README.md)" }
.venv-webcam/Scripts/python scripts/build_webcam_runtime.py
if ($LASTEXITCODE -ne 0) { throw "the webcam worker was not built" }
npx tauri build --bundles nsis --config src-tauri/tauri.bundle.conf.json
if ($LASTEXITCODE -ne 0) { throw "the build failed" }

$target = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { "src-tauri/target" }
$built = "$target/release/bundle/nsis/Supervisor_${version}_x64-setup.exe"
$name = "Supervisor-windows-x64-setup.exe"
$exe = "build/release/$name"
New-Item -ItemType Directory -Force build/release | Out-Null
# Windows goes first, so latest.json starts fresh here.
Remove-Item "build/release/latest.json" -ErrorAction SilentlyContinue
Copy-Item $built $exe
Copy-Item "$built.sig" "$exe.sig"
$hash = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
Set-Content "$exe.sha256" "$hash  $name`n" -Encoding ascii -NoNewline
python -I scripts/updater_manifest.py --tag $Tag windows-x86_64 $exe
if ($LASTEXITCODE -ne 0) { throw "latest.json was not written" }
Write-Host "release ready: $exe, $exe.sig, $exe.sha256 and build/release/latest.json"
