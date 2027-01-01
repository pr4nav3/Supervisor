mod activity;
mod app_identity;
mod app_update;
mod attribution;
mod focus;
mod session;
mod storage;
mod text_scale;
mod voice;
mod voice_runtime;
#[cfg(target_os = "macos")]
mod macos;
mod webcam;
mod website;

use session::{
    Beat, SessionManager, SessionSettings, SessionSnapshot, SessionSummary, SettingsUpdate,
    StartSessionInput, SupervisorIdentity,
};
use storage::{DailyFocus, HistoryWeek, MonthRecap, WeekRecap, SessionReport, StoredPhraseLibrary, TrendPeriod, TrendUnit, TrendsData};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Emitter, Manager, State, WebviewUrl, WebviewWindowBuilder,
};

const MAIN_WINDOW_LABEL: &str = "main";
const OVERLAY_WINDOW_LABEL: &str = "overlay";
const OVERLAY_WIDTH: f64 = 312.0;
const OVERLAY_HEIGHT: f64 = 286.0;

/// Session time: a monotonic clock that keeps running while the computer sleeps, so a closed
/// lid shows up as a gap (lost time, an expired timer) instead of vanishing. `Instant` does
/// that on Windows but not on macOS, where it stops during sleep.
#[derive(Clone, Copy)]
struct SessionClock {
    start: Duration,
}

impl SessionClock {
    fn now() -> Self {
        Self { start: Self::read() }
    }

    fn elapsed(&self) -> Duration {
        Self::read().saturating_sub(self.start)
    }

    #[cfg(target_os = "macos")]
    fn read() -> Duration {
        // On Darwin CLOCK_MONOTONIC counts sleep (mach_continuous_time); CLOCK_UPTIME_RAW,
        // which `Instant` uses, does not.
        let mut time = libc::timespec { tv_sec: 0, tv_nsec: 0 };
        unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut time) };
        Duration::new(time.tv_sec as u64, time.tv_nsec as u32)
    }

    #[cfg(not(target_os = "macos"))]
    fn read() -> Duration {
        static ORIGIN: std::sync::OnceLock<std::time::Instant> = std::sync::OnceLock::new();
        ORIGIN.get_or_init(std::time::Instant::now).elapsed()
    }
}

struct AppState {
    sessions: Mutex<SessionManager>,
    voice_download: Arc<Mutex<voice::VoiceDownloadState>>,
    voice_recording: Mutex<voice::VoiceRecordingState>,
    voice_worker: voice::VoiceWorker,
    webcam: webcam::WebcamPreview,
    started_at: SessionClock,
    identity: SupervisorIdentity,
}

#[tauri::command]
async fn start_session(
    input: StartSessionInput,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();

    // A second Start while one runs begins nothing.
    let began = !sessions.has_current();
    sessions.start(input, now);
    let should_show_status = sessions.status_window_enabled();
    let snapshot = sessions.snapshot(now);
    drop(sessions);
    state.voice_worker.release();
    sync_session_webcam(&app);
    // Even with the timer off: its page is what shows a distraction's card.
    if let Err(error) = status_window(&app) {
        eprintln!("Could not open the timer window: {error}");
    }
    // The timer window doesn't poll while idle; this is how it hears a session began. It shows
    // itself once its page has drawn the session (`set_status_window_size`).
    let _ = app.emit(SESSION_START_EVENT, began);

    if should_show_status {
        show_main_window(&app);
    }
    Ok(snapshot)
}

#[tauri::command]
fn get_session_snapshot(state: State<'_, AppState>) -> SessionSnapshot {
    let sessions = sessions(&state);
    let now = state.started_at.elapsed();
    sessions.snapshot(now)
}

#[tauri::command]
async fn pause_session(app: AppHandle, state: State<'_, AppState>) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    let snapshot = sessions.pause(now);
    drop(sessions);
    sync_session_webcam(&app);
    Ok(snapshot)
}

#[tauri::command]
async fn resume_session(app: AppHandle, state: State<'_, AppState>) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    let snapshot = sessions.resume(now);
    drop(sessions);
    sync_session_webcam(&app);
    Ok(snapshot)
}

#[tauri::command]
async fn snooze_session(state: State<'_, AppState>) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    Ok(sessions.snooze(now, 5 * 60))
}

#[tauri::command(async)]
fn stop_session(app: AppHandle, state: State<'_, AppState>) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    let ended = sessions.has_current();
    let snapshot = sessions.stop(now);
    drop(sessions);

    if ended {
        session_ended(&app);
    } else {
        hide_status_window(&app);
    }
    sync_session_webcam(&app);
    Ok(snapshot)
}

/// The practice's reminder was answered: the practice is over, and Supervisor comes to the
/// front so the person sees Getting started finish.
#[tauri::command(async)]
fn finish_practice(app: AppHandle, state: State<'_, AppState>) -> Result<SessionSnapshot, String> {
    let snapshot = stop_session(app.clone(), state)?;
    show_main_window(&app);
    Ok(snapshot)
}

#[tauri::command]
async fn flag_current_distracting(rule: focus::AppRule, app: AppHandle, state: State<'_, AppState>) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    let snapshot = sessions.flag_current(rule, now);
    // The timer window changed the rules, saved or not; the main window's Rules list reloads on this.
    let _ = app.emit(RULES_CHANGED_EVENT, ());
    snapshot
}

#[tauri::command]
async fn allow_current_for_session(rule: Option<focus::AppRule>, state: State<'_, AppState>) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    Ok(sessions.allow_current_for_session(rule, now))
}

#[tauri::command]
fn get_history(state: State<'_, AppState>) -> Vec<SessionSummary> {
    sessions(&state).history()
}

#[tauri::command]
async fn get_session_report(id: u64, state: State<'_, AppState>) -> Result<SessionReport, String> {
    sessions(&state).session_report(id)
}

#[tauri::command]
async fn get_trends(state: State<'_, AppState>) -> Result<TrendsData, String> {
    sessions(&state).storage()?.get_trends()
}

#[tauri::command]
async fn get_trend_periods(unit: TrendUnit, state: State<'_, AppState>) -> Result<Vec<TrendPeriod>, String> {
    sessions(&state).storage()?.get_trend_periods(unit)
}

#[tauri::command]
async fn get_focus_days(start: String, end: String, state: State<'_, AppState>) -> Result<Vec<DailyFocus>, String> {
    sessions(&state).storage()?.get_focus_days(&start, &end)
}

#[tauri::command]
async fn get_history_week(week_start: String, state: State<'_, AppState>) -> Result<HistoryWeek, String> {
    sessions(&state).storage()?.get_history_week(&week_start)
}

#[tauri::command]
async fn search_sessions(query: String, state: State<'_, AppState>) -> Result<Vec<SessionSummary>, String> {
    sessions(&state).storage()?.search_sessions(&query)
}

#[tauri::command]
async fn get_week_recap(start: String, state: State<'_, AppState>) -> Result<WeekRecap, String> {
    sessions(&state).storage()?.get_week_recap(&start)
}

/// The calendar month containing `start`, for the share card.
#[tauri::command]
async fn get_month_recap(start: String, state: State<'_, AppState>) -> Result<MonthRecap, String> {
    sessions(&state).storage()?.get_month_recap(&start)
}

#[tauri::command]
async fn delete_session(id: u64, state: State<'_, AppState>) -> Result<(), String> {
    sessions(&state).delete_session(id)
}

#[tauri::command]
async fn get_history_size(state: State<'_, AppState>) -> Result<u64, String> {
    sessions(&state).storage()?.history_bytes()
}

#[tauri::command]
async fn delete_all_history(state: State<'_, AppState>) -> Result<(), String> {
    // The sessions lock is released at the end of this statement (not so in an `if let`):
    // compacting a large file must not keep every window waiting.
    let path = sessions(&state).delete_all_history()?;
    if let Some(path) = path {
        storage::finish_deleting_history(&path);
    }
    Ok(())
}

#[tauri::command]
async fn dismiss_storage_notice(state: State<'_, AppState>) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    Ok(sessions.dismiss_storage_notice(now))
}

#[derive(serde::Serialize)]
struct CaptureAccess {
    platform: &'static str,
    permissions: activity::CapturePermissions,
    /// macOS granted Accessibility to an earlier build and no longer honors it: System
    /// Settings still lists Supervisor as allowed, but every read fails. Happens when a build
    /// is signed differently from the one that was allowed. Only removing Supervisor from the
    /// list and adding it again fixes it, so the user has to be told exactly that.
    accessibility_lost: bool,
}

/// What the OS lets Supervisor see, for the Getting started card. On macOS the first call
/// shows the system's Accessibility prompt.
#[tauri::command]
fn get_capture_access(app: AppHandle) -> CaptureAccess {
    let permissions = activity::capture_permissions();
    let accessibility_lost = accessibility_lost(&app, &permissions);
    CaptureAccess {
        platform: std::env::consts::OS,
        permissions,
        accessibility_lost,
    }
}

/// A marker file remembers that Accessibility was granted once; granted no longer means the
/// grant went stale (see `CaptureAccess::accessibility_lost`).
fn accessibility_lost(app: &AppHandle, permissions: &activity::CapturePermissions) -> bool {
    let Ok(dir) = app.path().app_data_dir() else {
        return false;
    };
    let marker = dir.join("accessibility-granted");
    match permissions.accessibility {
        activity::PermissionState::Granted => {
            if !marker.exists() {
                let _ = std::fs::create_dir_all(&dir);
                let _ = std::fs::write(&marker, b"");
            }
            false
        }
        activity::PermissionState::Missing => marker.exists(),
        activity::PermissionState::NotRequired => false,
    }
}

#[tauri::command]
fn open_accessibility_settings() -> Result<(), String> {
    if !cfg!(target_os = "macos") {
        return Ok(());
    }
    // `open` returns at once; waiting for it leaves no zombie process per click.
    std::process::Command::new("open")
        .arg("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")
        .status()
        .map(drop)
        .map_err(|error| error.to_string())
}

/// Where Report a problem goes: the form, prefilled by the page with the app's details.
const PROBLEM_FORM: &str = "https://docs.google.com/forms/d/e/1FAIpQLSdFLtxXlAqQrppIOcciOPrVoa8T7u0MYt-1i2qRd9feXOybVA/viewform";

/// Opens the problem form in the default browser. Only that address: the page builds the
/// query, and nothing else may be handed to the shell.
#[tauri::command]
fn open_problem_form(url: String) -> Result<(), String> {
    if !url.starts_with(PROBLEM_FORM) || url.contains(|c: char| c.is_whitespace() || c == '"') {
        return Err("That is not the problem form.".to_string());
    }
    // Straight to the shell: `cmd /C start` would cut the address at its first `&`.
    #[cfg(target_os = "windows")]
    {
        use windows::core::{w, HSTRING};
        use windows::Win32::UI::Shell::ShellExecuteW;
        use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
        let result = unsafe { ShellExecuteW(None, w!("open"), &HSTRING::from(url), None, None, SW_SHOWNORMAL) };
        // Above 32 is success.
        if result.0 as isize > 32 { Ok(()) } else { Err("Could not open the browser.".to_string()) }
    }
    #[cfg(not(target_os = "windows"))]
    std::process::Command::new(if cfg!(target_os = "macos") { "open" } else { "xdg-open" })
        .arg(&url)
        .status()
        .map(drop)
        .map_err(|error| error.to_string())
}

