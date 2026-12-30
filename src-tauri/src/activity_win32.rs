use crate::activity::{ActivitySample, Bounds, BrowserRead, CapturePermissions};
use crate::app_identity::{file_stem, host_script, host_script_label, is_shared_host, windows_identity, VersionNames};
use crate::website::is_browser;
use super::activity_normalize::{
    app_label, app_name_from_process_path, classify_foreground_surface, is_inside_dir, main_program,
    normalize_title_for_browser, ForegroundDisposition,
    RawForegroundIdentity,
};
use std::collections::HashMap;
use std::ffi::c_void;
use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicU32, Ordering};
use std::sync::{Mutex, OnceLock};
use time::{format_description::well_known::Rfc3339, OffsetDateTime};
use windows::core::{w, BOOL, HSTRING, PCWSTR, PWSTR};
use windows::ApplicationModel::AppInfo;
use windows::Wdk::System::Threading::{NtQueryInformationProcess, ProcessCommandLineInformation};
use windows::Win32::Foundation::{
    CloseHandle, ERROR_INSUFFICIENT_BUFFER, HANDLE, HINSTANCE, HWND, LPARAM, LRESULT, MAX_PATH,
    RECT, UNICODE_STRING, WPARAM,
};
use windows::Win32::Graphics::Dwm::{
    DwmGetWindowAttribute, DWMWA_CLOAKED, DWMWA_EXTENDED_FRAME_BOUNDS,
};
use windows::Win32::Storage::FileSystem::{
    GetFileVersionInfoSizeW, GetFileVersionInfoW, VerQueryValueW,
};
use windows::Win32::Storage::Packaging::Appx::GetApplicationUserModelId;
use windows::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W,
    TH32CS_SNAPPROCESS,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::Power::{RegisterPowerSettingNotification, POWERBROADCAST_SETTING};
use windows::Win32::System::SystemInformation::GetSystemWindowsDirectoryW;
use windows::Win32::System::SystemServices::GUID_SESSION_DISPLAY_STATUS;
use windows::Win32::System::Threading::{
    OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DispatchMessageW, EnumChildWindows, GetAncestor,
    GetClassNameW, GetForegroundWindow, GetGUIThreadInfo, GetMessageW, GetShellWindow, GetWindow, GetWindowRect,
    GetWindowTextW, GetWindowThreadProcessId, IsIconic, IsWindowVisible, RegisterClassW,
    DEVICE_NOTIFY_WINDOW_HANDLE, GA_PARENT, GA_ROOTOWNER, GW_OWNER, GUITHREADINFO, HWND_MESSAGE, MSG,
    PBT_POWERSETTINGCHANGE, WINDOW_EX_STYLE, WINDOW_STYLE, WM_POWERBROADCAST, WNDCLASSW,
};

/// Longest path Windows can return (the extended-length path limit).
const PROCESS_IMAGE_PATH_CHARS: usize = 32768;

/// Use the same OS metadata as foreground capture to relabel older app history.
pub(super) fn running_app_labels(keys: &[String]) -> HashMap<String, String> {
    let wanted: std::collections::HashSet<&str> = keys.iter().map(String::as_str).collect();
    let mut labels = HashMap::new();
    if wanted.is_empty() {
        return labels;
    }
    let Ok(snapshot) = (unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) }) else {
        return labels;
    };
    let mut entry = PROCESSENTRY32W {
        dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32,
        ..Default::default()
    };
    if unsafe { Process32FirstW(snapshot, &mut entry) }.is_ok() {
        loop {
            let end = entry.szExeFile.iter().position(|&unit| unit == 0).unwrap_or(entry.szExeFile.len());
            let exe = String::from_utf16_lossy(&entry.szExeFile[..end]);
            let key = file_stem(&exe).to_lowercase();
            if wanted.contains(key.as_str()) && !labels.contains_key(&key) {
                if let Some(path) = query_process_path(entry.th32ProcessID) {
                    let label = cached_program(&path, &key, entry.th32ProcessID).label;
                    labels.insert(key, label);
                }
            }
            if unsafe { Process32NextW(snapshot, &mut entry) }.is_err() {
                break;
            }
        }
    }
    let _ = unsafe { CloseHandle(snapshot) };
    labels
}

