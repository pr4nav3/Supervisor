use crate::voice_runtime::{self, sha256_file, write_json, DownloadProgress, DownloadStep, DOWNLOAD_CANCELLED};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::SampleFormat;
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;
use std::fs;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Stdio};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    mpsc, Arc, Mutex,
};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Manager};

const MODEL_ID: &str = "chatterbox-nano-minimal";
// The model files come from our own GitHub release, so huggingface.co being blocked (some
// countries, many office networks) does not stop the download. The release copies are byte
// for byte the files of https://huggingface.co/ResembleAI/chatterbox-nano at revision
// 71ccd1d0081b430592cea481f4307e764e07bc64 (MIT); MODEL_FILES holds their hashes.
const MODEL_RELEASE_URL: &str = "https://github.com/pr4nav3/Supervisor/releases/download/voice-runtime";
const GIBIBYTE: u64 = 1024 * 1024 * 1024;
// A nominal 8 GB laptop reports about 7.8 GiB (firmware reserves the rest), so 7 GiB admits it.
const MIN_REQUIRED_RAM_BYTES: u64 = 7 * GIBIBYTE;
// Measured 2026-10 on Windows (Chatterbox-Nano, CPU): the serve worker sits at 2.9 GB working
// set once the model is loaded (4.6 GB commit) and a warm generation adds nothing. Loading the
// model spikes to 4.1 GB working set (5.4 GB commit) for a few seconds, which may page. So
// 4 GiB free covers the resident model with a 1 GiB margin and lets that spike through.
const MIN_AVAILABLE_RAM_BYTES: u64 = 4 * GIBIBYTE;
// Measured 2026-12 on a 7 GB Mac: the engine peaks at 2.9 GB. With 3.6 GB to drop nothing was
// swapped; with 1.9 GB the lines were made too, but slower and with 0.8 GB swapped.
const MIN_DROPPABLE_RAM_BYTES: u64 = 3 * GIBIBYTE;
// Model already resident: only refuse when the machine is nearly out of memory.
const LOADED_WORKER_HEADROOM_BYTES: u64 = GIBIBYTE;
const WORKER_IDLE_TIMEOUT: Duration = Duration::from_secs(120);
const EXTRA_DOWNLOAD_HEADROOM_BYTES: u64 = 512 * 1024 * 1024;
// The voice needs 20 to 30 s of reading. Past the cap the mic stops and the recording is refused;
// under the floor there is too little voice to copy.
const MAX_RECORDING_SECONDS: u32 = 60;
const MIN_RECORDING_SECONDS: u32 = 5;
/// A check for updates with the engine installed that never reached the server.
const UPDATE_CHECK_FAILED: &str = "Couldn't check for updates. Check your connection.";
const MAX_VOICE_GENERATION: Duration = Duration::from_secs(30 * 60);
const STARTER_PROFILES: &[(&str, &str, &str)] = &[
    ("derek", "Derek", "derek.wav"),
    ("elise", "Elise", "elise.wav"),
];

#[derive(Clone, Copy, Debug, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum VoiceDownloadPhase {
    Idle,
    /// Hashing what is installed and reading the manifest; nothing is being fetched yet.
    Checking,
    Downloading,
    Cancelling,
    Complete,
    Error,
}

impl VoiceDownloadPhase {
    fn is_active(self) -> bool {
        matches!(self, Self::Checking | Self::Downloading | Self::Cancelling)
    }
}

/// How much of the worker's stderr to keep for error messages.
const STDERR_TAIL_BYTES: usize = 4096;

#[derive(Clone, Debug, Serialize)]
pub struct VoiceDownloadSnapshot {
    pub phase: VoiceDownloadPhase,
    pub downloaded_bytes: u64,
    pub total_bytes: u64,
    pub eta_seconds: Option<u64>,
    pub step: DownloadStep,
    pub message: String,
    /// Complete, and nothing needed fetching.
    pub up_to_date: bool,
    /// Error, and it was a check for updates that could not reach the server: the installed
    /// engine is fine, nothing was checked.
    pub check_failed: bool,
    pub model: VoiceModelStatus,
    pub runtime: voice_runtime::VoiceRuntimeStatus,
}

#[derive(Debug)]
pub struct VoiceDownloadState {
    phase: VoiceDownloadPhase,
    downloaded_bytes: u64,
    started_downloaded_bytes: u64,
    total_bytes: u64,
    step: DownloadStep,
    started_at: Option<Instant>,
    error: Option<String>,
    cancel: Option<Arc<AtomicBool>>,
    up_to_date: bool,
}

impl Default for VoiceDownloadState {
    fn default() -> Self {
        Self {
            phase: VoiceDownloadPhase::Idle,
            downloaded_bytes: 0,
            started_downloaded_bytes: 0,
            total_bytes: required_model_bytes(),
            step: DownloadStep::Downloading,
            started_at: None,
            error: None,
            cancel: None,
            up_to_date: false,
        }
    }
}

#[derive(Clone, Copy, Debug, Default, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum VoiceRecordingPhase {
    #[default]
    Idle,
    Recording,
    Recorded,
    Error,
}

#[derive(Clone, Debug, Serialize)]
pub struct VoiceRecordingSnapshot {
    pub phase: VoiceRecordingPhase,
    pub path: Option<String>,
    pub bytes: u64,
    pub duration_seconds: f64,
    pub elapsed_seconds: u64,
    pub message: String,
}

#[derive(Default)]
pub struct VoiceRecordingState {
    phase: VoiceRecordingPhase,
    started_at: Option<Instant>,
    command: Option<mpsc::Sender<RecordingCommand>>,
    last: Option<VoiceRecordingClip>,
    error: Option<String>,
}

enum RecordingCommand {
    Stop(PathBuf, mpsc::Sender<Result<VoiceRecordingClip, String>>),
    Cancel(mpsc::Sender<()>),
}

#[derive(Clone, Debug)]
struct VoiceRecordingClip {
    path: PathBuf,
    bytes: u64,
    duration_seconds: f64,
}

#[derive(Clone)]
pub struct VoiceWorker {
    inner: Arc<WorkerInner>,
}

struct WorkerInner {
    live: Mutex<Option<LiveWorker>>,
    killer: Mutex<Option<WorkerKiller>>,
    busy: AtomicBool,
    loaded: AtomicBool,
    stop_after: AtomicBool,
    /// A release asked for during a job: kill the worker once the job is done.
    release_after: AtomicBool,
    last_used: Mutex<Instant>,
}

struct LiveWorker {
    child: Child,
    stdin: ChildStdin,
    stdout: Option<BufReader<std::process::ChildStdout>>,
    /// The last few KB the worker wrote to stderr: the reason, when it dies.
    stderr_tail: Arc<Mutex<Vec<u8>>>,
    _lifetime: WorkerLifetime,
}

struct WorkerKiller {
    pid: u32,
    #[cfg(windows)]
    job: Option<isize>,
}

#[derive(Serialize)]
struct ServeRequest<'a> {
    id: &'a str,
    op: &'a str,
    reference: String,
    out_dir: String,
    phrases: &'a [VoicePhraseInput],
    overwrite: bool,
}

#[derive(Deserialize)]
struct ServeReply {
    ok: bool,
    error: Option<String>,
    loaded: Option<bool>,
}

impl VoiceWorker {
    pub fn new() -> Self {
        Self {
            inner: Arc::new(WorkerInner {
                live: Mutex::new(None),
                killer: Mutex::new(None),
                busy: AtomicBool::new(false),
                loaded: AtomicBool::new(false),
                stop_after: AtomicBool::new(false),
                release_after: AtomicBool::new(false),
                last_used: Mutex::new(Instant::now()),
            }),
        }
    }

    /// Whether the model sits in a live worker. A worker that died on its own (out of memory,
    /// a crash) has nothing loaded, and the next job pays the full load again.
    pub fn is_loaded(&self) -> bool {
        if !self.inner.loaded.load(Ordering::SeqCst) {
            return false;
        }
        // A running job holds `live`; then the flag is as good as it gets.
        if let Ok(mut live) = self.inner.live.try_lock() {
            if worker_is_dead(live.as_mut()) {
                self.forget_dead(&mut live);
                return false;
            }
        }
        true
    }

    /// Its pid and its job handle may be reused by something unrelated once `live` is dropped:
    /// no cancel may reach them after that, so the killer goes first.
    fn forget_dead(&self, live: &mut Option<LiveWorker>) {
        if let Ok(mut slot) = self.inner.killer.lock() {
            *slot = None;
        }
        *live = None;
        self.inner.loaded.store(false, Ordering::SeqCst);
    }

    /// Frees the model's RAM. A running job finishes first; only `cancel` interrupts one.
    pub fn release(&self) {
        if self.inner.busy.load(Ordering::SeqCst) {
            self.inner.release_after.store(true, Ordering::SeqCst);
        } else {
            self.kill();
        }
    }

    pub fn is_busy(&self) -> bool {
        self.inner.busy.load(Ordering::SeqCst)
    }

    /// Stops a running job. The job thread sees `stop_after`, kills the worker and reports
    /// "cancelled"; terminating here as well unblocks its stdout read at once.
    pub fn cancel(&self) {
        self.inner.stop_after.store(true, Ordering::SeqCst);
        if let Ok(killer) = self.inner.killer.lock() {
            if let Some(killer) = killer.as_ref() {
                killer.terminate();
            }
        }
        if !self.inner.busy.load(Ordering::SeqCst) {
            self.kill();
        }
    }

    /// Every few seconds: drop the worker once it sat idle or RAM got scarce.
    pub fn tick(&self) {
        if self.inner.busy.load(Ordering::SeqCst) {
            return;
        }
        let idle = self
            .inner
            .last_used
            .lock()
            .ok()
            .map(|used| used.elapsed() >= WORKER_IDLE_TIMEOUT)
            .unwrap_or(false);
        if idle || worker_memory_is_scarce() {
            self.kill();
        }
    }

    /// Kills the worker process. A running job holds `live` for its whole duration; it reaps the
    /// dead child itself, so never block on that lock here.
    fn kill(&self) {
        if let Some(killer) = self.inner.killer.lock().ok().and_then(|mut slot| slot.take()) {
            killer.terminate();
        }
        if let Ok(mut live) = self.inner.live.try_lock() {
            if let Some(mut worker) = live.take() {
                let _ = worker.child.kill();
                let _ = worker.child.wait();
            }
        }
        self.inner.loaded.store(false, Ordering::SeqCst);
    }

    fn run_job(
        &self,
        root: &Path,
        reference: &Path,
        out_dir: &Path,
        phrases: &[VoicePhraseInput],
    ) -> Result<(), String> {
        if self.inner.busy.swap(true, Ordering::SeqCst) {
            return Err("A line is already generating.".to_string());
        }
        self.inner.stop_after.store(false, Ordering::SeqCst);
        let started = Instant::now();
        // Cleared on every exit, a panic included; otherwise every later job says "already generating".
        let _busy = ClearOnDrop(&self.inner.busy);
        let result = self.run_job_inner(root, reference, out_dir, phrases, started);
        if let Ok(mut used) = self.inner.last_used.lock() {
            *used = Instant::now();
        }
        if self.inner.stop_after.swap(false, Ordering::SeqCst)
            | self.inner.release_after.swap(false, Ordering::SeqCst)
        {
            self.kill();
        }
        result
    }

    fn run_job_inner(
        &self,
        root: &Path,
        reference: &Path,
        out_dir: &Path,
        phrases: &[VoicePhraseInput],
        started: Instant,
    ) -> Result<(), String> {
        let mut live = self
            .inner
            .live
            .lock()
            .map_err(|_| "The voice engine is busy. Try again.".to_string())?;
        if worker_is_dead(live.as_mut()) {
            self.forget_dead(&mut live);
            let (worker, killer) = spawn_serve_worker(root)?;
            if let Ok(mut slot) = self.inner.killer.lock() {
                *slot = Some(killer);
            }
            *live = Some(worker);
        }
        let was_loaded = self.inner.loaded.load(Ordering::SeqCst);
        let worker = live.as_mut().ok_or_else(|| "The voice engine could not start.".to_string())?;
        let request = ServeRequest {
            // The worker only echoes it back; one job runs at a time.
            id: "1",
            op: "generate",
            reference: reference.to_string_lossy().into_owned(),
            out_dir: out_dir.to_string_lossy().into_owned(),
            phrases,
            overwrite: true,
        };
        let mut encoded = serde_json::to_vec(&request).map_err(|error| error.to_string())?;
        encoded.push(b'\n');
        // A closed pipe is a worker that died between jobs.
        worker
            .stdin
            .write_all(&encoded)
            .and_then(|()| worker.stdin.flush())
            .map_err(|error| crate::plain(ENGINE_STOPPED, error))?;

        let mut stdout = worker
            .stdout
            .take()
            .ok_or_else(|| "The voice engine could not start.".to_string())?;
        let pid = worker.child.id();
        let stderr_tail = Arc::clone(&worker.stderr_tail);
        let (tx, rx) = mpsc::channel();
        std::thread::spawn(move || {
            let mut line = String::new();
            let result = stdout.read_line(&mut line);
            let _ = tx.send((result, line, stdout));
        });

        let mut peak = process_tree_ram(pid).unwrap_or(0);
        persist_generation_peak(root, peak);
        let reply = loop {
            if self.inner.stop_after.load(Ordering::SeqCst) {
                drop(live);
                self.kill();
                return Err("Generating was canceled.".to_string());
            }
            if started.elapsed() >= MAX_VOICE_GENERATION {
                drop(live);
                self.kill();
                return Err("The voice engine took too long. Try the line again.".to_string());
            }
            if let Some(used) = process_tree_ram(pid).filter(|&used| used > peak) {
                peak = used;
                persist_generation_peak(root, peak);
            }
            // A read of zero bytes is EOF: the worker died (crash, kill, out of memory).
            let failure = match rx.recv_timeout(Duration::from_millis(250)) {
                Ok((Ok(read), line, stdout)) if read > 0 => {
                    if let Some(worker) = live.as_mut() {
                        worker.stdout = Some(stdout);
                    }
                    break line;
                }
                Ok((Ok(_), _, _)) => worker_stopped(&stderr_tail),
                Ok((Err(error), _, _)) => crate::plain(ENGINE_STOPPED, error),
                Err(mpsc::RecvTimeoutError::Timeout) => continue,
                Err(mpsc::RecvTimeoutError::Disconnected) => worker_stopped(&stderr_tail),
            };
            drop(live);
            self.kill();
            return Err(if was_loaded { failure } else { self.load_failure(root, failure) });
        };

        // A line that is not the reply means stdout is out of step; a fresh worker is safer
        // than reading last job's reply next time.
        let parsed: ServeReply = match serde_json::from_str(reply.trim()) {
            Ok(parsed) => parsed,
            Err(error) => {
                drop(live);
                self.kill();
                return Err(crate::plain("The voice engine sent a reply Supervisor could not read. Try again.", error));
            }
        };
        self.inner
            .loaded
            .store(parsed.loaded.unwrap_or(parsed.ok), Ordering::SeqCst);
        if !parsed.ok {
            // The engine's own reason names its files and fields; the line shows plain words.
            eprintln!("voice engine: {}", parsed.error.as_deref().unwrap_or("no reason given"));
            let failure = "The voice engine could not make this line. Try Generate again.".to_string();
            // An engine that could not load the model still holds over a gigabyte, enough for the
            // next try to be refused for memory.
            if !self.inner.loaded.load(Ordering::SeqCst) {
                drop(live);
                self.kill();
                return Err(self.load_failure(root, failure));
            }
            return Err(failure);
        }
        Ok(())
    }

    /// The engine never got its model loaded. The page judges the model by size alone, so this is
    /// where a file that is damaged inside is found; without it the page offers the download again.
    fn load_failure(&self, root: &Path, failure: String) -> String {
        let damaged = remove_damaged_files(&model_dir(root), MODEL_FILES, &self.inner.stop_after);
        if self.inner.stop_after.load(Ordering::SeqCst) {
            "Generating was canceled.".to_string()
        } else if damaged {
            ENGINE_DAMAGED.to_string()
        } else {
            failure
        }
    }
}

fn worker_is_dead(live: Option<&mut LiveWorker>) -> bool {
    match live {
        Some(worker) => !matches!(worker.child.try_wait(), Ok(None)),
        None => true,
    }
}

impl WorkerKiller {
    fn terminate(&self) {
        #[cfg(windows)]
        {
            if let Some(job) = self.job {
                unsafe {
                    let _ = windows::Win32::System::JobObjects::TerminateJobObject(
                        windows::Win32::Foundation::HANDLE(job as *mut core::ffi::c_void),
                        1,
                    );
                }
                return;
            }
        }
        #[cfg(unix)]
        kill_process_group(self.pid);
        #[cfg(windows)]
        {
            use windows::Win32::Foundation::CloseHandle;
            use windows::Win32::System::Threading::{
                OpenProcess, TerminateProcess, PROCESS_TERMINATE,
            };
            if let Ok(handle) = unsafe { OpenProcess(PROCESS_TERMINATE, false, self.pid) } {
                let _ = unsafe { TerminateProcess(handle, 1) };
                let _ = unsafe { CloseHandle(handle) };
            }
        }
    }
}

fn spawn_serve_worker(root: &Path) -> Result<(LiveWorker, WorkerKiller), String> {
    let mut command = voice_runtime::worker_command(root)?;
    command
        .arg("--serve")
        .arg("--model-dir")
        .arg(model_dir(root))
        .arg("--device")
        .arg("cpu")
        .arg("--cache-dir")
        .arg(root.join("worker_cache"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000);
    }
    // Its own process group, so a kill reaches anything it started (the job object's job).
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    start_worker(command)
}

fn start_worker(mut command: std::process::Command) -> Result<(LiveWorker, WorkerKiller), String> {
    // Most often antivirus quarantined the engine's program.
    let mut child = command.spawn().map_err(|error| {
        crate::plain(
            "The voice engine could not start. If your antivirus blocked it, allow it there, or delete the voice engine and download it again.",
            error,
        )
    })?;
    let stderr_tail = Arc::new(Mutex::new(Vec::new()));
    if let Some(mut stderr) = child.stderr.take() {
        let tail = Arc::clone(&stderr_tail);
        std::thread::spawn(move || {
            let mut buffer = [0u8; 4096];
            while let Ok(read) = stderr.read(&mut buffer) {
                if read == 0 {
                    break;
                }
                if let Ok(mut tail) = tail.lock() {
                    tail.extend_from_slice(&buffer[..read]);
                    if tail.len() > STDERR_TAIL_BYTES {
                        let drop = tail.len() - STDERR_TAIL_BYTES;
                        tail.drain(..drop);
                    }
                }
            }
        });
    }
    let lifetime = bind_worker_lifetime(&child);
    let killer = WorkerKiller {
        pid: child.id(),
        #[cfg(windows)]
        job: lifetime.job,
    };
    let stdin = child
        .stdin
        .take()
        .ok_or_else(|| "The voice engine could not start.".to_string())?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "The voice engine could not start.".to_string())?;
    Ok((
        LiveWorker {
            child,
            stdin,
            stdout: Some(BufReader::new(stdout)),
            stderr_tail,
        _lifetime: lifetime,
        },
        killer,
    ))
}

