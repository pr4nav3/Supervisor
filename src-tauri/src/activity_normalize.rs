//! Pure normalization and surface classification for activity samples (all platforms).

use crate::app_identity::file_stem;

/// Zero-width spaces and bidi marks: macOS app names carry a leading U+200E ("‎WhatsApp").
/// The zero-width joiner stays: it holds emoji sequences together.
const ZERO_WIDTH_CHARS: [char; 5] = ['\u{200b}', '\u{200c}', '\u{200e}', '\u{200f}', '\u{feff}'];

/// Every browser `website::BROWSERS` knows that puts its name after the page's. A key matches
/// any program name containing it ("firefox" is also "Firefox Developer Edition"). Safari puts
/// nothing after the page title.
const BROWSER_EXE_SUFFIXES: &[(&str, &[&str])] = &[
    ("chrome", &[" - Google Chrome", " — Google Chrome"]),
    ("chromium", &[" - Chromium", " — Chromium"]),
    (
        // "msedge" on Windows; the macOS app is "Microsoft Edge".
        "edge",
        &[
            " - Microsoft Edge",
            " — Microsoft Edge",
            " - Microsoft\u{200B} Edge",
            " — Microsoft\u{200B} Edge",
        ],
    ),
    (
        "firefox",
        &[
            " — Mozilla Firefox",
            " - Mozilla Firefox",
            " — Firefox Developer Edition",
            " - Firefox Developer Edition",
            " — Firefox Nightly",
            " - Firefox Nightly",
        ],
    ),
    ("librewolf", &[" — LibreWolf", " - LibreWolf"]),
    ("waterfox", &[" — Waterfox", " - Waterfox"]),
    ("floorp", &[" — Floorp", " - Floorp"]),
    ("zen", &[" — Zen Browser", " - Zen Browser"]),
    ("brave", &[" - Brave", " — Brave"]),
    ("opera", &[" - Opera", " — Opera", " - Opera GX", " — Opera GX"]),
    ("arc", &[" - Arc", " — Arc"]),
    ("vivaldi", &[" - Vivaldi", " — Vivaldi"]),
    ("duckduckgo", &[" - DuckDuckGo", " — DuckDuckGo"]),
    ("orion", &[" - Orion", " — Orion"]),
];

/// "New Tab" stays: attribution recognizes it as a browser page.
const PLACEHOLDER_TITLES: &[&str] = &["", "untitled", "about:blank"];