pub fn capture_current(
    permissions: CapturePermissions,
    idle_seconds: Option<f64>,
) -> Result<ActivitySample, String> {
    let captured_at = OffsetDateTime::now_utc()
        .format(&Rfc3339)
        .map_err(|error| error.to_string())?;
    // Asked first so the listener is running from the first sample, whatever is in front.
    let display_off = display_off();

    let hwnd = front_window();
    if hwnd.0.is_null() {
        return Err("no foreground window".to_string());
    }

    let window_class = class_name(hwnd);
    let raw_title = read_wide_string(|buffer| unsafe { GetWindowTextW(hwnd, buffer) });
    let process_id = window_process_id(hwnd);
    if process_id == 0 {
        return Err("foreground window has no process".to_string());
    }

    let (mut process_id, mut process_path) = resolve_process_identity(hwnd, process_id);
    if belongs_to_this_process(hwnd) {
        process_id = std::process::id();
        if let Ok(path) = std::env::current_exe() {
            process_path = path.to_string_lossy().into_owned();
        }
    }
    if process_path.is_empty() {
        return Err("foreground process could not be identified".to_string());
    }
    let exe_name = file_name_from_path(&process_path);

    let disposition = classify_foreground_surface(&RawForegroundIdentity {
        exe_name: exe_name.clone(),
        window_class: window_class.clone(),
        window_title: raw_title.clone(),
        is_system_app: system_apps_dir().is_some_and(|dir| is_inside_dir(&process_path, dir)),
        is_system_shell: system_apps_dir()
            .and_then(|dir| dir.strip_suffix("\\SystemApps"))
            .is_some_and(|windows| is_inside_dir(&process_path, &format!("{windows}\\System32"))),
        display_off,
        unseen: !on_screen(hwnd),
    });

    let shell_surface = match disposition {
        ForegroundDisposition::NoSample => {
            return Err("foreground surface is not classifiable".to_string());
        }
        ForegroundDisposition::ShellSurface => {
            let last = HWND(LAST_WINDOW.load(Ordering::Relaxed) as *mut c_void);
            if left_for_the_desktop(&GONE_SAMPLES, !last.0.is_null() && !on_screen(last)) {
                return desktop_sample(captured_at, permissions, idle_seconds);
            }
            true
        }
        ForegroundDisposition::Sample => {
            LAST_WINDOW.store(hwnd.0 as isize, Ordering::Relaxed);
            GONE_SAMPLES.store(0, Ordering::Relaxed);
            false
        }
    };

    Ok(build_sample(
        captured_at,
        permissions,
        idle_seconds,
        hwnd,
        process_id,
        process_path,
        exe_name,
        window_class,
        raw_title,
        shell_surface,
    ))
}

/// The window in front. A browser's own bubble (profiles, site information, tab search) or file
/// dialog is a window of its own with no address bar, so it stands for the browser window it
/// belongs to. The dialog runs in another process of the same program.
fn front_window() -> HWND {
    let front = unsafe { GetForegroundWindow() };
    let owner = unsafe { GetAncestor(front, GA_ROOTOWNER) };
    let browser_like = |hwnd| matches!(class_name(hwnd).as_str(), "Chrome_WidgetWin_1" | "MozillaWindowClass");
    let (owner_id, front_id) = (window_process_id(owner), window_process_id(front));
    let stands_for_owner = !owner.0.is_null()
        && owner != front
        && browser_like(owner)
        && (owner_id == front_id
            || query_process_path(owner_id).is_some_and(|path| query_process_path(front_id) == Some(path)))
        && on_screen(owner);
    if stands_for_owner { owner } else { front }
}