fn worker_memory_is_scarce() -> bool {
    if !macos_pressure_allows() {
        return true;
    }
    available_ram_bytes()
        .map(|bytes| bytes < LOADED_WORKER_HEADROOM_BYTES)
        .unwrap_or(false)
}

#[derive(Clone, Debug, Serialize)]
pub struct VoiceBackendStatus {
    pub model: VoiceModelStatus,
    pub runtime: voice_runtime::VoiceRuntimeStatus,
    pub system: VoiceSystemInfo,
    pub profiles: Vec<VoiceProfileSummary>,
}

#[derive(Clone, Debug, Serialize)]
pub struct VoiceModelStatus {
    pub installed: bool,
    pub installed_bytes: u64,
    /// Any file of the model or the engine's program is there, a canceled download's included.
    pub on_disk: bool,
    /// What a download would fetch now, the engine's program included.
    pub required_bytes: u64,
}

#[derive(Clone, Debug, Serialize)]
pub struct VoiceSystemInfo {
    pub total_ram_bytes: Option<u64>,
    pub available_ram_bytes: Option<u64>,
    pub min_free_ram_bytes: u64,
    pub last_peak_ram_bytes: Option<u64>,
    pub has_enough_ram: Option<bool>,
    /// Too little memory in the machine itself: closing apps can't help.
    pub too_small: bool,
}