#[tauri::command]
fn app_version(app: AppHandle) -> String {
    app.package_info().version.to_string()
}

/// Report a problem's system line. The webview's user agent is frozen (every Mac says Intel
/// 10.15.7), so the OS reports its own version. Async, so the child process runs off the UI
/// thread.
#[tauri::command]
async fn system_line() -> String {
    #[cfg(target_os = "macos")]
    let version = std::process::Command::new("sw_vers").arg("-productVersion").output().ok();
    #[cfg(target_os = "windows")]
    let version = {
        use std::os::windows::process::CommandExt;
        // "Microsoft Windows [Version 10.0.26100.2314]"; no console window flashes up.
        std::process::Command::new("cmd").args(["/C", "ver"]).creation_flags(0x0800_0000).output().ok()
    };
    #[cfg(not(any(target_os = "macos", target_os = "windows")))]
    let version: Option<std::process::Output> = None;
    let version = version.map(|out| String::from_utf8_lossy(&out.stdout).into_owned()).unwrap_or_default();
    // Windows tells an x64 program on an ARM64 machine (emulated) what the machine really is.
    let machine = if cfg!(windows) {
        std::env::var("PROCESSOR_ARCHITEW6432").or_else(|_| std::env::var("PROCESSOR_ARCHITECTURE")).unwrap_or_default()
    } else {
        String::new()
    };
    system_line_from(std::env::consts::OS, &version, &arch_line(std::env::consts::ARCH, &machine))
}

fn system_line_from(os: &str, version: &str, arch: &str) -> String {
    // The last word works in any language: "[Version 10.0...]", "[version 10.0...]", "15.1".
    let version = version.trim().trim_end_matches(']').split_whitespace().last().unwrap_or("");
    [os, version, arch].into_iter().filter(|part| !part.is_empty()).collect::<Vec<_>>().join(" ")
}

/// The build's architecture, or the machine's when Windows says it differs (an x64 build under
/// emulation). Windows names them AMD64, ARM64, x86; Rust x86_64, aarch64, x86.
fn arch_line(build: &str, machine: &str) -> String {
    let machine = machine.to_ascii_lowercase();
    let (build_as_windows, short) = match build {
        "x86_64" => ("amd64", "x64"),
        "aarch64" => ("arm64", "arm64"),
        other => (other, other),
    };
    if machine.is_empty() || machine == build_as_windows {
        return build.to_string();
    }
    format!("{machine} (running the {short} build)")
}

#[tauri::command]
fn get_rules(state: State<'_, AppState>) -> Vec<focus::AppRule> {
    sessions(&state).rules()
}

/// Turns what the user typed into a website or app rule, or says why it can't be one.
#[tauri::command]
async fn resolve_rule_input(text: String, state: State<'_, AppState>) -> Result<focus::AppRule, String> {
    let names = sessions(&state).storage().and_then(|storage| storage.app_names()).unwrap_or_default();
    let rule = focus::AppRule::from_input_with_apps(&text, &names)?;
    if rule.names_a_browser() {
        let name = names.get(&rule.value).cloned().unwrap_or_else(|| text.trim().to_string());
        return Err(format!(
            "{name} is a browser, so it can't be a distraction by itself. Add the website instead, like youtube.com."
        ));
    }
    Ok(rule)
}

/// The App box: what was typed, as an app, even when it is also a site's name.
#[tauri::command]
async fn resolve_app_input(text: String, state: State<'_, AppState>) -> Result<focus::AppRule, String> {
    let names = sessions(&state).storage().and_then(|storage| storage.app_names()).unwrap_or_default();
    let rule = focus::AppRule::app_from_input_with_apps(&text, &names)?;
    if rule.names_a_browser() {
        let name = names.get(&rule.value).cloned().unwrap_or_else(|| text.trim().to_string());
        return Err(format!("{name} is a browser, so block websites instead, like youtube.com."));
    }
    Ok(rule)
}

#[tauri::command]
async fn get_rule_names(state: State<'_, AppState>) -> Result<HashMap<String, String>, String> {
    sessions(&state).storage()?.rule_names()
}

#[tauri::command]
async fn set_rule_names(names: HashMap<String, String>, state: State<'_, AppState>) -> Result<HashMap<String, String>, String> {
    sessions(&state).storage()?.set_rule_names(names)
}

#[tauri::command]
async fn get_site_names(state: State<'_, AppState>) -> Result<HashMap<String, String>, String> {
    Ok(sessions(&state).site_names())
}

#[tauri::command]
async fn set_site_name(
    key: String,
    name: String,
    state: State<'_, AppState>,
) -> Result<HashMap<String, String>, String> {
    sessions(&state).set_site_name(&key, &name)
}

#[tauri::command]
async fn get_app_names(state: State<'_, AppState>) -> Result<HashMap<String, String>, String> {
    sessions(&state).storage()?.app_names()
}

#[tauri::command]
async fn review_candidates(id: u64, state: State<'_, AppState>) -> Result<Vec<storage::RecapApp>, String> {
    sessions(&state).review_candidates(id)
}

#[tauri::command]
async fn review_session(
    id: u64,
    distractions: Vec<focus::AppRule>,
    work: Vec<String>,
    state: State<'_, AppState>,
) -> Result<Vec<focus::AppRule>, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    sessions.review_session(id, distractions, work, now)
}

#[tauri::command]
async fn set_session_exception(rule: focus::AppRule, allowed: bool, state: State<'_, AppState>) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    Ok(sessions.set_session_exception(rule, allowed, now))
}

#[tauri::command]
async fn reclassify_session_app(
    id: u64,
    kind: String,
    key: String,
    distraction: bool,
    state: State<'_, AppState>,
) -> Result<SessionReport, String> {
    sessions(&state).reclassify_session_app(id, kind, key, distraction)
}

#[tauri::command]
async fn set_app_name(
    key: String,
    name: String,
    state: State<'_, AppState>,
) -> Result<HashMap<String, String>, String> {
    sessions(&state).set_app_name(&key, &name)
}

#[tauri::command]
async fn update_rules(
    rules: Vec<focus::AppRule>,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<Vec<focus::AppRule>, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    let saved = sessions.update_rules(rules, now);
    // Also when they could not be saved: they are in use all the same.
    let _ = app.emit(RULES_CHANGED_EVENT, ());
    saved
}

#[tauri::command]
async fn get_phrase_library(state: State<'_, AppState>) -> Result<StoredPhraseLibrary, String> {
    sessions(&state).storage()?.load_phrase_library()
}

#[tauri::command]
async fn update_phrase_library(
    library: StoredPhraseLibrary,
    state: State<'_, AppState>,
) -> Result<StoredPhraseLibrary, String> {
    sessions(&state).storage()?.save_phrase_library(library)
}