/// The last real window in front, and for how many samples in a row it has been gone while shell
/// UI is in front.
static LAST_WINDOW: AtomicIsize = AtomicIsize::new(0);
static GONE_SAMPLES: AtomicU32 = AtomicU32::new(0);

/// Shell UI stands in for the window the user came from only while that window is there. Once
/// it is closed or minimized the desktop is what is in front: YouTube closed must not go on
/// counting, or bring a reminder. Three samples, because windows blink out during a switch.
fn left_for_the_desktop(gone_samples: &AtomicU32, gone: bool) -> bool {
    if !gone {
        gone_samples.store(0, Ordering::Relaxed);
        return false;
    }
    gone_samples.fetch_add(1, Ordering::Relaxed) >= 2
}

/// The desktop as itself: Windows Explorer, the program that draws it.
fn desktop_sample(
    captured_at: String,
    permissions: CapturePermissions,
    idle_seconds: Option<f64>,
) -> Result<ActivitySample, String> {
    let desktop = unsafe { GetShellWindow() };
    let process_id = window_process_id(desktop);
    let process_path = query_process_path(process_id).ok_or("the desktop could not be identified")?;
    let exe_name = file_name_from_path(&process_path);
    Ok(build_sample(captured_at, permissions, idle_seconds, desktop, process_id, process_path,
        exe_name, class_name(desktop), String::new(), false))
}

/// Whether anyone can see the window: open, not minimized, and not cloaked (another virtual
/// desktop, a packaged app switching).
fn on_screen(hwnd: HWND) -> bool {
    !is_cloaked(hwnd)
        && !unsafe { IsIconic(hwnd) }.as_bool()
        && unsafe { IsWindowVisible(hwnd) }.as_bool()
}

/// Whether the console display is off. Windows only tells a window that asked, by message, so
/// the first sample starts a hidden message-only window on its own thread; Windows sends it the
/// current state at once and every change after. Until the first word arrives the display
/// counts as on. The lock screen needs none of this: it is LogonUI/LockApp in front (NoSample)
/// or a null foreground window from the secure desktop, and both record nothing.
fn display_off() -> bool {
    static LISTENER: OnceLock<()> = OnceLock::new();
    LISTENER.get_or_init(|| {
        let _ = std::thread::Builder::new()
            .name("display-state".to_string())
            .spawn(listen_for_display_state);
    });
    DISPLAY_OFF.load(Ordering::Relaxed)
}

static DISPLAY_OFF: AtomicBool = AtomicBool::new(false);

fn listen_for_display_state() {
    // SAFETY: plain Win32 window creation and a message loop on this thread; the window class
    // and the window live as long as the process.
    unsafe {
        let instance = GetModuleHandleW(None).map(|module| HINSTANCE(module.0)).unwrap_or_default();
        let class = w!("SupervisorDisplayState");
        let window_class = WNDCLASSW {
            lpfnWndProc: Some(display_state_proc),
            hInstance: instance,
            lpszClassName: class,
            ..Default::default()
        };
        if RegisterClassW(&window_class) == 0 {
            return;
        }
        let Ok(hwnd) = CreateWindowExW(
            WINDOW_EX_STYLE(0),
            class,
            class,
            WINDOW_STYLE(0),
            0,
            0,
            0,
            0,
            Some(HWND_MESSAGE),
            None,
            Some(instance),
            None,
        ) else {
            return;
        };
        if RegisterPowerSettingNotification(
            HANDLE(hwnd.0),
            // This session's display, not the console's: over Remote Desktop the machine's own
            // monitor going dark means nothing to the person working.
            &GUID_SESSION_DISPLAY_STATUS,
            DEVICE_NOTIFY_WINDOW_HANDLE,
        )
        .is_err()
        {
            return;
        }
        let mut message = MSG::default();
        while GetMessageW(&mut message, None, 0, 0).0 > 0 {
            DispatchMessageW(&message);
        }
    }
}

