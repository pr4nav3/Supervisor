# here.ps1 as the laptop will run it, on GitHub's Windows, with the public 1.0 detector in the real one's place.
if ($env:GITHUB_ACTIONS -ne "true") { exit 1 }
$ErrorActionPreference = "Stop"
$here = (Get-Location).Path
$data = "$here\old\webcam_worker\train\data"; $runs = "$here\old\webcam_worker\train\runs\distil2-neck"
New-Item -ItemType Directory $runs, "$data\10wh", "$here\old\webcam_worker\models" | Out-Null
Copy-Item "$here\one\webcam_worker\models\phone_detector.onnx" "$runs\epoch8.onnx"
Copy-Item "$here\one\webcam_worker\models\face*" "$here\old\webcam_worker\models"
Copy-Item -Recurse "$here\photos" "$data\photos"
Get-ChildItem "$data\photos" | Select-Object -First 60 | ForEach-Object { "photos/$($_.Name)" } | Set-Content -Encoding ascii few.txt
foreach ($name in "webcam", "train") { New-Item -ItemType Junction -Path "$here\old\.venv-$name" -Target "$here\env" | Out-Null }
$hash = (Get-FileHash "$runs\epoch8.onnx").Hash
function Start-Here([string]$Out) {
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\one-detector\here.ps1 -Go -Repo "$here\old" -Branch "$here\one" -Out $Out -List "$here\few.txt" -Hash $hash | Out-Host
    $LASTEXITCODE
}
$ErrorActionPreference = "Continue"
"a job" | Set-Content "$data\10wh\HEAVY.lock"
if ((Start-Here "$here\none") -eq 0 -or (Test-Path "$here\none")) { Write-Host "RAN BESIDE A LOCK"; exit 1 }
Remove-Item "$data\10wh\HEAVY.lock"
exit (Start-Here "$here\made")