#[tauri::command]
async fn update_settings(
    update: SettingsUpdate,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<SessionSettings, String> {
    let mut sessions = sessions(&state);
    let before = sessions.settings();
    let settings = sessions.update_settings(update)?;
    drop(sessions);
    // A new camera or device reaches a running session's worker by restarting it: the next
    // tick's sync starts one with the new settings. The Settings preview is the page's own.
    let webcam = &state.webcam;
    if settings.webcam_gpu != before.webcam_gpu || settings.webcam_camera != before.webcam_camera {
        if settings.webcam_gpu && !before.webcam_gpu {
            webcam.forget_gpu_failure();
        }
        if webcam.is_running() && !webcam.is_preview() {
            webcam::stop_preview(webcam);
            sync_session_webcam(&app);
        }
    }
    Ok(settings)
}

#[tauri::command(async)]
fn set_status_window_enabled(
    enabled: bool,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    let snapshot = sessions.set_status_window_enabled(enabled, now);
    drop(sessions);
    if enabled {
        // The timer window reads the setting now and shows itself once drawn.
        let _ = app.emit(SESSION_START_EVENT, false);
    } else {
        hide_status_window(&app);
    }
    Ok(snapshot)
}

#[tauri::command(async)]
fn set_status_window_on_top(
    enabled: bool,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<SessionSnapshot, String> {
    let mut sessions = sessions(&state);
    let now = state.started_at.elapsed();
    let snapshot = sessions.set_status_window_on_top(enabled, now);
    drop(sessions);
    if let Some(window) = app.get_webview_window(OVERLAY_WINDOW_LABEL) {
        if let Err(error) = window.set_always_on_top(enabled) {
            eprintln!("Could not pin the timer window: {error}");
        }
    }
    Ok(snapshot)
}

#[tauri::command]
async fn get_voice_backend_status(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<voice::VoiceBackendStatus, String> {
    voice::get_status(&app, &state.voice_worker)
}

/// Async so it runs off the main thread: the check hashes a gigabyte of model files.
#[tauri::command]
async fn start_voice_model_download(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<voice::VoiceDownloadSnapshot, String> {
    // A check can install a new runtime; a worker still running the old one would load half
    // its files from the new version (a running program's folder can be swapped on a Mac).
    if state.voice_worker.is_busy() {
        return Err("A line is generating. Wait for it or cancel it first.".to_string());
    }
    state.voice_worker.release();
    voice::start_model_download(app, Arc::clone(&state.voice_download))
}

#[tauri::command]
async fn get_voice_model_download(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<voice::VoiceDownloadSnapshot, String> {
    voice::model_download_snapshot(&app, &state.voice_download)
}

#[tauri::command]
async fn cancel_voice_model_download(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<voice::VoiceDownloadSnapshot, String> {
    voice::cancel_model_download(&app, &state.voice_download)
}

#[tauri::command]
async fn delete_voice_cloning_model(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<voice::VoiceModelStatus, String> {
    // The worker holds the model and runtime files open; deleting under it fails on Windows.
    if state.voice_worker.is_busy() {
        return Err("A line is generating. Wait for it or cancel it first.".to_string());
    }
    if voice::download_active(&state.voice_download) {
        return Err("A download is running. Cancel it first.".to_string());
    }
    state.voice_worker.release();
    voice::delete_model(&app)
}

#[tauri::command]
async fn save_voice_reference_from_path(
    app: AppHandle,
    input: voice::SaveVoiceReferenceFromPathInput,
) -> Result<voice::VoiceProfileSummary, String> {
    voice::save_reference_from_path(&app, input)
}

#[tauri::command]
async fn start_voice_recording(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<voice::VoiceRecordingSnapshot, String> {
    voice::start_recording(&app, &state.voice_recording)
}

#[tauri::command]
async fn stop_voice_recording(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<voice::VoiceRecordingSnapshot, String> {
    voice::stop_recording(&app, &state.voice_recording)
}

#[tauri::command]
async fn clear_voice_recording(
    state: State<'_, AppState>,
) -> Result<voice::VoiceRecordingSnapshot, String> {
    voice::clear_recording(&state.voice_recording)
}

#[tauri::command]
async fn generate_voice_clips(
    app: AppHandle,
    state: State<'_, AppState>,
    input: voice::GenerateVoiceClipsInput,
) -> Result<voice::VoiceProfileSummary, String> {
    // A download or update renames the engine folder the generation would run from.
    if voice::download_active(&state.voice_download) {
        return Err("The voice engine is downloading. Wait for it to finish.".to_string());
    }
    let worker = state.voice_worker.clone();
    tauri::async_runtime::spawn_blocking(move || voice::generate_clips(app, &worker, input))
        .await
        .map_err(|error| crate::plain("Generating stopped unexpectedly. Try again.", error))?
}

#[tauri::command]
fn release_voice_worker(state: State<'_, AppState>) {
    state.voice_worker.release();
}

#[tauri::command]
fn cancel_voice_generation(state: State<'_, AppState>) {
    state.voice_worker.cancel();
}

#[tauri::command]
async fn delete_voice_profile(
    app: AppHandle,
    profile_id: String,
    state: State<'_, AppState>,
) -> Result<Vec<voice::VoiceProfileSummary>, String> {
    // A line finishing after the delete would put the voice's folder back, as a ghost.
    if state.voice_worker.is_busy() {
        return Err("Wait for the line being generated to finish, then delete the voice.".to_string());
    }
    voice::delete_profile(&app, &state.voice_worker, profile_id)
}

#[tauri::command]
async fn set_voice_tone(
    app: AppHandle,
    profile_id: String,
    tone: String,
) -> Result<voice::VoiceProfileSummary, String> {
    voice::set_profile_tone(&app, profile_id, tone)
}

#[tauri::command]
async fn rename_voice_profile(
    app: AppHandle,
    profile_id: String,
    display_name: String,
) -> Result<voice::VoiceProfileSummary, String> {
    voice::rename_profile(&app, profile_id, display_name)
}

#[tauri::command]
async fn delete_voice_profile_clips(
    app: AppHandle,
    profile_id: String,
) -> Result<voice::VoiceProfileSummary, String> {
    voice::delete_profile_clips(&app, profile_id)
}

#[tauri::command]
async fn delete_voice_clip(
    app: AppHandle,
    input: voice::DeleteVoiceClipInput,
) -> Result<voice::VoiceProfileSummary, String> {
    voice::delete_clip(&app, input)
}

#[tauri::command]
async fn delete_lines_audio(app: AppHandle, line_ids: Vec<String>) -> Result<Vec<voice::VoiceProfileSummary>, String> {
    voice::delete_lines_audio(&app, &line_ids)
}

// Runs off the main thread: on macOS it can wait for the camera permission prompt.
#[tauri::command(async)]
fn start_webcam_preview(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    let settings = sessions(&state).settings();
    let gpu = settings.webcam_gpu && !state.webcam.gpu_failed();
    webcam::start_worker(app, &state.webcam, gpu, settings.webcam_camera, true)
}

/// Enumeration can take a moment on a slow driver, so it runs off the main thread.
#[tauri::command(async)]
fn list_cameras() -> Vec<String> {
    webcam::camera_names()
}

/// A session that still wants the camera gets a worker without pictures back. Off the main
/// thread: stopping waits for the worker to exit.
#[tauri::command(async)]
fn stop_webcam_preview(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    webcam::stop_preview(&state.webcam);
    sync_session_webcam(&app);
    Ok(())
}

/// Called for every reading, preview or not. Frames themselves never leave the webcam module
/// except as the preview JPEG, which only the Settings page asks for and nothing stores.
fn on_webcam_frame(app: &AppHandle, frame: &webcam::WebcamFrame) {
    // A preview picture between detections repeats the last labels; only a detection is news.
    if frame.error.is_none() && frame.detected {
        let state = app.state::<AppState>();
        let mut sessions = sessions(&state);
        let now = state.started_at.elapsed();
        sessions.record_webcam(frame.phone_in_frame, frame.present, now);
    }
}

/// Runs the webcam exactly while a session records with it turned on. The preview worker is
/// the Settings page's to stop. Starting happens off this thread (it can wait on a permission
/// prompt), and waits a while after a failure instead of retrying every second.
fn sync_session_webcam(app: &AppHandle) {
    let state = app.state::<AppState>();
    let (wants, settings) = {
        let sessions = sessions(&state);
        (sessions.wants_webcam(), sessions.settings())
    };
    let webcam = &state.webcam;
    // GPU mode that failed once this run would fail again every 30 s; CPU always works.
    let gpu = settings.webcam_gpu && !webcam.gpu_failed();
    if wants && webcam.is_stalled() {
        // Frozen, not crashed: kill it so the next tick starts a fresh one.
        eprintln!("webcam: worker sent nothing for a while; restarting it");
        webcam::stop_preview(webcam);
        return;
    }
    if wants {
        if !webcam.is_running() && !webcam.is_starting() && !webcam.recently_failed() {
            let app = app.clone();
            std::thread::spawn(move || {
                let state = app.state::<AppState>();
                if let Err(error) = webcam::start_worker(app.clone(), &state.webcam, gpu, settings.webcam_camera, false) {
                    eprintln!("webcam: {error}");
                    webcam::report_error(&app, error);
                }
            });
        }
    } else if webcam.is_running() && !webcam.is_preview() {
        webcam::stop_preview(webcam);
    }
}

fn sessions(state: &AppState) -> std::sync::MutexGuard<'_, SessionManager> {
    // A panic under the lock must not take the whole app down with it.
    state.sessions.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

/// An error for the screen: `message` is the sentence the person reads; `detail` (an OS or
/// parser error, a path) goes to log.txt, which Report a problem attaches.
pub(crate) fn plain(message: &str, detail: impl std::fmt::Display) -> String {
    eprintln!("{message} ({detail})");
    message.to_string()
}

/// One turn of a background loop. A panic inside is logged and swallowed, so the thread goes on
/// to its next turn instead of dying with the UI still showing a session nothing tracks.
pub(crate) fn guarded(name: &str, body: impl FnOnce()) {
    if let Err(payload) = std::panic::catch_unwind(std::panic::AssertUnwindSafe(body)) {
        let message = payload
            .downcast_ref::<&str>()
            .copied()
            .or_else(|| payload.downcast_ref::<String>().map(String::as_str))
            .unwrap_or("unknown panic");
        eprintln!("supervisor: {name} panicked: {message}");
    }
}

/// A development build keeps its own history. It shares the installed app's data folder, and a newer
/// history file is one the installed version can no longer save to.
const HISTORY_FILE: &str = if cfg!(debug_assertions) { "sessions-dev.db" } else { "sessions.db" };

fn database_path(app: &tauri::App) -> Result<PathBuf, String> {
    app.path()
        .app_data_dir()
        .map_err(|error| error.to_string())
        .map(|dir| dir.join(HISTORY_FILE))
}

/// A release build has no console, so every `eprintln!` (and the webcam worker's stderr, which
/// it inherits; the voice worker's is piped and logged by hand) would be lost. Points stderr at `path` instead. A thread checks the file once a
/// minute and empties it when it passes 1 MB, so a line repeated every few seconds for weeks
/// cannot fill the disk. A development build keeps its console.
fn log_stderr_to_file(path: &std::path::Path) {
    if cfg!(debug_assertions) {
        return;
    }
    // On a first run nothing has made the data folder yet.
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let Ok(file) = std::fs::OpenOptions::new().create(true).append(true).open(path) else { return };
    let capped = path.to_path_buf();
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(60));
        if std::fs::metadata(&capped).is_ok_and(|meta| meta.len() > 1 << 20) {
            // The appending stderr handle writes at the end, wherever that now is.
            let _ = std::fs::OpenOptions::new().write(true).truncate(true).open(&capped);
        }
    });
    #[cfg(windows)]
    {
        use std::os::windows::io::IntoRawHandle;
        use windows::Win32::Foundation::HANDLE;
        use windows::Win32::System::Console::{SetStdHandle, STD_ERROR_HANDLE};
        // The handle lives as long as the process; std reads STD_ERROR_HANDLE on every write.
        let _ = unsafe { SetStdHandle(STD_ERROR_HANDLE, HANDLE(file.into_raw_handle())) };
    }
    #[cfg(target_os = "macos")]
    {
        use std::os::fd::AsRawFd;
        unsafe { libc::dup2(file.as_raw_fd(), 2) };
    }
}

pub fn run() {
    #[cfg(all(debug_assertions, target_os = "macos"))]
    if let Ok(path) = std::env::var("SUPERVISOR_PROBE") {
        activity::probe_to_file(&path);
        std::process::exit(0);
    }
    // Before Tauri starts any thread; see `capture_local_offset`.
    storage::capture_local_offset();
    tauri::Builder::default()
        // Must be the first plugin: a second launch focuses this window and exits before
        // it can open the database.
        .plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            // `supervisor --quit` from the install script: the exit handler stops and saves
            // the running session, where a killed process would have lost its last seconds.
            if args.iter().any(|arg| arg == "--quit") {
                app.exit(0);
                return;
            }
            show_main_window(app);
        }))
        .plugin(tauri_plugin_updater::Builder::new().build())
        .setup(|app| {
            if let Ok(dir) = app.path().app_data_dir() {
                log_stderr_to_file(&dir.join("log.txt"));
            }
            voice::adopt_roaming_voice_folder(app.handle());
            let sessions = SessionManager::open(database_path(app));
            if sessions.storage().is_ok_and(|storage| storage.first_start_after_update(&app.package_info().version.to_string())) {
                RAISE_FIRST_SHOW.store(true, std::sync::atomic::Ordering::SeqCst);
            }
            app.manage(AppState {
                sessions: Mutex::new(sessions),
                voice_download: Arc::new(Mutex::new(voice::VoiceDownloadState::default())),
                voice_recording: Mutex::new(voice::VoiceRecordingState::default()),
                voice_worker: voice::VoiceWorker::new(),
                webcam: webcam::WebcamPreview::default(),
                started_at: SessionClock::now(),
                identity: supervisor_identity(),
            });

            if let Ok(path) = database_path(app) {
                std::thread::spawn(move || {
                    // After the launch's own reads, which would wait on the disk with it.
                    std::thread::sleep(Duration::from_secs(30));
                    storage::look_for_damage(&path);
                });
            }

            // A focus tracker works while it is out of sight. Without this, App Nap slows the
            // 1 s ticker and the hidden page that plays nudges once Supervisor is covered.
            #[cfg(target_os = "macos")]
            {
                use objc2_foundation::{NSActivityOptions, NSProcessInfo, NSString};
                let activity = NSProcessInfo::processInfo().beginActivityWithOptions_reason(
                    NSActivityOptions::UserInitiatedAllowingIdleSystemSleep,
                    &NSString::from_str("Tracking a focus session"),
                );
                // Held for the life of the app.
                std::mem::forget(activity);
            }
            if let Some(main) = app.get_webview_window(MAIN_WINDOW_LABEL) {
                size_page_exactly(&main);
                show_animation(&main, false);
                #[cfg(windows)]
                no_empty_menu(&main);
                // A hidden webview draws nothing, so shown at its first paint it could stay black
                // for half a second. Shown cloaked, it draws out of sight until the first show,
                // and has no taskbar button until then either.
                #[cfg(windows)]
                {
                    cloak(&main, true);
                    let _ = main.show();
                    let _ = main.set_skip_taskbar(true);
                }
            }
            // Grows both when Windows' Text size is above 100%.
            let main = &app.config().app.windows[0];
            let smallest = (main.min_width.unwrap_or(main.width), main.min_height.unwrap_or(main.height));
            text_scale::watch(app.handle(), (main.width, main.height), smallest);
            // The Mac install script (an update) sends TERM and waits ten seconds. Nothing
            // in Tauri or tao handles the signal, so the default would kill the process and
            // lose the running session's last seconds; the ticker turns it into a quit.
            #[cfg(unix)]
            unsafe {
                libc::signal(libc::SIGTERM, terminate_requested as *const () as libc::sighandler_t);
            }
            setup_tray(app)?;
            #[cfg(target_os = "macos")]
            take_over_quit_menu(app)?;
            #[cfg(target_os = "macos")]
            {
                let handle = app.handle().clone();
                macos::on_quit_event(move || quit(&handle));
            }
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                std::thread::sleep(MAIN_WINDOW_SHOW_FALLBACK);
                if !MAIN_WINDOW_SHOWN.load(std::sync::atomic::Ordering::SeqCst) {
                    eprintln!("supervisor: the page did not draw in time; showing the window anyway");
                    show_main_window(&handle);
                }
            });
            start_session_ticker(app.handle().clone());
            start_voice_worker_ticker(app.handle().clone());
            start_voice_update_check(app.handle().clone());
            app_update::start_check(app.handle().clone());
            #[cfg(debug_assertions)]
            start_automation(app.handle().clone());
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            start_session,
            get_session_snapshot,
            window_painted,
            quit_app,
            pause_session,
            resume_session,
            snooze_session,
            stop_session,
            finish_practice,
            flag_current_distracting,
            allow_current_for_session,
            get_history,
            get_history_week,
            get_week_recap,
            get_month_recap,
            search_sessions,
            get_session_report,
            get_trends,
            get_trend_periods,
            get_focus_days,
            delete_session,
            delete_all_history,
            get_history_size,
            dismiss_storage_notice,
            get_capture_access,
            open_accessibility_settings,
            open_problem_form,
            app_version,
            app_update::check_app_update,
            app_update::install_app_update,
            system_line,
            get_rules,
            resolve_rule_input,
            resolve_app_input,
            get_rule_names,
            set_rule_names,
            get_site_names,
            set_site_name,
            get_app_names,
            set_app_name,
            review_candidates,
            review_session,
            reclassify_session_app,
            set_session_exception,
            update_rules,
            get_phrase_library,
            update_phrase_library,
            update_settings,
            set_status_window_size,
            reveal_status_window,
            cloak_status_window,
            set_status_window_enabled,
            set_status_window_on_top,
            get_voice_backend_status,
            start_voice_model_download,
            get_voice_model_download,
            cancel_voice_model_download,
            delete_voice_cloning_model,
            save_voice_reference_from_path,
            start_voice_recording,
            stop_voice_recording,
            clear_voice_recording,
            generate_voice_clips,
            release_voice_worker,
            cancel_voice_generation,
            delete_voice_profile,
            delete_voice_profile_clips,
            set_voice_tone,
            rename_voice_profile,
            delete_voice_clip,
            delete_lines_audio,
            start_webcam_preview,
            stop_webcam_preview,
            list_cameras,
            automation_result,
            automation_tray,
            automation_input,
            automation_snapshot
        ])
        .build(tauri::generate_context!())
        .expect("failed to run Supervisor")
        .run(|app, event| match event {
            // No window closes by itself; see `close_action`.
            tauri::RunEvent::WindowEvent {
                label,
                event: tauri::WindowEvent::CloseRequested { api, .. },
                ..
            } => {
                api.prevent_close();
                close_window(app, &label);
            }
            // A Dock click (or a second launch, which macOS turns into this) shows the window.
            #[cfg(target_os = "macos")]
            tauri::RunEvent::Reopen { .. } => show_main_window(app),
            // Managed state is never dropped (the ticker threads hold AppHandles), so stop the
            // voice worker here; outside Windows nothing else kills it when the app exits.
            tauri::RunEvent::Exit => {
                let state = app.state::<AppState>();
                // Quitting mid-session ends it as stopped, saving its last seconds, rather than
                // leaving it open for the next launch to mark abandoned.
                let mut sessions = sessions(&state);
                let now = state.started_at.elapsed();
                sessions.stop(now);
                // Folds the -wal into sessions.db, so a backup of that file alone is current.
                let _ = sessions.checkpoint();
                drop(sessions);
                // Cancel first: a release alone waits for a running clip to finish.
                state.voice_worker.cancel();
                state.voice_worker.release();
                webcam::stop_preview(&state.webcam);
                voice::drop_unsaved_recording(&state.voice_recording);
            }
            _ => {}
        });
}

/// The session timer's window, built once the main window is up rather than before it, so
/// launch does not wait on it; a session starting builds it if that has not happened yet.
/// Never from a sync command: building a webview there deadlocks on Windows.
fn status_window(app: &AppHandle) -> tauri::Result<tauri::WebviewWindow> {
    // Launch and a session's start can both get here at once; one builds, the other waits.
    static BUILDING: Mutex<()> = Mutex::new(());
    let _building = BUILDING.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some(window) = app.get_webview_window(OVERLAY_WINDOW_LABEL) {
        return Ok(window);
    }
    let overlay_size = text_scale::scaled(OVERLAY_WIDTH, OVERLAY_HEIGHT);
    let builder = WebviewWindowBuilder::new(
        app,
        OVERLAY_WINDOW_LABEL,
        WebviewUrl::App("index.html?view=overlay".into()),
    )
    .title("Session timer")
    .inner_size(overlay_size.width, overlay_size.height)
    .resizable(false)
    .maximizable(false)
    // Minimized or closed from its own title bar it would never show a card again; the session
    // timer is turned off in Settings.
    .minimizable(false)
    .closable(false)
    .decorations(true)
    .always_on_top(true)
    // No taskbar button (a no-op on macOS, which has no such thing for a window).
    .skip_taskbar(true)
    .accept_first_mouse(true)
    .focused(false)
    .visible(false)
    // A distraction in a full-screen app or on another desktop must show its card there.
    .visible_on_all_workspaces(true)
    // This page is what brings a card up, and it is hidden whenever the session timer is off.
    // macOS 14 suspends a hidden webview after about five minutes; a suspended page hears no
    // event and shows no card.
    .background_throttling(tauri::utils::config::BackgroundThrottlingPolicy::Disabled);
    // Never the active window (WS_EX_NOACTIVATE), so showing it for a card leaves the keyboard
    // in the browser; its buttons still take clicks. tao keeps this through its own style
    // rewrites, which a style set by hand would not survive.
    #[cfg(windows)]
    let builder = builder.focusable(false);
    #[cfg(target_os = "macos")]
    macos::make_next_window_a_panel();
    let window = builder.build()?;
    // No zoom in or fade out: a card comes and goes in one frame.
    show_animation(&window, false);

    // AppKit is main-thread only, and a session starts on another thread.
    #[cfg(target_os = "macos")]
    {
        let window = window.clone();
        app.run_on_main_thread(move || {
            use objc2_app_kit::{NSWindow, NSWindowCollectionBehavior};
            if let Ok(pointer) = window.ns_window() {
                let ns_window: &NSWindow = unsafe { &*pointer.cast::<NSWindow>() };
                ns_window.setCollectionBehavior(
                    ns_window.collectionBehavior()
                        | NSWindowCollectionBehavior::CanJoinAllSpaces
                        | NSWindowCollectionBehavior::FullScreenAuxiliary
                        // The keyboard's way to the card: Supervisor, then Cmd-`.
                        | NSWindowCollectionBehavior::ParticipatesInCycle,
                );
            }
        })?;
    }

    Ok(window)
}

/// The default app menu's Quit (Cmd-Q) calls `terminate:` straight away, so nothing in the app
/// hears about it first. It is swapped for our own item, which asks the same way the tray's
/// Quit does when a session is running. The rest of the default menu (Edit, Window) stays.
#[cfg(target_os = "macos")]
fn take_over_quit_menu(app: &mut tauri::App) -> tauri::Result<()> {
    use tauri::menu::MenuItemKind;

    const MENU_QUIT_ID: &str = "menu_quit";
    let Some(menu) = app.menu() else {
        return Ok(());
    };
    let Some(MenuItemKind::Submenu(app_menu)) = menu.items()?.into_iter().next() else {
        return Ok(());
    };
    let Some(MenuItemKind::Predefined(default_quit)) = app_menu.items()?.pop() else {
        return Ok(());
    };
    let text = default_quit.text()?;
    if !text.starts_with("Quit") {
        return Ok(());
    }
    app_menu.remove(&default_quit)?;
    app_menu.append(&MenuItem::with_id(app, MENU_QUIT_ID, text, true, Some("CmdOrCtrl+Q"))?)?;
    app.on_menu_event(|app, event| {
        if event.id() == MENU_QUIT_ID {
            quit(app);
        }
    });
    Ok(())
}

fn setup_tray(app: &mut tauri::App) -> tauri::Result<()> {
    let quit_item = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&quit_item])?;

    let mut builder = TrayIconBuilder::new()
        .menu(&menu)
        .show_menu_on_left_click(false)
        // The tray hears every menu in the app, so Cmd-Q reaches this too and must not ask twice.
        .on_menu_event(|app, event| {
            if event.id() == "quit" {
                quit(app);
            }
        })
        .on_tray_icon_event(|tray, event| {
            if matches!(
                event,
                TrayIconEvent::Click {
                    button: MouseButton::Left,
                    button_state: MouseButtonState::Up,
                    ..
                }
            ) {
                show_main_window(tray.app_handle());
            }
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }

    builder.build(app)?;
    Ok(())
}