unsafe extern "system" fn display_state_proc(hwnd: HWND, message: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if message == WM_POWERBROADCAST && wparam.0 == PBT_POWERSETTINGCHANGE as usize {
        // SAFETY: for this event Windows passes a POWERBROADCAST_SETTING it owns for the call.
        let setting = unsafe { &*(lparam.0 as *const POWERBROADCAST_SETTING) };
        if setting.PowerSetting == GUID_SESSION_DISPLAY_STATUS && setting.DataLength >= 1 {
            // 0 off, 1 on, 2 dimmed (still readable, so still on).
            DISPLAY_OFF.store(setting.Data[0] == 0, Ordering::Relaxed);
        }
        return LRESULT(1);
    }
    unsafe { DefWindowProcW(hwnd, message, wparam, lparam) }
}

/// `<Windows>\SystemApps`, asked from Windows once (the Windows folder is not always `C:\Windows`).
fn system_apps_dir() -> Option<&'static str> {
    static DIR: OnceLock<Option<String>> = OnceLock::new();
    DIR.get_or_init(|| {
        let mut buffer = vec![0u16; MAX_PATH as usize];
        let length = unsafe { GetSystemWindowsDirectoryW(Some(&mut buffer)) } as usize;
        (length > 0 && length < buffer.len())
            .then(|| format!(r"{}\SystemApps", String::from_utf16_lossy(&buffer[..length])))
    })
    .as_deref()
}

fn build_sample(
    captured_at: String,
    permissions: CapturePermissions,
    idle_seconds: Option<f64>,
    hwnd: HWND,
    process_id: u32,
    process_path: String,
    exe_name: String,
    window_class: String,
    raw_title: String,
    shell_surface: bool,
) -> ActivitySample {
    let process_path = main_program(&process_path);
    let app_name = app_name_from_process_path(&process_path, &window_class);
    let window_title = normalize_title_for_browser(&exe_name, &raw_title);
    let browser = (!shell_surface && is_browser(&app_name.to_lowercase())).then(|| {
        let read = super::browser_win32::read_browser(hwnd, matches!(app_name.to_lowercase().as_str(), "chrome" | "msedge"));
        // The user may have switched windows during the read; don't credit the new one.
        if front_window() == hwnd {
            read
        } else {
            BrowserRead::default()
        }
    });

    let program = cached_program(&process_path, &app_name, process_id);
    // One java.exe or python.exe runs many apps; what it runs tells them apart.
    let script = is_shared_host(&app_name)
        .then(|| process_command_line(process_id))
        .flatten()
        .and_then(|line| host_script(&app_name, &line));
    let app_identity = windows_identity(
        &process_path,
        program.aumid.as_deref(),
        program.version.as_ref(),
        script.as_deref(),
    );
    let app_label = script.as_deref().map(host_script_label).unwrap_or(program.label);

    ActivitySample {
        captured_at,
        app_label,
        app_identity,
        app_key: None,
        app_name,
        process_path,
        process_id: process_id as u64,
        window_title,
        window_id: (hwnd.0 as isize).to_string(),
        bounds: read_bounds(hwnd),
        idle_seconds,
        permissions,
        shell_surface,
        browser,
    }
}

/// What one program is, read once per program: its label (the exe's FileDescription, "Visual
/// Studio Code" for Code.exe), its package's AUMID, and who made it.
#[derive(Clone)]
struct Program {
    label: String,
    aumid: Option<String>,
    version: Option<VersionNames>,
}

fn cached_program(process_path: &str, app_name: &str, process_id: u32) -> Program {
    static PROGRAMS: OnceLock<Mutex<HashMap<String, Program>>> = OnceLock::new();
    let mut programs = PROGRAMS
        .get_or_init(Default::default)
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some(program) = programs.get(process_path) {
        return program.clone();
    }
    let strings = file_version_strings(process_path);
    let version_name = strings.as_ref().and_then(VersionStrings::name);
    let aumid = process_aumid(process_id);
    let package_name = aumid.as_deref().and_then(package_display_name);
    let name = package_name.as_deref().filter(|name| !identifier_like(name))
        .or(version_name.as_deref())
        .or(package_name.as_deref());
    let program = Program {
        label: app_label(app_name, name),
        aumid,
        version: strings.map(|strings| VersionNames { company: strings.company, product: strings.product }),
    };
    if programs.len() >= 256 {
        programs.clear();
    }
    programs.insert(process_path.to_string(), program.clone());
    program
}

