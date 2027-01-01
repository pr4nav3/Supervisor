use serde::{Deserialize, Serialize};
use std::io::{BufRead, BufReader};
#[cfg(debug_assertions)]
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter};

const WORKER_EVENT: &str = "webcam-frame";
/// Watch rate during a session. The worker jumps to its burst rate (5) from the first frame that
/// looks like a phone, so with 3-of-5 smoothing a phone still shows up in about a second.
const SESSION_FPS: &str = "2";
/// The Settings preview detects at this rate (a phone still clears in about a second), and
/// sends every camera frame between detections, so the preview moves like video.
const PREVIEW_DETECT_FPS: &str = "4";
/// A worker that was sending frames and then goes this long without one is stuck (frozen camera
/// driver). Frames come at least twice a second, so this is never just a slow frame.
const STALL_AFTER: Duration = Duration::from_secs(15);
/// A worker that never sends its first line (model load, a wedged camera driver, a slow
/// first launch under antivirus) is given this long before it is replaced.
const FIRST_LINE_AFTER: Duration = Duration::from_secs(60);
/// A worker in GPU mode is given this long to load its models. The phone check's first start took
/// 22 to 28 s on GitHub's virtual Macs (macOS 15 and 26), and nobody has timed a slow real one, so
/// this is about ten times that: all a long limit costs is a late change to the processor.
const GPU_LOAD_AFTER: Duration = Duration::from_secs(300);
/// What a worker in GPU mode prints once its models are loaded (`run_tracker.py`).
const MODELS_READY: &str = "models ready";
/// After the worker fails (no camera, camera denied), sessions wait this long to try again.
const RETRY_AFTER: Duration = Duration::from_secs(30);
#[cfg(not(debug_assertions))]
const WORKER_NAME: &str = "supervisor-webcam-worker";

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct WebcamFrame {
    #[serde(default)]
    pub face_in_frame: bool,
    #[serde(default)]
    pub present: bool,
    #[serde(default)]
    pub phone_in_frame: bool,
    #[serde(default)]
    pub jpeg: String,
    pub error: Option<String>,
    /// False on a preview picture sent between detections: the labels are the last detection's.
    #[serde(default = "yes")]
    pub detected: bool,
}

fn yes() -> bool {
    true
}

/// Something the user should hear about from outside the worker (it could not start at all).
/// Reaches the page the same way a worker's own error frame does.
pub fn report_error(app: &AppHandle, message: impl Into<String>) {
    let _ = app.emit(WORKER_EVENT, WebcamFrame::error_frame(message));
}

impl WebcamFrame {
    fn error_frame(message: impl Into<String>) -> Self {
        Self {
            face_in_frame: false,
            present: false,
            phone_in_frame: false,
            jpeg: String::new(),
            error: Some(message.into()),
            detected: true,
        }
    }
}

/// How far the running worker has come, for telling a slow start from a hang.
#[derive(Clone, Copy, Debug, PartialEq)]
enum Stage {
    LoadingOnGpu,
    /// Nothing sent yet, or only that the models are ready: the camera may still be opening.
    Starting,
    Sending,
}

impl Stage {
    fn limit(self) -> Duration {
        match self {
            Self::LoadingOnGpu => GPU_LOAD_AFTER,
            Self::Starting => FIRST_LINE_AFTER,
            Self::Sending => STALL_AFTER,
        }
    }

    /// The stage once the worker has sent this line.
    fn after(self, line: &str) -> Self {
        match (self, line) {
            (_, MODELS_READY) => Self::Starting,
            // A log line of onnxruntime's says nothing about how far the loading is.
            (Self::LoadingOnGpu, _) => Self::LoadingOnGpu,
            _ => Self::Sending,
        }
    }
}

/// One worker serves both the Settings preview and live sessions.
#[derive(Default)]
pub struct WebcamPreview {
    starting: Mutex<()>,
    stop: Mutex<Arc<AtomicBool>>,
    child: Mutex<Option<Child>>,
    /// The running worker sends preview JPEGs.
    preview: AtomicBool,
    failed_at: Arc<Mutex<Option<Instant>>>,
    /// The running worker's stage, and when it was started or last sent a line.
    stage: Arc<Mutex<Option<(Stage, Instant)>>>,
    /// Keeps the Windows job object alive, so the worker dies with the app.
    lifetime: Mutex<Option<crate::voice::WorkerLifetime>>,
    /// GPU mode failed this run: sessions fall back to CPU instead of retrying it every 30 s.
    gpu_failed: Arc<AtomicBool>,
}