/// Debug builds only, for the automation hook: clicks the tray's Quit, its only item.
#[tauri::command]
async fn automation_tray(app: AppHandle) -> Result<(), String> {
    automation_dir()?;
    quit(&app);
    Ok(())
}

/// Debug builds only, for the automation hook: a keystroke or click as the user would make
/// it, posted by this process (which holds the Accessibility grant). Lets the Mac pass drive
/// Spotlight, Cmd-Tab and Mission Control without a person at the keyboard.
#[tauri::command]
fn automation_input(
    kind: String,
    key: Option<u16>,
    cmd: Option<bool>,
    ctrl: Option<bool>,
    alt: Option<bool>,
    x: Option<f64>,
    y: Option<f64>,
    hold_ms: Option<u64>,
) -> Result<(), String> {
    automation_dir()?;
    #[cfg(target_os = "macos")]
    {
        use objc2_core_graphics::{CGEvent, CGEventFlags, CGEventTapLocation, CGEventType, CGMouseButton};
        let hold = Duration::from_millis(hold_ms.unwrap_or(60));
        let post = |event: Option<objc2_core_foundation::CFRetained<CGEvent>>| {
            CGEvent::post(CGEventTapLocation::HIDEventTap, event.as_deref());
        };
        match kind.as_str() {
            "key" => {
                let key = key.ok_or("key needed")?;
                let mut flags = CGEventFlags::empty();
                if cmd.unwrap_or(false) { flags |= CGEventFlags(1 << 20); }
                if ctrl.unwrap_or(false) { flags |= CGEventFlags::MaskControl; }
                if alt.unwrap_or(false) { flags |= CGEventFlags::MaskAlternate; }
                let down = CGEvent::new_keyboard_event(None, key, true);
                CGEvent::set_flags(down.as_deref(), flags);
                post(down);
                std::thread::sleep(hold);
                let up = CGEvent::new_keyboard_event(None, key, false);
                CGEvent::set_flags(up.as_deref(), flags);
                post(up);
            }
            "click" => {
                let point = objc2_core_foundation::CGPoint::new(x.ok_or("x needed")?, y.ok_or("y needed")?);
                post(CGEvent::new_mouse_event(None, CGEventType::MouseMoved, point, CGMouseButton::Left));
                std::thread::sleep(Duration::from_millis(80));
                post(CGEvent::new_mouse_event(None, CGEventType::LeftMouseDown, point, CGMouseButton::Left));
                std::thread::sleep(hold);
                post(CGEvent::new_mouse_event(None, CGEventType::LeftMouseUp, point, CGMouseButton::Left));
            }
            other => return Err(format!("unknown input kind {other}")),
        }
        Ok(())
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = (kind, key, cmd, ctrl, alt, x, y, hold_ms);
        Err("only on macOS".to_string())
    }
}

