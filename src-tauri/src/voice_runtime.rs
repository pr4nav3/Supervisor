use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Component, Path, PathBuf};
use std::process::Command;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
};
use std::time::{Duration, SystemTime};
use zip::ZipArchive;

const WORKER_API_VERSION: u32 = 1;

const RUNTIME_DIR: &str = "runtime";
const CURRENT_DIR: &str = "current";
const STAGING_DIR: &str = "staging";
const PREVIOUS_DIR: &str = "previous";
const INSTALL_FILE: &str = "install.json";
pub(crate) const DOWNLOAD_CANCELLED: &str = "download cancelled";
/// The published list of engines failed a check; which check goes to the log.
pub(crate) const ENGINE_LIST_DAMAGED: &str = "The voice engine list is damaged. Try again later.";
/// Writing the engine to disk failed: nearly always a full disk.
const NOT_SAVED: &str = "Couldn't save the voice engine. Check that the disk has free space, then try again.";
/// Moving the old engine aside failed: a file in it is held open (antivirus, a worker not yet gone).
const NOT_REPLACED: &str = "Couldn't replace the installed voice engine. Restart Supervisor, then try again.";
const DOWNLOAD_DAMAGED: &str = "The voice engine download was damaged. Try again.";
/// No whole-request timeout: a gigabyte on a slow line takes as long as it takes. A stall is
/// what ends an attempt, and the next one resumes from the partial file.
const DOWNLOAD_CONNECT_TIMEOUT: Duration = Duration::from_secs(30);
const DOWNLOAD_READ_TIMEOUT: Duration = Duration::from_secs(60);
pub(crate) const SERVER_UNREACHABLE: &str = "Couldn't reach the download server. Check your connection.";
pub(crate) const SERVER_REFUSED: &str = "The download server refused the request. Try again later.";
pub(crate) const DOWNLOAD_UNAVAILABLE: &str =
    "The voice engine couldn't be downloaded right now. Check your connection and try again.";
/// The manifest is a few KB: offline, the user should see "could not reach" in seconds.
const MANIFEST_CONNECT_TIMEOUT: Duration = Duration::from_secs(10);
const MANIFEST_TIMEOUT: Duration = Duration::from_secs(20);

#[derive(Clone, Debug, Serialize)]
pub struct VoiceRuntimeStatus {
    pub installed: bool,
    /// What the engine's program takes up unpacked; `None` until it is counted.
    pub installed_bytes: Option<u64>,
    pub required_bytes: Option<u64>,
}

#[derive(Clone, Debug)]
pub struct VoiceRuntimeDownloadProgress {
    pub downloaded_bytes: u64,
    pub total_bytes: u64,
    pub step: DownloadStep,
}

/// What the download is doing right now, so the popup says so instead of a bar that stops.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum DownloadStep {
    #[default]
    Downloading,
    /// Hashing a file against its known checksum.
    Checking,
    /// Checking and unpacking the engine's zip.
    Unpacking,
}

#[derive(Clone, Debug, Deserialize)]
struct VoicePackManifest {
    version: String,
    worker_api: u32,
    runtimes: Vec<RuntimeAsset>,
}