fn mark_failed(failed_at: &Mutex<Option<Instant>>) {
    if let Ok(mut at) = failed_at.lock() {
        *at = Some(Instant::now());
    }
}

impl WebcamPreview {
    pub fn is_preview(&self) -> bool {
        self.preview.load(Ordering::SeqCst)
    }

    pub fn is_starting(&self) -> bool {
        self.starting.try_lock().is_err()
    }

    /// Running but silent too long: a hung worker that would otherwise never be restarted.
    pub fn is_stalled(&self) -> bool {
        let stalled = self.stage().is_some_and(|(stage, at)| at.elapsed() >= stage.limit());
        stalled && self.is_running()
    }

    fn stage(&self) -> Option<(Stage, Instant)> {
        self.stage.lock().ok().and_then(|stage| *stage)
    }

    pub fn is_loading_on_gpu(&self) -> bool {
        self.stage().is_some_and(|(stage, _)| stage == Stage::LoadingOnGpu)
    }

    /// The running worker is being given up on. True if the GPU never got going: sessions and
    /// previews use the processor for the rest of this run.
    fn give_up_gpu(&self) -> bool {
        let gpu = self.is_loading_on_gpu();
        if gpu {
            self.gpu_failed.store(true, Ordering::SeqCst);
        }
        gpu
    }

    pub fn gpu_failed(&self) -> bool {
        self.gpu_failed.load(Ordering::SeqCst)
    }

    /// The user turned GPU mode on again: it gets a fresh try.
    pub fn forget_gpu_failure(&self) {
        self.gpu_failed.store(false, Ordering::SeqCst);
    }

    /// Whether a session should leave the camera alone for now after a failure.
    pub fn recently_failed(&self) -> bool {
        self.failed_at
            .lock()
            .ok()
            .and_then(|at| *at)
            .is_some_and(|at| at.elapsed() < RETRY_AFTER)
    }

    fn take_child(&self) -> Option<Child> {
        self.child.lock().ok().and_then(|mut slot| slot.take())
    }

    pub fn is_running(&self) -> bool {
        self.child
            .lock()
            .ok()
            .and_then(|mut slot| {
                let child = slot.as_mut()?;
                match child.try_wait() {
                    Ok(None) => Some(true),
                    Ok(Some(_)) => {
                        *slot = None;
                        Some(false)
                    }
                    Err(_) => Some(false),
                }
            })
            .unwrap_or(false)
    }
}

/// Starts the worker unless one already serves: a preview worker also serves a session, and a
/// session worker is replaced by a preview one when the Settings page asks for pictures.
pub fn start_worker(
    app: AppHandle,
    state: &WebcamPreview,
    gpu: bool,
    camera: u32,
    preview: bool,
) -> Result<(), String> {
    let _one_start_at_a_time = state
        .starting
        .lock()
        .map_err(|_| "Supervisor needs a restart before it can use the webcam again.".to_string())?;
    if state.is_running() && (state.is_preview() || !preview) {
        return Ok(());
    }
    stop_preview(state);
    let started = spawn_worker(app, state, gpu, camera, preview);
    if started.is_err() {
        mark_failed(&state.failed_at);
    }
    started
}

fn spawn_worker(
    app: AppHandle,
    state: &WebcamPreview,
    gpu: bool,
    camera: u32,
    preview: bool,
) -> Result<(), String> {
    camera_access()?;

    let mut command = worker_command(&app)?;
    if preview {
        command.arg("--preview");
    }
    command
        .arg("--fps")
        .arg(if preview { PREVIEW_DETECT_FPS } else { SESSION_FPS })
        .arg("--device")
        .arg(if gpu { "gpu" } else { "cpu" })
        .arg("--camera")
        .arg(camera.to_string())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .env("PYTHONUNBUFFERED", "1")
        // onnxruntime sends usage data to Microsoft unless this is set before it loads.
        .env("ORT_DISABLE_TELEMETRY", "1")
        .env("ORT_LOG_SEVERITY_LEVEL", "3");

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(windows::Win32::System::Threading::CREATE_NO_WINDOW.0);
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }

    let mut child = command
        .spawn()
        .map_err(|error| crate::plain("Could not start the camera.", error))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "Could not start the camera: it gave no output.".to_string())?;
    let stop = Arc::new(AtomicBool::new(false));
    {
        let mut slot = state.stop.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        slot.store(true, Ordering::SeqCst);
        *slot = Arc::clone(&stop);
    }
    if let Ok(mut lifetime) = state.lifetime.lock() {
        *lifetime = Some(crate::voice::bind_worker_lifetime(&child));
    }
    if let Ok(mut stage) = state.stage.lock() {
        *stage = Some((if gpu { Stage::LoadingOnGpu } else { Stage::Starting }, Instant::now()));
    }
    *state.child.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = Some(child);
    state.preview.store(preview, Ordering::SeqCst);
    if let Ok(mut at) = state.failed_at.lock() {
        *at = None;
    }

    let failed_at = Arc::clone(&state.failed_at);
    let stage = Arc::clone(&state.stage);
    let gpu_failed = Arc::clone(&state.gpu_failed);
    std::thread::spawn(move || read_worker(app, stdout, stop, failed_at, stage, gpu_failed));
    Ok(())
}