/// Windows resolves the localized display name of a packaged app from its AUMID.
fn package_display_name(aumid: &str) -> Option<String> {
    let info = AppInfo::GetFromAppUserModelId(&HSTRING::from(aumid)).ok()?;
    let name = info.DisplayInfo().ok()?.DisplayName().ok()?.to_string();
    Some(name.trim().to_string()).filter(|name| !name.is_empty())
}

/// The command line of a shared host such as javaw.exe, to see what it runs. Read with the same
/// limited query right as the image path; only the script it names is kept.
fn process_command_line(process_id: u32) -> Option<String> {
    let handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, process_id) }.ok()?;
    let result = (|| {
        let mut length = 0u32;
        let _ = unsafe {
            NtQueryInformationProcess(handle, ProcessCommandLineInformation, std::ptr::null_mut(), 0, &mut length)
        };
        if (length as usize) < std::mem::size_of::<UNICODE_STRING>() || length > 1 << 20 {
            return None;
        }
        // u64s keep the UNICODE_STRING header aligned.
        let mut buffer = vec![0u64; (length as usize).div_ceil(8)];
        let status = unsafe {
            NtQueryInformationProcess(
                handle,
                ProcessCommandLineInformation,
                buffer.as_mut_ptr().cast(),
                length,
                &mut length,
            )
        };
        if status.is_err() {
            return None;
        }
        let text = unsafe { &*(buffer.as_ptr() as *const UNICODE_STRING) };
        if text.Buffer.is_null() || text.Length == 0 {
            return None;
        }
        let units = unsafe { std::slice::from_raw_parts(text.Buffer.0, text.Length as usize / 2) };
        Some(String::from_utf16_lossy(units))
    })();
    let _ = unsafe { CloseHandle(handle) };
    result
}

/// A packaged app's AUMID (`PackageFamily!App`), which stays the same across updates.
fn process_aumid(process_id: u32) -> Option<String> {
    let handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, process_id) }.ok()?;
    let result = (|| {
        let mut length = 0u32;
        if unsafe { GetApplicationUserModelId(handle, &mut length, None) } != ERROR_INSUFFICIENT_BUFFER
            || length == 0 || length > 4096
        {
            return None;
        }
        let mut buffer = vec![0u16; length as usize];
        if unsafe { GetApplicationUserModelId(handle, &mut length, Some(PWSTR(buffer.as_mut_ptr()))) }.0 != 0 {
            return None;
        }
        let id = String::from_utf16_lossy(&buffer[..(length as usize).saturating_sub(1)]);
        Some(id.trim().to_string()).filter(|id| !id.is_empty())
    })();
    let _ = unsafe { CloseHandle(handle) };
    result
}

struct VersionStrings {
    description: Option<String>,
    product: Option<String>,
    company: Option<String>,
}

impl VersionStrings {
    fn name(&self) -> Option<String> {
        match (&self.description, &self.product) {
            (Some(description), Some(product))
                if identifier_like(description) && !identifier_like(product) => Some(product.clone()),
            (Some(description), _) => Some(description.clone()),
            (None, product) => product.clone(),
        }
    }
}