#[derive(Clone, Debug, Deserialize)]
struct RuntimeAsset {
    target: String,
    url: String,
    sha256: String,
    bytes: u64,
    executable: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct RuntimeInstall {
    version: String,
    target: String,
    worker_api: u32,
    executable: String,
    archive_sha256: String,
    archive_bytes: u64,
}

pub fn status(root: &Path) -> VoiceRuntimeStatus {
    if dev_worker_command().is_some() {
        return VoiceRuntimeStatus {
            installed: true,
            installed_bytes: None,
            required_bytes: Some(0),
        };
    }

    match installed_runtime(root) {
        Ok(Some((install, _))) => VoiceRuntimeStatus {
            installed: true,
            installed_bytes: unpacked_bytes(root),
            required_bytes: Some(install.archive_bytes),
        },
        _ => VoiceRuntimeStatus {
            installed: false,
            installed_bytes: None,
            required_bytes: None,
        },
    }
}

/// Counted once per run and install, on a thread of its own: the program is 16,000 files, and a
/// status must not wait for them. An install writes its record anew, so the record's time tells
/// a new one, a repair with the same zip included.
fn unpacked_bytes(root: &Path) -> Option<u64> {
    type Install = (PathBuf, SystemTime);
    static COUNTED: Mutex<Option<(Install, Option<u64>)>> = Mutex::new(None);

    let record = runtime_root(root).join(INSTALL_FILE);
    let written = fs::metadata(&record).and_then(|meta| meta.modified()).ok()?;
    let install = (record, written);
    let mut counted = COUNTED.lock().ok()?;
    if let Some((of, bytes)) = counted.as_ref() {
        if *of == install {
            return *bytes;
        }
    }
    *counted = Some((install.clone(), None));
    let dir = current_runtime_dir(root);
    std::thread::spawn(move || {
        let bytes = crate::voice::dir_size(&dir).ok();
        if let Ok(mut counted) = COUNTED.lock() {
            // Not when another install came in between: that one has its own count.
            if let Some((_, slot)) = counted.as_mut().filter(|(of, _)| *of == install) {
                *slot = bytes;
            }
        }
    });
    None
}

/// The zips' `bytes` in the published engine list (DEFAULT_MANIFEST_URL), version 2026-11-05.2.
/// Only for the size said before a download: the list is not fetched until then, and the download
/// takes its size from there. scripts/build_voice_runtime_manifest.py says when these are old.
const ENGINE_ZIP_BYTES: u64 = if cfg!(target_os = "macos") { 245_301_016 } else { 310_795_234 };

pub(crate) fn missing_bytes(root: &Path) -> u64 {
    if status(root).installed { 0 } else { ENGINE_ZIP_BYTES }
}

pub fn worker_command(root: &Path) -> Result<Command, String> {
    if let Some(command) = dev_worker_command() {
        return Ok(command);
    }
    let Some((_install, executable)) = installed_runtime(root)? else {
        return Err("Download the voice engine before generating lines.".to_string());
    };
    Ok(Command::new(executable))
}

/// `rest_bytes` is what the caller fetches after the engine, so a full disk is said before the
/// first byte and not once the engine is in.
pub fn install_runtime(
    root: &Path,
    rest_bytes: u64,
    cancel: Arc<AtomicBool>,
    mut progress: impl FnMut(VoiceRuntimeDownloadProgress),
) -> Result<VoiceRuntimeStatus, String> {
    let current = status(root);
    if dev_worker_command().is_some() {
        return Ok(report_installed(current, &mut progress));
    }
    // An installed runtime still checks the manifest, so a new zip installs. Offline, keep what
    // is installed.
    if cancel.load(Ordering::SeqCst) {
        return Err(DOWNLOAD_CANCELLED.to_string());
    }
    let manifest = fetch_manifest();
    if cancel.load(Ordering::SeqCst) {
        return Err(DOWNLOAD_CANCELLED.to_string());
    }
    let manifest = manifest?;
    let target = runtime_target();
    let asset = select_runtime_asset(&manifest, &target)?;
    // A corrupt install record is not an error here: the download below replaces it.
    if let Some((install, _)) = installed_runtime(root).ok().flatten() {
        if same_engine(&install, &asset) {
            return Ok(report_installed(current, &mut progress));
        }
    }

    fs::create_dir_all(runtime_root(root)).map_err(|error| error.to_string())?;
    let archive_path = runtime_root(root).join(download_file(&asset.sha256));
    // Named after the hash, so a partial of an asset since replaced at the same URL is never
    // resumed into the new one (old bytes + new bytes fail the hash). Older partials go.
    remove_other_partials(&runtime_root(root), &archive_path);
    // The zip, then its unpacked copy (about twice the zip) beside it until the zip is removed.
    // A part kept from an earlier attempt already has its share.
    let kept = file_bytes(&archive_path).min(asset.bytes);
    crate::voice::ensure_free_space(root, install_space(asset.bytes, rest_bytes) - kept)?;
    let client = download_client()?;
    // A failed attempt leaves the partial zip for the next one to resume; a cancel removes it.
    fetch_file(&client, &asset.url, &archive_path, asset.bytes, &cancel, |downloaded| {
        progress(VoiceRuntimeDownloadProgress {
            downloaded_bytes: downloaded,
            total_bytes: asset.bytes,
            step: DownloadStep::Downloading,
        });
    })?;
    progress(VoiceRuntimeDownloadProgress {
        downloaded_bytes: asset.bytes,
        total_bytes: asset.bytes,
        step: DownloadStep::Unpacking,
    });

    install_archive(
        root,
        &archive_path,
        &manifest.version,
        &target,
        &asset,
        &cancel,
    )?;

    Ok(status(root))
}

/// The zip decides, not the version: that one number covers every kind of computer, so it also
/// moves when only another kind got a new engine.
fn same_engine(install: &RuntimeInstall, asset: &RuntimeAsset) -> bool {
    install.archive_sha256 == asset.sha256
}

pub(crate) fn install_space(archive_bytes: u64, rest_bytes: u64) -> u64 {
    archive_bytes.saturating_mul(3).saturating_add(rest_bytes)
}

/// 0 when there is no such file.
pub(crate) fn file_bytes(path: &Path) -> u64 {
    fs::metadata(path).map(|meta| meta.len()).unwrap_or(0)
}

fn download_file(sha256: &str) -> String {
    format!("runtime-{}.download.zip", sha256.get(..16).unwrap_or(sha256))
}

fn remove_other_partials(dir: &Path, keep: &Path) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for path in entries.flatten().map(|entry| entry.path()) {
        let partial = path.file_name().and_then(|name| name.to_str()).is_some_and(|name| name.ends_with(".download.zip"));
        if partial && path != keep {
            let _ = fs::remove_file(path);
        }
    }
}

fn report_installed(
    current: VoiceRuntimeStatus,
    progress: &mut impl FnMut(VoiceRuntimeDownloadProgress),
) -> VoiceRuntimeStatus {
    progress(VoiceRuntimeDownloadProgress {
        downloaded_bytes: current.required_bytes.unwrap_or(0),
        total_bytes: current.required_bytes.unwrap_or(0),
        step: DownloadStep::Checking,
    });
    current
}

pub fn delete_runtime(root: &Path) -> Result<(), String> {
    let dir = runtime_root(root);
    if dir.exists() {
        fs::remove_dir_all(&dir).map_err(|error| error.to_string())?;
    }
    Ok(())
}

fn runtime_target() -> String {
    let os = std::env::consts::OS;
    let arch = match std::env::consts::ARCH {
        "aarch64" if os == "macos" => "arm64",
        "x86_64" => "x64",
        other => other,
    };
    format!("{os}-{arch}")
}

fn fetch_manifest() -> Result<VoicePackManifest, String> {
    let url = manifest_url();
    let client = reqwest::blocking::Client::builder()
        .connect_timeout(MANIFEST_CONNECT_TIMEOUT)
        .timeout(MANIFEST_TIMEOUT)
        .build()
        .map_err(|error| error.to_string())?;
    let body = client
        .get(url)
        .send()
        .map_err(|error| plain_fetch_error(&error))?
        .error_for_status()
        .map_err(|error| plain_fetch_error(&error))?
        .text()
        .map_err(|error| plain_fetch_error(&error))?;
    serde_json::from_str::<VoicePackManifest>(&body).map_err(|_| DOWNLOAD_UNAVAILABLE.to_string())
}

/// What the user reads when a fetch fails: a 4xx means the server turned the request down (a
/// proxy, a rate limit, a missing file), a 5xx that the files are not there right now; anything
/// else means the server was not reached. Never reqwest's own text.
fn plain_fetch_error(error: &reqwest::Error) -> String {
    match error.status() {
        Some(status) if status.is_client_error() => SERVER_REFUSED.to_string(),
        Some(_) => DOWNLOAD_UNAVAILABLE.to_string(),
        None => SERVER_UNREACHABLE.to_string(),
    }
}

pub(crate) fn download_client() -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .connect_timeout(DOWNLOAD_CONNECT_TIMEOUT)
        .read_timeout(DOWNLOAD_READ_TIMEOUT)
        .build()
        .map_err(|error| error.to_string())
}