/// Camera names in the order the worker opens them: OpenCV's Media Foundation backend numbers
/// devices the way MFEnumDeviceSources lists them. Empty where the OS gives no list.
#[cfg(windows)]
pub fn camera_names() -> Vec<String> {
    use windows::core::PWSTR;
    use windows::Win32::Media::MediaFoundation::{
        IMFActivate, MFCreateAttributes, MFEnumDeviceSources, MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME,
        MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE, MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID,
    };
    use windows::Win32::System::Com::{CoInitializeEx, CoTaskMemFree, COINIT_MULTITHREADED};

    // SAFETY: plain Media Foundation enumeration; every buffer it hands out is freed below.
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        let mut attributes = None;
        if MFCreateAttributes(&mut attributes, 1).is_err() {
            return Vec::new();
        }
        let Some(attributes) = attributes else {
            return Vec::new();
        };
        if attributes
            .SetGUID(&MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE, &MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE_VIDCAP_GUID)
            .is_err()
        {
            return Vec::new();
        }
        let mut devices: *mut Option<IMFActivate> = std::ptr::null_mut();
        let mut count = 0u32;
        if MFEnumDeviceSources(&attributes, &mut devices, &mut count).is_err() || devices.is_null() {
            return Vec::new();
        }
        let names = std::slice::from_raw_parts(devices, count as usize)
            .iter()
            .enumerate()
            .map(|(index, device)| {
                let mut name = PWSTR::null();
                let mut length = 0u32;
                let friendly = device.as_ref().and_then(|device| {
                    device
                        .GetAllocatedString(&MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME, &mut name, &mut length)
                        .ok()
                        .and_then(|_| name.to_string().ok())
                });
                if !name.is_null() {
                    CoTaskMemFree(Some(name.0 as *const _));
                }
                friendly.filter(|value| !value.trim().is_empty()).unwrap_or_else(|| format!("Camera {index}"))
            })
            .collect();
        // Each IMFActivate is dropped by the slice iteration's clones going out of scope, but the
        // array itself is ours to free.
        for device in std::slice::from_raw_parts_mut(devices, count as usize) {
            drop(device.take());
        }
        CoTaskMemFree(Some(devices as *const _));
        names
    }
}

/// macOS: the same discovery session OpenCV's AVFoundation backend uses (built-in cameras,
/// then external ones), so index N here is the worker's camera N.
#[cfg(target_os = "macos")]
pub fn camera_names() -> Vec<String> {
    // OpenCV's AVFoundation backend (cap_avfoundation_mac.mm) numbers cameras as: every video
    // device, then every muxed one, sorted by uniqueID. The index the worker opens is the
    // index here, so the list must be built the same way.
    // Called from a command thread with no pool of its own; the device list is autoreleased.
    #[allow(deprecated)]
    objc2::rc::autoreleasepool(|_| unsafe {
        use objc2_av_foundation::{AVCaptureDevice, AVMediaTypeMuxed, AVMediaTypeVideo};
        let mut devices: Vec<(String, String)> = Vec::new();
        for kind in [AVMediaTypeVideo, AVMediaTypeMuxed].into_iter().flatten() {
            for device in AVCaptureDevice::devicesWithMediaType(kind).iter() {
                devices.push((device.uniqueID().to_string(), device.localizedName().to_string()));
            }
        }
        devices.sort_by(|a, b| a.0.cmp(&b.0));
        devices.into_iter().map(|(_, name)| name).collect()
    })
}

#[cfg(not(any(windows, target_os = "macos")))]
pub fn camera_names() -> Vec<String> {
    Vec::new()
}

pub fn stop_preview(state: &WebcamPreview) {
    if let Ok(flag) = state.stop.lock() {
        flag.store(true, Ordering::SeqCst);
    }
    if let Some(mut child) = state.take_child() {
        #[cfg(unix)]
        crate::voice::kill_process_group(child.id());
        let _ = child.kill();
        let _ = child.wait();
    }
    if let Ok(mut lifetime) = state.lifetime.lock() {
        *lifetime = None;
    }
}