fn file_version_strings(path: &str) -> Option<VersionStrings> {
    if path.is_empty() {
        return None;
    }
    let wide: Vec<u16> = path.encode_utf16().chain(std::iter::once(0)).collect();
    let path = PCWSTR(wide.as_ptr());
    unsafe {
        let size = GetFileVersionInfoSizeW(path, None);
        if size == 0 {
            return None;
        }
        let mut data = vec![0u8; size as usize];
        GetFileVersionInfoW(path, None, size, data.as_mut_ptr().cast()).ok()?;

        let mut value: *mut c_void = std::ptr::null_mut();
        let mut length = 0u32;
        // The first language/codepage pair names the string table; US English as a fallback.
        let table = if VerQueryValueW(
            data.as_ptr().cast(),
            w!("\\VarFileInfo\\Translation"),
            &mut value,
            &mut length,
        )
        .as_bool()
            && length >= 4
        {
            let pair = value as *const u16;
            format!("{:04x}{:04x}", *pair, *pair.add(1))
        } else {
            "040904b0".to_string()
        };
        let mut read = |field: &str| {
            let query: Vec<u16> = format!("\\StringFileInfo\\{table}\\{field}")
                .encode_utf16()
                .chain(std::iter::once(0))
                .collect();
            if !VerQueryValueW(data.as_ptr().cast(), PCWSTR(query.as_ptr()), &mut value, &mut length)
                .as_bool()
                || length == 0
            {
                return None;
            }
            let text = std::slice::from_raw_parts(value as *const u16, length as usize);
            let text = String::from_utf16_lossy(text);
            Some(text.trim_end_matches('\0').trim().to_string()).filter(|text| !text.is_empty())
        };
        Some(VersionStrings {
            description: read("FileDescription"),
            product: read("ProductName"),
            company: read("CompanyName"),
        })
    }
}

fn identifier_like(name: &str) -> bool {
    !name.contains(char::is_whitespace) && (name.contains('.') || name.contains('_'))
}

fn resolve_process_identity(hwnd: HWND, process_id: u32) -> (u32, String) {
    // A window class describes a UI surface, not the application that owns it. Without a
    // process identity (an empty path) this tick cannot safely enter history or rules.
    resolve_uwp_process(hwnd, process_id)
        .unwrap_or_else(|| (process_id, query_process_path(process_id).unwrap_or_default()))
}

fn resolve_uwp_process(hwnd: HWND, host_pid: u32) -> Option<(u32, String)> {
    let host_path = query_process_path(host_pid)?;
    let host_exe = file_name_from_path(&host_path);
    if !host_exe.eq_ignore_ascii_case("ApplicationFrameHost.exe") {
        return None;
    }

    if let Some(child_hwnd) = find_core_window_child(hwnd) {
        let child_pid = window_process_id(child_hwnd);
        if child_pid != 0 {
            if let Some(path) = query_process_path(child_pid) {
                return Some((child_pid, path));
            }
        }
    }

    let mut info = GUITHREADINFO {
        cbSize: std::mem::size_of::<GUITHREADINFO>() as u32,
        ..Default::default()
    };
    unsafe { GetGUIThreadInfo(0, &mut info) }.ok()?;

    let target = if info.hwndFocus.0.is_null() {
        info.hwndActive
    } else {
        info.hwndFocus
    };
    if target.0.is_null() {
        return None;
    }

    let gui_pid = window_process_id(target);
    if gui_pid == 0 || gui_pid == host_pid {
        return None;
    }

    query_process_path(gui_pid).map(|path| (gui_pid, path))
}

unsafe extern "system" fn enum_core_window(hwnd: HWND, lparam: LPARAM) -> BOOL {
    let found = unsafe { &mut *(lparam.0 as *mut Option<HWND>) };
    if class_name(hwnd).eq_ignore_ascii_case("Windows.UI.Core.CoreWindow") {
        *found = Some(hwnd);
        return false.into();
    }
    true.into()
}

fn find_core_window_child(parent: HWND) -> Option<HWND> {
    let mut found: Option<HWND> = None;
    // The return value only reports whether enumeration stopped early.
    let _ = unsafe {
        EnumChildWindows(
            Some(parent),
            Some(enum_core_window),
            LPARAM(&mut found as *mut Option<HWND> as isize),
        )
    };
    found
}