/// The bytes of a partial file worth asking the server to skip: none when there is no partial
/// or it is already as long as the whole (a stale or wrong file, fetched again from zero).
fn range_start(partial_bytes: u64, total_bytes: u64) -> Option<u64> {
    (partial_bytes > 0 && partial_bytes < total_bytes).then_some(partial_bytes)
}

/// How much of the partial file to keep once the server answered: all of it on a 206 to the
/// range asked for, nothing when it sent the whole file (200) or no range was asked for.
fn kept_bytes(range_start: Option<u64>, status: reqwest::StatusCode) -> u64 {
    match range_start {
        Some(start) if status == reqwest::StatusCode::PARTIAL_CONTENT => start,
        _ => 0,
    }
}

/// Fetches `url` into `path`, continuing a partial file an earlier attempt left there. On a
/// network failure the partial stays for the next attempt; on cancel it is removed. The
/// caller checks the hash.
pub(crate) fn fetch_file(
    client: &reqwest::Client,
    url: &str,
    path: &Path,
    expected_bytes: u64,
    cancel: &AtomicBool,
    mut progress: impl FnMut(u64),
) -> Result<(), String> {
    if cancel.load(Ordering::SeqCst) {
        return Err(DOWNLOAD_CANCELLED.to_string());
    }
    let partial = file_bytes(path);
    let mut start = range_start(partial, expected_bytes);
    let send = |start: Option<u64>| {
        let mut request = client.get(url);
        if let Some(start) = start {
            request = request.header(reqwest::header::RANGE, format!("bytes={start}-"));
        }
        // `send` builds its timers on call, so it has to run inside the runtime.
        tauri::async_runtime::block_on(async { request.send().await }).map_err(|error| plain_fetch_error(&error))
    };
    let mut response = send(start)?;
    // The server can't serve that range (the file changed under the same name): start over
    // now rather than fail every attempt on the same partial.
    if start.is_some() && response.status() == reqwest::StatusCode::RANGE_NOT_SATISFIABLE {
        start = None;
        response = send(None)?;
    }
    let mut response = response.error_for_status().map_err(|error| plain_fetch_error(&error))?;
    let mut downloaded = kept_bytes(start, response.status());
    let mut writer = if downloaded > 0 {
        fs::OpenOptions::new().append(true).open(path)
    } else {
        File::create(path)
    }
    .map_err(|error| crate::plain(NOT_SAVED, error))?;
    progress(downloaded);

    loop {
        if cancel.load(Ordering::SeqCst) {
            let _ = fs::remove_file(path);
            return Err(DOWNLOAD_CANCELLED.to_string());
        }
        let chunk = match tauri::async_runtime::block_on(response.chunk()) {
            Ok(Some(chunk)) => chunk,
            Ok(None) => break,
            Err(_) if cancel.load(Ordering::SeqCst) => {
                let _ = fs::remove_file(path);
                return Err(DOWNLOAD_CANCELLED.to_string());
            }
            Err(error) => return Err(plain_fetch_error(&error)),
        };
        writer.write_all(&chunk).map_err(|error| crate::plain(NOT_SAVED, error))?;
        downloaded += chunk.len() as u64;
        progress(downloaded);
    }
    writer.flush().map_err(|error| crate::plain(NOT_SAVED, error))?;

    if cancel.load(Ordering::SeqCst) {
        let _ = fs::remove_file(path);
        return Err(DOWNLOAD_CANCELLED.to_string());
    }
    if downloaded > expected_bytes {
        let _ = fs::remove_file(path);
        return Err(DOWNLOAD_UNAVAILABLE.to_string());
    }
    if downloaded < expected_bytes {
        // The server closed early: the partial stays, the next attempt picks it up.
        return Err(SERVER_UNREACHABLE.to_string());
    }
    Ok(())
}

fn select_runtime_asset(
    manifest: &VoicePackManifest,
    target: &str,
) -> Result<RuntimeAsset, String> {
    if manifest.worker_api != WORKER_API_VERSION {
        return Err(crate::plain(
            "The newest voice engine needs a newer Supervisor. Update Supervisor, then try again.",
            format!("worker_api {}", manifest.worker_api),
        ));
    }

    let mut matches = manifest
        .runtimes
        .iter()
        .filter(|runtime| runtime.target == target);
    let asset = matches
        .next()
        .ok_or_else(|| crate::plain("The voice engine is not available for this kind of computer yet.", target))?;
    if matches.next().is_some() {
        return Err(crate::plain(ENGINE_LIST_DAMAGED, format!("duplicate target {target}")));
    }
    if asset.bytes == 0 {
        return Err(crate::plain(ENGINE_LIST_DAMAGED, format!("{target} has an invalid byte count")));
    }
    if asset.sha256.len() != 64 || !asset.sha256.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(crate::plain(ENGINE_LIST_DAMAGED, format!("{target} has an invalid checksum")));
    }
    if !asset.url.starts_with("https://") {
        return Err(crate::plain(ENGINE_LIST_DAMAGED, format!("{target} must use HTTPS")));
    }
    let executable = asset.executable.clone().unwrap_or_else(default_executable);
    if safe_relative_path(&executable).is_none() {
        return Err(crate::plain(ENGINE_LIST_DAMAGED, format!("{target} has an unsafe executable path")));
    }

    Ok(asset.clone())
}

/// Where installed copies look for the voice runtime. A fixed GitHub Release (tag
/// `voice-runtime`, marked pre-release so it never becomes "latest" for the app installer)
/// holds this manifest and the zips it lists; publishing a new runtime replaces those assets,
/// and no app build has to change. See notes/plans/distribution.md.
///
/// `SUPERVISOR_VOICE_PACK_MANIFEST_URL` at build time bakes in another address; at run time it
/// is read only by debug builds, so nobody who can set a variable on the machine can point an
/// installed copy at their own manifest.
const DEFAULT_MANIFEST_URL: &str =
    "https://github.com/pr4nav3/Supervisor/releases/download/voice-runtime/voice-runtime-manifest.json";