#[derive(Default, Deserialize, Serialize)]
struct GenerationRamBudget {
    last_peak_ram_bytes: Option<u64>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct GenerateVoiceClipsInput {
    pub profile_id: String,
    pub phrases: Vec<VoicePhraseInput>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct VoicePhraseInput {
    pub id: String,
    pub tone: String,
    pub text: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct VoiceProfileSummary {
    pub profile_id: String,
    pub display_name: String,
    pub profile_dir: String,
    pub reference_path: Option<String>,
    /// The tone this voice speaks in sessions; `None` until the user picks one.
    pub tone: Option<String>,
    pub clips: Vec<VoiceClipSummary>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct VoiceClipSummary {
    pub clip_id: String,
    pub phrase_id: String,
    pub path: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct DeleteVoiceClipInput {
    pub profile_id: String,
    pub clip_id: String,
}

#[derive(Clone, Debug, Deserialize)]
pub struct SaveVoiceReferenceFromPathInput {
    pub profile_id: String,
    pub display_name: Option<String>,
    pub reference_audio_path: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct VoiceProfileMetadata {
    profile_id: String,
    display_name: String,
    /// Older profiles have none.
    #[serde(default)]
    tone: Option<String>,
}

#[derive(Clone, Copy)]
struct ModelFile {
    path: &'static str,
    bytes: u64,
    sha256: &'static str,
}

const MODEL_FILES: &[ModelFile] = &[
    ModelFile {
        path: "added_tokens.json",
        bytes: 418,
        sha256: "72e4ab6acb0d9309ac3df4b526ae5fd80a2da5bc5ab7bb02d85096a374f69193",
    },
    ModelFile {
        path: "tokenizer_config.json",
        bytes: 3_878,
        sha256: "bca16a2ac1ddbd78b8d6228f0031884cc74b6ea54b967d6f6d2ebae9ccde23e6",
    },
    ModelFile {
        path: "special_tokens_map.json",
        bytes: 470,
        sha256: "92ba8063bf40aa163eadebbfe0de07c2aebe44cf0d4a9e8726580b0781fd2640",
    },
    ModelFile {
        path: "merges.txt",
        bytes: 456_318,
        sha256: "1ce1664773c50f3e0cc8842619a93edc4624525b728b188a9e0be33b7726adc5",
    },
    ModelFile {
        path: "vocab.json",
        bytes: 999_186,
        sha256: "f6bd25a65e4e63ca31360e9fb11c7e4f9a391a78385d640acd814092dd6eee4f",
    },
    ModelFile {
        path: "conds.pt",
        bytes: 169_454,
        sha256: "b1852099306fd6a7814eb9d0bd10186caba7249596cc23868f78a0eefbfa5033",
    },
    ModelFile {
        path: "ve.safetensors",
        bytes: 5_695_784,
        sha256: "f0921cab452fa278bc25cd23ffd59d36f816d7dc5181dd1bef9751a7fb61f63c",
    },
    ModelFile {
        path: "t3_nano_v1.safetensors",
        bytes: 869_899_204,
        sha256: "72b110185087d945dbdf54dee4e333848e1811bdd5fd6cb16ceb8da50006f0c9",
    },
    ModelFile {
        path: "s3gen_meanflow.safetensors",
        bytes: 1_064_875_036,
        sha256: "d65cb687a2ed581ee6cc297e919ffefa63386944f42364ae13b78a594945514f",
    },
];

pub fn get_status(app: &AppHandle, worker: &VoiceWorker) -> Result<VoiceBackendStatus, String> {
    status_at(&voice_root(app)?, Some(app), worker.is_loaded())
}

fn status_at(root: &Path, app: Option<&AppHandle>, loaded: bool) -> Result<VoiceBackendStatus, String> {
    fs::create_dir_all(root).map_err(|error| error.to_string())?;
    prepare_voice_folder(root, app);
    Ok(status_for_root(root, loaded))
}

/// Once a run, before the first status or line: nothing in a run takes a starter voice away,
/// and no generation has started yet, so every staging folder found is a crash's leftover.
fn prepare_voice_folder(root: &Path, app: Option<&AppHandle>) {
    static PREPARED: std::sync::Once = std::sync::Once::new();
    PREPARED.call_once(|| {
        remove_generation_leftovers(root);
        let rewritten = match app {
            Some(app) => crate::sessions(&app.state::<crate::AppState>())
                .storage()
                .ok()
                .and_then(|storage| storage.rewritten_lines()),
            None => Some(BTreeSet::new()),
        };
        seed_starter_profiles(root, app, rewritten.as_ref());
        // The asset scope was built at launch; on a first launch this folder did not exist
        // yet, and its lines were refused (403) until a restart.
        if let Some(app) = app {
            let _ = app.asset_protocol_scope().allow_directory(root, true);
        }
    });
}

/// Marks the download as started and returns its cancel flag; `None` when one is already running.
/// One lock for the look and the mark: the person's click and the daily check can come together.
fn claim_download(state: &Mutex<VoiceDownloadState>, total_bytes: u64) -> Result<Option<Arc<AtomicBool>>, String> {
    let mut download = state.lock().map_err(|_| RESTART_FOR_DOWNLOADS.to_string())?;
    if download.phase.is_active() {
        return Ok(None);
    }
    let cancel = Arc::new(AtomicBool::new(false));
    download.phase = VoiceDownloadPhase::Checking;
    download.downloaded_bytes = 0;
    download.total_bytes = total_bytes;
    download.step = DownloadStep::Checking;
    download.error = None;
    download.up_to_date = false;
    download.cancel = Some(Arc::clone(&cancel));
    Ok(Some(cancel))
}

pub fn start_model_download(
    app: AppHandle,
    state: Arc<Mutex<VoiceDownloadState>>,
) -> Result<VoiceDownloadSnapshot, String> {
    let root = voice_root(&app)?;

    // Hashing the installed model takes seconds, so it happens on the worker thread: this
    // returns at once in the Checking phase, and Downloading starts with the first fetch.
    let required_bytes = model_status(&root).required_bytes;
    let Some(cancel) = claim_download(&state, required_bytes)? else {
        let download = state.lock().map_err(|_| RESTART_FOR_DOWNLOADS.to_string())?;
        return Ok(download_snapshot(&download, &root));
    };

    let download_state = Arc::clone(&state);
    let root_for_worker = root.clone();
    std::thread::spawn(move || {
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            download_pack_to_with_progress(&root_for_worker, Arc::clone(&cancel), |progress| {
                if let Ok(mut download) = download_state.lock() {
                    if download.phase == VoiceDownloadPhase::Checking && progress.step == DownloadStep::Downloading {
                        download.phase = VoiceDownloadPhase::Downloading;
                        download.started_at = Some(Instant::now());
                        download.started_downloaded_bytes = progress.downloaded_bytes;
                    }
                    download.downloaded_bytes = progress.downloaded_bytes;
                    download.total_bytes = progress.total_bytes;
                    download.step = progress.step;
                }
            })
        }))
        .unwrap_or_else(|_| Err("The download stopped. Try again.".to_string()));

        if let Ok(mut download) = download_state.lock() {
            download.cancel = None;
            match result {
                Ok(fetched) => {
                    // A finished download is today's update check: none runs right after it.
                    mark_update_checked_at(&root_for_worker);
                    download.phase = VoiceDownloadPhase::Complete;
                    download.up_to_date = !fetched;
                    download.downloaded_bytes = download.total_bytes;
                }
                Err(error) if cancel.load(Ordering::SeqCst) || error == DOWNLOAD_CANCELLED => {
                    download.phase = VoiceDownloadPhase::Idle;
                    download.downloaded_bytes = 0;
                }
                Err(error) => {
                    download.phase = VoiceDownloadPhase::Error;
                    download.error = Some(error);
                }
            }
        }
    });

    let download = state
        .lock()
        .map_err(|_| RESTART_FOR_DOWNLOADS.to_string())?;
    Ok(download_snapshot(&download, &root))
}

/// Weights and worker both in place: the only state the daily check has anything to update.
pub fn engine_installed(app: &AppHandle) -> bool {
    voice_root(app).is_ok_and(|root| engine_installed_at(&root))
}

/// By size only: hashing 1.9 GB takes seconds. Install verifies.
fn engine_installed_at(root: &Path) -> bool {
    model_status(root).installed && voice_runtime::status(root).installed
}

/// A poisoned lock: a background thread crashed holding it. Only a restart clears it.
const RESTART_FOR_DOWNLOADS: &str = "Supervisor needs a restart before it can download the voice engine again.";
/// The microphone thread is gone (it hit the length limit and exited, or crashed).
const RECORDING_LOST: &str = "The recording stopped unexpectedly. Record again.";
const RESTART_FOR_RECORDING: &str = "Supervisor needs a restart before it can record again.";

const UPDATE_CHECK_FILE: &str = "last-update-check";

/// Same rule as the app's own daily check: a day since the stamp, or a stamp from the future.
pub fn update_check_due(app: &AppHandle) -> bool {
    let Ok(root) = voice_root(app) else {
        return false;
    };
    crate::app_update::check_due(last_update_check(&root), SystemTime::now())
}

fn last_update_check(root: &Path) -> Option<SystemTime> {
    fs::read_to_string(root.join(UPDATE_CHECK_FILE))
        .ok()
        .and_then(|text| text.trim().parse::<u64>().ok())
        .map(|secs| UNIX_EPOCH + Duration::from_secs(secs))
}

pub fn mark_update_checked(app: &AppHandle) {
    if let Ok(root) = voice_root(app) {
        mark_update_checked_at(&root);
    }
}

fn mark_update_checked_at(root: &Path) {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let _ = fs::write(root.join(UPDATE_CHECK_FILE), now.to_string());
}

/// For a check nobody asked for: `None` while it runs, then whether it fetched anything. A
/// failure (offline, manifest missing) is swallowed, so the popup never shows an error the
/// user did not cause.
pub fn settle_quiet_check(state: &Arc<Mutex<VoiceDownloadState>>) -> Option<bool> {
    let mut download = state.lock().ok()?;
    match download.phase {
        VoiceDownloadPhase::Checking | VoiceDownloadPhase::Downloading | VoiceDownloadPhase::Cancelling => None,
        VoiceDownloadPhase::Complete => Some(!download.up_to_date),
        VoiceDownloadPhase::Error => {
            download.phase = VoiceDownloadPhase::Idle;
            download.error = None;
            Some(false)
        }
        VoiceDownloadPhase::Idle => Some(false),
    }
}

/// Whether a check or download is running, so nothing deletes the files under it.
pub fn download_active(state: &Arc<Mutex<VoiceDownloadState>>) -> bool {
    state.lock().map(|download| download.phase.is_active()).unwrap_or(false)
}

pub fn model_download_snapshot(
    app: &AppHandle,
    state: &Arc<Mutex<VoiceDownloadState>>,
) -> Result<VoiceDownloadSnapshot, String> {
    let root = voice_root(app)?;
    let download = state
        .lock()
        .map_err(|_| RESTART_FOR_DOWNLOADS.to_string())?;
    Ok(download_snapshot(&download, &root))
}

pub fn cancel_model_download(
    app: &AppHandle,
    state: &Arc<Mutex<VoiceDownloadState>>,
) -> Result<VoiceDownloadSnapshot, String> {
    let root = voice_root(app)?;
    let mut download = state
        .lock()
        .map_err(|_| RESTART_FOR_DOWNLOADS.to_string())?;
    if matches!(download.phase, VoiceDownloadPhase::Checking | VoiceDownloadPhase::Downloading) {
        download.phase = VoiceDownloadPhase::Cancelling;
        if let Some(cancel) = &download.cancel {
            cancel.store(true, Ordering::SeqCst);
        }
    }
    Ok(download_snapshot(&download, &root))
}

pub fn delete_model(app: &AppHandle) -> Result<VoiceModelStatus, String> {
    delete_model_at(&voice_root(app)?)
}

/// Whole or in parts: the model's folder and the program's hold only what the app downloaded. The
/// voices, their lines and the recordings are beside them.
fn delete_model_at(root: &Path) -> Result<VoiceModelStatus, String> {
    let dir = model_dir(root);
    if dir.exists() {
        fs::remove_dir_all(&dir).map_err(|error| error.to_string())?;
    }
    voice_runtime::delete_runtime(root)?;
    Ok(model_status(root))
}

pub fn delete_profile(
    app: &AppHandle,
    worker: &VoiceWorker,
    profile_id: String,
) -> Result<Vec<VoiceProfileSummary>, String> {
    delete_profile_at(&voice_root(app)?, worker, &profile_id)
}

fn delete_profile_at(root: &Path, worker: &VoiceWorker, profile_id: &str) -> Result<Vec<VoiceProfileSummary>, String> {
    let id = clean_id(profile_id)?;
    if is_starter_profile(&id) {
        return Err("Starter voices stay on this computer.".into());
    }
    // The engine knows a voice by its recording's path. A new voice under the same name gets the
    // same path, and would be spoken in the deleted voice.
    worker.release();
    let dir = profile_dir(root, &id);
    if dir.exists() {
        fs::remove_dir_all(dir).map_err(|error| error.to_string())?;
    }
    Ok(profile_summaries(root))
}

pub fn save_reference_from_path(
    app: &AppHandle,
    input: SaveVoiceReferenceFromPathInput,
) -> Result<VoiceProfileSummary, String> {
    let root = voice_root(app)?;
    fs::create_dir_all(&root).map_err(|error| error.to_string())?;
    let profile_id = clean_id(&input.profile_id)?;
    let reference = supervisor_storage_file(&root, &input.reference_audio_path, "recording")?;

    let display_name = clean_display_name(input.display_name.as_deref(), &profile_id);
    let dir = profile_dir(&root, &profile_id);
    fs::create_dir_all(&dir).map_err(|error| error.to_string())?;
    copy_whole(&reference, &dir.join("reference.wav")).map_err(|error| error.to_string())?;

    let metadata = VoiceProfileMetadata {
        profile_id: profile_id.clone(),
        display_name,
        tone: read_profile_metadata(&dir).and_then(|existing| existing.tone),
    };
    write_json(&dir.join("profile.json"), &metadata)?;
    profile_summary(&dir, &profile_id)
}

pub fn start_recording(
    app: &AppHandle,
    state: &Mutex<VoiceRecordingState>,
) -> Result<VoiceRecordingSnapshot, String> {
    // Ask first, so the prompt names Supervisor and a "no" is said, not recorded as silence.
    // Before the lock: the user may take a while to answer, and status reads must not wait.
    #[cfg(target_os = "macos")]
    crate::macos::microphone_access()?;
    let root = voice_root(app)?;
    fs::create_dir_all(recordings_dir(&root)).map_err(|error| error.to_string())?;
    let mut recording = state
        .lock()
        .map_err(|_| RESTART_FOR_RECORDING.to_string())?;
    if recording.phase == VoiceRecordingPhase::Recording {
        return Ok(recording_snapshot(&recording));
    }
    if let Some(previous) = recording.last.take() {
        let _ = fs::remove_file(previous.path);
    }

    let (command_tx, command_rx) = mpsc::channel();
    let (ready_tx, ready_rx) = mpsc::channel();
    std::thread::spawn(move || run_recording_thread(command_rx, ready_tx));
    ready_rx
        .recv_timeout(Duration::from_secs(15))
        .map_err(|_| "Microphone did not become ready.".to_string())??;

    recording.phase = VoiceRecordingPhase::Recording;
    recording.started_at = Some(Instant::now());
    recording.command = Some(command_tx);
    recording.error = None;
    Ok(recording_snapshot(&recording))
}

pub fn stop_recording(
    app: &AppHandle,
    state: &Mutex<VoiceRecordingState>,
) -> Result<VoiceRecordingSnapshot, String> {
    let command = {
        let mut recording = state
            .lock()
            .map_err(|_| RESTART_FOR_RECORDING.to_string())?;
        if recording.phase != VoiceRecordingPhase::Recording {
            return Ok(recording_snapshot(&recording));
        }
        recording.command.take()
    };
    let Some(command) = command else {
        let mut recording = state
            .lock()
            .map_err(|_| RESTART_FOR_RECORDING.to_string())?;
        recording.phase = VoiceRecordingPhase::Error;
        recording.error = Some(RECORDING_LOST.to_string());
        return Ok(recording_snapshot(&recording));
    };

    let root = voice_root(app)?;
    let dir = recordings_dir(&root);
    fs::create_dir_all(&dir).map_err(|error| error.to_string())?;
    let path = dir.join(format!("recording-{}.wav", unix_millis()));
    let (result_tx, result_rx) = mpsc::channel();
    command
        .send(RecordingCommand::Stop(path, result_tx))
        .map_err(|_| RECORDING_LOST.to_string())?;
    // A timeout is an error the dialog can show, not an early return that leaves the
    // phase on Recording with no stream behind it.
    let clip = result_rx
        .recv_timeout(Duration::from_secs(10))
        .unwrap_or_else(|_| Err("Recording did not stop cleanly.".to_string()));

    let mut recording = state
        .lock()
        .map_err(|_| RESTART_FOR_RECORDING.to_string())?;
    recording.started_at = None;
    match clip {
        Ok(clip) => {
            if let Some(previous) = recording.last.take() {
                let _ = fs::remove_file(previous.path);
            }
            recording.phase = VoiceRecordingPhase::Recorded;
            recording.last = Some(clip);
            recording.error = None;
        }
        Err(error) => {
            recording.phase = VoiceRecordingPhase::Error;
            recording.error = Some(error);
        }
    }
    Ok(recording_snapshot(&recording))
}

pub fn clear_recording(
    state: &Mutex<VoiceRecordingState>,
) -> Result<VoiceRecordingSnapshot, String> {
    let command = {
        let mut recording = state
            .lock()
            .map_err(|_| RESTART_FOR_RECORDING.to_string())?;
        recording.command.take()
    };
    if let Some(command) = command {
        let (done_tx, done_rx) = mpsc::channel();
        let _ = command.send(RecordingCommand::Cancel(done_tx));
        let _ = done_rx.recv_timeout(Duration::from_secs(2));
    }

    let mut recording = state
        .lock()
        .map_err(|_| RESTART_FOR_RECORDING.to_string())?;
    if let Some(last) = recording.last.take() {
        let _ = fs::remove_file(last.path);
    }
    recording.phase = VoiceRecordingPhase::Idle;
    recording.started_at = None;
    recording.error = None;
    Ok(recording_snapshot(&recording))
}

/// The app is quitting: a recording nobody saved goes too, since nothing knows of it at the next
/// start. Quitting waits for nothing here: one still being made is only in memory.
pub fn drop_unsaved_recording(state: &Mutex<VoiceRecordingState>) {
    if let Some(last) = state.try_lock().ok().and_then(|mut recording| recording.last.take()) {
        let _ = fs::remove_file(last.path);
    }
}

/// Records which tone a voice speaks in sessions. Starter voices included: they have profiles too.
pub fn set_profile_tone(
    app: &AppHandle,
    profile_id: String,
    tone: String,
) -> Result<VoiceProfileSummary, String> {
    let tone = tone.trim();
    if tone.is_empty() || tone.chars().count() > 80 {
        return Err("A personality name must be 1 to 80 characters.".to_string());
    }
    edit_profile(app, &profile_id, |metadata| metadata.tone = Some(tone.to_string()))
}

/// Renames a voice. Starter voices included: the name is the user's, and reseeding keeps it.
pub fn rename_profile(
    app: &AppHandle,
    profile_id: String,
    display_name: String,
) -> Result<VoiceProfileSummary, String> {
    let name = display_name.trim();
    if name.is_empty() || name.chars().count() > 80 {
        return Err("A voice name must be 1 to 80 characters.".to_string());
    }
    edit_profile(app, &profile_id, |metadata| metadata.display_name = name.to_string())
}

fn edit_profile(
    app: &AppHandle,
    profile_id: &str,
    edit: impl FnOnce(&mut VoiceProfileMetadata),
) -> Result<VoiceProfileSummary, String> {
    let root = voice_root(app)?;
    let profile_id = clean_id(profile_id)?;
    let dir = profile_dir(&root, &profile_id);
    if !dir.exists() {
        return Err("That voice was not found.".to_string());
    }
    let mut metadata = metadata_or_default(&dir, &profile_id);
    edit(&mut metadata);
    write_json(&dir.join("profile.json"), &metadata)?;
    profile_summary(&dir, &profile_id)
}

pub fn delete_profile_clips(
    app: &AppHandle,
    profile_id: String,
) -> Result<VoiceProfileSummary, String> {
    let root = voice_root(app)?;
    let profile_id = clean_id(&profile_id)?;
    let dir = profile_dir(&root, &profile_id);
    if !dir.exists() {
        return Err("That voice was not found.".to_string());
    }

    let clips_dir = dir.join("clips");
    if clips_dir.exists() {
        fs::remove_dir_all(&clips_dir).map_err(|error| error.to_string())?;
    }

    profile_summary(&dir, &profile_id)
}

pub fn delete_clip(
    app: &AppHandle,
    input: DeleteVoiceClipInput,
) -> Result<VoiceProfileSummary, String> {
    let root = voice_root(app)?;
    let profile_id = clean_id(&input.profile_id)?;
    let clip_id = clean_id(&input.clip_id)?;
    let clips_dir = profile_dir(&root, &profile_id).join("clips");
    let mut deleted = false;

    if clips_dir.exists() {
        for entry in fs::read_dir(&clips_dir).map_err(|error| error.to_string())? {
            let path = entry.map_err(|error| error.to_string())?.path();
            if path.is_file() && clip_path_matches(&path, &clip_id) {
                fs::remove_file(&path).map_err(|error| error.to_string())?;
                deleted = true;
            }
        }
    }

    if !deleted {
        return Err("That line's audio was not found.".to_string());
    }

    profile_summary(&profile_dir(&root, &profile_id), &profile_id)
}

/// Takes the audio of deleted lines out of every voice.
pub fn delete_lines_audio(app: &AppHandle, line_ids: &[String]) -> Result<Vec<VoiceProfileSummary>, String> {
    delete_lines_audio_at(&voice_root(app)?, Some(app), line_ids)
}

/// A starter voice keeps the takes the app shipped: they came with it, nobody made them here. One
/// file that can't be removed leaves none of the others behind.
fn delete_lines_audio_at(
    root: &Path,
    app: Option<&AppHandle>,
    line_ids: &[String],
) -> Result<Vec<VoiceProfileSummary>, String> {
    let mut failed = None;
    for voice in fs::read_dir(profiles_dir(root)).into_iter().flatten().flatten() {
        let id = voice.file_name().to_string_lossy().into_owned();
        for clip in fs::read_dir(voice.path().join("clips")).into_iter().flatten().flatten().map(|entry| entry.path()) {
            let Some(line) = line_ids.iter().find(|line| clip_path_matches(&clip, line)) else {
                continue;
            };
            let shipped = is_starter_profile(&id)
                && came_with_the_app(&clip, &starter_resource(&format!("{id}/{line}.wav"), app).unwrap_or_default());
            if !shipped {
                if let Err(error) = fs::remove_file(&clip) {
                    failed = Some(crate::plain("Some of the deleted audio could not be removed.", error));
                }
            }
        }
    }
    failed.map_or_else(|| Ok(profile_summaries(root)), Err)
}

pub fn generate_clips(
    app: AppHandle,
    worker: &VoiceWorker,
    input: GenerateVoiceClipsInput,
) -> Result<VoiceProfileSummary, String> {
    let root = voice_root(&app)?;
    fs::create_dir_all(&root).map_err(|error| error.to_string())?;
    prepare_voice_folder(&root, Some(&app));
    let profile_id = clean_id(&input.profile_id)?;
    let dir = profile_dir(&root, &profile_id);
    let reference = dir.join("reference.wav");
    if !reference.is_file() {
        return Err("The recording was not found.".to_string());
    }
    if !engine_installed_at(&root) {
        return Err("Download the voice engine before generating lines.".to_string());
    }
    ensure_generation_ram(worker.is_loaded())?;

    let phrases = input.phrases;
    validate_phrases(&phrases)?;

    let staging = generation_staging_dir(&dir);
    fs::create_dir_all(&staging).map_err(|error| error.to_string())?;

    let merged = worker
        .run_job(&root, &reference, &staging, &phrases)
        .and_then(|()| merge_generated_clips(&dir, &staging));
    let _ = fs::remove_dir_all(&staging);
    merged?;
    profile_summary(&dir, &profile_id)
}

fn status_for_root(root: &Path, worker_loaded: bool) -> VoiceBackendStatus {
    let model = model_status(root);
    let runtime = voice_runtime::status(root);
    VoiceBackendStatus {
        system: system_info(root, worker_loaded),
        model,
        runtime,
        profiles: profile_summaries(root),
    }
}

/// Size checks only. The Voice screen polls this, and hashing the model pack keeps the disk busy.
fn model_status(root: &Path) -> VoiceModelStatus {
    let dir = model_dir(root);
    VoiceModelStatus {
        installed: MODEL_FILES.iter().all(|file| model_file_valid(&dir, file)),
        installed_bytes: dir_size(&dir).unwrap_or(0),
        on_disk: holds_a_file(&dir) || voice_runtime::on_disk(root),
        required_bytes: missing_bytes(&dir, MODEL_FILES) + voice_runtime::missing_bytes(root),
    }
}

fn model_file_valid(dir: &Path, file: &ModelFile) -> bool {
    fs::metadata(dir.join(file.path)).is_ok_and(|metadata| metadata.is_file() && metadata.len() == file.bytes)
}

fn download_snapshot(state: &VoiceDownloadState, root: &Path) -> VoiceDownloadSnapshot {
    let elapsed_seconds = state
        .started_at
        .map(|started| started.elapsed().as_secs())
        .unwrap_or(0);
    let transferred = state
        .downloaded_bytes
        .saturating_sub(state.started_downloaded_bytes);
    let eta_seconds =
        if state.phase == VoiceDownloadPhase::Downloading
            && state.step == DownloadStep::Downloading
            && transferred > 0
            && elapsed_seconds > 0
        {
            let remaining = state.total_bytes.saturating_sub(state.downloaded_bytes);
            let bytes_per_second = transferred / elapsed_seconds.max(1);
            (bytes_per_second > 0).then_some(remaining.div_ceil(bytes_per_second))
        } else {
            None
        };

    VoiceDownloadSnapshot {
        phase: state.phase,
        downloaded_bytes: state.downloaded_bytes,
        total_bytes: state.total_bytes,
        eta_seconds,
        step: state.step,
        // Only an error is shown; every other phase speaks through `phase` and `step`.
        message: state.error.clone().unwrap_or_default(),
        up_to_date: state.phase == VoiceDownloadPhase::Complete && state.up_to_date,
        check_failed: state.phase == VoiceDownloadPhase::Error
            && state.error.as_deref() == Some(UPDATE_CHECK_FAILED),
        model: model_status(root),
        runtime: voice_runtime::status(root),
    }
}

/// The model's progress counted from its first fetch, after `engine` bytes of the engine's program:
/// what was in place before (`download_model_files` passes it first) is not part of the download.
fn only_fetched(engine: u64) -> impl FnMut(DownloadProgress) -> DownloadProgress {
    let (mut in_place, mut fetching) = (0, false);
    move |model| {
        fetching |= model.step == DownloadStep::Downloading;
        if !fetching {
            in_place = model.downloaded_bytes;
        }
        DownloadProgress {
            downloaded_bytes: engine + model.downloaded_bytes - in_place,
            total_bytes: engine + model.total_bytes - in_place,
            step: model.step,
        }
    }
}

/// Ok(true) when anything was fetched; Ok(false) means everything was already in place.
fn download_pack_to_with_progress(
    root: &Path,
    cancel: Arc<AtomicBool>,
    mut progress: impl FnMut(DownloadProgress),
) -> Result<bool, String> {
    let was_installed = engine_installed_at(root);
    let mut fetched = false;
    let model_bytes = missing_bytes(&model_dir(root), MODEL_FILES);
    let model_total: u64 =
        MODEL_FILES.iter().filter(|file| !model_file_valid(&model_dir(root), file)).map(|file| file.bytes).sum();
    let runtime = voice_runtime::install_runtime(root, model_bytes, Arc::clone(&cancel), |runtime_progress| {
        fetched |= runtime_progress.step == DownloadStep::Downloading;
        progress(DownloadProgress {
            downloaded_bytes: runtime_progress.downloaded_bytes,
            total_bytes: model_total + runtime_progress.total_bytes,
            step: runtime_progress.step,
        });
    })
    .map_err(|error| engine_step_error(error, was_installed && !fetched))?;
    let mut counted = only_fetched(if fetched { runtime.required_bytes.unwrap_or(0) } else { 0 });

    let fetched_model = download_model_files(&model_dir(root), MODEL_FILES, MODEL_RELEASE_URL, cancel, |model_progress| {
        progress(counted(model_progress));
    })?;
    Ok(fetched || fetched_model)
}

/// With everything installed and nothing fetched this was a check for updates; one that never
/// reached the engine list says so. Any other reason (a newer Supervisor needed, a damaged list,
/// a full disk) is its own sentence.
fn engine_step_error(error: String, checking: bool) -> String {
    let offline = [
        voice_runtime::SERVER_UNREACHABLE,
        voice_runtime::SERVER_REFUSED,
        voice_runtime::DOWNLOAD_UNAVAILABLE,
    ];
    if checking && offline.contains(&error.as_str()) {
        UPDATE_CHECK_FAILED.to_string()
    } else {
        error
    }
}

/// Deletes the files that have the right size and the wrong contents, or that can't be read to
/// the end. Reads all of the model, so only for when something is wrong.
fn remove_damaged_files(dir: &Path, files: &[ModelFile], cancel: &AtomicBool) -> bool {
    let mut removed = false;
    for file in files.iter().filter(|file| model_file_valid(dir, file)) {
        let path = dir.join(file.path);
        let hash = sha256_file(&path, cancel);
        if cancel.load(Ordering::SeqCst) {
            break;
        }
        if hash.as_deref() != Ok(file.sha256) && fs::remove_file(&path).is_ok() {
            eprintln!("voice engine: {} was damaged and is deleted", file.path);
            removed = true;
        }
    }
    removed
}

/// What the missing files still need on the disk: a part an earlier attempt left is already there.
fn missing_bytes(dir: &Path, files: &[ModelFile]) -> u64 {
    files
        .iter()
        .filter(|file| !model_file_valid(dir, file))
        .map(|file| file.bytes.saturating_sub(voice_runtime::file_bytes(&part_path(&dir.join(file.path)))))
        .sum()
}

/// A failed attempt leaves `<file>.download` for the next one to resume from.
fn part_path(target: &Path) -> PathBuf {
    target.with_extension("download")
}

/// Fetches only the files whose size or hash disagrees with the table; a file that matches is
/// counted, before the first fetch, and never touched. Ok(true) when anything was fetched.
/// `release` is where the files are published.
fn download_model_files(
    dir: &Path,
    files: &[ModelFile],
    release: &str,
    cancel: Arc<AtomicBool>,
    mut progress: impl FnMut(DownloadProgress),
) -> Result<bool, String> {
    let total: u64 = files.iter().map(|file| file.bytes).sum();
    let mut report = |downloaded_bytes, step| progress(DownloadProgress { downloaded_bytes, total_bytes: total, step });
    // Every file the right size: each was hashed before it was moved into place, so the daily
    // check does not read 1.9 GB again.
    if files.iter().all(|file| model_file_valid(dir, file)) {
        report(total, DownloadStep::Checking);
        return Ok(false);
    }
    fs::create_dir_all(dir).map_err(|error| error.to_string())?;
    ensure_free_space(dir, missing_bytes(dir, files))?;
    let client = voice_runtime::download_client()?;
    let mut completed_bytes = 0u64;
    let mut files: Vec<_> = files.iter().collect();
    files.sort_by_key(|file| !model_file_valid(dir, file));

    for file in files {
        if cancel.load(Ordering::SeqCst) {
            return Err(DOWNLOAD_CANCELLED.to_string());
        }
        let target = dir.join(file.path);
        // One hash per file: a valid one is counted and skipped. The hash stops on cancel.
        let size_ok = fs::metadata(&target).map(|meta| meta.len() == file.bytes).unwrap_or(false);
        if size_ok {
            report(completed_bytes, DownloadStep::Checking);
        }
        if size_ok && sha256_file(&target, &cancel)? == file.sha256 {
            completed_bytes += file.bytes;
            report(completed_bytes, DownloadStep::Checking);
            continue;
        }
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent).map_err(|error| error.to_string())?;
        }

        let tmp = part_path(&target);
        voice_runtime::fetch_file(&client, &model_file_url(release, file.path), &tmp, file.bytes, &cancel, |bytes| {
            report(completed_bytes + bytes, DownloadStep::Downloading);
        })?;
        report(completed_bytes + file.bytes, DownloadStep::Checking);
        let hash = sha256_file(&tmp, &cancel);
        if cancel.load(Ordering::SeqCst) {
            let _ = fs::remove_file(&tmp);
            return Err(DOWNLOAD_CANCELLED.to_string());
        }
        if hash? != file.sha256 {
            let _ = fs::remove_file(&tmp);
            return Err(crate::plain("Part of the download was damaged. Try again.", file.path));
        }
        fs::rename(&tmp, &target).map_err(|error| error.to_string())?;
        completed_bytes += file.bytes;
    }

    Ok(true)
}

const LINE_NOT_SAVED: &str = "The line could not be saved. Check that the disk isn't full, then try again.";

/// Copies a file whole or not at all: a full disk or a crash midway leaves what was there.
fn copy_whole(from: &Path, to: &Path) -> io::Result<()> {
    let part = to.with_extension("part");
    fs::copy(from, &part).and_then(|_| fs::rename(&part, to)).inspect_err(|_| {
        let _ = fs::remove_file(&part);
    })
}

fn merge_generated_clips(profile_dir: &Path, staging_dir: &Path) -> Result<(), String> {
    let staged_clips = staging_dir.join("clips");
    if !staged_clips.is_dir() {
        return Err("The voice engine finished without generating the line. Try again.".to_string());
    }

    let clips_dir = profile_dir.join("clips");
    fs::create_dir_all(&clips_dir).map_err(|error| error.to_string())?;
    let staged = fs::read_dir(&staged_clips).map_err(|error| error.to_string())?;
    for entry in staged {
        let staged_path = entry.map_err(|error| error.to_string())?.path();
        if !staged_path.is_file() {
            continue;
        }
        let Some(file_name) = staged_path.file_name() else {
            continue;
        };
        let phrase_id = staged_path
            .file_stem()
            .and_then(|value| value.to_str())
            .map(clip_phrase_id)
            .unwrap_or_default();
        let target = clips_dir.join(file_name);
        // The new take is in place before the old one goes: a full disk keeps what there was.
        fs::rename(&staged_path, &target).map_err(|error| crate::plain(LINE_NOT_SAVED, error))?;
        if !phrase_id.is_empty() {
            let existing = fs::read_dir(&clips_dir).map_err(|error| error.to_string())?;
            for old in existing {
                let old_path = old.map_err(|error| error.to_string())?.path();
                if old_path != target && clip_path_matches(&old_path, phrase_id) {
                    fs::remove_file(&old_path).map_err(|error| error.to_string())?;
                }
            }
        }
    }
    Ok(())
}

fn clip_phrase_id(stem: &str) -> &str {
    stem.split_once('_')
        .filter(|(head, _)| !head.is_empty() && head.chars().all(|ch| ch.is_ascii_digit()))
        .map(|(_, rest)| rest)
        .unwrap_or(stem)
}

/// Refuses a download that would not fit: `needed` bytes plus a margin, on the disk under `path`.
pub(crate) fn ensure_free_space(path: &Path, needed: u64) -> Result<(), String> {
    let recommended = needed + EXTRA_DOWNLOAD_HEADROOM_BYTES;
    let Some(available) = available_disk_bytes(path) else {
        return Ok(());
    };
    if available < recommended {
        return Err(format!(
            "Not enough free disk space for the voice engine: it needs about {} free and this disk has {}.",
            format_bytes(recommended),
            format_bytes(available)
        ));
    }
    Ok(())
}

/// The release holds the model's files flat, each prefixed with the model's name; a path
/// with directories in it has its slashes turned into "__".
fn model_file_url(release: &str, path: &str) -> String {
    format!("{release}/chatterbox-nano-{}", path.replace('/', "__"))
}

fn profile_summaries(root: &Path) -> Vec<VoiceProfileSummary> {
    let dir = profiles_dir(root);
    let Ok(entries) = fs::read_dir(dir) else {
        return Vec::new();
    };

    let mut profiles = entries
        .flatten()
        .filter_map(|entry| {
            let path = entry.path();
            if !path.is_dir() {
                return None;
            }
            let id = path.file_name()?.to_string_lossy().into_owned();
            profile_summary(&path, &id).ok()
        })
        .collect::<Vec<_>>();
    profiles.sort_by(|left, right| left.display_name.cmp(&right.display_name));
    profiles
}

fn profile_summary(dir: &Path, fallback_id: &str) -> Result<VoiceProfileSummary, String> {
    let metadata = metadata_or_default(dir, fallback_id);
    let clips = clip_summaries(&dir.join("clips"))?;
    let reference_path = dir.join("reference.wav");

    Ok(VoiceProfileSummary {
        profile_id: metadata.profile_id,
        display_name: metadata.display_name,
        profile_dir: dir.to_string_lossy().into_owned(),
        reference_path: reference_path.exists().then(|| reference_path.to_string_lossy().into_owned()),
        tone: metadata.tone,
        clips,
    })
}

fn read_profile_metadata(dir: &Path) -> Option<VoiceProfileMetadata> {
    let bytes = fs::read(dir.join("profile.json")).ok()?;
    serde_json::from_slice(&bytes).ok()
}

fn metadata_or_default(dir: &Path, profile_id: &str) -> VoiceProfileMetadata {
    read_profile_metadata(dir).unwrap_or_else(|| VoiceProfileMetadata {
        profile_id: profile_id.to_string(),
        display_name: profile_id.to_string(),
        tone: None,
    })
}

const MIN_CLIP_BYTES: u64 = 44;

fn clip_summaries(dir: &Path) -> Result<Vec<VoiceClipSummary>, String> {
    let Ok(entries) = fs::read_dir(dir) else {
        return Ok(Vec::new());
    };
    let mut clips = Vec::new();
    for entry in entries {
        let path = entry.map_err(|error| error.to_string())?.path();
        if path.extension().and_then(|value| value.to_str()) != Some("wav") {
            continue;
        }
        let bytes = match fs::metadata(&path) {
            Ok(meta) if meta.is_file() => meta.len(),
            _ => continue,
        };
        if bytes < MIN_CLIP_BYTES || !path.exists() {
            continue;
        }
        let Some(clip_id) = path.file_stem().map(|value| value.to_string_lossy().into_owned()) else {
            continue;
        };
        clips.push(VoiceClipSummary {
            phrase_id: clip_phrase_id(&clip_id).to_string(),
            clip_id,
            path: path.to_string_lossy().into_owned(),
        });
    }
    // One folder, so the path orders them as the file name does.
    clips.sort_by(|left, right| left.path.cmp(&right.path));
    Ok(clips)
}

fn clip_path_matches(path: &Path, clip_id: &str) -> bool {
    let Some(stem) = path.file_stem().and_then(|value| value.to_str()) else {
        return false;
    };
    // Exact id, not a suffix: `custom_gentle_come_on_back` is a different line from
    // `gentle_come_on_back`.
    stem == clip_id || clip_phrase_id(stem) == clip_id
}

fn recording_snapshot(state: &VoiceRecordingState) -> VoiceRecordingSnapshot {
    if state.phase == VoiceRecordingPhase::Recording {
        let elapsed_seconds = state
            .started_at
            .map(|started_at| started_at.elapsed().as_secs())
            .unwrap_or(0);
        return VoiceRecordingSnapshot {
            phase: VoiceRecordingPhase::Recording,
            path: None,
            bytes: 0,
            duration_seconds: elapsed_seconds as f64,
            elapsed_seconds,
            message: "Recording.".to_string(),
        };
    }

    if let Some(last) = &state.last {
        return VoiceRecordingSnapshot {
            phase: VoiceRecordingPhase::Recorded,
            path: Some(last.path.to_string_lossy().into_owned()),
            bytes: last.bytes,
            duration_seconds: last.duration_seconds,
            elapsed_seconds: last.duration_seconds.round() as u64,
            message: "Recording ready.".to_string(),
        };
    }

    if let Some(error) = &state.error {
        return VoiceRecordingSnapshot {
            phase: VoiceRecordingPhase::Error,
            path: None,
            bytes: 0,
            duration_seconds: 0.0,
            elapsed_seconds: 0,
            message: error.clone(),
        };
    }

    VoiceRecordingSnapshot {
        phase: VoiceRecordingPhase::Idle,
        path: None,
        bytes: 0,
        duration_seconds: 0.0,
        elapsed_seconds: 0,
        message: "Ready to record.".to_string(),
    }
}

fn run_recording_thread(
    commands: mpsc::Receiver<RecordingCommand>,
    ready: mpsc::Sender<Result<(), String>>,
) {
    let host = cpal::default_host();
    // The user sees plain words; the device's own account goes to stderr for a problem report.
    let Some(device) = host.default_input_device() else {
        eprintln!("Supervisor voice recording: no default input device");
        let _ = ready.send(Err(NO_MICROPHONE.to_string()));
        return;
    };
    let supported_config = match device.default_input_config() {
        Ok(config) => config,
        Err(error) => {
            eprintln!("Supervisor voice recording: default input config: {error}");
            let _ = ready.send(Err(microphone_start_failed()));
            return;
        }
    };
    let sample_rate = supported_config.sample_rate().0;
    let channels = usize::from(supported_config.channels());
    let stream_config = supported_config.config();
    let max_samples = sample_rate as usize * MAX_RECORDING_SECONDS as usize;
    let samples = Arc::new(Mutex::new(Vec::new()));
    let capture_samples = Arc::clone(&samples);
    let error_handler = |error| eprintln!("Supervisor voice recording stream error: {error}");
    let stream = match supported_config.sample_format() {
        SampleFormat::F32 => device.build_input_stream(
            &stream_config,
            move |data: &[f32], _| {
                capture_samples_from(data, channels, max_samples, &capture_samples, |v| {
                    (v.clamp(-1.0, 1.0) * i16::MAX as f32) as i16
                })
            },
            error_handler,
            None,
        ),
        SampleFormat::I16 => device.build_input_stream(
            &stream_config,
            move |data: &[i16], _| {
                capture_samples_from(data, channels, max_samples, &capture_samples, |v| v)
            },
            error_handler,
            None,
        ),
        SampleFormat::U16 => device.build_input_stream(
            &stream_config,
            move |data: &[u16], _| {
                capture_samples_from(data, channels, max_samples, &capture_samples, |v| {
                    (i32::from(v) - 32768) as i16
                })
            },
            error_handler,
            None,
        ),
        format => {
            eprintln!("Supervisor voice recording: unsupported sample format {format:?}");
            let _ = ready.send(Err(microphone_start_failed()));
            return;
        }
    };
    let stream = match stream {
        Ok(stream) => stream,
        Err(error) => {
            eprintln!("Supervisor voice recording: build input stream: {error}");
            let _ = ready.send(Err(microphone_start_failed()));
            return;
        }
    };
    if let Err(error) = stream.play() {
        eprintln!("Supervisor voice recording: start stream: {error}");
        let _ = ready.send(Err(microphone_start_failed()));
        return;
    }
    let _ = ready.send(Ok(()));

    let mut stream = Some(stream);
    loop {
        let full = samples.lock().map(|s| s.len() >= max_samples).unwrap_or(false);
        if full {
            // Release the mic; the stop below reports the limit.
            stream = None;
        }
        match commands.recv_timeout(Duration::from_millis(200)) {
            Ok(RecordingCommand::Stop(path, result)) => {
                drop(stream);
                let captured = samples
                    .lock()
                    .map(|samples| samples.clone())
                    .unwrap_or_default();
                let _ = result.send(if full {
                    Err(format!(
                        "Recording stopped at the {MAX_RECORDING_SECONDS} second limit. Make a shorter recording; 20 to 30 seconds is plenty."
                    ))
                } else {
                    recording_clip_from_samples(path, captured, sample_rate)
                });
                return;
            }
            Ok(RecordingCommand::Cancel(done)) => {
                drop(stream);
                let _ = done.send(());
                return;
            }
            Err(mpsc::RecvTimeoutError::Timeout) => continue,
            Err(mpsc::RecvTimeoutError::Disconnected) => return,
        }
    }
}

const NO_MICROPHONE: &str =
    "No microphone was found. Plug one in or pick one in your system's sound settings, then try again.";

/// Where the OS keeps the microphone switch, for messages that ask the user to check it.
fn microphone_settings_hint() -> &'static str {
    if cfg!(target_os = "macos") {
        " (System Settings > Privacy & Security > Microphone)"
    } else if cfg!(target_os = "windows") {
        " (Settings > Privacy & security > Microphone)"
    } else {
        ""
    }
}