fn belongs_to_this_process(hwnd: HWND) -> bool {
    // WebView popups (menus, dropdowns) are a different process, owned by our window.
    let self_pid = std::process::id();
    let mut current = hwnd;
    for _ in 0..8 {
        if current.0.is_null() {
            return false;
        }
        if window_process_id(current) == self_pid {
            return true;
        }
        let owner = unsafe { GetWindow(current, GW_OWNER) }.unwrap_or_default();
        let parent = unsafe { GetAncestor(current, GA_PARENT) };
        let next = if !owner.0.is_null() && owner != current {
            owner
        } else if !parent.0.is_null() && parent != current {
            parent
        } else {
            return false;
        };
        current = next;
    }
    false
}

fn window_process_id(hwnd: HWND) -> u32 {
    let mut process_id = 0u32;
    unsafe { GetWindowThreadProcessId(hwnd, Some(&mut process_id)) };
    process_id
}

fn query_process_path(process_id: u32) -> Option<String> {
    let handle =
        unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, process_id) }.ok()?;
    let path = read_process_image_path(handle);
    let _ = unsafe { CloseHandle(handle) };
    path
}

fn read_process_image_path(handle: HANDLE) -> Option<String> {
    let mut buffer = vec![0u16; PROCESS_IMAGE_PATH_CHARS];
    let mut size = buffer.len() as u32;
    unsafe {
        QueryFullProcessImageNameW(
            handle,
            PROCESS_NAME_WIN32,
            PWSTR(buffer.as_mut_ptr()),
            &mut size,
        )
    }
    .ok()?;
    Some(String::from_utf16_lossy(&buffer[..size as usize]))
}

fn read_bounds(hwnd: HWND) -> Bounds {
    let mut rect = RECT::default();
    let dwm = unsafe {
        DwmGetWindowAttribute(
            hwnd,
            DWMWA_EXTENDED_FRAME_BOUNDS,
            (&mut rect as *mut RECT).cast(),
            std::mem::size_of::<RECT>() as u32,
        )
    };
    if dwm.is_err() {
        let _ = unsafe { GetWindowRect(hwnd, &mut rect) };
    }

    Bounds {
        x: rect.left as f64,
        y: rect.top as f64,
        width: (rect.right - rect.left).max(0) as f64,
        height: (rect.bottom - rect.top).max(0) as f64,
    }
}

fn is_cloaked(hwnd: HWND) -> bool {
    let mut cloaked = 0u32;
    let result = unsafe {
        DwmGetWindowAttribute(
            hwnd,
            DWMWA_CLOAKED,
            (&mut cloaked as *mut u32).cast(),
            std::mem::size_of::<u32>() as u32,
        )
    };
    result.is_ok() && cloaked != 0
}

fn file_name_from_path(path: &str) -> String {
    std::path::Path::new(path)
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("unknown-window")
        .to_owned()
}

fn class_name(hwnd: HWND) -> String {
    read_wide_string(|buffer| unsafe { GetClassNameW(hwnd, buffer) })
}