fn manifest_url() -> String {
    cfg!(debug_assertions)
        .then(|| std::env::var("SUPERVISOR_VOICE_PACK_MANIFEST_URL").ok())
        .flatten()
        .filter(|url| !url.trim().is_empty())
        .or_else(|| {
            option_env!("SUPERVISOR_VOICE_PACK_MANIFEST_URL")
                .map(str::to_string)
                .filter(|url| !url.trim().is_empty())
        })
        .unwrap_or_else(|| DEFAULT_MANIFEST_URL.to_string())
}

fn install_archive(
    root: &Path,
    archive_path: &Path,
    version: &str,
    target: &str,
    asset: &RuntimeAsset,
    cancel: &AtomicBool,
) -> Result<(), String> {
    let staging = runtime_root(root).join(STAGING_DIR);
    let result = (|| {
        let bytes = fs::metadata(archive_path)
            .map_err(|error| error.to_string())?
            .len();
        if bytes != asset.bytes {
            return Err("The voice engine download was incomplete. Try again.".to_string());
        }
        if sha256_file(archive_path, cancel)? != asset.sha256 {
            return Err(DOWNLOAD_DAMAGED.to_string());
        }
        if cancel.load(Ordering::SeqCst) {
            return Err(DOWNLOAD_CANCELLED.to_string());
        }

        if staging.exists() {
            fs::remove_dir_all(&staging).map_err(|error| error.to_string())?;
        }
        fs::create_dir_all(&staging).map_err(|error| error.to_string())?;
        if let Err(error) = extract_zip(archive_path, &staging, cancel) {
            let _ = fs::remove_dir_all(&staging);
            return Err(error);
        }
        if cancel.load(Ordering::SeqCst) {
            let _ = fs::remove_dir_all(&staging);
            return Err(DOWNLOAD_CANCELLED.to_string());
        }

        let executable = asset.executable.clone().unwrap_or_else(default_executable);
        let executable_path = staging.join(&executable);
        if !executable_path.is_file() {
            let _ = fs::remove_dir_all(&staging);
            return Err(crate::plain("The voice engine download is incomplete. Try again.", executable));
        }
        make_executable(&executable_path)?;

        let had_previous = replace_runtime_dir(root, &staging)?;
        if let Err(error) = write_json(
            &runtime_root(root).join(INSTALL_FILE),
            &RuntimeInstall {
                version: version.to_string(),
                target: target.to_string(),
                worker_api: WORKER_API_VERSION,
                executable,
                archive_sha256: asset.sha256.clone(),
                archive_bytes: asset.bytes,
            },
        ) {
            restore_previous_runtime(root, had_previous);
            return Err(error);
        }
        remove_previous_runtime(root);
        Ok(())
    })();

    if result.is_err() {
        let _ = fs::remove_dir_all(&staging);
    }
    let _ = fs::remove_file(archive_path);
    result
}

fn replace_runtime_dir(root: &Path, staging: &Path) -> Result<bool, String> {
    let current = current_runtime_dir(root);
    let previous = runtime_root(root).join(PREVIOUS_DIR);
    if previous.exists() {
        fs::remove_dir_all(&previous).map_err(|error| crate::plain(NOT_REPLACED, error))?;
    }
    let had_previous = current.exists();
    if had_previous {
        fs::rename(&current, &previous).map_err(|error| crate::plain(NOT_REPLACED, error))?;
    }

    if let Err(error) = fs::rename(staging, &current) {
        if previous.exists() {
            let _ = fs::rename(&previous, &current);
        }
        return Err(crate::plain(NOT_REPLACED, error));
    }
    Ok(had_previous)
}

fn restore_previous_runtime(root: &Path, had_previous: bool) {
    let current = current_runtime_dir(root);
    let previous = runtime_root(root).join(PREVIOUS_DIR);
    let _ = fs::remove_dir_all(&current);
    if had_previous {
        let _ = fs::rename(previous, current);
    }
}

fn remove_previous_runtime(root: &Path) {
    let previous = runtime_root(root).join(PREVIOUS_DIR);
    if previous.exists() {
        let _ = fs::remove_dir_all(previous);
    }
}

fn installed_runtime(root: &Path) -> Result<Option<(RuntimeInstall, PathBuf)>, String> {
    let install_path = runtime_root(root).join(INSTALL_FILE);
    let Ok(bytes) = fs::read(&install_path) else {
        return Ok(None);
    };
    let install =
        serde_json::from_slice::<RuntimeInstall>(&bytes).map_err(|error| error.to_string())?;
    if install.target != runtime_target() || install.worker_api != WORKER_API_VERSION {
        return Ok(None);
    }
    let executable = safe_relative_path(&install.executable)
        .ok_or_else(|| "The installed voice engine's record has an unsafe program path.".to_string())?;
    let executable = current_runtime_dir(root).join(executable);
    if !executable.is_file() {
        return Ok(None);
    }
    Ok(Some((install, executable)))
}

