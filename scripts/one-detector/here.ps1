# The real detector never leaves the laptop, so this runs there, and only when the planner says so:
#   powershell -ExecutionPolicy Bypass -File here.ps1 -Go -Branch <worktree of installed-detector-2> -Out <new folder>
# 1. writes a copy of the detector without the personal path into -Out
# 2. compares the raw outputs of both files on the pictures in pictures.txt
# 3. compares the installed worker with the original against the branch with the cleaned copy, three looks a picture
# About 10 minutes on two threads at low priority, under 1 GB, no graphics card. Everything else it only reads.
param([switch]$Go, [string]$Branch, [string]$Out, [string]$Repo, [string]$List = "$PSScriptRoot\pictures.txt",
    [string]$Hash = "d62da80acbdc3b67339a69d93e4b8b2a633b38f352a34f128beb228b5d70b57e")
$ErrorActionPreference = "Stop"
if (-not $Go) { throw "not without -Go" }
$Branch = (Resolve-Path $Branch).Path
if (-not $Repo) { $Repo = (Resolve-Path "$Branch\..\..\..").Path }
if (Test-Path $Out) { throw "$Out is there already" }
$worker = "$Repo\webcam_worker"
$data = "$worker\train\data"
$model = "$worker\train\runs\distil2-neck\epoch8.onnx"

# Why it may not run now, or go on: the limits in laptop-rules.md.
function Get-Stop([long]$LeastGB) {
    $free = (Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory * 1KB # it counts in KB
    if ($free -lt $LeastGB) { return "only $([math]::Round($free / 1GB, 1)) GB of memory free" }
    if (Get-CimInstance Win32_Battery | Where-Object BatteryStatus -eq 1) { return "on battery" }
    foreach ($lock in "HEAVY.lock", "GPU.lock") { if (Test-Path "$data\10wh\$lock") { return "the webcam group's $lock is there" } }
}
function Invoke-Step([string]$Python, [string[]]$Arguments) {
    $quoted = $Arguments | ForEach-Object { '"' + $_ + '"' }
    $process = Start-Process $Python $quoted -NoNewWindow -PassThru
    $null = $process.Handle # without it ExitCode stays empty
    while (-not $process.WaitForExit(5000)) {
        if ($why = Get-Stop 2684354560) { # 2.5 GB
            taskkill /T /F /PID $process.Id | Out-Null
            throw "stopped: $why"
        }
    }
    if ($process.ExitCode) { throw "ended with $($process.ExitCode): $($Arguments[0..1])" }
}

if ($why = Get-Stop 4GB) { throw "not now: $why" }
if ((Get-FileHash $model).Hash -ne $Hash) { throw "not the installed detector" }
New-Item -ItemType Directory $Out, "$Out\old-worker" | Out-Null
foreach ($name in "run_tracker.py", "detectors.py", "labels.py", "download_models.py") {
    $text = git -C $Repo show "5581de62d6acf96301f2255ab9b2c2ae7fd2524b:webcam_worker/$name" # plain ASCII, all four
    if ($LASTEXITCODE) { throw "git could not show $name" }
    [IO.File]::WriteAllLines("$Out\old-worker\$name", $text)
}
$env:PYTHONDONTWRITEBYTECODE = "1"; $env:OPENBLAS_NUM_THREADS = "1"; $env:OMP_NUM_THREADS = "2"
(Get-Process -Id $PID).PriorityClass = "BelowNormal" # every Python it starts takes it over
$train = "$Repo\.venv-train\Scripts\python.exe"; $webcam = "$Repo\.venv-webcam\Scripts\python.exe"
Invoke-Step $train "$PSScriptRoot\clean_model.py", "clean", $model, "$Out\phone_detector.onnx", "$Branch\webcam_worker\train"
Invoke-Step $webcam "$PSScriptRoot\clean_model.py", "outputs", $model, "$Out\phone_detector.onnx", "$Branch\webcam_worker", $List, $data
Invoke-Step $webcam "$PSScriptRoot\same_answers.py", "$Out\old-worker", $model, "$Branch\webcam_worker", "$Out\phone_detector.onnx", "$worker\models\face_detection_yunet_2023mar.onnx", $List, $data
"all three steps passed"