/// Debug builds only, for the automation hook: the window's page rendered by its own
/// webview to a TIFF at `path` (no Screen Recording grant needed). `sips` turns it into PNG.
#[tauri::command]
fn automation_snapshot(label: String, path: String, height: Option<f64>, app: AppHandle) -> Result<(), String> {
    automation_dir()?;
    let window = app.get_webview_window(&label).ok_or("no such window")?;
    window
        .with_webview(move |webview| {
            #[cfg(target_os = "macos")]
            unsafe {
                use objc2_app_kit::NSImage;
                use objc2_foundation::{NSError, NSString};
                use objc2_web_kit::WKWebView;
                let web_view: &WKWebView = &*webview.inner().cast::<WKWebView>();
                // Only the page the user sees: the view's bounds run on under the title bar.
                let configuration = objc2_web_kit::WKSnapshotConfiguration::new(objc2::MainThreadMarker::new_unchecked());
                if let Some(height) = height {
                    let bounds = web_view.bounds();
                    configuration.setRect(objc2_core_foundation::CGRect::new(
                        objc2_core_foundation::CGPoint::new(0.0, 0.0),
                        objc2_core_foundation::CGSize::new(bounds.size.width, height),
                    ));
                }
                let handler = block2::RcBlock::new(move |image: *mut NSImage, _error: *mut NSError| {
                    if let Some(image) = image.as_ref() {
                        if let Some(tiff) = image.TIFFRepresentation() {
                            let _ = tiff.writeToFile_atomically(&NSString::from_str(&path), true);
                        }
                    }
                });
                web_view.takeSnapshotWithConfiguration_completionHandler(Some(&configuration), &handler);
            }
            #[cfg(not(target_os = "macos"))]
            {
                let _ = (webview, path, height);
            }
        })
        .map_err(|error| error.to_string())
}

/// A hidden app (Cmd-H, or another app's Hide Others) shows none of its windows: `show` and
/// `set_focus` do nothing until it is unhidden. Without activating it, so nobody loses the
/// keyboard to a card. Nothing to do on other systems.
fn unhide_app(app: &tauri::AppHandle) {
    #[cfg(target_os = "macos")]
    let _ = app.run_on_main_thread(|| {
        if let Some(mtm) = objc2::MainThreadMarker::new() {
            objc2_app_kit::NSApplication::sharedApplication(mtm).unhideWithoutActivation();
        }
    });
    #[cfg(not(target_os = "macos"))]
    let _ = app;
}

/// The main window starts hidden (tauri.conf.json; on Windows, cloaked), so launch never shows
/// an empty frame: the page shows it once its first real frame is on screen (`window_painted`),
/// or this long after launch if the page never gets that far.
const MAIN_WINDOW_SHOW_FALLBACK: Duration = Duration::from_secs(3);
/// Set the first time the main window is shown, by whichever path gets there first.
static MAIN_WINDOW_SHOWN: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
/// This start follows an update. The person has just pressed Update, but the installer starts
/// the app without the right to come to the front, so its window would open behind the others.
static RAISE_FIRST_SHOW: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// The theme's canvas colour (base.css `--sv-canvas`), so a frame shown before the page paints,
/// or the strip a resize uncovers, matches the page.
const LIGHT_CANVAS: tauri::window::Color = tauri::window::Color(0xf4, 0xea, 0xd7, 0xff);
const DARK_CANVAS: tauri::window::Color = tauri::window::Color(0x40, 0x40, 0x3c, 0xff);

/// A page drew its first real frame, or switched theme.
#[tauri::command]
fn window_painted(window: tauri::WebviewWindow, dark: bool) {
    let _ = window.set_background_color(Some(if dark { DARK_CANVAS } else { LIGHT_CANVAS }));
    if window.label() == MAIN_WINDOW_LABEL && !MAIN_WINDOW_SHOWN.swap(true, std::sync::atomic::Ordering::SeqCst) {
        let _ = window.show();
        after_first_show(window.clone());
        if RAISE_FIRST_SHOW.load(std::sync::atomic::Ordering::SeqCst) {
            raise_main_window(window.app_handle());
        }
    }
}

/// Windows zooms and fades a window in as it is shown. At launch the page is already drawn, so
/// that reads as the window changing size: the first show skips it, and later ones (from the
/// tray) keep it once that first show is over.
fn show_animation(window: &tauri::WebviewWindow, on: bool) {
    #[cfg(windows)]
    if let Ok(handle) = window.hwnd() {
        use windows::Win32::Graphics::Dwm::{DwmSetWindowAttribute, DWMWA_TRANSITIONS_FORCEDISABLED};
        let disabled = i32::from(!on);
        unsafe {
            let _ = DwmSetWindowAttribute(
                handle,
                DWMWA_TRANSITIONS_FORCEDISABLED,
                &disabled as *const i32 as *const _,
                std::mem::size_of::<i32>() as u32,
            );
        }
    }
    let _ = (window, on);
}

/// The main window was just shown for the first time: it comes out of cloak, the timer window is
/// built now, off the launch path and before any session needs it, and the show animation comes
/// back once the first show is over.
fn after_first_show(window: tauri::WebviewWindow) {
    #[cfg(windows)]
    {
        cloak(&window, false);
        let _ = window.set_skip_taskbar(false);
    }
    std::thread::spawn(move || {
        if let Err(error) = status_window(window.app_handle()) {
            eprintln!("Could not open the timer window: {error}");
        }
        std::thread::sleep(Duration::from_secs(1));
        show_animation(&window, true);
    });
}

fn show_main_window(app: &tauri::AppHandle) {
    let first = !MAIN_WINDOW_SHOWN.swap(true, std::sync::atomic::Ordering::SeqCst);
    if let Some(window) = app.get_webview_window(MAIN_WINDOW_LABEL) {
        unhide_app(app);
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
        if first {
            after_first_show(window);
        }
    }
}

fn hide_status_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window(OVERLAY_WINDOW_LABEL) {
        #[cfg(windows)]
        catch_second_click(&window);
        let _ = window.hide();
    }
}

/// The timer window is wanted: true when a session began, false when the timer was turned on.
const SESSION_START_EVENT: &str = "session-start";

/// A session ended, run out or stopped: the status window goes, and the main window plays a
/// closing line. Sent once per session, from wherever it ended.
const SESSION_END_EVENT: &str = "session-end";
const RULES_CHANGED_EVENT: &str = "rules-changed";

/// The main window comes to the front, so the closing line is heard with its card and report
/// in view, not as a voice from nowhere.
fn session_ended(app: &AppHandle) {
    hide_status_window(app);
    raise_main_window(app);
    let _ = app.emit(SESSION_END_EVENT, ());
}

/// The main window up front without taking the keyboard. Nobody asked for the window here (a
/// timer ran out), so Windows refuses `set_focus`, and tao then presses and releases a fake Alt
/// key to take the foreground anyway. That key press reaches whatever the user is doing, and
/// can leave Alt-Tab and Task View in a strange state. A topmost flip raises the window
/// without any key press; the user's own window keeps the keyboard, as Windows intends.
fn raise_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window(MAIN_WINDOW_LABEL) {
        unhide_app(app);
        let _ = window.unminimize();
        let _ = window.show();
        #[cfg(windows)]
        {
            let _ = window.set_always_on_top(true);
            let _ = window.set_always_on_top(false);
        }
        // macOS: in front without becoming the active app, as the name says; tao's set_focus
        // is activateIgnoringOtherApps, which takes the keyboard mid-sentence, or is refused
        // by macOS 14 and leaves the window behind.
        #[cfg(target_os = "macos")]
        {
            let window = window.clone();
            let _ = app.run_on_main_thread(move || {
                if let Ok(pointer) = window.ns_window() {
                    let ns_window: &objc2_app_kit::NSWindow = unsafe { &*pointer.cast::<objc2_app_kit::NSWindow>() };
                    ns_window.orderFrontRegardless();
                }
            });
        }
        #[cfg(not(any(windows, target_os = "macos")))]
        let _ = window.set_focus();
    }
}

/// Quit while a session is running asks first, in the main window ("End this session and
/// quit?"); its answer comes back as `quit_app`. With no session it quits at once.
const QUIT_REQUESTED_EVENT: &str = "quit-requested";

#[derive(Debug, PartialEq)]
enum CloseAction {
    Quit,
    AskFirst,
    Hide,
}

/// What closing a window does. The main window's X is Quit, on every OS. The session timer has
/// no close button, but Task View and Alt-Tab offer one on Windows: that only hides it, since a
/// destroyed timer window would mean no cards until a restart, and a close must not turn the
/// timer off either; the next card or session brings it back.
fn close_action(label: &str, has_session: bool) -> CloseAction {
    if label == OVERLAY_WINDOW_LABEL {
        CloseAction::Hide
    } else if has_session {
        CloseAction::AskFirst
    } else {
        CloseAction::Quit
    }
}

fn close_window(app: &AppHandle, label: &str) {
    let running = sessions(&app.state::<AppState>()).has_current();
    match close_action(label, running) {
        CloseAction::Quit => app.exit(0),
        CloseAction::AskFirst => {
            show_main_window(app);
            let _ = app.emit(QUIT_REQUESTED_EVENT, ());
        }
        CloseAction::Hide => hide_status_window(app),
    }
}

/// The tray's, the menu's and the Dock's Quit: the main window's close.
fn quit(app: &AppHandle) {
    close_window(app, MAIN_WINDOW_LABEL);
}

/// "End and quit": the exit handler ends the session as stopped, without a closing line.
#[tauri::command]
fn quit_app(app: AppHandle) {
    app.exit(0);
}

/// Whether the timer window was last placed as a card in the middle of the screen.
static STATUS_WINDOW_CENTRED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
/// The window size to grow to once the page has drawn, or None: the window is cloaked, and is
/// uncloaked then.
type StatusWindowStep = Option<(f64, f64)>;
/// A change waiting on the page to draw it, by request.
static STATUS_WINDOW_PENDING: Mutex<Option<(u64, StatusWindowStep)>> = Mutex::new(None);
/// If the page never says it drew, the change finishes anyway after this long.
const STATUS_WINDOW_REVEAL_FALLBACK: Duration = Duration::from_millis(400);