fn extract_zip(archive_path: &Path, out_dir: &Path, cancel: &AtomicBool) -> Result<(), String> {
    let file = File::open(archive_path).map_err(|error| crate::plain(NOT_SAVED, error))?;
    let mut archive = ZipArchive::new(file).map_err(|error| crate::plain(DOWNLOAD_DAMAGED, error))?;
    for index in 0..archive.len() {
        if cancel.load(Ordering::SeqCst) {
            return Err(DOWNLOAD_CANCELLED.to_string());
        }
        let mut entry = archive.by_index(index).map_err(|error| crate::plain(DOWNLOAD_DAMAGED, error))?;
        let name = entry.name().map_err(|error| crate::plain(DOWNLOAD_DAMAGED, error))?.into_owned();
        let Some(relative) = safe_relative_path(&name) else {
            return Err(crate::plain(DOWNLOAD_DAMAGED, format!("unsafe path {name}")));
        };
        // A link extracted earlier must not become a way out: nothing is written through one.
        if passes_through_link(out_dir, &relative) {
            return Err(crate::plain(DOWNLOAD_DAMAGED, format!("writes through a link: {name}")));
        }
        let out_path = out_dir.join(&relative);
        if entry.is_dir() {
            fs::create_dir_all(&out_path).map_err(|error| crate::plain(NOT_SAVED, error))?;
            continue;
        }
        if let Some(parent) = out_path.parent() {
            fs::create_dir_all(parent).map_err(|error| crate::plain(NOT_SAVED, error))?;
        }
        // PyInstaller's macOS output relies on symlinks (`_internal/Python` into
        // Python.framework); a copy in its place breaks the library's rpath. A link may only
        // point inside the runtime.
        if entry.is_symlink() {
            let mut target = String::new();
            io::Read::read_to_string(&mut entry, &mut target).map_err(|error| crate::plain(DOWNLOAD_DAMAGED, error))?;
            if !symlink_stays_inside(&relative, &target) {
                return Err(crate::plain(DOWNLOAD_DAMAGED, format!("unsafe link {name} -> {target}")));
            }
            #[cfg(unix)]
            std::os::unix::fs::symlink(&target, &out_path).map_err(|error| crate::plain(NOT_SAVED, error))?;
            #[cfg(not(unix))]
            return Err(crate::plain(DOWNLOAD_DAMAGED, format!("a link on Windows: {name}")));
            #[cfg(unix)]
            continue;
        }
        let mut output = File::create(&out_path).map_err(|error| crate::plain(NOT_SAVED, error))?;
        io::copy(&mut entry, &mut output).map_err(|error| crate::plain(NOT_SAVED, error))?;

        #[cfg(unix)]
        if let Some(mode) = entry.unix_mode() {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&out_path, fs::Permissions::from_mode(mode))
                .map_err(|error| crate::plain(NOT_SAVED, error))?;
        }
    }
    Ok(())
}

fn safe_relative_path(value: &str) -> Option<PathBuf> {
    let path = Path::new(value);
    if path.is_absolute() {
        return None;
    }
    let mut safe = PathBuf::new();
    for component in path.components() {
        match component {
            Component::Normal(part) => safe.push(part),
            Component::CurDir => {}
            _ => return None,
        }
    }
    (!safe.as_os_str().is_empty()).then_some(safe)
}

/// Whether a link at `link` (relative to the runtime root) pointing at `target` resolves
/// inside the root, judged on the path text alone: relative, and never climbing above it.
/// Whether any folder on the way to `relative` under `root` is a symlink (the entry itself
/// may be one; only its parents matter).
fn passes_through_link(root: &Path, relative: &Path) -> bool {
    let mut path = root.to_path_buf();
    let parts: Vec<_> = relative.components().collect();
    for part in parts.iter().take(parts.len().saturating_sub(1)) {
        path.push(part);
        if fs::symlink_metadata(&path).is_ok_and(|meta| meta.file_type().is_symlink()) {
            return true;
        }
    }
    false
}

fn symlink_stays_inside(link: &Path, target: &str) -> bool {
    let target = Path::new(target);
    if target.is_absolute() || target.as_os_str().is_empty() {
        return false;
    }
    let mut depth = link.components().count().saturating_sub(1);
    for component in target.components() {
        match component {
            Component::Normal(_) => depth += 1,
            Component::CurDir => {}
            Component::ParentDir if depth > 0 => depth -= 1,
            _ => return false,
        }
    }
    true
}

#[cfg(unix)]
fn make_executable(path: &Path) -> Result<(), String> {
    use std::os::unix::fs::PermissionsExt;
    let mut permissions = fs::metadata(path)
        .map_err(|error| error.to_string())?
        .permissions();
    permissions.set_mode(permissions.mode() | 0o755);
    fs::set_permissions(path, permissions).map_err(|error| error.to_string())
}

#[cfg(not(unix))]
fn make_executable(_path: &Path) -> Result<(), String> {
    Ok(())
}

fn dev_worker_command() -> Option<Command> {
    // An installed copy runs only the verified runtime; the environment cannot swap it.
    if !cfg!(debug_assertions) {
        return None;
    }
    if let Some(worker) = std::env::var_os("SUPERVISOR_VOICE_WORKER").map(PathBuf::from) {
        let python = std::env::var_os("SUPERVISOR_VOICE_PYTHON").map(PathBuf::from);
        return worker_command_from_paths(worker, python);
    }
    let root = dev_repo_root()?;
    let worker = root.join("voice_worker").join("chatterbox_nano_worker.py");
    worker_command_from_paths(worker, debug_worker_python(&root))
}

/// A script runs under a Python (given, or the venv beside it); anything else runs as is.
fn worker_command_from_paths(worker: PathBuf, python: Option<PathBuf>) -> Option<Command> {
    let worker = resolve_dev_path(worker)?;
    let python = python
        .and_then(resolve_dev_path)
        .or_else(|| inferred_python_for_worker(&worker));
    let is_python_script = worker
        .extension()
        .and_then(|extension| extension.to_str())
        .is_some_and(|extension| extension.eq_ignore_ascii_case("py"));
    match (python, is_python_script) {
        (Some(python), _) => {
            let mut command = Command::new(python);
            command.arg(worker);
            Some(command)
        }
        (None, true) => None,
        (None, false) => Some(Command::new(worker)),
    }
}

fn resolve_dev_path(path: PathBuf) -> Option<PathBuf> {
    let candidates = if path.is_absolute() {
        vec![path]
    } else {
        let mut candidates = Vec::new();
        if let Ok(cwd) = std::env::current_dir() {
            candidates.push(cwd.join(&path));
        }
        if let Some(root) = dev_repo_root() {
            candidates.push(root.join(path));
        }
        candidates
    };

    // Not canonicalized: a venv interpreter may be a symlink that must stay as written.
    candidates.into_iter().find(|candidate| candidate.is_file())
}

fn inferred_python_for_worker(worker: &Path) -> Option<PathBuf> {
    let dir = worker.parent()?;
    let python = if cfg!(target_os = "windows") {
        dir.join(".venv").join("Scripts").join("python.exe")
    } else {
        dir.join(".venv").join("bin").join("python")
    };
    // Never canonicalize a venv's python: on macOS and Linux `bin/python` is a symlink to the
    // base interpreter, and resolving it runs that interpreter without the venv's packages.
    python.is_file().then_some(python)
}