/// Frozen, not crashed: kills the worker, so the next tick or the page starts a fresh one.
pub fn stop_stalled(app: &AppHandle, state: &WebcamPreview) {
    let gpu = state.give_up_gpu();
    stop_preview(state);
    if gpu {
        report_error(app, "GPU mode did not load its models in time");
    }
}

fn read_worker<R: std::io::Read>(
    app: AppHandle,
    stdout: R,
    stop: Arc<AtomicBool>,
    failed_at: Arc<Mutex<Option<Instant>>>,
    stage: Arc<Mutex<Option<(Stage, Instant)>>>,
    gpu_failed: Arc<AtomicBool>,
) {
    let reader = BufReader::new(stdout);
    // GPU mode gave up this run. Not a camera failure: the CPU worker starts on the next tick
    // instead of waiting out RETRY_AFTER.
    let mut gpu_broke = false;
    // The worker's own error (camera denied, no camera) says what to do; the generic stopped
    // frame after it would replace that on the Webcam page within milliseconds.
    let mut reported_error = false;
    for line in reader.lines() {
        if stop.load(Ordering::SeqCst) {
            return;
        }
        let Ok(line) = line else {
            break;
        };
        let line = line.trim();
        if let Ok(mut stage) = stage.lock() {
            *stage = stage.map(|(was, at)| match was.after(line) {
                Stage::LoadingOnGpu => (was, at),
                now => (now, Instant::now()),
            });
        }
        if line.is_empty() || line == MODELS_READY {
            continue;
        }
        match serde_json::from_str::<WebcamFrame>(line) {
            Ok(mut frame) => {
                frame.error = frame.error.map(|error| plain_worker_error(&error));
                if frame.error.as_deref().is_some_and(|error| error.contains("GPU mode")) {
                    gpu_failed.store(true, Ordering::SeqCst);
                    gpu_broke = true;
                }
                reported_error |= frame.error.is_some();
                crate::on_webcam_frame(&app, &frame);
                let _ = app.emit(WORKER_EVENT, &frame);
            }
            // Anything else on stdout (ONNX Runtime's provider fallback banner) is a log line,
            // not a reading; the worker reports its own errors as frames.
            Err(_) => eprintln!("webcam worker: {line}"),
        }
    }
    if !stop.load(Ordering::SeqCst) {
        if !gpu_broke {
            mark_failed(&failed_at);
        }
        if !reported_error {
            let _ = app.emit(WORKER_EVENT, WebcamFrame::error_frame("The camera stopped."));
        }
    }
}

/// The worker's own sentences (a camera it cannot open, a camera that stopped, GPU mode that
/// failed, which the page words itself) reach the page; anything else is onnxruntime or OpenCV
/// talking, which goes to the log.
fn plain_worker_error(error: &str) -> String {
    let known = ["Could not open camera ", "The camera stopped sending frames.", "GPU mode"];
    if known.iter().any(|start| error.starts_with(start)) {
        return error.to_string();
    }
    crate::plain("Camera tracking could not start. Restart Supervisor, and reinstall it if this keeps happening.", error)
}

/// Release builds run the frozen worker that the installer put next to the app
/// (see `scripts/build_webcam_runtime.py` and `tauri.bundle.conf.json`).
#[cfg(not(debug_assertions))]
fn worker_command(app: &AppHandle) -> Result<Command, String> {
    use tauri::Manager;

    let root = app
        .path()
        .resource_dir()
        .map_err(|error| crate::plain("Supervisor's webcam files are missing. Reinstall Supervisor.", error))?
        .join("webcam");
    let worker = root
        .join("worker")
        .join(format!("{WORKER_NAME}{}", std::env::consts::EXE_SUFFIX));
    if !worker.is_file() {
        return Err(format!(
            "Camera tracking is missing from this install ({}). Reinstall Supervisor.",
            worker.display()
        ));
    }
    let mut command = Command::new(&worker);
    command.arg("--models").arg(root.join("models")).current_dir(&root);
    Ok(command)
}