/// The page drew new content and measured it: the window takes that size and place in one step,
/// shown or hidden for what it holds. Whatever the page has not drawn yet stays out of view:
/// coming out, or jumping between the corner and a card in the middle (`cloak_status_window`
/// took it out of view before the page drew), the window is cloaked until the page has drawn
/// itself at the new size (shown at once, it showed a stale frame of the old content or size);
/// growing in place, the page is drawn at the new height inside the old window first (grown at
/// once, the new strip showed black until the page caught up).
/// Returns the request the page passes to `reveal_status_window` once it has drawn, or 0.
#[tauri::command]
fn set_status_window_size(width: f64, height: f64, center: bool, app: AppHandle) -> Result<u64, String> {
    use std::sync::atomic::Ordering;
    let Some(window) = app.get_webview_window(OVERLAY_WINDOW_LABEL) else {
        return Ok(0);
    };
    // The page measured itself in its own pixels; the window grows with Windows' Text size.
    // As short as the page's content: idle, the window holds one small card.
    let size = text_scale::scaled(width.clamp(200.0, 800.0), height.clamp(40.0, 960.0));
    let size = (size.width, size.height);
    let (timer_shown, pin) = {
        let state = app.state::<AppState>();
        let sessions = sessions(&state);
        (sessions.status_window_enabled() && sessions.has_current(), sessions.status_window_on_top())
    };
    let mut pending = STATUS_WINDOW_PENDING.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let previous = pending.take();
    let cloaked = matches!(previous, Some((_, None)));
    // A grow cut short leaves the page taller than its window; this request sizes both.
    if matches!(previous, Some((_, Some(_)))) {
        let _ = window.as_ref().set_size(tauri::LogicalSize::new(size.0, size.1));
    }
    // A card (centred) shows whether or not the session timer is on: with the timer off the
    // window is hidden the rest of the time, so it comes out for the card and goes back after.
    if !center && !timer_shown {
        let _ = window.hide();
        return Ok(0);
    }
    let in_view = window.is_visible().unwrap_or(false) && !cloaked;
    let moved = STATUS_WINDOW_CENTRED.swap(center, Ordering::SeqCst) != center;
    if in_view && !moved {
        #[cfg(windows)]
        {
            let page = window.inner_size().map_err(|error| error.to_string())?;
            let scale = window.scale_factor().map_err(|error| error.to_string())?;
            if size.1 * scale > f64::from(page.height) + 0.5 {
                window
                    .as_ref()
                    .set_size(tauri::LogicalSize::new(size.0, size.1))
                    .map_err(|error| error.to_string())?;
                let request = next_status_request();
                *pending = Some((request, Some(size)));
                drop(pending);
                finish_status_window_later(request, window);
                return Ok(request);
            }
        }
        place_status_window(&window, size, center)?;
        return Ok(0);
    }
    // Show desktop (Win+D) can still minimize it, and on a Mac Hide (Cmd-H) or another app's
    // Hide Others can hide it; a card must come back from all of those.
    unhide_app(&app);
    let _ = window.unminimize();
    let _ = window.set_always_on_top(center || pin);
    #[cfg(windows)]
    {
        let request = next_status_request();
        *pending = Some((request, None));
        drop(pending);
        cloak(&window, true);
        if center {
            bring_card_forward(&window);
        }
        // Shown (still cloaked) before it is placed: the frame's border is measured on screen.
        let _ = window.show();
        place_status_window(&window, size, center)?;
        finish_status_window_later(request, window);
        Ok(request)
    }
    #[cfg(not(windows))]
    {
        drop(pending);
        // Put up afresh: a window that was already up when an app went to full screen can stay
        // behind on the desktop, and showing it again there doesn't move it.
        #[cfg(target_os = "macos")]
        if center {
            let _ = window.hide();
        }
        place_status_window(&window, size, center)?;
        let _ = window.show();
        Ok(0)
    }
}

/// The page is about to draw the other placement (the corner timer or a card): a window in view
/// goes out of view first, or a frame could show the new layout in the old window. The page's
/// next `set_status_window_size` finds it cloaked, places it and brings it back once drawn.
/// Off the main thread: it waits up to a screen frame for the cloak to be composed (without
/// that wait the page's next frame could still reach the screen first).
#[tauri::command]
async fn cloak_status_window(window: tauri::WebviewWindow) {
    #[cfg(windows)]
    if window.is_visible().unwrap_or(false) {
        catch_second_click(&window);
        let request = next_status_request();
        *STATUS_WINDOW_PENDING.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = Some((request, None));
        cloak(&window, true);
        unsafe {
            let _ = windows::Win32::Graphics::Dwm::DwmFlush();
        }
        finish_status_window_later(request, window);
    }
    #[cfg(not(windows))]
    let _ = window;
}

#[cfg(windows)]
fn next_status_request() -> u64 {
    static REQUESTS: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    REQUESTS.fetch_add(1, std::sync::atomic::Ordering::SeqCst) + 1
}

/// The page drew itself for `request`: the window grows to show it, or comes into view.
#[tauri::command]
fn reveal_status_window(request: u64, window: tauri::WebviewWindow) {
    let done = {
        let mut pending = STATUS_WINDOW_PENDING.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        if !matches!(*pending, Some((waiting, _)) if waiting == request) {
            return;
        }
        pending.take()
    };
    match done {
        Some((_, Some(size))) => {
            let center = STATUS_WINDOW_CENTRED.load(std::sync::atomic::Ordering::SeqCst);
            if let Err(error) = place_status_window(&window, size, center) {
                eprintln!("Could not size the timer window: {error}");
            }
        }
        #[cfg(windows)]
        _ => cloak(&window, false),
        #[cfg(not(windows))]
        _ => {}
    }
}

/// A page that never says it drew (a stalled webview) still gets its window shown.
fn finish_status_window_later(request: u64, window: tauri::WebviewWindow) {
    std::thread::spawn(move || {
        std::thread::sleep(STATUS_WINDOW_REVEAL_FALLBACK);
        reveal_status_window(request, window);
    });
}

/// Out of view without being hidden: a hidden webview draws nothing, and showed its last frame
/// (old content, the old size) when it came back.
#[cfg(windows)]
fn cloak(window: &tauri::WebviewWindow, on: bool) {
    use windows::Win32::Graphics::Dwm::{DwmSetWindowAttribute, DWMWA_CLOAK};
    if let Ok(handle) = window.hwnd() {
        let value = i32::from(on);
        unsafe {
            let _ = DwmSetWindowAttribute(
                handle,
                DWMWA_CLOAK,
                &value as *const i32 as *const _,
                std::mem::size_of::<i32>() as u32,
            );
        }
    }
}

/// A card goes at the first click on its button, and the second click of a double click pressed
/// what was behind it: Pause or Mute in the main window, a link in the browser. So as the timer
/// window leaves from under the pointer, an unseen square stays there and takes that click, for
/// as long as Windows counts two clicks as one double click.
#[cfg(windows)]
fn catch_second_click(window: &tauri::WebviewWindow) {
    use windows::core::w;
    use windows::Win32::Foundation::{COLORREF, HWND, POINT, RECT};
    use windows::Win32::System::SystemServices::SS_NOTIFY;
    use windows::Win32::UI::Input::KeyboardAndMouse::GetDoubleClickTime;
    use windows::Win32::UI::WindowsAndMessaging::{
        CreateWindowExW, DestroyWindow, GetCursorPos, GetWindowRect, SetLayeredWindowAttributes, SetTimer, ShowWindow,
        LWA_ALPHA, SW_SHOWNA, WINDOW_STYLE, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_POPUP,
    };
    const REACH: i32 = 20;

    unsafe extern "system" fn over(square: HWND, _: u32, _: usize, _: u32) {
        let _ = unsafe { DestroyWindow(square) };
    }
    let (mut at, mut frame) = (POINT::default(), RECT::default());
    let Ok(hwnd) = window.hwnd() else { return };
    let known = unsafe { GetCursorPos(&mut at).is_ok() && GetWindowRect(hwnd, &mut frame).is_ok() };
    let inside = (frame.left..frame.right).contains(&at.x) && (frame.top..frame.bottom).contains(&at.y);
    if !known || !inside || !window.is_visible().unwrap_or(false) {
        return;
    }
    // A window answers on the thread that made it, and only the main one listens.
    let _ = window.run_on_main_thread(move || unsafe {
        let Ok(square) = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST,
            w!("Static"),
            None,
            // Without SS_NOTIFY a static lets clicks through.
            WS_POPUP | WINDOW_STYLE(SS_NOTIFY.0),
            at.x - REACH,
            at.y - REACH,
            2 * REACH,
            2 * REACH,
            None,
            None,
            None,
            None,
        ) else {
            return;
        };
        // All but invisible: at 0 it might not be given clicks.
        let _ = SetLayeredWindowAttributes(square, COLORREF(0), 1, LWA_ALPHA);
        let _ = ShowWindow(square, SW_SHOWNA);
        SetTimer(Some(square), 1, GetDoubleClickTime(), Some(over));
    });
}

/// Alt or F10 pressed alone goes to a window's menu bar. The main window has none, but Windows
/// waited in the empty menu all the same and the app with it: the timer, the reminders and a
/// round's end stood still until the next key or click. Alt+Space still opens the window's menu.
#[cfg(windows)]
fn no_empty_menu(window: &tauri::WebviewWindow) {
    use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, WPARAM};
    use windows::Win32::UI::Shell::{DefSubclassProc, SetWindowSubclass};
    use windows::Win32::UI::WindowsAndMessaging::{SC_KEYMENU, WM_SYSCOMMAND};

    unsafe extern "system" fn messages(hwnd: HWND, message: u32, w: WPARAM, l: LPARAM, _: usize, _: usize) -> LRESULT {
        // The low four bits are Windows' own; `l` is the letter pressed with Alt, 0 for none.
        if message == WM_SYSCOMMAND && w.0 & 0xFFF0 == SC_KEYMENU as usize && l.0 == 0 {
            return LRESULT(0);
        }
        // TESTING ONLY: five ways to open the window's menu, by SUPERVISOR_ALTSPACE.
        if message == WM_SYSCOMMAND && w.0 & 0xFFF0 == SC_KEYMENU as usize && l.0 == 32 {
            use windows::Win32::Foundation::POINT;
            use windows::Win32::Graphics::Gdi::ClientToScreen;
            use windows::Win32::UI::WindowsAndMessaging::{GetSystemMenu, PostMessageW, TrackPopupMenu, SC_MOUSEMENU, TPM_RETURNCMD};
            let way = std::env::var("SUPERVISOR_ALTSPACE").unwrap_or_default();
            eprintln!("alt+space: {way}, nested in a sent message: {}", unsafe { windows::Win32::UI::WindowsAndMessaging::InSendMessage().as_bool() });
            let mut at = POINT::default();
            let _ = unsafe { ClientToScreen(hwnd, &mut at) };
            if way.starts_with("post") && w.0 & 0xF != 1 {
                let _ = unsafe { PostMessageW(Some(hwnd), WM_SYSCOMMAND, WPARAM(SC_KEYMENU as usize | 1), l) };
                return LRESULT(0);
            }
            if way.ends_with("track") {
                unsafe {
                    let menu = GetSystemMenu(hwnd, false);
                    let chosen = TrackPopupMenu(menu, TPM_RETURNCMD, at.x, at.y, None, hwnd, None);
                    if chosen.0 != 0 {
                        let _ = PostMessageW(Some(hwnd), WM_SYSCOMMAND, WPARAM(chosen.0 as usize), LPARAM(0));
                    }
                }
                return LRESULT(0);
            }
            if way.ends_with("mouse") {
                return unsafe { DefSubclassProc(hwnd, message, WPARAM(SC_MOUSEMENU as usize), LPARAM(((at.y as isize) << 16) | (at.x as isize & 0xFFFF))) };
            }
            return unsafe { DefSubclassProc(hwnd, message, WPARAM(SC_KEYMENU as usize), l) };
        }
        unsafe { DefSubclassProc(hwnd, message, w, l) }
    }
    if let Ok(hwnd) = window.hwnd() {
        unsafe {
            let _ = SetWindowSubclass(hwnd, Some(messages), 1, 0);
        }
    }
}