fn read_wide_string(read: impl FnOnce(&mut [u16]) -> i32) -> String {
    let mut buffer = vec![0u16; 512];
    let length = read(&mut buffer).max(0) as usize;
    String::from_utf16_lossy(&buffer[..length.min(buffer.len())])
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Set SUPERVISOR_PROBE_PID to a running packaged app's PID, then run this ignored test.
    #[test]
    #[ignore = "manual: checks the OS display name of a running packaged app"]
    fn manual_packaged_app_name() {
        let pid: u32 = std::env::var("SUPERVISOR_PROBE_PID").expect("pid").parse().expect("numeric pid");
        let aumid = process_aumid(pid).expect("packaged app");
        let name = package_display_name(&aumid).expect("package display name");
        println!("{aumid}");
        assert!(!identifier_like(&name), "{name}");
        println!("{name}");
    }

    /// Set SUPERVISOR_PROBE_PID to a running java/python app's PID, then run this ignored test.
    #[test]
    #[ignore = "manual: prints the identity of a running process"]
    fn manual_process_identity() {
        let pid: u32 = std::env::var("SUPERVISOR_PROBE_PID").expect("pid").parse().expect("numeric pid");
        let path = query_process_path(pid).expect("process path");
        let name = app_name_from_process_path(&path, "");
        let line = process_command_line(pid).expect("command line");
        let program = cached_program(&path, &name, pid);
        let script = host_script(&name, &line);
        let identity = windows_identity(&path, program.aumid.as_deref(), program.version.as_ref(), script.as_deref());
        println!("{line}\n{identity}");
    }

    /// Turns the display off for about two seconds, then back on:
    /// `cargo test manual_display_off_is_noticed -- --ignored`
    #[test]
    #[ignore = "manual: turns the display off for two seconds to see the flag flip"]
    fn manual_display_off_is_noticed() {
        use std::time::Duration;
        use windows::Win32::UI::Input::KeyboardAndMouse::{
            SendInput, INPUT, INPUT_MOUSE, MOUSEEVENTF_MOVE, MOUSEINPUT,
        };
        use windows::Win32::UI::WindowsAndMessaging::{SendMessageW, HWND_BROADCAST, SC_MONITORPOWER, WM_SYSCOMMAND};

        let monitor = |state: isize| unsafe {
            SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, Some(WPARAM(SC_MONITORPOWER as usize)), Some(LPARAM(state)))
        };
        assert!(!display_off(), "the display should start on");
        std::thread::sleep(Duration::from_secs(1));
        monitor(2);
        std::thread::sleep(Duration::from_secs(2));
        let noticed_off = DISPLAY_OFF.load(Ordering::Relaxed);
        monitor(-1);
        // A mouse move wakes the display where the message alone does not.
        let mut input = INPUT { r#type: INPUT_MOUSE, ..Default::default() };
        input.Anonymous.mi = MOUSEINPUT { dx: 1, dy: 0, dwFlags: MOUSEEVENTF_MOVE, ..Default::default() };
        unsafe { SendInput(&[input], std::mem::size_of::<INPUT>() as i32) };
        std::thread::sleep(Duration::from_secs(2));
        assert!(noticed_off, "the listener never heard the display go off");
        assert!(!display_off(), "the listener never heard the display come back");
    }

    #[test]
    fn a_closed_window_gives_way_to_the_desktop() {
        let samples = AtomicU32::new(0);
        let gone = [true, true, false, true, true, true, true];
        assert_eq!(gone.map(|gone| left_for_the_desktop(&samples, gone)), [false, false, false, false, false, true, true]);
        assert!(!on_screen(HWND(std::ptr::null_mut())));

        let desktop = desktop_sample(String::new(), crate::activity::capture_permissions(), None).expect("a desktop");
        assert_eq!(desktop.app_name.to_lowercase(), "explorer");
        assert!(!desktop.shell_surface);
    }

    #[test]
    fn this_process_has_an_unpackaged_identity_and_a_readable_command_line() {
        let pid = std::process::id();
        let path = query_process_path(pid).expect("own path");
        let line = process_command_line(pid).expect("own command line");
        assert!(!line.is_empty());
        let name = app_name_from_process_path(&path, "");
        let program = cached_program(&path, &name, pid);
        assert_eq!(program.aumid, None);
        let identity = windows_identity(&path, None, program.version.as_ref(), None);
        assert_eq!(identity, crate::app_identity::fallback_identity(&path, &name), "{:?}", program.version);
    }

    #[test]
    fn system_apps_dir_is_a_real_folder_holding_shell_programs() {
        let dir = system_apps_dir().expect("Windows folder");
        let has_program = std::fs::read_dir(dir)
            .expect("read SystemApps")
            .filter_map(Result::ok)
            .filter_map(|package| std::fs::read_dir(package.path()).ok())
            .flatten()
            .filter_map(Result::ok)
            .any(|file| {
                let path = file.path().to_string_lossy().into_owned();
                path.to_ascii_lowercase().ends_with(".exe") && is_inside_dir(&path, dir)
            });
        assert!(has_program, "no programs found under {dir}");
    }
}