fn debug_worker_python(root: &Path) -> Option<PathBuf> {
    let platform_venv = if cfg!(target_os = "windows") {
        ".venv-voice-runtime-windows"
    } else {
        ".venv-voice-runtime-macos"
    };
    let executable = if cfg!(target_os = "windows") {
        PathBuf::from("Scripts").join("python.exe")
    } else {
        PathBuf::from("bin").join("python")
    };

    [root.join(platform_venv), root.join(".venv-voice-runtime")]
        .into_iter()
        .map(|venv| venv.join(&executable))
        .find(|python| python.is_file())
}

fn dev_repo_root() -> Option<PathBuf> {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .map(Path::to_path_buf)
}

fn default_executable() -> String {
    if cfg!(target_os = "windows") {
        "supervisor-voice-worker.exe".to_string()
    } else {
        "supervisor-voice-worker".to_string()
    }
}

fn runtime_root(root: &Path) -> PathBuf {
    root.join(RUNTIME_DIR)
}

fn current_runtime_dir(root: &Path) -> PathBuf {
    runtime_root(root).join(CURRENT_DIR)
}

/// Written beside the old file, then put in its place: a crash or a full disk midway leaves the
/// old one whole.
pub(crate) fn write_json(path: &Path, value: &impl Serialize) -> Result<(), String> {
    let bytes = serde_json::to_vec_pretty(value).map_err(|error| error.to_string())?;
    let part = path.with_extension("json.part");
    let written = File::create(&part).and_then(|mut file| {
        file.write_all(&bytes)?;
        file.sync_all()
    });
    written.and_then(|()| fs::rename(&part, path)).map_err(|error| error.to_string())
}