/// Any failure between finding the microphone and hearing from it: the causes a user can fix
/// are another app holding it or the OS not allowing Supervisor to use it.
fn microphone_start_failed() -> String {
    format!(
        "The microphone couldn't be started. Check that nothing else is using it and that Supervisor is allowed to use it{}, then try again.",
        microphone_settings_hint()
    )
}

/// A blocked microphone records digital silence on macOS (and on Windows with the privacy
/// switch off) instead of failing; a voice made from that would be a voice of nothing.
fn silent_recording_message() -> String {
    format!(
        "No voice was heard in that recording. Check that Supervisor can use the microphone{} and that the right one is selected in your sound settings, then record again.",
        microphone_settings_hint()
    )
}

const RECORDING_TOO_SHORT: &str = "That recording is too short. Read for 20 to 30 seconds.";

/// Under a second of sound above -50 dBFS, in 20 ms blocks: digital silence, or the hum of a quiet
/// room through a microphone that isn't the one being spoken into (its peak measured at -50 dBFS
/// on a laptop). Someone reading aloud is at about -20, so a faint microphone still passes.
fn is_silent(samples: &[i16], sample_rate: u32) -> bool {
    const FLOOR: f64 = 104.0;
    let block = (sample_rate as usize / 50).max(1);
    let heard = samples
        .chunks_exact(block)
        .filter(|chunk| {
            let power: f64 = chunk.iter().map(|&sample| f64::from(sample).powi(2)).sum();
            power / block as f64 > FLOOR * FLOOR
        })
        .count();
    heard < 50
}

fn recording_clip_from_samples(
    path: PathBuf,
    samples: Vec<i16>,
    sample_rate: u32,
) -> Result<VoiceRecordingClip, String> {
    if samples.is_empty() {
        return Err("No audio was captured.".to_string());
    }
    if samples.len() < sample_rate as usize * MIN_RECORDING_SECONDS as usize {
        return Err(RECORDING_TOO_SHORT.to_string());
    }
    if is_silent(&samples, sample_rate) {
        return Err(silent_recording_message());
    }
    write_wav(&path, &samples, sample_rate)?;
    let bytes = fs::metadata(&path)
        .map_err(|error| error.to_string())?
        .len();
    let duration_seconds = samples.len() as f64 / f64::from(sample_rate);
    Ok(VoiceRecordingClip {
        path,
        bytes,
        duration_seconds,
    })
}

/// Keeps the first channel of each frame, converted to i16, up to `max_samples` in total.
fn capture_samples_from<T: Copy>(
    data: &[T],
    channels: usize,
    max_samples: usize,
    samples: &Arc<Mutex<Vec<i16>>>,
    convert: impl Fn(T) -> i16,
) {
    if channels == 0 {
        return;
    }
    if let Ok(mut output) = samples.lock() {
        let room = max_samples.saturating_sub(output.len());
        output.extend(data.chunks(channels).take(room).map(|frame| convert(frame[0])));
    }
}

fn write_wav(path: &Path, samples: &[i16], sample_rate: u32) -> Result<(), String> {
    let spec = hound::WavSpec {
        channels: 1,
        sample_rate,
        bits_per_sample: 16,
        sample_format: hound::SampleFormat::Int,
    };
    let mut writer = hound::WavWriter::create(path, spec).map_err(|error| error.to_string())?;
    for sample in samples {
        writer
            .write_sample(*sample)
            .map_err(|error| error.to_string())?;
    }
    writer.finalize().map_err(|error| error.to_string())
}

fn clean_display_name(value: Option<&str>, fallback: &str) -> String {
    value
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .unwrap_or(fallback)
        .chars()
        .take(80)
        .collect()
}

fn validate_phrases(phrases: &[VoicePhraseInput]) -> Result<(), String> {
    if phrases.is_empty() {
        return Err("Pick at least one line to generate.".to_string());
    }
    for phrase in phrases {
        clean_id(&phrase.id)?;
        if phrase.text.trim().is_empty() {
            return Err("One of the lines has no words. Edit it, then generate again.".to_string());
        }
    }
    Ok(())
}

fn clean_id(value: &str) -> Result<String, String> {
    let trimmed = value.trim();
    if trimmed.is_empty()
        || trimmed.len() > 80
        || !trimmed
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-' || byte == b'_')
    {
        // Ids come from the app, never typed; a bad one is a line or voice that is not there.
        return Err(crate::plain("That line or voice was not found. Try again.", value));
    }
    Ok(trimmed.to_string())
}

fn system_info(root: &Path, worker_loaded: bool) -> VoiceSystemInfo {
    let total_ram_bytes = total_ram_bytes();
    let (available_ram_bytes, need) = memory_gate(worker_loaded, available_ram_bytes(), droppable_ram_bytes());
    VoiceSystemInfo {
        total_ram_bytes,
        available_ram_bytes,
        min_free_ram_bytes: need,
        last_peak_ram_bytes: load_generation_budget(root).last_peak_ram_bytes,
        has_enough_ram: ram_allows_job(available_ram_bytes, total_ram_bytes, need)
            .map(|ok| ok && macos_pressure_allows()),
        too_small: machine_too_small(total_ram_bytes),
    }
}

fn machine_too_small(total_ram_bytes: Option<u64>) -> bool {
    total_ram_bytes.is_some_and(|bytes| bytes < MIN_REQUIRED_RAM_BYTES)
}

/// The free memory that decides whether a line may be made, and how much of it is needed.
/// `droppable` is the Mac's better count, for the engine's start. `available` still decides where
/// it is enough by itself, so no Mac that could make lines before that count is refused now.
fn memory_gate(worker_loaded: bool, available: Option<u64>, droppable: Option<u64>) -> (Option<u64>, u64) {
    if worker_loaded {
        (available, LOADED_WORKER_HEADROOM_BYTES)
    } else if droppable.is_some() && available < Some(MIN_AVAILABLE_RAM_BYTES) {
        (droppable, MIN_DROPPABLE_RAM_BYTES)
    } else {
        (available, MIN_AVAILABLE_RAM_BYTES)
    }
}

fn ram_allows_job(
    available_ram_bytes: Option<u64>,
    total_ram_bytes: Option<u64>,
    need: u64,
) -> Option<bool> {
    let available_ok = available_ram_bytes.map(|bytes| bytes >= need)?;
    Some(available_ok && !machine_too_small(total_ram_bytes))
}

fn macos_pressure_allows() -> bool {
    #[cfg(target_os = "macos")]
    {
        // 0 normal, 1 warning, 2 urgent, 3 critical.
        match crate::macos::memory_pressure_level() {
            // 1 normal, 2 warning, 4 critical. Loading the model can itself raise a warning
            // on an 8 GB Mac, so only critical blocks.
            Some(level) if level >= 4 => false,
            _ => true,
        }
    }
    #[cfg(not(target_os = "macos"))]
    {
        true
    }
}

fn ensure_generation_ram(worker_loaded: bool) -> Result<(), String> {
    if machine_too_small(total_ram_bytes()) {
        return Err("Generating lines takes a computer with 8 GB of memory.".into());
    }
    if !macos_pressure_allows() {
        return Err(
            "macOS is under memory pressure. Close other apps, then try again.".into(),
        );
    }
    let (available, need) = memory_gate(worker_loaded, available_ram_bytes(), droppable_ram_bytes());
    match ram_allows_job(available, total_ram_bytes(), need) {
        Some(true) => Ok(()),
        Some(false) => Err(format!(
            "Not enough free memory to generate lines. Supervisor needs about {} and this computer has {} available. Close other apps and try again.",
            format_bytes(need),
            available.map(format_bytes).unwrap_or_default()
        )),
        None if cfg!(target_os = "windows") => Err(
            "Couldn't measure free memory, so no lines were generated. Try again.".to_string(),
        ),
        None => Ok(()),
    }
}

fn format_bytes(bytes: u64) -> String {
    if bytes >= GIBIBYTE {
        format!("{:.1} GB", bytes as f64 / GIBIBYTE as f64)
    } else if bytes >= 1024 * 1024 {
        format!("{:.0} MB", bytes as f64 / (1024.0 * 1024.0))
    } else {
        format!("{bytes} B")
    }
}

fn generation_budget_path(root: &Path) -> PathBuf {
    root.join("generation_ram.json")
}

fn load_generation_budget(root: &Path) -> GenerationRamBudget {
    let Ok(bytes) = fs::read(generation_budget_path(root)) else {
        return GenerationRamBudget::default();
    };
    serde_json::from_slice(&bytes).unwrap_or_default()
}