/// Windows: the timer window belongs to the virtual desktop it was last shown on (tao's
/// "visible on all workspaces" does nothing here), so a card would come up on the wrong
/// desktop; it is moved to the one the window in front is on. And a topmost flag already set
/// is not re-applied by tao, so a topmost window opened since (a picture-in-picture video)
/// would cover the card: it is put on top again, without taking activation.
#[cfg(windows)]
fn bring_card_forward(window: &tauri::WebviewWindow) {
    use windows::Win32::System::Com::{CoCreateInstance, CLSCTX_ALL};
    use windows::Win32::UI::Shell::{IVirtualDesktopManager, VirtualDesktopManager};
    use windows::Win32::UI::WindowsAndMessaging::{
        GetForegroundWindow, SetWindowPos, HWND_TOPMOST, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE,
    };

    let Ok(hwnd) = window.hwnd() else {
        return;
    };
    unsafe {
        if let Ok(manager) = CoCreateInstance::<_, IVirtualDesktopManager>(&VirtualDesktopManager, None, CLSCTX_ALL) {
            let here = manager.IsWindowOnCurrentVirtualDesktop(hwnd).map(|on| on.as_bool()).unwrap_or(true);
            if !here {
                if let Ok(desktop) = manager.GetWindowDesktopId(GetForegroundWindow()) {
                    let _ = manager.MoveWindowToDesktop(hwnd, &desktop);
                }
            }
        }
        let _ = SetWindowPos(hwnd, Some(HWND_TOPMOST), 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
    }
}

/// How much of a window's "inner" height the title bar takes. On macOS the window's content
/// view runs under the title bar (Tauri's full-size content view), the page is laid out below
/// it, and so a window asked for 286 shows 258 of page. On Windows the inner size is the page.
fn titlebar_inset(window: &tauri::WebviewWindow) -> f64 {
    #[cfg(target_os = "macos")]
    {
        use objc2_app_kit::NSWindow;
        if let Ok(pointer) = window.ns_window() {
            let ns_window: &NSWindow = unsafe { &*pointer.cast::<NSWindow>() };
            let frame = ns_window.frame();
            let content = ns_window.contentLayoutRect();
            return (frame.size.height - content.size.height).max(0.0);
        }
    }
    let _ = window;
    0.0
}

/// Give the page the size the config asked for, title bar not included.
fn size_page_exactly(window: &tauri::WebviewWindow) {
    let inset = titlebar_inset(window);
    if inset <= 0.0 {
        return;
    }
    let Ok(scale) = window.scale_factor() else { return };
    let Ok(inner) = window.inner_size() else { return };
    let logical: tauri::LogicalSize<f64> = inner.to_logical(scale);
    let _ = window.set_size(tauri::LogicalSize::new(logical.width, logical.height + inset));
}

/// AppKit's screen list is main-thread only. A sync command is already there; an async one
/// (`start_session`) and the ticker are not, so the read is sent over and waited for. On the
/// main thread that wait would be on itself.
#[cfg(target_os = "macos")]
fn mac_work_area_under_pointer(app: &AppHandle) -> Option<crate::macos::ScreenArea> {
    if objc2::MainThreadMarker::new().is_some() {
        return crate::macos::work_area_under_pointer();
    }
    let (sender, receiver) = std::sync::mpsc::channel();
    app.run_on_main_thread(move || {
        let _ = sender.send(crate::macos::work_area_under_pointer());
    })
    .ok()?;
    receiver.recv_timeout(Duration::from_secs(2)).ok().flatten()
}

fn place_status_window(
    window: &tauri::WebviewWindow,
    (width, height): (f64, f64),
    center: bool,
) -> Result<(), String> {
    let app = window.app_handle();
    // On a Mac the display the pointer is on, in points: the user is looking there, and two
    // displays at different scales (a Retina laptop beside an external screen) would otherwise
    // mix pixel sizes, landing the card on the wrong screen or off it.
    #[cfg(target_os = "macos")]
    if let Some(area) = mac_work_area_under_pointer(app) {
        // The size first: the window keeps the one it was built with until told otherwise.
        let height = height + titlebar_inset(window);
        window
            .set_size(tauri::LogicalSize::new(width, height))
            .map_err(|error| error.to_string())?;
        // Never above or left of the display: a card taller than a short screen keeps its top.
        let (x, y) = if center {
            (area.x + ((area.width - width) / 2.0).max(0.0), area.y + ((area.height - height) / 2.0).max(0.0))
        } else {
            (area.x + area.width - width, area.y)
        };
        return window
            .set_position(tauri::LogicalPosition::new(x, y))
            .map_err(|error| error.to_string());
    }
    // The display the pointer is on; failing that, the main window's, then the primary.
    let monitor = app
        .cursor_position()
        .ok()
        .and_then(|at| app.monitor_from_point(at.x, at.y).ok().flatten())
        .or_else(|| app.get_webview_window(MAIN_WINDOW_LABEL).and_then(|main| main.current_monitor().ok().flatten()))
        .or_else(|| app.primary_monitor().ok().flatten());
    let Some(monitor) = monitor else {
        return Ok(());
    };
    let area = monitor.work_area();
    // The target display's scale: the window may still be on another display.
    let scale = monitor.scale_factor();
    let size = tauri::PhysicalSize::new((width * scale).round() as u32, (height * scale).round() as u32);
    // One call for both: a resize at the old spot followed by a move was seen as the window
    // shrinking in place and then jumping to the corner. Only on the display the window is on
    // already: moved to one at another scale, Windows rescales it on arrival, so there the size
    // is set where it is (in its own scale) and the move follows.
    #[cfg(windows)]
    if window.scale_factor().ok() == Some(scale) {
        return move_and_resize(window, area, size, center);
    }
    window
        .set_size(tauri::LogicalSize::new(width, height + titlebar_inset(window)))
        .map_err(|error| error.to_string())?;
    let min_x = area.position.x;
    let max_x = area.position.x + area.size.width as i32 - size.width as i32;
    let (x, y) = if center {
        (
            centred(area.position.x, area.size.width, size.width as i32),
            centred(area.position.y, area.size.height, size.height as i32),
        )
    } else {
        (max_x.max(min_x), area.position.y)
    };

    window
        .set_position(tauri::PhysicalPosition::new(x, y))
        .map_err(|error| error.to_string())?;
    if center {
        return Ok(());
    }
    // The size above is the page's, not the frame's, and on Windows the frame's reported size
    // counts an invisible border too. Measure where the frame really ended up and shift it
    // the rest of the way, so its visible edges touch the corner.
    if let (Ok(at), Some(frame)) = (window.outer_position(), visible_frame(window)) {
        let dx = area.position.x + area.size.width as i32 - frame.right;
        let dy = area.position.y - frame.top;
        if dx != 0 || dy != 0 {
            let _ = window.set_position(tauri::PhysicalPosition::new(at.x + dx, at.y + dy));
        }
    }
    Ok(())
}

/// The window's frame set to hold a `page` of this many pixels, centred in `area` or in its top
/// right corner, in one `SetWindowPos`. The frame's invisible resize border can only be measured
/// on a shown window (cloaked will do), so its visible edges touch the corner.
#[cfg(windows)]
fn move_and_resize(
    window: &tauri::WebviewWindow,
    area: &tauri::PhysicalRect<i32, u32>,
    page: tauri::PhysicalSize<u32>,
    center: bool,
) -> Result<(), String> {
    use windows::Win32::Foundation::RECT;
    use windows::Win32::UI::WindowsAndMessaging::{GetWindowRect, SetWindowPos, SWP_NOACTIVATE, SWP_NOZORDER};
    let hwnd = window.hwnd().map_err(|error| error.to_string())?;
    let mut rect = RECT::default();
    unsafe { GetWindowRect(hwnd, &mut rect) }.map_err(|error| error.to_string())?;
    let inner = window.inner_size().map_err(|error| error.to_string())?;
    let outer_width = page.width as i32 + (rect.right - rect.left) - inner.width as i32;
    let outer_height = page.height as i32 + (rect.bottom - rect.top) - inner.height as i32;
    let (border_right, border_top) = visible_frame(window)
        .map(|frame| (rect.right - frame.right, frame.top - rect.top))
        .unwrap_or((0, 0));
    let (x, y) = if center {
        (
            centred(area.position.x, area.size.width, outer_width),
            centred(area.position.y, area.size.height, outer_height),
        )
    } else {
        (
            (area.position.x + area.size.width as i32 - outer_width + border_right).max(area.position.x),
            area.position.y - border_top,
        )
    };
    unsafe { SetWindowPos(hwnd, None, x, y, outer_width, outer_height, SWP_NOZORDER | SWP_NOACTIVATE) }
        .map_err(|error| error.to_string())
}

/// Where a window `size` long starts, centred in `room` from `start`; never before `start`, so a
/// card taller than a short screen (large Text size) keeps its title bar and top on it.
fn centred(start: i32, room: u32, size: i32) -> i32 {
    start + ((room as i32 - size) / 2).max(0)
}

struct FrameEdges {
    top: i32,
    right: i32,
}

/// The window's visible frame in screen pixels: what DWM draws on Windows (the plain window
/// rectangle includes an invisible resize border), the reported frame elsewhere.
fn visible_frame(window: &tauri::WebviewWindow) -> Option<FrameEdges> {
    if !window.is_visible().unwrap_or(false) {
        return None;
    }
    #[cfg(windows)]
    {
        use windows::Win32::Foundation::RECT;
        use windows::Win32::Graphics::Dwm::{DwmGetWindowAttribute, DWMWA_EXTENDED_FRAME_BOUNDS};
        let hwnd = window.hwnd().ok()?;
        let mut rect = RECT::default();
        let dwm = unsafe {
            DwmGetWindowAttribute(
                hwnd,
                DWMWA_EXTENDED_FRAME_BOUNDS,
                (&mut rect as *mut RECT).cast(),
                std::mem::size_of::<RECT>() as u32,
            )
        };
        if dwm.is_ok() {
            return Some(FrameEdges { top: rect.top, right: rect.right });
        }
    }
    let at = window.outer_position().ok()?;
    let size = window.outer_size().ok()?;
    Some(FrameEdges { top: at.y, right: at.x + size.width as i32 })
}

/// Once a day, with the voice engine installed and nothing using it, the same check as the
/// popup's button runs on its own: a new worker build downloads without anyone asking. A check
/// that cannot reach the manifests says nothing; the button is there for a check that should.
fn start_voice_update_check(app: AppHandle) {
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(120));
        guarded("voice update check", || {
            let state = app.state::<AppState>();
            // Paused and on a break too: a session is still running.
            let in_session = sessions(&state).has_current();
            if in_session
                || state.voice_worker.is_busy()
                || voice::download_active(&state.voice_download)
                || !voice::engine_installed(&app)
                || !voice::update_check_due(&app)
            {
                return;
            }
            voice::mark_update_checked(&app);
            state.voice_worker.release();
            if voice::start_model_download(app.clone(), Arc::clone(&state.voice_download)).is_err() {
                return;
            }
            let fetched = loop {
                std::thread::sleep(Duration::from_secs(2));
                if let Some(fetched) = voice::settle_quiet_check(&state.voice_download) {
                    break fetched;
                }
            };
            if fetched {
                let _ = app.emit("voice-engine-updated", ());
            }
        });
    });
}

