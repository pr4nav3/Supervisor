# The comparison with the real detector, on the laptop, since that file never leaves it. Only when the
# planner says so:  powershell -File here.ps1 -Go -Branch <worktree of installed-detector>
# 200 pictures, three looks each, twice: about 5 minutes on two threads, under 1 GB. Reads the
# pictures, the model and the webcam environment, and writes only the old worker into a temporary folder.
param([switch]$Go, [string]$Branch, [string]$Repo = (Resolve-Path "$Branch\..\..\.."))
$ErrorActionPreference = "Stop"
if (-not $Go) { throw "not without -Go" }
if ((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory -lt 4MB) { throw "under 4 GB of memory free" } # counted in KB
if ((Get-CimInstance Win32_Battery | Where-Object BatteryStatus -eq 1)) { throw "on battery" }
$train = "$Repo\webcam_worker\train"
$model = "$train\runs\distil2-neck\epoch8.onnx"
if ((Get-FileHash $model).Hash -ne "d62da80acbdc3b67339a69d93e4b8b2a633b38f352a34f128beb228b5d70b57e") { throw "not the installed detector" }
$old = Join-Path ([IO.Path]::GetTempPath()) ("old-worker-" + [guid]::NewGuid())
New-Item -ItemType Directory $old | Out-Null
try {
    foreach ($name in "run_tracker.py", "detectors.py", "labels.py", "download_models.py") {
        $text = git -C $Repo show "5581de62d6acf96301f2255ab9b2c2ae7fd2524b:webcam_worker/$name"
        if ($LASTEXITCODE) { throw "git could not show $name" }
        [IO.File]::WriteAllLines("$old\$name", $text) # UTF-8 without a mark
    }
    $env:AT_MOST = "200"; $env:PYTHONDONTWRITEBYTECODE = "1"; $env:OMP_NUM_THREADS = "2"
    (Get-Process -Id $PID).PriorityClass = "BelowNormal" # the two Pythons take it over
    & "$Repo\.venv-webcam\Scripts\python.exe" "$PSScriptRoot\same_answers.py" $old "$Branch\webcam_worker" $model `
        "$Repo\webcam_worker\models\face_detection_yunet_2023mar.onnx" "$train\data\test\desk" "$train\data\held\images"
    $ended = $LASTEXITCODE
} finally { Remove-Item -Recurse -Force $old }
exit $ended