fn persist_generation_peak(root: &Path, peak_ram_bytes: u64) {
    const MIN_USEFUL_PEAK: u64 = 2 * GIBIBYTE;
    if peak_ram_bytes < MIN_USEFUL_PEAK {
        return;
    }
    let mut budget = load_generation_budget(root);
    if budget
        .last_peak_ram_bytes
        .map(|old| peak_ram_bytes > old)
        .unwrap_or(true)
    {
        budget.last_peak_ram_bytes = Some(peak_ram_bytes);
        let _ = write_json(&generation_budget_path(root), &budget);
    }
}

/// The worker and anything it started: it leads its own process group (see the spawns).
#[cfg(unix)]
pub(crate) fn kill_process_group(pid: u32) {
    let _ = std::process::Command::new("kill")
        .args(["-9", "--", &format!("-{pid}")])
        .status();
}

/// Ties a child to this process, so that it ends with the app however the app ends. On Windows a
/// job object does it when its handle closes, on a Mac a helper that `bind_mac_helper` starts.
pub(crate) struct WorkerLifetime {
    #[cfg(windows)]
    job: Option<isize>,
    /// The worker's process group, and the helper in it.
    #[cfg(target_os = "macos")]
    helper: Option<(u32, Child)>,
}

impl Drop for WorkerLifetime {
    fn drop(&mut self) {
        #[cfg(windows)]
        if let Some(job) = self.job.take() {
            unsafe {
                let _ = windows::Win32::Foundation::CloseHandle(
                    windows::Win32::Foundation::HANDLE(job as *mut core::ffi::c_void),
                );
            };
        }
        // Cancel and quit have ended the whole group by now. After a worker that ended by itself
        // the helper is still there; until it is reaped, no other group can get its number.
        #[cfg(target_os = "macos")]
        if let Some((group, mut helper)) = self.helper.take() {
            if matches!(helper.try_wait(), Ok(None)) {
                kill_process_group(group);
            }
            let _ = helper.wait();
        }
    }
}

struct ClearOnDrop<'a>(&'a AtomicBool);

impl Drop for ClearOnDrop<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

const ENGINE_STOPPED: &str = "The voice engine stopped. Try Generate again.";
const ENGINE_DAMAGED: &str = "Part of the voice engine is damaged. Download it again, then press Generate.";

/// The person reads that the engine stopped; its last stderr line goes to the log, so a
/// startup failure can still be traced.
fn worker_stopped(tail: &Mutex<Vec<u8>>) -> String {
    let text = tail
        .lock()
        .map(|bytes| String::from_utf8_lossy(&bytes).into_owned())
        .unwrap_or_default();
    match text.lines().rev().find(|line| !line.trim().is_empty()) {
        Some(line) => crate::plain(ENGINE_STOPPED, line.trim().chars().take(200).collect::<String>()),
        None => ENGINE_STOPPED.to_string(),
    }
}

pub(crate) fn bind_worker_lifetime(child: &std::process::Child) -> WorkerLifetime {
    #[cfg(windows)]
    {
        WorkerLifetime {
            job: bind_windows_job(child)
                .map_err(|error| eprintln!("A worker is not tied to Supervisor and could outlive it: {error}"))
                .ok(),
        }
    }
    #[cfg(target_os = "macos")]
    {
        WorkerLifetime {
            helper: bind_mac_helper(child.id())
                .map_err(|error| eprintln!("A worker is not tied to Supervisor and could outlive it: {error}"))
                .ok(),
        }
    }
    #[cfg(not(any(windows, target_os = "macos")))]
    {
        let _ = child;
        WorkerLifetime {}
    }
}

/// A shell in the worker's process group that waits on a pipe only this app holds (Rust opens
/// pipes so that no program started later inherits them). The app's end, a crash included, closes
/// the pipe, and the shell then ends its own group. A busy worker does not notice by itself: it
/// reads its input again only once the line is done.
#[cfg(target_os = "macos")]
fn bind_mac_helper(group: u32) -> io::Result<(u32, Child)> {
    use std::os::unix::process::CommandExt;

    let mut helper = std::process::Command::new("/bin/sh")
        .args(["-c", "read x; kill -9 0"])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .process_group(group as i32)
        .spawn()?;
    // Anywhere else it would end the wrong programs.
    if unsafe { libc::getpgid(helper.id() as libc::pid_t) } != group as libc::pid_t {
        let _ = helper.kill();
        let _ = helper.wait();
        return Err(io::Error::other("the helper is not in the worker's group"));
    }
    Ok((group, helper))
}

#[cfg(windows)]
fn bind_windows_job(child: &std::process::Child) -> windows::core::Result<isize> {
    use std::os::windows::io::AsRawHandle;
    use windows::Win32::Foundation::{CloseHandle, HANDLE};
    use windows::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, SetInformationJobObject,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JobObjectExtendedLimitInformation,
    };

    let job = unsafe { CreateJobObjectW(None, None)? };
    // Windows takes this flag in the extended structure only.
    let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    let bound = unsafe {
        SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            (&raw const limits).cast(),
            std::mem::size_of_val(&limits) as u32,
        )
        .and_then(|()| AssignProcessToJobObject(job, HANDLE(child.as_raw_handle())))
    };
    if let Err(error) = bound {
        let _ = unsafe { CloseHandle(job) };
        return Err(error);
    }
    Ok(job.0 as isize)
}

/// Working set of the worker and everything it started, in bytes.
fn process_tree_ram(pid: u32) -> Option<u64> {
    let total: u64 = process_tree_pids(pid).into_iter().filter_map(process_ram_one).sum();
    (total > 0).then_some(total)
}

fn process_tree_pids(root: u32) -> Vec<u32> {
    let mut pids = vec![root];
    let mut index = 0;
    while index < pids.len() {
        let parent = pids[index];
        for child in child_pids(parent) {
            if !pids.contains(&child) {
                pids.push(child);
            }
        }
        index += 1;
    }
    pids
}

#[cfg(target_os = "windows")]
fn child_pids(pid: u32) -> Vec<u32> {
    use windows::Win32::Foundation::CloseHandle;
    use windows::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W,
        TH32CS_SNAPPROCESS,
    };

    let snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
    let Ok(snapshot) = snapshot else {
        return Vec::new();
    };
    let mut entry = PROCESSENTRY32W {
        dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32,
        ..Default::default()
    };
    let mut children = Vec::new();
    let mut more = unsafe { Process32FirstW(snapshot, &mut entry) }.is_ok();
    while more {
        if entry.th32ParentProcessID == pid {
            children.push(entry.th32ProcessID);
        }
        more = unsafe { Process32NextW(snapshot, &mut entry) }.is_ok();
    }
    let _ = unsafe { CloseHandle(snapshot) };
    children
}

#[cfg(target_os = "macos")]
fn child_pids(pid: u32) -> Vec<u32> {
    // Ask for the count first, then for that many; a worker spawns a handful of helpers at most.
    let count = unsafe { libc::proc_listchildpids(pid as libc::pid_t, std::ptr::null_mut(), 0) };
    if count <= 0 {
        return Vec::new();
    }
    let mut pids = vec![0 as libc::pid_t; count as usize + 8];
    let bytes = (pids.len() * std::mem::size_of::<libc::pid_t>()) as libc::c_int;
    let filled = unsafe { libc::proc_listchildpids(pid as libc::pid_t, pids.as_mut_ptr().cast(), bytes) };
    pids.truncate(filled.max(0) as usize);
    pids.into_iter().filter(|&child| child > 0).map(|child| child as u32).collect()
}

#[cfg(not(any(target_os = "windows", target_os = "macos")))]
fn child_pids(_pid: u32) -> Vec<u32> {
    Vec::new()
}

#[cfg(target_os = "windows")]
fn process_ram_one(pid: u32) -> Option<u64> {
    use windows::Win32::Foundation::CloseHandle;
    use windows::Win32::System::ProcessStatus::{K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS};
    use windows::Win32::System::Threading::{
        OpenProcess, PROCESS_QUERY_INFORMATION, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_VM_READ,
    };

    let handle = unsafe {
        OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_QUERY_INFORMATION | PROCESS_VM_READ,
            false,
            pid,
        )
    }
    .ok()?;
    let mut counters = PROCESS_MEMORY_COUNTERS {
        cb: std::mem::size_of::<PROCESS_MEMORY_COUNTERS>() as u32,
        ..Default::default()
    };
    let ok = unsafe { K32GetProcessMemoryInfo(handle, &mut counters, counters.cb) }.as_bool();
    let _ = unsafe { CloseHandle(handle) };
    ok.then_some(counters.WorkingSetSize as u64)
}

#[cfg(target_os = "macos")]
use crate::macos::process_ram_bytes as process_ram_one;

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
fn process_ram_one(_pid: u32) -> Option<u64> {
    None
}

#[cfg(not(any(target_os = "windows", target_os = "macos")))]
fn available_disk_bytes(_path: &Path) -> Option<u64> {
    None
}

#[cfg(target_os = "windows")]
fn available_disk_bytes(path: &Path) -> Option<u64> {
    use std::os::windows::ffi::OsStrExt;
    use windows::core::PCWSTR;
    use windows::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;

    let wide = path
        .as_os_str()
        .encode_wide()
        .chain(std::iter::once(0))
        .collect::<Vec<_>>();
    let mut available = 0u64;
    unsafe { GetDiskFreeSpaceExW(PCWSTR(wide.as_ptr()), Some(&mut available), None, None) }
        .ok()?;
    Some(available)
}

#[cfg(target_os = "macos")]
use crate::macos::{available_disk_bytes, available_ram_bytes, droppable_ram_bytes, total_ram_bytes};

/// Only the Mac has a second count; see macos.rs.
#[cfg(not(target_os = "macos"))]
fn droppable_ram_bytes() -> Option<u64> {
    None
}

#[cfg(target_os = "windows")]
fn total_ram_bytes() -> Option<u64> {
    windows_memory_status().map(|status| status.ullTotalPhys)
}

#[cfg(target_os = "windows")]
fn available_ram_bytes() -> Option<u64> {
    // ullAvailPhys is available physical memory, not unused-only.
    windows_memory_status().map(|status| status.ullAvailPhys)
}