/// A gigabyte takes seconds to hash, so a cancel must be able to interrupt it.
pub(crate) fn sha256_file(path: &Path, cancel: &AtomicBool) -> Result<String, String> {
    let mut file = File::open(path).map_err(|error| error.to_string())?;
    let mut hasher = Sha256::new();
    let mut buffer = [0u8; 1024 * 64];
    loop {
        if cancel.load(Ordering::SeqCst) {
            return Err(DOWNLOAD_CANCELLED.to_string());
        }
        let read = file.read(&mut buffer).map_err(|error| error.to_string())?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::UNIX_EPOCH;
    use zip::write::SimpleFileOptions;

    #[test]
    fn target_uses_release_arch_names() {
        let target = runtime_target();
        assert!(target.contains('-'));
        assert!(!target.ends_with("-x86_64"));
        assert!(!target.ends_with("-aarch64"));
    }

    #[test]
    fn a_partial_download_resumes_only_when_the_server_honours_the_range() {
        use reqwest::StatusCode;
        assert_eq!(range_start(0, 100), None);
        assert_eq!(range_start(40, 100), Some(40));
        assert_eq!(range_start(100, 100), None);
        assert_eq!(range_start(120, 100), None);
        assert_eq!(kept_bytes(Some(40), StatusCode::PARTIAL_CONTENT), 40);
        assert_eq!(kept_bytes(Some(40), StatusCode::OK), 0);
        assert_eq!(kept_bytes(None, StatusCode::OK), 0);
        assert_eq!(kept_bytes(None, StatusCode::PARTIAL_CONTENT), 0);
    }

    #[test]
    fn fetch_errors_read_as_plain_sentences() {
        let root = test_dir("fetch-error");
        fs::create_dir_all(&root).unwrap();
        let path = root.join("x.download");
        // Nothing listens on this port: a connection failure, never reqwest's own text.
        let error = fetch_file(&download_client().unwrap(), "http://127.0.0.1:9/x", &path, 10, &AtomicBool::new(false), |_| {})
            .unwrap_err();
        assert_eq!(error, SERVER_UNREACHABLE);
        // A server that answers 403 refused the request; the connection was fine.
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/x", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            // Read the request first: a socket closed under an unsent request reads as no reply.
            let _ = std::io::Read::read(&mut stream, &mut [0u8; 4096]);
            stream.write_all(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").unwrap();
            let _ = stream.flush();
        });
        let error = fetch_file(&download_client().unwrap(), &url, &path, 10, &AtomicBool::new(false), |_| {}).unwrap_err();
        assert_eq!(error, SERVER_REFUSED);
        server.join().unwrap();
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_refused_range_starts_the_download_over() {
        use std::io::{BufRead, BufReader};
        use std::net::TcpListener;
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/x", listener.local_addr().unwrap());
        // Answers a Range request with 416 and a plain one with the whole file.
        let server = std::thread::spawn(move || {
            for stream in listener.incoming().take(2) {
                let mut stream = stream.unwrap();
                let mut ranged = false;
                for line in BufReader::new(&stream).lines() {
                    let line = line.unwrap();
                    ranged |= line.to_ascii_lowercase().starts_with("range:");
                    if line.is_empty() {
                        break;
                    }
                }
                let reply = if ranged {
                    "HTTP/1.1 416 Range Not Satisfiable
Content-Length: 0
Connection: close

"
                } else {
                    "HTTP/1.1 200 OK
Content-Length: 10
Connection: close

new bytes!"
                };
                stream.write_all(reply.as_bytes()).unwrap();
            }
        });
        let root = test_dir("refused-range");
        fs::create_dir_all(&root).unwrap();
        let path = root.join("x.download");
        fs::write(&path, b"old").unwrap();
        fetch_file(&download_client().unwrap(), &url, &path, 10, &AtomicBool::new(false), |_| {}).unwrap();
        assert_eq!(fs::read(&path).unwrap(), b"new bytes!");
        server.join().unwrap();
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn safe_relative_path_rejects_zip_slip() {
        assert_eq!(
            safe_relative_path("supervisor-voice-worker").unwrap(),
            PathBuf::from("supervisor-voice-worker")
        );
        assert!(safe_relative_path("../escape").is_none());
        assert!(safe_relative_path("/tmp/escape").is_none());
    }

    #[test]
    fn an_unsafe_zip_entry_reads_as_a_damaged_download() {
        let root = test_dir("zip-slip");
        fs::create_dir_all(root.join("out")).unwrap();
        let archive = root.join("runtime.zip");
        write_test_archive(&archive, "../escape");
        let error = extract_zip(&archive, &root.join("out"), &AtomicBool::new(false)).unwrap_err();
        assert_eq!(error, DOWNLOAD_DAMAGED);
        assert!(!root.join("escape").exists());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn manifest_rejects_unsafe_or_ambiguous_runtime_assets() {
        let target = runtime_target();
        let mut manifest = manifest_for(&target);
        assert!(select_runtime_asset(&manifest, &target).is_ok());

        manifest.runtimes.push(manifest.runtimes[0].clone());
        assert_eq!(select_runtime_asset(&manifest, &target).unwrap_err(), ENGINE_LIST_DAMAGED);

        manifest.runtimes.pop();
        manifest.runtimes[0].executable = Some("../worker".to_string());
        assert_eq!(select_runtime_asset(&manifest, &target).unwrap_err(), ENGINE_LIST_DAMAGED);
    }

    #[test]
    fn installs_synthetic_runtime_archive_without_launching_worker() {
        let root = test_dir("archive-install");
        let archive = root.join("runtime.zip");
        fs::create_dir_all(&root).unwrap();
        write_test_archive(&archive, &default_executable());
        let asset = asset_for_archive(&archive);

        install_archive(
            &root,
            &archive,
            "test-version",
            &runtime_target(),
            &asset,
            &AtomicBool::new(false),
        )
        .unwrap();

        let (install, executable) = installed_runtime(&root).unwrap().unwrap();
        assert_eq!(install.version, "test-version");
        assert!(executable.is_file());
        assert!(!archive.exists());

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn an_engine_list_with_a_new_number_and_the_same_zip_changes_nothing() {
        let root = test_dir("same-zip");
        fs::create_dir_all(&root).unwrap();
        let archive = root.join("runtime.zip");
        write_test_archive(&archive, &default_executable());
        let mut asset = asset_for_archive(&archive);
        install_archive(&root, &archive, "last-month", &runtime_target(), &asset, &AtomicBool::new(false)).unwrap();
        let (install, _) = installed_runtime(&root).unwrap().unwrap();
        assert!(same_engine(&install, &asset), "the same zip would be downloaded again");
        asset.sha256 = "0".repeat(64);
        assert!(!same_engine(&install, &asset), "a new zip would never arrive");
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn the_unpacked_size_is_counted_again_after_an_install() {
        let root = test_dir("unpacked-size");
        fs::create_dir_all(&root).unwrap();
        let archive = root.join("runtime.zip");
        let install_and_count = |content: &[u8]| {
            let mut zip = zip::ZipWriter::new(File::create(&archive).unwrap());
            zip.start_file(default_executable(), SimpleFileOptions::default()).unwrap();
            zip.write_all(b"worker").unwrap();
            zip.start_file("_internal/lib.bin", SimpleFileOptions::default()).unwrap();
            zip.write_all(content).unwrap();
            zip.finish().unwrap();
            let asset = asset_for_archive(&archive);
            install_archive(&root, &archive, "v", &runtime_target(), &asset, &AtomicBool::new(false)).unwrap();
            assert_eq!(unpacked_bytes(&root), None, "nothing waits for the count");
            for _ in 0..100 {
                if let Some(bytes) = unpacked_bytes(&root) {
                    return bytes;
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            panic!("never counted");
        };
        assert_eq!(install_and_count(&[0; 1000]), 1006);
        assert_eq!(install_and_count(&[0; 50]), 56, "the size of the engine before");
        let _ = fs::remove_dir_all(root);
    }

    /// The count on a real engine: `SUPERVISOR_TEST_VOICE_DIR=<a voice folder>
    /// cargo test manual_count_real_engine -- --ignored --nocapture`
    #[test]
    #[ignore = "manual: needs an installed engine"]
    fn manual_count_real_engine() {
        let root = PathBuf::from(std::env::var("SUPERVISOR_TEST_VOICE_DIR").expect("set SUPERVISOR_TEST_VOICE_DIR"));
        for _ in 0..3 {
            let started = std::time::Instant::now();
            let bytes = crate::voice::dir_size(&current_runtime_dir(&root)).unwrap();
            println!("{bytes} bytes in {:?}", started.elapsed());
        }
    }

    #[test]
    fn runtime_links_must_stay_inside_the_runtime() {
        let link = Path::new("_internal/Python");
        assert!(symlink_stays_inside(link, "Python.framework/Versions/3.11/Python"));
        assert!(symlink_stays_inside(Path::new("a/b/lib"), "../c/lib"));
        assert!(!symlink_stays_inside(link, "../../etc/passwd"));
        assert!(!symlink_stays_inside(link, "/usr/lib/libSystem.B.dylib"));
        assert!(!symlink_stays_inside(link, ""));
    }

    #[cfg(unix)]
    #[test]
    fn nothing_is_written_through_an_extracted_link() {
        let root = test_dir("through-link");
        fs::create_dir_all(root.join("d")).unwrap();
        std::os::unix::fs::symlink("..", root.join("d/up")).unwrap();
        assert!(passes_through_link(&root, Path::new("d/up/escape")));
        assert!(!passes_through_link(&root, Path::new("d/up")));
        assert!(!passes_through_link(&root, Path::new("d/file")));
    }

    /// Install a real runtime zip through the app's own install path and print the worker it
    /// would launch: `SUPERVISOR_TEST_RUNTIME_ZIP=dist/supervisor-voice-runtime-macos-arm64.zip
    /// cargo test manual_install_real_runtime_zip -- --ignored --nocapture`
    #[test]
    #[ignore = "manual: needs a built runtime zip"]
    fn manual_install_real_runtime_zip() {
        let zip = PathBuf::from(std::env::var("SUPERVISOR_TEST_RUNTIME_ZIP").expect("set SUPERVISOR_TEST_RUNTIME_ZIP"));
        let root = test_dir("real-runtime");
        fs::create_dir_all(&root).unwrap();
        let archive = root.join("runtime.zip");
        fs::copy(&zip, &archive).unwrap();
        let asset = asset_for_archive(&archive);
        install_archive(&root, &archive, "manual", &runtime_target(), &asset, &AtomicBool::new(false)).unwrap();
        let (_, executable) = installed_runtime(&root).unwrap().unwrap();
        println!("installed worker: {}", executable.display());
    }

    #[test]
    fn invalid_archive_does_not_replace_existing_runtime() {
        let root = test_dir("archive-preserve");
        let current = current_runtime_dir(&root);
        let archive = root.join("runtime.zip");
        fs::create_dir_all(&current).unwrap();
        fs::write(current.join("keep.txt"), b"keep").unwrap();
        write_test_archive(&archive, "wrong-worker");
        let asset = asset_for_archive(&archive);

        let error = install_archive(
            &root,
            &archive,
            "test-version",
            &runtime_target(),
            &asset,
            &AtomicBool::new(false),
        )
        .unwrap_err();

        assert!(error.contains("incomplete"));
        assert_eq!(fs::read(current.join("keep.txt")).unwrap(), b"keep");

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn a_damaged_archive_is_refused_and_removed() {
        let root = test_dir("archive-damaged");
        let archive = root.join("runtime.zip");
        fs::create_dir_all(&root).unwrap();
        write_test_archive(&archive, &default_executable());
        let mut asset = asset_for_archive(&archive);
        asset.sha256 = "0".repeat(64);

        let error = install_archive(&root, &archive, "test-version", &runtime_target(), &asset, &AtomicBool::new(false))
            .unwrap_err();

        assert_eq!(error, "The voice engine download was damaged. Try again.");
        assert!(!archive.exists(), "a download that failed its checksum is not kept");
        assert!(!current_runtime_dir(&root).exists());

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn metadata_write_failure_restores_existing_runtime() {
        let root = test_dir("metadata-rollback");
        let current = current_runtime_dir(&root);
        let archive = root.join("runtime.zip");
        fs::create_dir_all(&current).unwrap();
        fs::write(current.join("keep.txt"), b"keep").unwrap();
        fs::create_dir(runtime_root(&root).join(INSTALL_FILE)).unwrap();
        write_test_archive(&archive, &default_executable());
        let asset = asset_for_archive(&archive);

        assert!(install_archive(
            &root,
            &archive,
            "test-version",
            &runtime_target(),
            &asset,
            &AtomicBool::new(false),
        )
        .is_err());
        assert_eq!(fs::read(current.join("keep.txt")).unwrap(), b"keep");

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn python_worker_uses_resolved_sibling_venv() {
        let root = test_dir("worker-launch");
        let worker = root.join("worker.py");
        let python = if cfg!(target_os = "windows") {
            root.join(".venv").join("Scripts").join("python.exe")
        } else {
            root.join(".venv").join("bin").join("python")
        };
        fs::create_dir_all(python.parent().unwrap()).unwrap();
        fs::write(&worker, b"print('ok')").unwrap();
        fs::write(&python, b"").unwrap();

        let command = worker_command_from_paths(worker.clone(), None).unwrap();

        assert_eq!(command.get_program(), python.as_os_str());
        assert_eq!(command.get_args().collect::<Vec<_>>(), [worker.as_os_str()]);

        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn missing_dev_worker_is_not_reported_available() {
        assert!(worker_command_from_paths(test_dir("missing").join("worker.py"), None).is_none());
    }

    fn manifest_for(target: &str) -> VoicePackManifest {
        VoicePackManifest {
            version: "test-version".to_string(),
            worker_api: WORKER_API_VERSION,
            runtimes: vec![RuntimeAsset {
                target: target.to_string(),
                url: "https://example.invalid/runtime.zip".to_string(),
                sha256: "0".repeat(64),
                bytes: 1,
                executable: Some(default_executable()),
            }],
        }
    }

    fn asset_for_archive(path: &Path) -> RuntimeAsset {
        RuntimeAsset {
            target: runtime_target(),
            url: "https://example.invalid/runtime.zip".to_string(),
            sha256: sha256_file(path, &AtomicBool::new(false)).unwrap(),
            bytes: fs::metadata(path).unwrap().len(),
            executable: Some(default_executable()),
        }
    }

    fn write_test_archive(path: &Path, executable: &str) {
        let file = File::create(path).unwrap();
        let mut archive = zip::ZipWriter::new(file);
        archive
            .start_file(executable, SimpleFileOptions::default())
            .unwrap();
        archive.write_all(b"synthetic worker").unwrap();
        archive.finish().unwrap();
    }

    #[test]
    fn debug_worker_prefers_runtime_venv_at_repo_root() {
        let root = test_dir("runtime-venv");
        let venv = if cfg!(target_os = "windows") {
            root.join(".venv-voice-runtime-windows")
        } else {
            root.join(".venv-voice-runtime-macos")
        };
        let python = if cfg!(target_os = "windows") {
            venv.join("Scripts").join("python.exe")
        } else {
            venv.join("bin").join("python")
        };
        fs::create_dir_all(python.parent().unwrap()).unwrap();
        fs::write(&python, b"").unwrap();

        assert_eq!(debug_worker_python(&root).unwrap(), python);

        let _ = fs::remove_dir_all(root);
    }

    fn test_dir(name: &str) -> PathBuf {
        let millis = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|duration| duration.as_millis())
            .unwrap_or(0);
        std::env::temp_dir().join(format!(
            "supervisor-runtime-{name}-{}-{millis}",
            std::process::id()
        ))
    }

    #[test]
    fn a_json_file_is_replaced_whole_not_written_over() {
        let dir = std::env::temp_dir().join(format!("supervisor-json-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("profile.json");
        write_json(&path, &"old").unwrap();
        // A second name for the same file sees a write in place, not a replacement.
        fs::hard_link(&path, dir.join("kept.json")).unwrap();
        write_json(&path, &"new").unwrap();
        assert_eq!(fs::read_to_string(dir.join("kept.json")).unwrap(), "\"old\"");
        assert_eq!(fs::read_to_string(&path).unwrap(), "\"new\"");
        let _ = fs::remove_dir_all(&dir);
    }
}