fn start_voice_worker_ticker(app: AppHandle) {
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(5));
        guarded("voice worker ticker", || {
            let state = app.state::<AppState>();
            state.voice_worker.tick();
        });
    });
}

/// Tells the main window the moment a nudge is due. Its own poll is a webview timer, which the
/// OS throttles while the window is minimized or hidden (up to a minute late); this thread isn't.
const NUDGE_EVENT: &str = "session-nudge";

/// Tells the windows about a reminder or a Pomodoro moment that `beat` is the first to show.
fn announce(app: &AppHandle, beat: Option<&Beat>, nudges_seen: &mut (u64, u64), moments_seen: &mut (u64, u64)) {
    let Some(beat) = beat else {
        return;
    };
    if counted_new_nudge(nudges_seen, beat.id, beat.nudges) {
        let _ = app.emit(NUDGE_EVENT, ());
    }
    if let Some(pomodoro) = beat.pomodoro {
        if counted_new_nudge(moments_seen, beat.id, pomodoro.moments) {
            let _ = app.emit(MOMENT_EVENT, pomodoro.phase);
        }
    }
}

/// A Pomodoro round ended ("break") or its break ran out ("break_over"): the main window plays
/// a line for it and the status window shows its card. Sent once per moment, like a nudge.
const MOMENT_EVENT: &str = "session-moment";

fn counted_new_nudge(seen: &mut (u64, u64), id: u64, nudges: u64) -> bool {
    let before = if seen.0 == id { seen.1 } else { 0 };
    *seen = (id, nudges);
    nudges > before
}

/// Debug builds only: with `SUPERVISOR_AUTOMATION=<dir>`, a script dropped at `<dir>/cmd.js`
/// runs inside the main window's page (as the body of an async function; `return` a
/// JSON-serializable value) and its result lands in `<dir>/result.json`. This is how the
/// app's own flows are driven end to end on a Mac, where no WebDriver exists.
#[cfg(debug_assertions)]
fn start_automation(app: AppHandle) {
    let Some(dir) = std::env::var_os("SUPERVISOR_AUTOMATION").map(PathBuf::from) else {
        return;
    };
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_millis(200));
        let script_path = dir.join("cmd.js");
        let Ok(script) = std::fs::read_to_string(&script_path) else {
            continue;
        };
        let _ = std::fs::remove_file(&script_path);
        let _ = std::fs::remove_file(dir.join("result.json"));
        // A first line `//window=overlay` targets another window; the main window otherwise.
        let label = script
            .lines()
            .next()
            .and_then(|line| line.trim().strip_prefix("//window="))
            .map(str::trim)
            .unwrap_or(MAIN_WINDOW_LABEL)
            .to_string();
        let Some(window) = app.get_webview_window(&label) else {
            let _ = std::fs::write(dir.join("result.json"), format!("{{\"error\":\"no window {label}\"}}"));
            continue;
        };
        let wrapped = format!(
            "(async () => {{ let out; try {{ out = {{ ok: await (async () => {{ {script} }})() }}; }} \
             catch (error) {{ out = {{ error: String(error && error.stack || error) }}; }} \
             window.__TAURI_INTERNALS__.invoke('automation_result', {{ text: JSON.stringify(out) }}); }})();"
        );
        if let Err(error) = window.eval(&wrapped) {
            let _ = std::fs::write(dir.join("result.json"), format!("{{\"error\":{:?}}}", error.to_string()));
        }
    });
}

/// The automation hook's folder, or an error in a release build or without the variable.
fn automation_dir() -> Result<PathBuf, String> {
    std::env::var_os("SUPERVISOR_AUTOMATION")
        .filter(|_| cfg!(debug_assertions))
        .map(PathBuf::from)
        .ok_or_else(|| "automation is off".to_string())
}

/// The receiving end of `start_automation`; inert in release builds and without the variable.
#[tauri::command]
fn automation_result(text: String) -> Result<(), String> {
    let dir = automation_dir()?;
    let tmp = dir.join("result.json.part");
    std::fs::write(&tmp, text).map_err(|error| error.to_string())?;
    std::fs::rename(&tmp, dir.join("result.json")).map_err(|error| error.to_string())
}

/// Set by the TERM handler; only a flag may be touched inside a signal handler.
static TERM_REQUESTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

#[cfg(unix)]
extern "C" fn terminate_requested(_signal: libc::c_int) {
    TERM_REQUESTED.store(true, std::sync::atomic::Ordering::SeqCst);
}

fn start_session_ticker(app: AppHandle) {
    let mut last_loop = app.state::<AppState>().started_at.elapsed();
    let mut nudges_seen = (0, 0);
    let mut moments_seen = (0, 0);
    let mut was_running = false;
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(1));
        if TERM_REQUESTED.load(std::sync::atomic::Ordering::SeqCst) {
            // The exit handler stops and saves the session.
            app.exit(0);
            return;
        }
        // One tick; a panic in it is logged and the next second's tick runs anyway.
        guarded("session ticker", || {
            let (ended_after_tick, should_poll) = {
                let state = app.state::<AppState>();
                // The lock first, then the clock, as every command does: `now` is never older than
                // a time a command already used. A command that held the lock for long (a VACUUM)
                // still reads here as lost time, since `last_loop` is from before the wait.
                let mut sessions = sessions(&state);
                let now = state.started_at.elapsed();
                // This loop runs every second; a long silence means the machine slept or froze.
                if now.saturating_sub(last_loop) > session::LOST_TIME_AFTER {
                    sessions.record_lost_time(last_loop, now);
                }
                last_loop = now;
                let had_current = sessions.has_current();
                // A new session starts its counts over, whatever its id (0 with history off).
                if had_current && !was_running {
                    nudges_seen = (0, 0);
                    moments_seen = (0, 0);
                }
                was_running = had_current;
                let beat = sessions.tick(now);
                // A phone nudge can come from a webcam frame or this tick; both show up here.
                announce(&app, beat.as_ref(), &mut nudges_seen, &mut moments_seen);
                (had_current && beat.is_none(), sessions.should_poll_activity())
            };
            if ended_after_tick {
                session_ended(&app);
            }
            sync_session_webcam(&app);
            if !should_poll {
                return;
            }

            let Ok(sample) = activity::current_activity_sample() else {
                let ended = {
                    let state = app.state::<AppState>();
                    let mut sessions = sessions(&state);
                    let now = state.started_at.elapsed();
                    last_loop = now;
                    sessions.record_capture_gap(now);
                    let had_current = sessions.has_current();
                    had_current && sessions.tick(now).is_none()
                };
                if ended {
                    session_ended(&app);
                }
                return;
            };

            let ended = {
                let state = app.state::<AppState>();
                let mut sessions = sessions(&state);
                let now = state.started_at.elapsed();
                let was_polling = sessions.should_poll_activity();
                let beat = sessions.record_sample(sample, now, &state.identity);
                // A slow capture (a hung Accessibility read) is not the machine sleeping.
                last_loop = now;
                announce(&app, beat.as_ref(), &mut nudges_seen, &mut moments_seen);
                was_polling && beat.is_none()
            };

            if ended {
                session_ended(&app);
            }
        });
    });
}

fn supervisor_identity() -> SupervisorIdentity {
    SupervisorIdentity {
        process_id: u64::from(std::process::id()),
        process_path: std::env::current_exe()
            .map(|path| path.to_string_lossy().into_owned())
            .unwrap_or_default(),
    }
}

#[cfg(test)]
mod tests {
    use super::{
        arch_line, centred, close_action, counted_new_nudge, guarded, system_line_from, CloseAction,
        MAIN_WINDOW_LABEL, OVERLAY_WINDOW_LABEL,
    };

    #[test]
    fn the_system_line_names_the_real_os_version() {
        assert_eq!(system_line_from("macos", "15.1\n", "aarch64"), "macos 15.1 aarch64");
        assert_eq!(
            system_line_from("windows", "\r\nMicrosoft Windows [Version 10.0.26100.2314]\r\n", "x86_64"),
            "windows 10.0.26100.2314 x86_64"
        );
        assert_eq!(
            system_line_from("windows", "\r\nMicrosoft Windows [version 10.0.19045.4529]\r\n", "x86_64"),
            "windows 10.0.19045.4529 x86_64"
        );
        assert_eq!(system_line_from("linux", "", "x86_64"), "linux x86_64");
    }

    #[test]
    fn the_machine_is_named_when_the_build_runs_under_emulation() {
        assert_eq!(arch_line("x86_64", "AMD64"), "x86_64");
        assert_eq!(arch_line("x86_64", ""), "x86_64");
        assert_eq!(arch_line("aarch64", "ARM64"), "aarch64");
        assert_eq!(arch_line("x86_64", "ARM64"), "arm64 (running the x64 build)");
    }

    #[test]
    fn a_guarded_turn_survives_a_panic() {
        let mut after = false;
        guarded("test", || panic!("boom"));
        guarded("test", || panic!("{}", String::from("boom")));
        guarded("test", || after = true);
        assert!(after);
    }

    #[test]
    fn closing_the_main_window_quits_asking_first_during_a_session() {
        assert_eq!(close_action(MAIN_WINDOW_LABEL, false), CloseAction::Quit);
        assert_eq!(close_action(MAIN_WINDOW_LABEL, true), CloseAction::AskFirst);
    }

    #[test]
    fn closing_the_timer_window_only_hides_it() {
        assert_eq!(close_action(OVERLAY_WINDOW_LABEL, false), CloseAction::Hide);
        assert_eq!(close_action(OVERLAY_WINDOW_LABEL, true), CloseAction::Hide);
        // And it has no close button of its own.
        let source = include_str!("lib.rs");
        let builder = &source[source.find("fn status_window(").unwrap()..source.find(".build()?").unwrap()];
        assert!(builder.contains(".closable(false)"), "no close button");
    }

    #[test]
    fn the_tray_menu_holds_only_quit() {
        let source = include_str!("lib.rs");
        let start = source.find("fn setup_tray(").unwrap();
        let tray = &source[start..start + source[start..].find("\n}").unwrap()];
        assert_eq!(tray.matches("MenuItem::with_id(").count(), 1, "one tray item");
        assert!(tray.contains("MenuItem::with_id(app, \"quit\", \"Quit\""));
    }

    #[test]
    fn a_centred_card_keeps_its_top_on_a_short_screen() {
        assert_eq!(centred(100, 1000, 400), 400);
        // Taller than the display: its top at the display's, not above it.
        assert_eq!(centred(-1080, 700, 900), -1080);
    }

    #[test]
    fn each_nudge_is_announced_once_per_session() {
        let mut seen = (0, 0);
        assert!(!counted_new_nudge(&mut seen, 1, 0));
        assert!(counted_new_nudge(&mut seen, 1, 1));
        assert!(!counted_new_nudge(&mut seen, 1, 1));
        assert!(counted_new_nudge(&mut seen, 1, 2));
        // A new session starts counting from zero, even if the old one had more.
        assert!(!counted_new_nudge(&mut seen, 2, 0));
        assert!(counted_new_nudge(&mut seen, 2, 1));
    }
}