/// Debug builds run the worker script from the source tree with the dev venv.
#[cfg(debug_assertions)]
fn worker_command(_app: &AppHandle) -> Result<Command, String> {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .canonicalize()
        .map_err(|error| error.to_string())?;
    let worker_dir = root.join("webcam_worker");
    let venv = root.join(".venv-webcam");
    let python = if cfg!(windows) {
        venv.join("Scripts").join("python.exe")
    } else {
        venv.join("bin").join("python")
    };
    if !python.is_file() {
        return Err(format!(
            "Webcam dev venv missing at {}. See webcam_worker/README.md.",
            venv.display()
        ));
    }
    let mut command = Command::new(python);
    command
        .arg("-u")
        .arg(worker_dir.join("run_tracker.py"))
        .arg("--models")
        .arg(worker_dir.join("models"))
        .current_dir(&worker_dir);
    Ok(command)
}

#[cfg(not(target_os = "macos"))]
fn camera_access() -> Result<(), String> {
    Ok(())
}

#[cfg(target_os = "macos")]
use crate::macos::camera_access;

#[cfg(test)]
mod tests {
    use super::{Stage, WebcamFrame, WebcamPreview, FIRST_LINE_AFTER, GPU_LOAD_AFTER, MODELS_READY, STALL_AFTER};
    use std::time::{Duration, Instant};

    /// `cargo test manual_camera_names -- --ignored --nocapture`
    #[test]
    #[ignore = "manual: lists the cameras the OS reports, in worker index order"]
    fn manual_camera_names() {
        for (index, name) in super::camera_names().iter().enumerate() {
            println!("camera {index}: {name}");
        }
    }

    #[test]
    fn parses_worker_json_line() {
        let line = r#"{"detected":true,"face_in_frame":true,"present":true,"phone_in_frame":false,"jpeg":""}"#;
        let frame: WebcamFrame = serde_json::from_str(line).unwrap();
        assert!(frame.face_in_frame);
        assert!(frame.present);
        assert!(!frame.phone_in_frame);
        assert!(frame.jpeg.is_empty());
    }

    #[test]
    fn only_the_workers_own_sentences_reach_the_page() {
        let open = "Could not open camera 1. Check that no other app is using it.";
        assert_eq!(super::plain_worker_error(open), open);
        assert_eq!(super::plain_worker_error("The camera stopped sending frames."), "The camera stopped sending frames.");
        let gpu = "GPU mode: DmlExecutionProvider could not start on this computer (no usable GPU?)";
        assert_eq!(super::plain_worker_error(gpu), gpu);
        let raw = "[ONNXRuntimeError] : 7 : INVALID_PROTOBUF : Load model from yolo.onnx failed";
        assert!(super::plain_worker_error(raw).starts_with("Camera tracking could not start."));
    }

    #[test]
    fn a_slow_gpu_start_gets_its_own_time_and_then_the_camera_gets_its_own() {
        let after = Stage::after;
        // The processor: as it always was.
        assert_eq!(Stage::Starting.limit(), FIRST_LINE_AFTER);
        assert_eq!(after(Stage::Starting, r#"{"present":true}"#), Stage::Sending);
        assert_eq!(Stage::Sending.limit(), STALL_AFTER);
        // The GPU: no log line ends the loading, only the worker's own word does.
        assert_eq!(Stage::LoadingOnGpu.limit(), GPU_LOAD_AFTER);
        assert_eq!(after(Stage::LoadingOnGpu, "EP Error, falling back"), Stage::LoadingOnGpu);
        let ready = after(Stage::LoadingOnGpu, MODELS_READY);
        assert!(ready.limit() > Duration::from_secs(20), "a camera that opens slowly is not a hang");
        assert_eq!(ready.limit(), FIRST_LINE_AFTER);
        assert_eq!(after(ready, r#"{"present":true}"#), Stage::Sending);
    }

    #[test]
    fn the_ready_line_is_no_reading() {
        assert!(serde_json::from_str::<WebcamFrame>(MODELS_READY).is_err());
    }

    #[test]
    fn only_a_gpu_that_never_got_going_is_given_up() {
        for (stage, gpu) in [(Stage::LoadingOnGpu, true), (Stage::Starting, false), (Stage::Sending, false)] {
            let worker = WebcamPreview::default();
            *worker.stage.lock().unwrap() = Some((stage, Instant::now()));
            assert_eq!((worker.give_up_gpu(), worker.gpu_failed()), (gpu, gpu), "{stage:?}");
        }
    }

    #[test]
    fn parses_worker_error_line_with_only_device() {
        let line = r#"{"device":"gpu","error":"GPU mode: DmlExecutionProvider could not start"}"#;
        let frame: WebcamFrame = serde_json::from_str(line).unwrap();
        assert!(!frame.phone_in_frame);
        assert!(frame.error.unwrap().starts_with("GPU mode"));
    }
}