#[cfg(target_os = "windows")]
fn windows_memory_status() -> Option<windows::Win32::System::SystemInformation::MEMORYSTATUSEX> {
    use windows::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};

    let mut status = MEMORYSTATUSEX {
        dwLength: std::mem::size_of::<MEMORYSTATUSEX>() as u32,
        ..Default::default()
    };
    unsafe { GlobalMemoryStatusEx(&mut status) }.ok()?;
    Some(status)
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
fn total_ram_bytes() -> Option<u64> {
    None
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
fn available_ram_bytes() -> Option<u64> {
    None
}

/// Voices, their lines and the engine, under Local AppData on Windows: the engine is 2 GB,
/// and Roaming AppData follows a domain account from machine to machine. On the Mac both
/// folders are one.
fn voice_root(app: &AppHandle) -> Result<PathBuf, String> {
    Ok(app
        .path()
        .app_local_data_dir()
        .map_err(|error| error.to_string())?
        .join("voice"))
}

/// The first release kept the voice folder under Roaming AppData. One rename at launch brings
/// it over; a rename that fails (a redirected profile on another drive) is logged and the app
/// starts afresh, with the old folder still there.
pub fn adopt_roaming_voice_folder(app: &AppHandle) {
    let (Ok(old), Ok(new)) = (app.path().app_data_dir(), voice_root(app)) else {
        return;
    };
    let old = old.join("voice");
    if old == new || !old.is_dir() || new.exists() {
        return;
    }
    let moved = new
        .parent()
        .map_or(Ok(()), fs::create_dir_all)
        .and_then(|()| fs::rename(&old, &new));
    if let Err(error) = moved {
        eprintln!("voice folder stays at {}: could not move it to {}: {error}", old.display(), new.display());
    }
}

/// The file at `value` if it sits under the voice folder. Both sides are resolved for the
/// comparison only; the root stays as given, so every path the app hands out is plain (on
/// Windows a resolved path carries a `\\?\` prefix, and the frontend keys caches by path).
fn supervisor_storage_file(root: &Path, value: &str, purpose: &str) -> Result<PathBuf, String> {
    let path = PathBuf::from(value)
        .canonicalize()
        .map_err(|error| crate::plain(&format!("The {purpose} was not found."), error))?;
    let resolved_root = root.canonicalize().map_err(|error| error.to_string())?;
    if !path.starts_with(&resolved_root) {
        return Err(format!("The {purpose} must come from Supervisor's voice folder."));
    }
    if !path.is_file() {
        return Err(format!("The {purpose} was not found."));
    }
    Ok(path)
}

fn model_dir(root: &Path) -> PathBuf {
    root.join("model_packs").join(MODEL_ID)
}

fn is_starter_profile(id: &str) -> bool {
    STARTER_PROFILES.iter().any(|(starter, _, _)| *starter == id)
}

/// A starter voice's bundled file or folder: the source tree in dev, the install's resources otherwise.
fn starter_resource(relative: &str, app: Option<&AppHandle>) -> Option<PathBuf> {
    // Dev only: an installed copy on the build machine must find its own bundle, as users do, and
    // a release doesn't carry this computer's paths.
    #[cfg(debug_assertions)]
    {
        let crate_path = Path::new(env!("CARGO_MANIFEST_DIR")).join("voices").join(relative);
        if crate_path.exists() {
            return Some(crate_path);
        }
    }
    let bundled = app?.path().resource_dir().ok()?.join("voices").join(relative);
    bundled.exists().then_some(bundled)
}

/// The bundled lines already offered to a starter voice, one phrase id per line, so a clip the
/// user deletes or regenerates stays their choice, while a line added in a later version still
/// arrives.
const STARTER_CLIPS_MARKER: &str = "starter-clips-seeded";

/// The length of the bundled recording a starter voice's lines were made from. A different
/// recording is a new voice, and its bundled lines replace the ones made from the old one.
const STARTER_RECORDING_MARKER: &str = "starter-recording";

/// The takes 1.0 shipped for Elise, before her new recording; Derek's are still the bundled ones.
/// A release that changes a starter voice's takes adds the ones it replaces here.
const ELISE_1_0_TAKES: &str = include_str!("elise_1_0_takes.sha256");

/// Whether this audio is, byte for byte, a take the app shipped rather than one the user made.
fn came_with_the_app(clip: &Path, bundled: &Path) -> bool {
    let sha256 = |path: &Path| sha256_file(path, &AtomicBool::new(false)).ok();
    let Some(clip) = sha256(clip) else {
        return false;
    };
    ELISE_1_0_TAKES.lines().any(|line| line.starts_with(&clip)) || sha256(bundled).is_some_and(|take| take == clip)
}

/// The bundled phrase clips (`voices/<id>/<phrase_id>.wav`), so a first session with a starter
/// voice already speaks. Each is offered once; a clip the profile already has for it is kept,
/// unless the voice changed (`replace`): then every bundled line still in the folder is made
/// from the new recording. A line the user deleted stays deleted, their own lines stay theirs.
/// A bundled line in `rewritten` is one of those: no bundled take is put in for it, and one it
/// still has is taken out, since it says the old words. Any other audio is the user's.
fn seed_starter_clips(dir: &Path, id: &str, replace: bool, app: Option<&AppHandle>, rewritten: &BTreeSet<String>) {
    let Some(entries) = starter_resource(id, app).and_then(|src| fs::read_dir(src).ok()) else {
        return;
    };
    let bundled: Vec<PathBuf> = entries.flatten().map(|entry| entry.path()).collect();
    let marker = dir.join(STARTER_CLIPS_MARKER);
    let mut offered: BTreeSet<String> = fs::read_to_string(&marker)
        .unwrap_or_default()
        .lines()
        .map(str::to_string)
        .collect();
    let before = offered.len();
    let clips = dir.join("clips");
    if fs::create_dir_all(&clips).is_err() {
        return;
    }
    let mut existing: Vec<PathBuf> = fs::read_dir(&clips)
        .map(|entries| entries.flatten().map(|entry| entry.path()).collect())
        .unwrap_or_default();
    for take in &bundled {
        let Some(phrase) = take.file_stem().and_then(|value| value.to_str()).filter(|phrase| rewritten.contains(*phrase)) else {
            continue;
        };
        for clip in existing.iter().filter(|clip| clip_path_matches(clip, phrase) && came_with_the_app(clip, take)) {
            let _ = fs::remove_file(clip);
        }
    }
    if replace {
        for phrase in bundled.iter().filter_map(|path| path.file_stem().and_then(|value| value.to_str())) {
            if rewritten.contains(phrase) {
                continue;
            }
            let (stale, kept): (Vec<PathBuf>, Vec<PathBuf>) =
                existing.into_iter().partition(|clip| clip_path_matches(clip, phrase));
            existing = kept;
            if !stale.is_empty() && stale.iter().all(|clip| fs::remove_file(clip).is_ok()) {
                offered.remove(phrase);
            }
        }
    }
    for path in bundled {
        let (Some("wav"), Some(phrase), Some(name)) = (
            path.extension().and_then(|value| value.to_str()),
            path.file_stem().and_then(|value| value.to_str()),
            path.file_name(),
        ) else {
            continue;
        };
        if offered.contains(phrase) || rewritten.contains(phrase) {
            continue;
        }
        let have = existing.iter().any(|clip| clip_path_matches(clip, phrase));
        // A failed copy is not marked, so it is tried again next time.
        if have || copy_whole(&path, &clips.join(name)).is_ok() {
            offered.insert(phrase.to_string());
        }
    }
    if offered.len() != before {
        let list: Vec<&str> = offered.iter().map(String::as_str).collect();
        let _ = fs::write(marker, list.join("
"));
    }
}

/// `rewritten`: the bundled lines whose words the user changed. `None` when that can't be read: any
/// audio could then be the user's, so a voice already here is left for the next start.
fn seed_starter_profiles(root: &Path, app: Option<&AppHandle>, rewritten: Option<&BTreeSet<String>>) {
    let nothing = BTreeSet::new();
    for (id, name, file) in STARTER_PROFILES {
        let Some(src) = starter_resource(file, app) else {
            continue;
        };
        let dir = profile_dir(root, id);
        let dest = dir.join("reference.wav");
        if (rewritten.is_none() && dir.exists()) || fs::create_dir_all(&dir).is_err() {
            continue;
        }
        let length = |path: &Path| fs::metadata(path).map(|meta| meta.len()).ok();
        let bundled = length(&src);
        let marker = dir.join(STARTER_RECORDING_MARKER);
        let seeded = fs::read_to_string(&marker)
            .ok()
            .and_then(|text| text.trim().parse().ok())
            // Before the marker existed, the recording a profile has is the one it was given.
            .or_else(|| length(&dest));
        // A new install, or a starter voice re-recorded in a newer version; only the latter had
        // lines made from an older recording.
        let fresh = seeded != bundled;
        let re_recorded = fresh && seeded.is_some();
        if fresh && copy_whole(&src, &dest).is_err() {
            continue;
        }
        // The voice's hello, played from its card. Not a line, so it lives beside the recording
        // rather than among the clips, and a newer bundled take replaces it.
        if let Some(intro) = starter_resource(&format!("{id}-intro.wav"), app) {
            let dest = dir.join("intro.wav");
            if length(&dest) != length(&intro) {
                let _ = copy_whole(&intro, &dest);
            }
        }
        seed_starter_clips(&dir, id, re_recorded, app, rewritten.unwrap_or(&nothing));
        if let Some(bundled) = bundled.filter(|_| fresh || !marker.exists()) {
            let _ = fs::write(&marker, bundled.to_string());
        }
        // A rename and a picked personality are the user's; only a missing name is filled in.
        let existing = read_profile_metadata(&dir);
        let _ = write_json(
            &dir.join("profile.json"),
            &VoiceProfileMetadata {
                profile_id: (*id).to_string(),
                display_name: existing
                    .as_ref()
                    .map(|existing| existing.display_name.trim())
                    .filter(|name| !name.is_empty())
                    .unwrap_or(name)
                    .to_string(),
                tone: existing.and_then(|existing| existing.tone),
            },
        );
    }
}

fn profiles_dir(root: &Path) -> PathBuf {
    root.join("profiles")
}

fn recordings_dir(root: &Path) -> PathBuf {
    root.join("recordings")
}

fn profile_dir(root: &Path, profile_id: &str) -> PathBuf {
    profiles_dir(root).join(profile_id)
}

/// Staging folders a crash or a kill left behind in the middle of generating.
fn remove_generation_leftovers(root: &Path) {
    let Ok(profiles) = fs::read_dir(profiles_dir(root)) else {
        return;
    };
    for entry in profiles.flatten().filter_map(|profile| fs::read_dir(profile.path()).ok()).flatten().flatten() {
        if entry.file_name().to_string_lossy().starts_with(".generation-") {
            let _ = fs::remove_dir_all(entry.path());
        }
    }
}

fn generation_staging_dir(profile_dir: &Path) -> PathBuf {
    profile_dir.join(format!(".generation-{}", unix_millis()))
}

fn required_model_bytes() -> u64 {
    MODEL_FILES.iter().map(|file| file.bytes).sum()
}

fn unix_millis() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_millis())
        .unwrap_or(0)
}

/// Whether any file is in there. Stops at the first one: the engine's program is 16,000 files, and the Voice page polls this.
pub(crate) fn holds_a_file(dir: &Path) -> bool {
    fs::read_dir(dir).is_ok_and(|entries| {
        entries.flatten().map(|entry| entry.path()).any(|path| !path.is_dir() || holds_a_file(&path))
    })
}

/// Links are not followed: what they point to is counted where it is.
pub(crate) fn dir_size(path: &Path) -> io::Result<u64> {
    let mut total = 0;
    for entry in fs::read_dir(path)? {
        let entry = entry?;
        let metadata = entry.metadata()?;
        if metadata.is_dir() {
            total += dir_size(&entry.path())?;
        } else {
            total += metadata.len();
        }
    }
    Ok(total)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(target_os = "macos")]
    #[test]
    fn killing_a_worker_takes_what_it_started_with_it() {
        use std::os::unix::process::CommandExt;
        let mut worker = std::process::Command::new("sh")
            .args(["-c", "sleep 30 & wait"])
            .process_group(0)
            .spawn()
            .unwrap();
        std::thread::sleep(Duration::from_millis(300));
        let grandchild = child_pids(worker.id());
        assert!(!grandchild.is_empty(), "the worker started nothing to check");
        kill_process_group(worker.id());
        let _ = worker.wait();
        std::thread::sleep(Duration::from_millis(200));
        for pid in grandchild {
            let alive = std::process::Command::new("kill").args(["-0", &pid.to_string()]).status().unwrap().success();
            assert!(!alive, "child {pid} outlived its worker");
        }
    }

    #[cfg(windows)]
    #[test]
    fn a_busy_worker_ends_with_the_app() {
        // It never reads its input, like an engine that is loading or in the middle of a line.
        let mut worker = std::process::Command::new("ping")
            .args(["-n", "60", "127.0.0.1"])
            .stdout(Stdio::null())
            .spawn()
            .unwrap();
        // Windows closes this when the app ends, however it ends.
        drop(bind_worker_lifetime(&worker));
        let started = Instant::now();
        let mut ended = false;
        while !ended && started.elapsed() < Duration::from_secs(5) {
            std::thread::sleep(Duration::from_millis(50));
            ended = worker.try_wait().unwrap().is_some();
        }
        let _ = worker.kill();
        let _ = worker.wait();
        assert!(ended, "the worker outlived the app");
    }

    /// Whether the process is there and not only waiting to be reaped.
    #[cfg(target_os = "macos")]
    fn runs(pid: i32) -> bool {
        let state = std::process::Command::new("ps").args(["-o", "stat=", "-p", &pid.to_string()]).output().unwrap();
        let state = String::from_utf8_lossy(&state.stdout).trim().to_string();
        !state.is_empty() && !state.starts_with('Z')
    }

    #[cfg(target_os = "macos")]
    fn within_5_seconds(done: impl Fn() -> bool) -> bool {
        let started = Instant::now();
        while !done() {
            if started.elapsed() > Duration::from_secs(5) {
                return false;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        true
    }

    /// Runs itself a second time as the app, which is then killed.
    #[cfg(target_os = "macos")]
    #[test]
    fn a_busy_worker_ends_when_the_app_is_killed() {
        use std::os::unix::process::CommandExt;
        // It never reads its input, like an engine that is loading or in the middle of a line.
        let busy = || {
            let mut command = std::process::Command::new("sleep");
            command.arg("60").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
            command
        };
        if std::env::var_os("SUPERVISOR_TEST_AS_APP").is_some() {
            let engine = busy().process_group(0).spawn().unwrap();
            let lifetime = bind_worker_lifetime(&engine);
            let helper = lifetime.helper.as_ref().unwrap().1.id();
            // Started after the helper: had it inherited the pipe, the helper would never end.
            let outside = busy().spawn().unwrap();
            println!("pids {} {helper} {}", engine.id(), outside.id());
            std::thread::sleep(Duration::from_secs(60));
            return;
        }
        let mut app = std::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "voice::tests::a_busy_worker_ends_when_the_app_is_killed", "--nocapture"])
            .env("SUPERVISOR_TEST_AS_APP", "1")
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let pids: Vec<i32> = BufReader::new(app.stdout.take().unwrap())
            .lines()
            .map_while(Result::ok)
            .find_map(|line| line.split_once("pids ").map(|(_, pids)| pids.to_string()))
            .unwrap()
            .split(' ')
            .map(|pid| pid.trim().parse().unwrap())
            .collect();
        let [engine, helper, outside] = pids[..] else { panic!("{pids:?}") };
        let all_ran = runs(engine) && runs(helper) && runs(outside);
        app.kill().unwrap();
        app.wait().unwrap();
        let ended = within_5_seconds(|| !runs(engine) && !runs(helper));
        let outside_ran_on = runs(outside);
        for pid in pids {
            unsafe { libc::kill(pid, libc::SIGKILL) };
        }
        assert!(all_ran);
        assert!(ended, "the engine or the helper outlived the app");
        assert!(outside_ran_on, "a program outside the engine's group was ended too");
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn a_worker_already_gone_gets_no_helper() {
        use std::os::unix::process::CommandExt;
        let mut worker = std::process::Command::new("true").process_group(0).spawn().unwrap();
        worker.wait().unwrap();
        assert!(bind_worker_lifetime(&worker).helper.is_none());
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn the_helper_is_reaped_however_the_engine_ends() {
        let start = || {
            let engine = engine_that_replies(r#"{"ok":true,"loaded":true}"#);
            let helper = engine.inner.live.lock().unwrap().as_ref().unwrap()._lifetime.helper.as_ref().unwrap().1.id();
            (engine, helper as i32)
        };
        // -1: no longer a child of this process, not even one waiting to be reaped.
        let reaped = |pid| unsafe { libc::waitpid(pid, std::ptr::null_mut(), libc::WNOHANG) } == -1;

        // Cancel, and quit, which does the same.
        let (engine, helper) = start();
        engine.cancel();
        assert!(reaped(helper));

        // An engine that ends by itself.
        let root = test_dir("helper-reaped");
        let (engine, helper) = start();
        engine.run_job(&root, Path::new("r.wav"), Path::new("out"), &[]).unwrap();
        assert!(runs(helper), "it waits for as long as the engine is there");
        engine.inner.live.lock().unwrap().as_mut().unwrap().child.kill().unwrap();
        assert!(within_5_seconds(|| !engine.is_loaded()));
        assert!(reaped(helper));
        let _ = fs::remove_dir_all(root);
    }

    /// A stand-in engine, already started: it answers its first request with `reply`, then waits.
    fn engine_that_replies(reply: &str) -> VoiceWorker {
        #[cfg(windows)]
        let mut command = {
            use std::os::windows::process::CommandExt;
            let mut command = std::process::Command::new("cmd");
            command.raw_arg(format!("/d /c \"set /p a=& echo {reply}& set /p b=\""));
            command
        };
        #[cfg(unix)]
        let mut command = {
            use std::os::unix::process::CommandExt;
            let mut command = std::process::Command::new("sh");
            command.args(["-c", &format!("read a; echo '{reply}'; read b")]).process_group(0);
            command
        };
        command.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
        let (live, killer) = start_worker(command).unwrap();
        let worker = VoiceWorker::new();
        *worker.inner.live.lock().unwrap() = Some(live);
        *worker.inner.killer.lock().unwrap() = Some(killer);
        worker
    }

    #[test]
    fn an_engine_that_could_not_load_the_model_is_closed() {
        let root = test_dir("engine-reply");
        let running = |reply| {
            let engine = engine_that_replies(reply);
            let result = engine.run_job(&root, Path::new("r.wav"), Path::new("out"), &[]);
            let running = engine.inner.live.lock().unwrap().is_some();
            (result.is_ok(), running)
        };
        assert_eq!(running(r#"{"ok":false,"error":"bad model file","loaded":false}"#), (false, false));
        assert_eq!(running(r#"{"ok":false,"error":"bad line","loaded":true}"#), (false, true), "the model is still good");
        assert_eq!(running(r#"{"ok":true,"loaded":true}"#), (true, true));
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_model_file_damaged_at_its_right_size_has_to_be_downloaded_again() {
        let root = test_dir("damaged-model");
        let file = model_dir(&root).join(MODEL_FILES[0].path);
        let error = |reply| {
            fs::create_dir_all(model_dir(&root)).unwrap();
            fs::write(&file, vec![0; MODEL_FILES[0].bytes as usize]).unwrap();
            engine_that_replies(reply).run_job(&root, Path::new("r.wav"), Path::new("out"), &[]).unwrap_err()
        };
        assert_ne!(error(r#"{"ok":false,"error":"bad line","loaded":true}"#), ENGINE_DAMAGED);
        assert!(file.exists(), "the model loaded, so nothing is read again");
        assert_eq!(error(r#"{"ok":false,"error":"bad model file","loaded":false}"#), ENGINE_DAMAGED);
        assert!(!file.exists(), "the page would go on saying Up to date");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn only_a_damaged_file_is_deleted_and_a_cancel_deletes_none() {
        let dir = test_dir("damaged-files");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("good.bin"), b"good").unwrap();
        fs::write(dir.join("bad.bin"), b"evil").unwrap();
        let good: &'static str = Box::leak(sha256_file(&dir.join("good.bin"), &AtomicBool::new(false)).unwrap().into_boxed_str());
        let table = [
            ModelFile { path: "good.bin", bytes: 4, sha256: good },
            ModelFile { path: "bad.bin", bytes: 4, sha256: good },
        ];
        assert!(!remove_damaged_files(&dir, &table, &AtomicBool::new(true)));
        assert!(dir.join("bad.bin").exists());
        assert!(remove_damaged_files(&dir, &table, &AtomicBool::new(false)));
        assert!(dir.join("good.bin").exists() && !dir.join("bad.bin").exists());
        assert!(!remove_damaged_files(&dir, &table, &AtomicBool::new(false)), "the rest is good");
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn deleting_a_voice_makes_the_engine_forget_it() {
        let root = test_dir("delete-voice");
        fs::create_dir_all(profile_dir(&root, "voice_3")).unwrap();
        let engine = engine_that_replies(r#"{"ok":true,"loaded":true}"#);
        engine.run_job(&root, Path::new("r.wav"), Path::new("out"), &[]).unwrap();
        assert!(engine.is_loaded());
        delete_profile_at(&root, &engine, "voice_3").unwrap();
        assert!(!profile_dir(&root, "voice_3").exists());
        assert!(!engine.is_loaded(), "a new voice_3 would be spoken in the old voice");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_silent_or_too_short_recording_is_refused() {
        assert!(is_silent(&[0; 48_000], 48_000));
        assert!(is_silent(&[3, -5, 12, -20].repeat(12_000), 48_000));
        assert!(!is_silent(&[0, 900, -1200, 40].repeat(12_000), 48_000));
        let path = std::env::temp_dir().join(format!("supervisor-silent-test-{}.wav", std::process::id()));
        let five_seconds = 48_000 * MIN_RECORDING_SECONDS as usize;
        assert_eq!(
            recording_clip_from_samples(path.clone(), vec![0; five_seconds], 48_000).unwrap_err(),
            silent_recording_message()
        );
        let mut short = vec![0i16; five_seconds - 1];
        short[10] = 900;
        assert_eq!(recording_clip_from_samples(path.clone(), short, 48_000).unwrap_err(), RECORDING_TOO_SHORT);
        let _ = fs::remove_file(path);
    }

    #[test]
    fn an_empty_room_is_refused_and_a_faint_voice_is_not() {
        let path = std::env::temp_dir().join(format!("supervisor-room-test-{}.wav", std::process::id()));
        // As loud as an empty room was on a laptop's own microphone.
        let room: Vec<i16> = (0..48_000 * 8).map(|n: i64| (n * 7919 % 211 - 105) as i16).collect();
        assert_eq!(recording_clip_from_samples(path.clone(), room, 48_000).unwrap_err(), silent_recording_message());
        // A starter voice turned down by 20 dB: a microphone far too quiet, but a voice.
        let voice = Path::new(env!("CARGO_MANIFEST_DIR")).join("voices").join("derek.wav");
        let mut reader = hound::WavReader::open(voice).unwrap();
        let rate = reader.spec().sample_rate;
        let faint: Vec<i16> = reader.samples::<i16>().map(|sample| sample.unwrap() / 10).collect();
        assert!(recording_clip_from_samples(path.clone(), faint, rate).is_ok());
        let _ = fs::remove_file(path);
    }

    #[test]
    fn a_stamp_from_the_future_makes_the_update_check_due() {
        let root = test_dir("update-stamp");
        fs::create_dir_all(&root).unwrap();
        let now = SystemTime::now();
        assert!(crate::app_update::check_due(last_update_check(&root), now), "no stamp yet");
        mark_update_checked_at(&root);
        assert!(!crate::app_update::check_due(last_update_check(&root), now));
        let tomorrow = now.duration_since(UNIX_EPOCH).unwrap().as_secs() + 24 * 60 * 60;
        fs::write(root.join(UPDATE_CHECK_FILE), tomorrow.to_string()).unwrap();
        assert!(crate::app_update::check_due(last_update_check(&root), now), "the clock was set back");
        let _ = fs::remove_dir_all(root);
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn child_pids_lists_a_spawned_child() {
        let mut child = std::process::Command::new("sleep").arg("5").spawn().unwrap();
        let children = child_pids(std::process::id());
        let _ = child.kill();
        let _ = child.wait();
        assert!(children.contains(&child.id()), "{children:?}");
    }

    #[test]
    #[cfg(any(target_os = "windows", target_os = "macos"))]
    fn system_resource_queries_return_real_values() {
        let total = total_ram_bytes().expect("total ram");
        let available = available_ram_bytes().expect("available ram");
        assert!(total > 0);
        assert!(available > 0 && available <= total);
        assert!(available_disk_bytes(&std::env::temp_dir()).expect("free disk") > 0);
        assert!(process_tree_ram(std::process::id()).expect("own process ram") > 0);
    }

    #[test]
    fn ids_reject_path_traversal() {
        assert_eq!(clean_id("derek_01").unwrap(), "derek_01");
        assert!(clean_id("../derek").is_err());
        assert!(clean_id("derek/profile").is_err());
        assert!(clean_id("").is_err());
    }

    #[test]
    fn generation_ram_gate_admits_an_8gb_laptop_with_4gb_free() {
        let laptop = Some(7_800 * 1024 * 1024);
        let allows = |available, total, loaded| {
            let (free, need) = memory_gate(loaded, available, None);
            ram_allows_job(free, total, need)
        };
        assert_eq!(allows(Some(4 * GIBIBYTE), laptop, false), Some(true));
        assert_eq!(allows(Some(4 * GIBIBYTE - 1), laptop, false), Some(false));
        assert_eq!(allows(Some(7 * GIBIBYTE), Some(4 * GIBIBYTE), false), Some(false));
        assert_eq!(allows(None, laptop, false), None);

        assert_eq!(memory_gate(true, None, None).1, LOADED_WORKER_HEADROOM_BYTES);
        assert_eq!(allows(Some(GIBIBYTE), laptop, true), Some(true));
        assert_eq!(allows(Some(GIBIBYTE - 1), laptop, true), Some(false));
        assert_eq!(allows(Some(2 * GIBIBYTE), laptop, false), Some(false));

        assert!(machine_too_small(Some(6 * GIBIBYTE)), "no closing of apps helps a 6 GB computer");
        assert!(!machine_too_small(laptop) && !machine_too_small(None));
    }

    #[test]
    fn a_mac_is_judged_by_what_it_can_drop_but_never_more_strictly_than_before() {
        let gb = |count: f64| Some((count * GIBIBYTE as f64) as u64);
        let mac = Some(7 * GIBIBYTE);
        let allows = |(free, need)| ram_allows_job(free, mac, need).unwrap();
        // Both measured on the same 7 GB Mac: made its lines with no swap, and swapped 0.8 GB.
        let easy = memory_gate(false, gb(2.76), gb(3.64));
        assert_eq!(easy, (gb(3.64), 3 * GIBIBYTE));
        assert!(allows(easy));
        let swapped = memory_gate(false, gb(2.81), gb(1.93));
        assert_eq!(swapped, (gb(1.93), 3 * GIBIBYTE), "the refusal names the count that decided");
        assert!(!allows(swapped));
        // Much inactive, little to drop: this Mac could make lines before.
        let before = memory_gate(false, gb(4.0), gb(1.0));
        assert_eq!(before, (gb(4.0), 4 * GIBIBYTE));
        assert!(allows(before));
        // Once the engine is loaded the second count has no say.
        assert_eq!(memory_gate(true, gb(1.52), gb(0.85)), (gb(1.52), GIBIBYTE));
    }

    #[test]
    fn recording_capture_stops_at_the_sample_cap() {
        let samples = Arc::new(Mutex::new(Vec::new()));
        capture_samples_from(&[1i16, 9, 2, 9, 3, 9], 2, 5, &samples, |v| v);
        capture_samples_from(&[4i16, 9, 5, 9, 6, 9], 2, 5, &samples, |v| v);
        assert_eq!(*samples.lock().unwrap(), [1, 2, 3, 4, 5]);
        capture_samples_from(&[0.5f32, 0.0], 1, 7, &samples, |v| (v * i16::MAX as f32) as i16);
        assert_eq!(samples.lock().unwrap().len(), 7);
        assert_eq!(samples.lock().unwrap()[5], 16383);
    }

    #[test]
    fn clip_summaries_only_keep_real_wavs_and_phrase_ids() {
        let root = test_dir("clip-summaries");
        let clips = root.join("clips");
        fs::create_dir_all(&clips).unwrap();
        fs::write(clips.join("01_hello.wav"), vec![0u8; 80]).unwrap();
        fs::write(clips.join("empty.wav"), []).unwrap();
        fs::write(clips.join("note.txt"), b"not a clip").unwrap();
        fs::write(clips.join("plain.wav"), vec![1u8; 60]).unwrap();

        let found = clip_summaries(&clips).unwrap();
        let ids: Vec<_> = found.iter().map(|clip| clip.phrase_id.as_str()).collect();
        assert_eq!(ids, ["hello", "plain"]);
        assert!(found.iter().all(|clip| Path::new(&clip.path).is_file()));

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn clip_id_matches_worker_output_names() {
        assert!(clip_path_matches(
            Path::new("01_focus_tab_switching_lock_in.wav"),
            "focus_tab_switching_lock_in"
        ));
        assert!(clip_path_matches(
            Path::new("focus_tab_switching_lock_in.wav"),
            "focus_tab_switching_lock_in"
        ));
        assert!(!clip_path_matches(
            Path::new("01_focus_tab_switching_lock_in.wav"),
            "other"
        ));
        assert!(!clip_path_matches(
            Path::new("custom_gentle_come_on_back.wav"),
            "gentle_come_on_back"
        ));
        assert!(clip_path_matches(
            Path::new("custom_gentle_come_on_back.wav"),
            "custom_gentle_come_on_back"
        ));
    }

    #[test]
    fn status_poll_uses_size_only_model_check() {
        let root = test_dir("status-size-only");
        let dir = model_dir(&root);
        fs::create_dir_all(&dir).unwrap();
        // Every file at its size and none with the right bytes: only a check that hashed would
        // call the model missing. set_len writes nothing, so this costs no time.
        for file in MODEL_FILES {
            fs::File::create(dir.join(file.path)).unwrap().set_len(file.bytes).unwrap();
        }
        let status = status_for_root(&root, false);
        assert!(status.model.installed);
        assert_eq!(status.model.installed_bytes, required_model_bytes());
        fs::File::create(dir.join(MODEL_FILES[0].path)).unwrap().set_len(1).unwrap();
        assert!(!status_for_root(&root, false).model.installed, "a file of the wrong size is missing");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn the_size_offered_is_what_the_download_fetches() {
        let root = test_dir("offered-size");
        let engine = voice_runtime::missing_bytes(&root);
        assert_eq!(model_status(&root).required_bytes, required_model_bytes() + engine);
        fs::create_dir_all(model_dir(&root)).unwrap();
        let there = &MODEL_FILES[0];
        fs::File::create(model_dir(&root).join(there.path)).unwrap().set_len(there.bytes).unwrap();
        assert_eq!(model_status(&root).required_bytes, required_model_bytes() + engine - there.bytes);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn matching_model_files_are_never_fetched() {
        // Nothing listens at the address, so any attempt to fetch fails the call: Ok(false)
        // proves the matching file was skipped.
        let dir = test_dir("skip-valid");
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("already-here.bin");
        fs::write(&path, b"installed and intact").unwrap();
        let table = [ModelFile {
            path: "already-here.bin",
            bytes: fs::metadata(&path).unwrap().len(),
            sha256: Box::leak(sha256_file(&path, &AtomicBool::new(false)).unwrap().into_boxed_str()),
        }];

        let mut reports = Vec::new();
        let fetched = download_model_files(&dir, &table, NOTHING_LISTENS, Arc::new(AtomicBool::new(false)), |progress| {
            reports.push(progress);
        })
        .unwrap();

        assert!(!fetched);
        assert_eq!(fs::read(&path).unwrap(), b"installed and intact");
        assert!(reports.iter().all(|report| report.step != DownloadStep::Downloading));
        assert_eq!(reports.last().map(|report| report.downloaded_bytes), Some(table[0].bytes));
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn a_wrong_sized_model_file_is_what_triggers_a_fetch() {
        let dir = test_dir("fetch-wrong-size");
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("short.bin");
        fs::write(&path, b"short").unwrap();
        let table = [ModelFile { path: "short.bin", bytes: 999, sha256: "00" }];
        // A local release that answers 404 and says which file was asked for.
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let release = format!("http://{}", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut request = [0u8; 4096];
            let read = stream.read(&mut request).unwrap();
            stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").unwrap();
            String::from_utf8_lossy(&request[..read]).lines().next().unwrap_or_default().to_string()
        });

        let result = download_model_files(&dir, &table, &release, Arc::new(AtomicBool::new(false)), |_| {});

        assert_eq!(result, Err(voice_runtime::SERVER_REFUSED.to_string()));
        assert_eq!(server.join().unwrap(), "GET /chatterbox-nano-short.bin HTTP/1.1");
        assert_eq!(fs::read(&path).unwrap(), b"short", "the installed file stays until a good one replaces it");
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn deleting_the_engine_takes_a_canceled_downloads_parts_and_nothing_else() {
        let root = test_dir("delete-parts");
        assert!(!model_status(&root).on_disk);
        fs::create_dir_all(model_dir(&root)).unwrap();
        fs::create_dir_all(root.join("runtime").join("current")).unwrap();
        assert!(!model_status(&root).on_disk, "empty folders are nothing to delete");

        let write = |path: &Path| {
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, b"x").unwrap();
        };
        let own = [
            profile_dir(&root, "mom").join("reference.wav"),
            profile_dir(&root, "mom").join("clips").join("01_hello.wav"),
            root.join("recordings").join("recording-1.wav"),
            generation_budget_path(&root),
        ];
        own.iter().for_each(|path| write(path));
        let parts = [
            model_dir(&root).join(MODEL_FILES[0].path),
            part_path(&model_dir(&root).join(MODEL_FILES[1].path)),
            root.join("runtime").join("current").join("engine").join("program.exe"),
            root.join("runtime").join("runtime-0123456789abcdef.download.zip"),
        ];
        // Each is enough by itself for the page to offer Delete.
        for part in &parts {
            write(part);
            let status = model_status(&root);
            assert!(status.on_disk && !engine_installed_at(&root), "{}", part.display());
            assert!(!delete_model_at(&root).unwrap().on_disk, "{}", part.display());
            assert!(!part.exists());
        }
        assert!(own.iter().all(|path| path.exists()), "a voice, its lines or a recording went too");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_download_counts_only_what_it_fetches() {
        let dir = test_dir("count-fetched");
        fs::create_dir_all(&dir).unwrap();
        let hash = |bytes: &[u8]| -> &'static str {
            fs::write(dir.join("hashed"), bytes).unwrap();
            Box::leak(sha256_file(&dir.join("hashed"), &AtomicBool::new(false)).unwrap().into_boxed_str())
        };
        // The missing file comes first in the table: what is in place has to be passed before it.
        let table = [
            ModelFile { path: "missing.bin", bytes: 5, sha256: hash(b"model") },
            ModelFile { path: "installed.bin", bytes: 9, sha256: hash(b"installed") },
        ];
        fs::write(dir.join("installed.bin"), b"installed").unwrap();
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let release = format!("http://{}", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let _ = stream.read(&mut [0u8; 4096]).unwrap();
            stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nmodel").unwrap();
        });
        // 100 bytes of the engine's program came before.
        let mut counted = only_fetched(100);
        let mut reports = Vec::new();
        let fetched = download_model_files(&dir, &table, &release, Arc::new(AtomicBool::new(false)), |progress| {
            reports.push(counted(progress));
        });
        server.join().unwrap();
        assert_eq!(fetched, Ok(true));
        let fetching: Vec<_> = reports.iter().filter(|report| report.step == DownloadStep::Downloading).collect();
        assert!(fetching.iter().all(|report| report.total_bytes == 105 && report.downloaded_bytes >= 100), "{reports:?}");
        assert_eq!(reports.last().map(|report| (report.downloaded_bytes, report.total_bytes)), Some((105, 105)));

        // A newer engine over a whole model is the engine's size and no more.
        let mut counted = only_fetched(100);
        let mut last = None;
        let fetched = download_model_files(&dir, &table, NOTHING_LISTENS, Arc::new(AtomicBool::new(false)), |progress| {
            last = Some(counted(progress));
        });
        assert_eq!(fetched, Ok(false));
        assert_eq!(last.map(|report| (report.downloaded_bytes, report.total_bytes)), Some((100, 100)));
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn canceling_while_a_fetched_file_is_checked_leaves_nothing_behind() {
        let dir = test_dir("cancel-check");
        let table = [ModelFile { path: "a.bin", bytes: 5, sha256: "00" }];
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let release = format!("http://{}", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let _ = stream.read(&mut [0u8; 4096]).unwrap();
            stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nmodel").unwrap();
        });
        let cancel = Arc::new(AtomicBool::new(false));
        let result = download_model_files(&dir, &table, &release, Arc::clone(&cancel), |progress| {
            // All of it is here and its check is about to start.
            if progress.step == DownloadStep::Checking {
                cancel.store(true, Ordering::SeqCst);
            }
        });
        server.join().unwrap();
        assert_eq!(result, Err(DOWNLOAD_CANCELLED.to_string()));
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 0, "the fetched file stayed on the disk");
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn the_space_asked_for_covers_the_engine_and_the_model() {
        let dir = test_dir("space");
        // The Windows engine of 2026-11-05: its zip, and what it takes up unpacked, as measured on
        // a disk with 4 KB clusters.
        let (zip, unpacked) = (310_795_234, 968_359_936);
        let asked = |rest| voice_runtime::install_space(zip, rest) + EXTRA_DOWNLOAD_HEADROOM_BYTES;
        let model = missing_bytes(&dir, MODEL_FILES);
        assert_eq!(model, required_model_bytes(), "nothing is installed");
        assert!(asked(0) >= zip + unpacked, "the disk fills up while the engine is unpacked");
        assert!(asked(model) >= unpacked + model, "the disk fills up during the model's download");
        assert!(asked(0) < model, "an engine update with the model in place asks for the model's room too");
    }

    #[test]
    fn a_resumed_download_asks_only_for_the_room_it_still_needs() {
        let dir = test_dir("resume-space");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("installed.bin"), [0; 50]).unwrap();
        fs::write(dir.join("half.download"), [0; 60]).unwrap();
        let table = [
            ModelFile { path: "installed.bin", bytes: 50, sha256: "00" },
            ModelFile { path: "half.bin", bytes: 100, sha256: "00" },
            ModelFile { path: "absent.bin", bytes: 7, sha256: "00" },
        ];
        assert_eq!(missing_bytes(&dir, &table), 40 + 7);
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn a_click_and_the_daily_check_together_start_one_download() {
        for _ in 0..50 {
            let state = Mutex::new(VoiceDownloadState::default());
            let start = std::sync::Barrier::new(2);
            let claim = || {
                start.wait();
                claim_download(&state, 1).unwrap().is_some()
            };
            let (click, check) = std::thread::scope(|threads| {
                let other = threads.spawn(claim);
                (claim(), other.join().unwrap())
            });
            assert!(click != check, "click started: {click}, check started: {check}");
        }
    }

    #[test]
    fn disk_space_refusal_reads_in_gigabytes() {
        let error = ensure_free_space(&std::env::temp_dir(), u64::MAX / 4).unwrap_err();
        assert!(error.starts_with("Not enough free disk space for the voice engine: it needs about "), "{error}");
        assert!(error.contains(" GB free and this disk has "), "{error}");
        assert!(!error.contains("bytes"), "{error}");
        assert!(ensure_free_space(&std::env::temp_dir(), 1).is_ok());
    }

    #[test]
    fn supervisor_storage_file_rejects_external_reference_paths() {
        let root = test_dir("storage-root");
        let outside = test_dir("storage-outside");
        fs::create_dir_all(&root).unwrap();
        fs::create_dir_all(&outside).unwrap();
        let inside_file = root.join("recording.wav");
        let outside_file = outside.join("recording.wav");
        fs::write(&inside_file, b"wav").unwrap();
        fs::write(&outside_file, b"wav").unwrap();

        // The root is used as given, never resolved: on Windows a resolved root would put the
        // `\\?\` prefix on every profile path and break the frontend's cache keys.
        assert_eq!(
            supervisor_storage_file(&root, inside_file.to_str().unwrap(), "recording").unwrap(),
            inside_file.canonicalize().unwrap()
        );
        assert!(
            supervisor_storage_file(&root, outside_file.to_str().unwrap(), "recording").is_err()
        );
        let dir = profile_dir(&root, "plain");
        fs::create_dir_all(dir.join("clips")).unwrap();
        fs::write(dir.join("reference.wav"), b"wav").unwrap();
        fs::write(dir.join("clips").join("01_hi.wav"), vec![0u8; 80]).unwrap();
        let summary = profile_summary(&dir, "plain").unwrap();
        assert!(!summary.profile_dir.contains("\\\\?\\"), "{}", summary.profile_dir);
        assert!(!summary.reference_path.as_deref().unwrap_or("").contains("\\\\?\\"));
        assert!(!summary.clips[0].path.contains("\\\\?\\"));
        assert_eq!(summary.clips[0].path, dir.join("clips").join("01_hi.wav").to_string_lossy());

        let _ = fs::remove_dir_all(root);
        let _ = fs::remove_dir_all(outside);
    }

    #[test]
    fn a_missing_recording_reads_as_not_found() {
        let root = test_dir("missing-recording");
        fs::create_dir_all(&root).unwrap();
        let gone = root.join("recordings").join("recording-1.wav");
        assert_eq!(
            supervisor_storage_file(&root, gone.to_str().unwrap(), "recording").unwrap_err(),
            "The recording was not found."
        );
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn leftover_generation_folders_are_swept_and_lines_kept() {
        let root = test_dir("generation-leftovers");
        let profile = profile_dir(&root, "mine");
        fs::create_dir_all(profile.join(".generation-123").join("clips")).unwrap();
        fs::create_dir_all(profile.join("clips")).unwrap();
        fs::write(profile.join("clips").join("01_hello.wav"), b"line").unwrap();

        remove_generation_leftovers(&root);

        assert!(!profile.join(".generation-123").exists());
        assert_eq!(fs::read(profile.join("clips").join("01_hello.wav")).unwrap(), b"line");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_check_with_every_model_size_right_hashes_nothing() {
        let dir = test_dir("sizes-match");
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("a.bin"), b"installed").unwrap();
        // The table's hash is wrong, so a check that hashed would fetch. The first report cancels,
        // so a hash stops with an error before anything reaches for a server.
        let table = [ModelFile { path: "a.bin", bytes: 9, sha256: "00" }];
        let cancel = Arc::new(AtomicBool::new(false));
        let mut reports = Vec::new();
        let fetched = download_model_files(&dir, &table, NOTHING_LISTENS, Arc::clone(&cancel), |progress| {
            cancel.store(true, Ordering::SeqCst);
            reports.push(progress);
        });
        assert_eq!(fetched, Ok(false));
        assert_eq!(reports.last().map(|report| report.downloaded_bytes), Some(9), "the bar reaches the end");
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn a_line_that_cannot_be_saved_keeps_its_old_audio() {
        let root = test_dir("merge-fails");
        let clips = root.join("clips");
        let staged = root.join(".generation-test").join("clips");
        fs::create_dir_all(&staged).unwrap();
        fs::write(staged.join("01_hello.wav"), b"new").unwrap();
        // A folder in the way stands in for a disk that refuses the write.
        fs::create_dir_all(clips.join("01_hello.wav").join("x")).unwrap();
        fs::write(clips.join("03_hello.wav"), b"old").unwrap();

        assert!(merge_generated_clips(&root, &root.join(".generation-test")).is_err());

        assert_eq!(fs::read(clips.join("03_hello.wav")).unwrap(), b"old");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_copy_that_fails_leaves_the_file_that_was_there() {
        let root = test_dir("copy-whole");
        fs::create_dir_all(&root).unwrap();
        let to = root.join("reference.wav");
        fs::write(root.join("new.wav"), b"new").unwrap();
        fs::write(&to, b"old").unwrap();
        fs::create_dir_all(root.join("reference.part").join("x")).unwrap();
        assert!(copy_whole(&root.join("new.wav"), &to).is_err());
        assert_eq!(fs::read(&to).unwrap(), b"old");
        fs::remove_dir_all(root.join("reference.part")).unwrap();
        copy_whole(&root.join("new.wav"), &to).unwrap();
        assert_eq!(fs::read(&to).unwrap(), b"new");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn merging_generated_clips_replaces_matching_phrase_only() {
        let root = test_dir("merge-clips");
        let profile = root.join("profile");
        let clips = profile.join("clips");
        let staging = profile.join(".generation-test");
        fs::create_dir_all(&clips).unwrap();
        fs::create_dir_all(staging.join("clips")).unwrap();
        fs::write(clips.join("03_hello.wav"), b"old-hello").unwrap();
        fs::write(clips.join("04_other.wav"), b"keep").unwrap();
        fs::write(staging.join("clips").join("01_hello.wav"), b"new-hello").unwrap();

        merge_generated_clips(&profile, &staging).unwrap();

        assert!(!clips.join("03_hello.wav").exists());
        assert_eq!(fs::read(clips.join("01_hello.wav")).unwrap(), b"new-hello");
        assert_eq!(fs::read(clips.join("04_other.wav")).unwrap(), b"keep");

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_profile_keeps_its_tone_and_name_through_reseeding_and_metadata_rewrites() {
        let root = test_dir("tone-keeps");
        let dir = profile_dir(&root, "derek");
        fs::create_dir_all(&dir).unwrap();
        write_json(
            &dir.join("profile.json"),
            &VoiceProfileMetadata {
                profile_id: "derek".into(),
                display_name: "Starter Male".into(),
                tone: Some("stern".into()),
            },
        )
        .unwrap();

        seed(&root);
        let summary = profile_summary(&dir, "derek").unwrap();
        assert_eq!(summary.tone.as_deref(), Some("stern"));
        assert_eq!(summary.display_name, "Starter Male");

        // A profile written before tones existed reads back without one.
        fs::write(
            dir.join("profile.json"),
            br#"{"profile_id":"derek","display_name":"Starter Male","reference_retained":true}"#,
        )
        .unwrap();
        assert_eq!(profile_summary(&dir, "derek").unwrap().tone, None);
        let _ = fs::remove_dir_all(root);
    }

    /// The starter voices for somebody who rewrote no line.
    fn seed(root: &Path) {
        seed_starter_profiles(root, None, Some(&BTreeSet::new()));
    }

    /// The names of a starter voice's audio files for one line.
    fn audio(root: &Path, voice: &str, line: &str) -> Vec<String> {
        let entries = fs::read_dir(profile_dir(root, voice).join("clips")).unwrap();
        entries.flatten().filter(|entry| clip_path_matches(&entry.path(), line))
            .map(|entry| entry.file_name().to_string_lossy().into_owned()).collect()
    }

    /// Elise as an older version left her: another recording, and these audio files.
    fn elise_from_before(root: &Path, files: &[(&str, &[u8])]) -> PathBuf {
        let dir = profile_dir(root, "elise");
        let clips = dir.join("clips");
        fs::create_dir_all(&clips).unwrap();
        fs::write(dir.join("reference.wav"), vec![1u8; 4000]).unwrap();
        for (name, bytes) in files {
            fs::write(clips.join(name), bytes).unwrap();
        }
        let offered: Vec<&str> = files.iter().map(|(name, _)| clip_phrase_id(name.trim_end_matches(".wav"))).collect();
        fs::write(dir.join(STARTER_CLIPS_MARKER), offered.join("\n")).unwrap();
        clips
    }

    fn rewritten<const N: usize>(lines: [&str; N]) -> BTreeSet<String> {
        lines.map(str::to_string).into()
    }

    #[test]
    fn a_voices_new_recording_leaves_the_audio_of_a_rewritten_line() {
        let root = test_dir("rewritten-made");
        // The second has the name of a bundled take and other content, so it is the user's too.
        let clips = elise_from_before(&root, &[
            ("01_gentle_come_on_back.wav", &[2; 100]),
            ("gentle_itll_keep.wav", &[3; 100]),
            ("01_gentle_thats_enough.wav", &[4; 100]),
        ]);
        let mine = rewritten(["gentle_come_on_back", "gentle_itll_keep"]);
        // The update, then the next start.
        for _ in 0..2 {
            seed_starter_profiles(&root, None, Some(&mine));
            assert_eq!(audio(&root, "elise", "gentle_come_on_back"), ["01_gentle_come_on_back.wav"]);
            assert_eq!(fs::read(clips.join("01_gentle_come_on_back.wav")).unwrap(), vec![2; 100]);
            assert_eq!(fs::read(clips.join("gentle_itll_keep.wav")).unwrap(), vec![3; 100]);
            assert_eq!(audio(&root, "elise", "gentle_thats_enough"), ["gentle_thats_enough.wav"], "not rewritten: the new voice");
        }
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_deleted_line_takes_its_audio_along_in_every_voice() {
        let root = test_dir("delete-lines");
        seed(&root);
        // Derek: a line made again by the user, one with the take it came with.
        let derek = profile_dir(&root, "derek").join("clips");
        fs::remove_file(derek.join("gentle_itll_keep.wav")).unwrap();
        fs::write(derek.join("01_gentle_itll_keep.wav"), vec![9; 100]).unwrap();
        // A recorded voice: the same bundled line, a line of the user's, and lines with names like them.
        let nan = profile_dir(&root, "nan");
        fs::create_dir_all(nan.join("clips")).unwrap();
        fs::write(nan.join("reference.wav"), vec![1; 100]).unwrap();
        let kept = ["01_custom_gentle_itll_keep.wav", "01_custom_hello_2.wav"];
        for name in ["01_custom_hello.wav", "01_gentle_itll_keep.wav"].iter().chain(&kept) {
            fs::write(nan.join("clips").join(name), vec![2; 100]).unwrap();
        }
        let ids = ["custom_hello", "gentle_itll_keep", "gentle_come_on_back"].map(str::to_string);
        // The line is playing: its file is open.
        let playing = fs::File::open(nan.join("clips/01_custom_hello.wav")).unwrap();
        delete_lines_audio_at(&root, None, &ids).unwrap();
        drop(playing);

        let mut left: Vec<String> = fs::read_dir(nan.join("clips")).unwrap().flatten()
            .map(|entry| entry.file_name().to_string_lossy().into_owned()).collect();
        left.sort();
        assert_eq!(left, kept);
        assert!(nan.join("reference.wav").is_file(), "the recording stays");
        assert_eq!(audio(&root, "derek", "gentle_come_on_back"), ["gentle_come_on_back.wav"], "the app's own take stays");
        for _ in 0..2 {
            assert!(audio(&root, "derek", "gentle_itll_keep").is_empty());
            seed(&root); // the next start doesn't bring it back
        }

        // One that can't be removed (here a folder) is said, and the others still go.
        fs::create_dir_all(nan.join("clips/01_custom_hello.wav")).unwrap();
        fs::write(nan.join("clips/custom_hello.wav"), vec![2; 100]).unwrap();
        fs::write(derek.join("custom_hello.wav"), vec![2; 100]).unwrap();
        assert!(delete_lines_audio_at(&root, None, &ids).is_err());
        assert!(!derek.join("custom_hello.wav").exists() && !nan.join("clips/custom_hello.wav").exists());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_rewritten_line_loses_the_take_it_came_with() {
        let root = test_dir("rewritten-only");
        seed(&root);
        for voice in ["derek", "elise"] {
            assert_eq!(audio(&root, voice, "gentle_come_on_back"), ["gentle_come_on_back.wav"]);
        }
        for _ in 0..2 {
            seed_starter_profiles(&root, None, Some(&rewritten(["gentle_come_on_back"])));
            for voice in ["derek", "elise"] {
                assert!(audio(&root, voice, "gentle_come_on_back").is_empty(), "{voice} says the old words");
                assert!(!audio(&root, voice, "gentle_itll_keep").is_empty());
            }
        }
        // 1.0's takes for Elise are known by their fingerprints: one for each line, none of today's.
        let today = starter_resource("elise", None).unwrap();
        let mut count = 0;
        for line in ELISE_1_0_TAKES.lines() {
            let (sha256, name) = line.split_once("  ").unwrap();
            assert_eq!(sha256.len(), 64);
            assert_ne!(sha256_file(&today.join(name), &AtomicBool::new(false)).unwrap(), sha256);
            count += 1;
        }
        assert_eq!(count, fs::read_dir(today).unwrap().count());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_rewritten_line_a_voice_never_had_gets_no_take() {
        let root = test_dir("rewritten-new");
        elise_from_before(&root, &[("gentle_itll_keep.wav", &[3; 100])]);
        let mine = rewritten(["gentle_come_on_back"]);
        seed_starter_profiles(&root, None, Some(&mine));
        for voice in ["derek", "elise"] {
            assert!(audio(&root, voice, "gentle_come_on_back").is_empty(), "{voice} says the old words");
            assert!(!audio(&root, voice, "gentle_thats_enough").is_empty());
        }
        // With its own words back, the take fits again.
        seed(&root);
        assert_eq!(audio(&root, "elise", "gentle_come_on_back"), ["gentle_come_on_back.wav"]);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn nothing_is_replaced_while_the_saved_lines_cannot_be_read() {
        let root = test_dir("rewritten-unknown");
        let clips = elise_from_before(&root, &[("01_gentle_come_on_back.wav", &[2; 100]), ("gentle_itll_keep.wav", &[3; 100])]);
        let recording = || fs::metadata(profile_dir(&root, "elise").join("reference.wav")).unwrap().len();
        seed_starter_profiles(&root, None, None);
        assert_eq!(fs::read(clips.join("01_gentle_come_on_back.wav")).unwrap(), vec![2; 100]);
        assert_eq!(fs::read(clips.join("gentle_itll_keep.wav")).unwrap(), vec![3; 100]);
        assert_eq!((clip_summaries(&clips).unwrap().len(), recording()), (2, 4000));
        assert!(!audio(&root, "derek", "gentle_come_on_back").is_empty(), "a voice not here yet has nothing to lose");

        // The next start can read them.
        seed_starter_profiles(&root, None, Some(&rewritten(["gentle_come_on_back"])));
        assert_eq!(audio(&root, "elise", "gentle_come_on_back"), ["01_gentle_come_on_back.wav"]);
        assert_ne!(fs::read(clips.join("gentle_itll_keep.wav")).unwrap(), vec![3; 100], "the new voice arrives");
        assert_ne!(recording(), 4000);
        assert!(audio(&root, "derek", "gentle_come_on_back").is_empty());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn seed_starter_profiles_copies_derek_and_elise_references() {
        let root = test_dir("starter-seed");
        seed(&root);
        let derek = profile_dir(&root, "derek").join("reference.wav");
        let elise = profile_dir(&root, "elise").join("reference.wav");
        assert!(derek.is_file(), "missing {derek:?}");
        assert!(elise.is_file(), "missing {elise:?}");
        assert!(derek.metadata().unwrap().len() > MIN_CLIP_BYTES);
        assert!(elise.metadata().unwrap().len() > MIN_CLIP_BYTES);
        seed(&root);
        let first = derek.metadata().unwrap().len();
        seed(&root);
        assert_eq!(derek.metadata().unwrap().len(), first);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn starter_clips_are_seeded_once_and_never_replace_the_users() {
        let root = test_dir("starter-clips");
        let dir = profile_dir(&root, "derek");
        let clips = dir.join("clips");
        fs::create_dir_all(&clips).unwrap();
        // The user already regenerated one bundled line before this version.
        fs::write(clips.join("03_gentle_come_on_back.wav"), vec![9u8; 100]).unwrap();
        seed(&root);

        let bundled = fs::read_dir(starter_resource("derek", None).unwrap()).unwrap().count();
        assert!(bundled >= 20, "the starter voice ships its phrase clips ({bundled})");
        let found = clip_summaries(&clips).unwrap();
        assert_eq!(found.len(), bundled, "one clip per bundled line, the user's kept");
        assert!(!clips.join("gentle_come_on_back.wav").exists());
        assert_eq!(fs::read(clips.join("03_gentle_come_on_back.wav")).unwrap(), vec![9u8; 100]);

        // A clip deleted afterwards stays deleted.
        fs::remove_file(clips.join("stern_not_the_work.wav")).unwrap();
        seed(&root);
        assert!(!clips.join("stern_not_the_work.wav").exists());

        // A line bundled by a later version still arrives.
        let marker = dir.join(STARTER_CLIPS_MARKER);
        let without: Vec<String> = fs::read_to_string(&marker).unwrap().lines()
            .filter(|line| *line != "gentle_phone_face_down").map(str::to_string).collect();
        fs::write(&marker, without.join("
")).unwrap();
        fs::remove_file(clips.join("gentle_phone_face_down.wav")).unwrap();
        seed(&root);
        assert!(clips.join("gentle_phone_face_down.wav").exists());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_re_recorded_starter_voice_replaces_its_lines_but_not_the_users_choices() {
        let root = test_dir("starter-rerecord");
        let dir = profile_dir(&root, "elise");
        let clips = dir.join("clips");
        fs::create_dir_all(&clips).unwrap();
        // An install from before this version: the old recording, the old lines (one regenerated
        // by the user, one deleted by the user), and a line of the user's own.
        fs::write(dir.join("reference.wav"), vec![1u8; 4000]).unwrap();
        fs::write(clips.join("gentle_itll_keep.wav"), vec![2u8; 100]).unwrap();
        fs::write(clips.join("03_gentle_come_on_back.wav"), vec![3u8; 100]).unwrap();
        fs::write(clips.join("custom_hello.wav"), vec![4u8; 100]).unwrap();
        let offered = "gentle_come_on_back\ngentle_itll_keep\nstern_not_the_work";
        fs::write(dir.join(STARTER_CLIPS_MARKER), offered).unwrap();

        seed(&root);
        let bundled = starter_resource("elise.wav", None).unwrap();
        let bundled_len = bundled.metadata().unwrap().len();
        assert_eq!(dir.join("reference.wav").metadata().unwrap().len(), bundled_len, "new recording");
        assert_eq!(fs::read_to_string(dir.join(STARTER_RECORDING_MARKER)).unwrap(), bundled_len.to_string());
        let src = starter_resource("elise", None).unwrap();
        assert_eq!(fs::read(clips.join("gentle_itll_keep.wav")).unwrap(), fs::read(src.join("gentle_itll_keep.wav")).unwrap());
        assert!(!clips.join("03_gentle_come_on_back.wav").exists(), "the regenerated old-voice line goes");
        assert!(clips.join("gentle_come_on_back.wav").is_file(), "and the new voice's take arrives");
        assert!(!clips.join("stern_not_the_work.wav").exists(), "a deleted line stays deleted");
        assert_eq!(fs::read(clips.join("custom_hello.wav")).unwrap(), vec![4u8; 100], "the user's line is theirs");

        // The next start changes nothing.
        fs::write(clips.join("gentle_itll_keep.wav"), vec![5u8; 100]).unwrap();
        seed(&root);
        assert_eq!(fs::read(clips.join("gentle_itll_keep.wav")).unwrap(), vec![5u8; 100]);

        // A voice whose recording did not change keeps the user's regenerated line, marker or not.
        let derek = profile_dir(&root, "derek");
        fs::create_dir_all(derek.join("clips")).unwrap();
        fs::copy(starter_resource("derek.wav", None).unwrap(), derek.join("reference.wav")).unwrap();
        fs::write(derek.join("clips").join("03_gentle_come_on_back.wav"), vec![9u8; 100]).unwrap();
        fs::write(derek.join(STARTER_CLIPS_MARKER), "gentle_come_on_back").unwrap();
        seed(&root);
        assert_eq!(fs::read(derek.join("clips").join("03_gentle_come_on_back.wav")).unwrap(), vec![9u8; 100]);
        assert!(derek.join(STARTER_RECORDING_MARKER).is_file());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn the_starter_voices_are_checked_once_per_run() {
        let root = test_dir("starter-once");
        status_at(&root, None, false).unwrap();
        let marker = profile_dir(&root, "derek").join(STARTER_CLIPS_MARKER);
        assert!(marker.is_file(), "the first status call seeds the starter voices");
        fs::remove_file(&marker).unwrap();
        status_at(&root, None, false).unwrap();
        assert!(!marker.exists(), "a second status call reads and writes no starter files");
        let _ = fs::remove_dir_all(root);
    }

    /// Port 9 (discard) has no listener: a fetch fails at once, never reaching a real server.
    const NOTHING_LISTENS: &str = "http://127.0.0.1:9";

    fn test_dir(name: &str) -> PathBuf {
        std::env::temp_dir().join(format!(
            "supervisor-voice-{name}-{}-{}",
            std::process::id(),
            unix_millis()
        ))
    }

    #[test]
    fn a_recording_nobody_saved_goes_when_the_app_quits() {
        let root = test_dir("unsaved-recording");
        fs::create_dir_all(&root).unwrap();
        let path = root.join("recording-1.wav");
        fs::write(&path, vec![1; 100]).unwrap();
        let state = Mutex::new(VoiceRecordingState::default());
        drop_unsaved_recording(&state); // nothing recorded
        state.lock().unwrap().last = Some(VoiceRecordingClip { path: path.clone(), bytes: 100, duration_seconds: 9.0 });
        // The microphone is still opening, which can hold this for seconds: quitting goes on.
        let opening = state.lock().unwrap();
        drop_unsaved_recording(&state);
        drop(opening);
        assert!(path.exists());
        drop_unsaved_recording(&state);
        assert!(!path.exists());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_failed_check_for_updates_is_flagged_and_a_quiet_one_leaves_no_error_behind() {
        let root = test_dir("check-failed");
        let failed = |error: &str, checking: bool| {
            Arc::new(Mutex::new(VoiceDownloadState {
                phase: VoiceDownloadPhase::Error,
                error: Some(engine_step_error(error.to_string(), checking)),
                ..VoiceDownloadState::default()
            }))
        };
        for offline in [voice_runtime::SERVER_UNREACHABLE, voice_runtime::SERVER_REFUSED, voice_runtime::DOWNLOAD_UNAVAILABLE] {
            let state = failed(offline, true);
            let snapshot = download_snapshot(&state.lock().unwrap(), &root);
            assert!(snapshot.check_failed, "the Voice page skips this error; the popup shows it");
            assert_eq!(snapshot.message, UPDATE_CHECK_FAILED);

            assert_eq!(settle_quiet_check(&state), Some(false));
            let snapshot = download_snapshot(&state.lock().unwrap(), &root);
            assert_eq!(snapshot.phase, VoiceDownloadPhase::Idle);
            assert!(!snapshot.check_failed);
        }

        // A check that reached the server and failed for another reason says that reason.
        let disk_full = ensure_free_space(&std::env::temp_dir(), u64::MAX / 4).unwrap_err();
        for reason in [voice_runtime::ENGINE_LIST_DAMAGED, disk_full.as_str()] {
            let snapshot = download_snapshot(&failed(reason, true).lock().unwrap(), &root);
            assert!(!snapshot.check_failed, "{reason}");
            assert_eq!(snapshot.message, reason);
        }
        // So does a download that really failed.
        let damaged = "The voice engine download was damaged. Try again.";
        assert!(!download_snapshot(&failed(damaged, false).lock().unwrap(), &root).check_failed);
        assert_eq!(engine_step_error(DOWNLOAD_CANCELLED.to_string(), true), DOWNLOAD_CANCELLED);
    }
}