/// The window class File Explorer folder windows have used for decades. Every other top-level
/// window owned by explorer.exe is shell UI: desktop, taskbar, Alt-Tab, tray, Run dialog.
const FILE_EXPLORER_WINDOW_CLASS: &str = "CabinetWClass";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ForegroundDisposition {
    Sample,
    /// Shell UI (Start, Search, Alt-Tab, taskbar...): the session keeps the previous window.
    ShellSurface,
    NoSample,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RawForegroundIdentity {
    pub exe_name: String,
    pub window_class: String,
    pub window_title: String,
    /// The process runs from `<Windows>\SystemApps`, where Windows installs its shell UI
    /// (Start, Search, notification center, touch keyboard, system dialogs).
    pub is_system_app: bool,
    pub is_system_shell: bool,
    /// The console display is off (power timeout, Win+L without a lock, the screen's own
    /// button). Nobody can see the window in front, so it earns nothing, like the lock screen.
    pub display_off: bool,
    /// Nobody can see the window: cloaked while a packaged app switches, minimized with its
    /// button, or hidden (Arc's sign-in does this). Like the desktop, the window the user came
    /// from keeps the time, instead of writing the minutes off as unknown.
    pub unseen: bool,
}

pub fn classify_foreground_surface(identity: &RawForegroundIdentity) -> ForegroundDisposition {
    let exe = file_stem(&identity.exe_name).to_ascii_lowercase();
    let class = identity.window_class.as_str();
    let title = normalize_title_text(&identity.window_title);

    if identity.display_off {
        return ForegroundDisposition::NoSample;
    }

    if identity.exe_name.is_empty() && title.is_none() && class.is_empty() {
        return ForegroundDisposition::NoSample;
    }

    if exe == "lockapp" || exe == "logonui" || exe == "credentialuibroker" {
        return ForegroundDisposition::NoSample;
    }

    if identity.unseen {
        return ForegroundDisposition::ShellSurface;
    }

    // ShellHost is a Windows shell process under System32, outside SystemApps.
    if exe == "shellhost" && identity.is_system_shell {
        return ForegroundDisposition::ShellSurface;
    }

    if identity.is_system_app {
        return ForegroundDisposition::ShellSurface;
    }

    if exe == "explorer" && !class.eq_ignore_ascii_case(FILE_EXPLORER_WINDOW_CLASS) {
        return ForegroundDisposition::ShellSurface;
    }

    if exe == "applicationframehost" {
        // A Store-app frame whose app could not be resolved. Every Store app shares this host,
        // so crediting it would mix them up; the window the user came from keeps the time.
        return ForegroundDisposition::ShellSurface;
    }

    ForegroundDisposition::Sample
}

/// macOS system UI runs from the CoreServices folder. Finder folders stay real windows.
#[cfg_attr(target_os = "windows", allow(dead_code))]
pub fn classify_macos_surface(app_path: &str, core_services: &str) -> ForegroundDisposition {
    let at = |bundle: &str| {
        let dir = format!("{}/{bundle}", core_services.trim_end_matches('/'));
        app_path.eq_ignore_ascii_case(&dir) || is_inside_dir(app_path, &dir)
    };
    if !is_inside_dir(app_path, core_services) || at("Applications") {
        return ForegroundDisposition::Sample;
    }
    if at("loginwindow.app") {
        return ForegroundDisposition::NoSample;
    }
    // A Finder window is a folder: the desktop itself has no window and never gets here.
    // Without Screen Recording or Accessibility its title cannot be read, so the title must
    // not decide.
    if at("Finder.app") {
        return ForegroundDisposition::Sample;
    }
    ForegroundDisposition::ShellSurface
}

/// Case-insensitive "is `path` inside `dir`", as Windows and macOS paths are.
pub fn is_inside_dir(path: &str, dir: &str) -> bool {
    let dir = dir.trim_end_matches(['\\', '/']);
    path.len() > dir.len()
        && path.is_char_boundary(dir.len())
        && path[..dir.len()].eq_ignore_ascii_case(dir)
        && path[dir.len()..].starts_with(['\\', '/'])
}

pub fn normalize_title_text(raw: &str) -> Option<String> {
    let cleaned = strip_zero_width(raw);
    let stripped = cleaned.trim();
    if stripped.is_empty() {
        return None;
    }
    let lower = stripped.to_ascii_lowercase();
    if PLACEHOLDER_TITLES.iter().any(|placeholder| *placeholder == lower) {
        return None;
    }
    Some(stripped.to_owned())
}

/// The page's own title. One that comes out blank or a placeholder once the browser's name is
/// off stays whole.
pub fn normalize_title_for_browser(exe_name: &str, raw_title: &str) -> Option<String> {
    let base = normalize_title_text(raw_title)?;
    let mut without_suffix = strip_browser_suffix_for_exe(exe_name, &base);
    if file_stem(exe_name).eq_ignore_ascii_case("msedge") {
        without_suffix = strip_edge_tab_count(&without_suffix).to_owned();
    }
    normalize_title_text(&strip_browser_profile_segment(&without_suffix)).or(Some(base))
}

fn strip_browser_suffix_for_exe(exe_name: &str, title: &str) -> String {
    let exe_key = file_stem(exe_name).to_ascii_lowercase();
    let normalized_title = strip_zero_width(title);

    for (browser_key, suffixes) in BROWSER_EXE_SUFFIXES {
        if exe_key != *browser_key && !exe_key.contains(browser_key) {
            continue;
        }
        for suffix in *suffixes {
            let normalized_suffix = strip_zero_width(suffix);
            if let Some(prefix) = normalized_title.strip_suffix(normalized_suffix.as_str()) {
                return prefix.trim_end().to_owned();
            }
            // macOS Chromium browsers add the profile after the name with an en dash:
            // "YouTube - Google Chrome – Alex (Work)".
            if let Some(index) = normalized_title.rfind(normalized_suffix.as_str()) {
                let rest = &normalized_title[index + normalized_suffix.len()..];
                if rest.starts_with(" – ") || rest.starts_with(" - ") {
                    return normalized_title[..index].trim_end().to_owned();
                }
            }
        }
        if let Some(stripped) = strip_profile_browser_suffix(&normalized_title, browser_key) {
            return stripped;
        }
    }

    normalized_title.trim().to_owned()
}

/// Edge counts the window's other tabs after the page's title, then may name the profile:
/// "Me at the zoo - YouTube and 3 more pages - Personal".
fn strip_edge_tab_count(title: &str) -> &str {
    let Some(at) = title.rfind(" and ") else { return title };
    let rest = title[at + " and ".len()..].trim_start_matches(|c: char| c.is_ascii_digit());
    let counted = title.as_bytes().get(at + " and ".len()).is_some_and(u8::is_ascii_digit);
    let profile = rest.strip_prefix(" more pages").or_else(|| rest.strip_prefix(" more page"));
    match profile {
        Some(profile) if counted && (profile.is_empty() || profile.starts_with(" - ")) => &title[..at],
        _ => title,
    }
}

fn strip_browser_profile_segment(title: &str) -> String {
    const MARKER: &str = " - Profile ";
    if let Some(idx) = title.rfind(MARKER) {
        return title[..idx].trim_end().to_owned();
    }
    title.to_owned()
}

fn strip_profile_browser_suffix(title: &str, browser_key: &str) -> Option<String> {
    let edge_markers = [
        " - Microsoft Edge",
        " — Microsoft Edge",
        " - Microsoft\u{200B} Edge",
        " — Microsoft\u{200B} Edge",
    ];
    let chrome_markers = [" - Google Chrome", " — Google Chrome"];

    let markers: &[&str] = if browser_key == "edge" {
        &edge_markers
    } else if browser_key == "chrome" {
        &chrome_markers
    } else {
        return None;
    };

    for marker in markers {
        let normalized_marker = strip_zero_width(marker);
        if let Some(idx) = title.rfind(normalized_marker.as_str()) {
            let prefix = title[..idx].trim_end();
            if prefix.contains(" - Profile ") || prefix.contains(" — Profile ") {
                return Some(prefix.to_owned());
            }
        }
    }
    None
}

/// The program a window belongs to as the user knows it: Steam draws its store and library from
/// a helper of its own, "Steam Client WebHelper", which a rule for Steam would never catch.
pub fn main_program(path: &str) -> String {
    match path.to_ascii_lowercase().find(r"\bin\cef\") {
        Some(at) if file_stem(path).eq_ignore_ascii_case("steamwebhelper") => format!(r"{}\steam.exe", &path[..at]),
        _ => path.to_owned(),
    }
}

pub fn app_name_from_process_path(path: &str, fallback_class: &str) -> String {
    let stem = file_stem(path.trim());
    if !stem.is_empty() {
        return stem.to_owned();
    }

    if !fallback_class.is_empty() {
        return fallback_class.to_owned();
    }

    "unknown-window".to_owned()
}

pub fn idle_elapsed_seconds(last_input_tick: u32, now_tick: u32) -> f64 {
    let elapsed_ms = now_tick.wrapping_sub(last_input_tick);
    round_seconds(f64::from(elapsed_ms) / 1000.0)
}

pub fn round_seconds(seconds: f64) -> f64 {
    (seconds * 10.0).round() / 10.0
}

/// The name people know an app by: the exe's own description, with every shell as "Terminal".
pub fn app_label(app_name: &str, description: Option<&str>) -> String {
    const TERMINALS: &[&str] = &[
        "cmd", "powershell", "pwsh", "windowsterminal", "wt", "conhost", "openconsole", "terminal",
    ];
    let stem = file_stem(app_name).to_ascii_lowercase();
    if TERMINALS.contains(&stem.as_str()) {
        return "Terminal".to_string();
    }
    // Opera's program description is "Opera Internet Browser"; nobody calls it that.
    if stem == "opera" {
        return "Opera".to_string();
    }
    description
        .map(str::trim)
        .filter(|description| !description.is_empty())
        .unwrap_or(app_name)
        .to_string()
}

pub fn strip_zero_width(value: &str) -> String {
    value
        .chars()
        .filter(|ch| !ZERO_WIDTH_CHARS.contains(ch))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn placeholder_titles_become_none() {
        assert_eq!(normalize_title_text("   "), None);
        assert_eq!(normalize_title_text("about:blank"), None);
        assert_eq!(normalize_title_text("New Tab").as_deref(), Some("New Tab"));
    }

    #[test]
    fn strips_chrome_and_edge_suffixes() {
        assert_eq!(
            normalize_title_for_browser("chrome.exe", "Plan.md - Google Chrome"),
            Some("Plan.md".to_string())
        );
        assert_eq!(
            normalize_title_for_browser("msedge.exe", "Docs — Microsoft\u{200B} Edge"),
            Some("Docs".to_string())
        );
        assert_eq!(
            normalize_title_for_browser(
                "msedge.exe",
                "Inbox - Profile 1 - Microsoft Edge",
            ),
            Some("Inbox".to_string())
        );
        assert_eq!(normalize_title_for_browser("chromium.exe", "Plan.md - Chromium").as_deref(), Some("Plan.md"));
        assert_eq!(normalize_title_for_browser("firefox.exe", "Docs — Firefox Developer Edition").as_deref(), Some("Docs"));
        assert_eq!(normalize_title_for_browser("librewolf.exe", "Docs — LibreWolf").as_deref(), Some("Docs"));
        assert_eq!(normalize_title_for_browser("vivaldi.exe", "Docs - Vivaldi").as_deref(), Some("Docs"));
        // Nothing left but a placeholder: the title stays whole.
        assert_eq!(normalize_title_for_browser("chrome.exe", "Untitled - Google Chrome").as_deref(), Some("Untitled - Google Chrome"));
    }

    #[test]
    fn an_edge_new_tab_is_one_whatever_its_profile_is_called() {
        for raw in [
            "New tab - Microsoft\u{200B} Edge",
            "New tab - Profile 1 - Microsoft\u{200B} Edge",
            "New tab - Profile - Microsoft\u{200B} Edge",
            "New tab - Work - Microsoft\u{200B} Edge",
        ] {
            let title = normalize_title_for_browser("msedge.exe", raw).expect("a title");
            assert!(crate::website::is_new_tab_title(&title), "{raw} -> {title}");
        }
    }

    #[test]
    fn edge_counting_its_other_tabs_leaves_the_page_title() {
        let edge = |raw: &str| normalize_title_for_browser("msedge.exe", raw);
        for raw in [
            "Me at the zoo - YouTube and 1 more page - Microsoft\u{200B} Edge",
            "Me at the zoo - YouTube and 12 more pages - Profile 1 - Microsoft\u{200B} Edge",
            "Me at the zoo - YouTube and 3 more pages - Personal - Microsoft\u{200B} Edge",
        ] {
            assert_eq!(edge(raw).as_deref(), Some("Me at the zoo - YouTube"), "{raw}");
        }
        // The page's own words stay.
        let own = "Tips and 3 more pages of notes - Microsoft\u{200B} Edge";
        assert_eq!(edge(own).as_deref(), Some("Tips and 3 more pages of notes"));
        assert_eq!(
            normalize_title_for_browser("chrome.exe", "Notes and 2 more pages - Google Chrome").as_deref(),
            Some("Notes and 2 more pages")
        );
    }

    #[test]
    fn strips_macos_browser_names_and_profiles() {
        // Titles as the macOS Accessibility API reports them, with the app names macOS uses.
        assert_eq!(
            normalize_title_for_browser("Google Chrome", "YouTube - Google Chrome – Alex (Work)").as_deref(),
            Some("YouTube")
        );
        assert_eq!(
            normalize_title_for_browser("Google Chrome", "New Tab - Google Chrome – Alex (Work)").as_deref(),
            Some("New Tab")
        );
        assert_eq!(normalize_title_for_browser("Microsoft Edge", "Inbox - Microsoft Edge").as_deref(), Some("Inbox"));
        assert_eq!(normalize_title_for_browser("Brave Browser", "Rust - Brave").as_deref(), Some("Rust"));
        assert_eq!(normalize_title_for_browser("Firefox", "Docs — Mozilla Firefox").as_deref(), Some("Docs"));
        assert_eq!(
            normalize_title_for_browser("Firefox Developer Edition", "Docs — Firefox Developer Edition").as_deref(),
            Some("Docs")
        );
        // Safari puts nothing after the page title.
        assert_eq!(normalize_title_for_browser("Safari", "Start Page").as_deref(), Some("Start Page"));
        // A page whose own title mentions the browser keeps it.
        assert_eq!(
            normalize_title_for_browser("Google Chrome", "Why Google Chrome is slow - Google Chrome").as_deref(),
            Some("Why Google Chrome is slow")
        );
    }

    fn identity(exe: &str, class: &str, title: &str, is_system_app: bool) -> RawForegroundIdentity {
        RawForegroundIdentity {
            exe_name: exe.to_string(),
            window_class: class.to_string(),
            window_title: title.to_string(),
            is_system_app,
            is_system_shell: exe.eq_ignore_ascii_case("ShellHost.exe"),
            display_off: false,
            unseen: false,
        }
    }

    #[test]
    fn a_dark_display_records_nothing_whatever_is_in_front() {
        let mut code = identity("Code.exe", "Chrome_WidgetWin_1", "main.rs", false);
        assert_eq!(classify_foreground_surface(&code), ForegroundDisposition::Sample);
        code.display_off = true;
        assert_eq!(classify_foreground_surface(&code), ForegroundDisposition::NoSample);
    }

    #[test]
    fn explorer_shell_windows_are_shell_surfaces_but_folders_are_not() {
        for class in ["WorkerW", "Shell_TrayWnd", "XamlExplorerHostIslandWindow", "SomeFutureClass"] {
            assert_eq!(
                classify_foreground_surface(&identity("explorer.exe", class, "", false)),
                ForegroundDisposition::ShellSurface,
                "{class}"
            );
        }
        assert_eq!(
            classify_foreground_surface(&identity("Explorer.EXE", "CabinetWClass", "Downloads", false)),
            ForegroundDisposition::Sample
        );
    }

    #[test]
    fn system_apps_are_shell_surfaces_whatever_their_name() {
        for exe in ["SearchHost.exe", "StartMenuExperienceHost.exe", "RenamedIn2030.exe"] {
            assert_eq!(
                classify_foreground_surface(&identity(exe, "Windows.UI.Core.CoreWindow", "", true)),
                ForegroundDisposition::ShellSurface,
                "{exe}"
            );
        }
        assert_eq!(
            classify_foreground_surface(&identity("ShellHost.exe", "ShellHost", "", false)),
            ForegroundDisposition::ShellSurface
        );
        let mut unrelated = identity("ShellHost.exe", "AppWindow", "Work", false);
        unrelated.is_system_shell = false;
        assert_eq!(classify_foreground_surface(&unrelated), ForegroundDisposition::Sample);
    }

    #[test]
    fn store_apps_are_not_hidden_by_their_window_class() {
        assert_eq!(
            classify_foreground_surface(&identity("Spotify.exe", "Windows.UI.Core.CoreWindow", "Spotify", false)),
            ForegroundDisposition::Sample
        );
    }

    #[test]
    fn an_unresolved_store_app_frame_is_never_credited() {
        for title in ["", "Calculator", "Settings"] {
            assert_eq!(
                classify_foreground_surface(&identity("ApplicationFrameHost.exe", "ApplicationFrameWindow", title, false)),
                ForegroundDisposition::ShellSurface,
                "{title}"
            );
        }
    }

    #[test]
    fn a_window_nobody_can_see_keeps_the_previous_one_but_never_hides_a_locked_or_dark_screen() {
        let mut code = identity("Code.exe", "Chrome_WidgetWin_1", "main.rs", false);
        code.unseen = true;
        assert_eq!(classify_foreground_surface(&code), ForegroundDisposition::ShellSurface);
        code.display_off = true;
        assert_eq!(classify_foreground_surface(&code), ForegroundDisposition::NoSample);
        for exe in ["LockApp.exe", "LogonUI.exe"] {
            let mut lock = identity(exe, "Windows.UI.Core.CoreWindow", "", true);
            lock.unseen = true;
            assert_eq!(classify_foreground_surface(&lock), ForegroundDisposition::NoSample, "{exe}");
        }
    }

    #[test]
    fn lock_screen_is_no_sample() {
        assert_eq!(
            classify_foreground_surface(&identity("LockApp.exe", "Windows.UI.Core.CoreWindow", "", true)),
            ForegroundDisposition::NoSample
        );
    }

    #[test]
    fn macos_system_ui_is_a_shell_surface_but_apps_and_finder_folders_are_not() {
        let core = "/System/Library/CoreServices";
        let classify = |path: &str| classify_macos_surface(path, core);
        assert_eq!(classify("/System/Library/CoreServices/Dock.app"), ForegroundDisposition::ShellSurface);
        // A folder window, whether or not its title can be read: never the previous app's time.
        assert_eq!(classify("/System/Library/CoreServices/Finder.app"), ForegroundDisposition::Sample);
        assert_eq!(classify("/System/Library/CoreServices/loginwindow.app"), ForegroundDisposition::NoSample);
        assert_eq!(classify("/Applications/Safari.app"), ForegroundDisposition::Sample);
    }

    #[test]
    fn inside_dir_matches_whole_folder_names_only() {
        let apps = r"C:\WINDOWS\SystemApps";
        assert!(is_inside_dir(r"c:\windows\systemapps\Search\SearchHost.exe", apps));
        assert!(is_inside_dir(r"C:\WINDOWS\SystemApps\x.exe", r"C:\Windows\SystemApps\"));
        assert!(!is_inside_dir(r"C:\WINDOWS\SystemAppsX\x.exe", apps));
        assert!(!is_inside_dir(r"C:\WINDOWS\SystemApps", apps));
        assert!(!is_inside_dir(r"C:\Program Files\app.exe", apps));
    }

    #[test]
    fn idle_tick_wraparound_uses_wrapping_sub() {
        // Input 1 s before the 49.7-day tick counter wrapped, read 47 s after it.
        assert_eq!(idle_elapsed_seconds(0xffff_fc18, 47_000), 48.0);
    }

    #[test]
    fn app_name_never_empty_with_class_fallback() {
        assert_eq!(
            app_name_from_process_path("", "TaskManagerWindow"),
            "TaskManagerWindow"
        );
        assert_eq!(
            app_name_from_process_path("", ""),
            "unknown-window"
        );
    }

    #[test]
    fn app_label_prefers_the_description_and_names_shells_terminal() {
        assert_eq!(app_label("Code", Some("Visual Studio Code")), "Visual Studio Code");
        assert_eq!(app_label("cmd", Some("Windows Command Processor")), "Terminal");
        assert_eq!(app_label("Thorium", Some("  ")), "Thorium");
        assert_eq!(app_label("opera.exe", Some("Opera Internet Browser")), "Opera");
    }

    #[test]
    fn steams_window_is_steam_not_its_web_helper() {
        assert_eq!(
            main_program(r"C:\Program Files (x86)\Steam\bin\cef\cef.win64\steamwebhelper.exe"),
            r"C:\Program Files (x86)\Steam\steam.exe"
        );
        assert_eq!(main_program(r"C:\Apps\bin\cef\Code.exe"), r"C:\Apps\bin\cef\Code.exe");
    }
}
