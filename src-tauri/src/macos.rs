//! macOS system calls, all through maintained bindings (objc2 family, libc, mach2).
//! Type-checked from Windows with `cargo check --target aarch64-apple-darwin` in a scratch
//! crate; see notes/plans/mac-handoff.md for what still needs a real Mac.

use std::ffi::CString;
use std::sync::OnceLock;

use crate::activity::Bounds;

pub fn screen_recording_granted() -> bool {
    objc2_core_graphics::CGPreflightScreenCaptureAccess()
}

pub fn idle_seconds() -> Option<f64> {
    use objc2_core_graphics::{CGEventSource, CGEventSourceStateID, CGEventType};

    // kCGAnyInputEventType is a C macro, `(CGEventType)(~0)`, so the bindings cannot export it.
    let any_input = CGEventType(!0);
    let seconds =
        CGEventSource::seconds_since_last_event_type(CGEventSourceStateID::HIDSystemState, any_input);
    seconds.is_finite().then_some(seconds)
}

/// The bundle identifier ("com.microsoft.VSCode") of the app bundle at `path`. It survives
/// renames and updates, unlike the app's display name. Read once per path: it runs every tick.
pub fn bundle_identifier(path: &str) -> Option<String> {
    use objc2_foundation::{NSBundle, NSString};
    use std::collections::HashMap;
    use std::sync::Mutex;

    static CACHE: OnceLock<Mutex<HashMap<String, Option<String>>>> = OnceLock::new();
    if path.is_empty() {
        return None;
    }
    let mut cache = CACHE.get_or_init(Default::default).lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Some(id) = cache.get(path) {
        return id.clone();
    }
    let id = NSBundle::bundleWithPath(&NSString::from_str(path))
        .and_then(|bundle| bundle.bundleIdentifier())
        .map(|id| id.to_string().trim().to_string())
        .filter(|id| !id.is_empty());
    if cache.len() >= 256 {
        cache.clear();
    }
    cache.insert(path.to_string(), id.clone());
    id
}

/// The app macOS considers in front, even when it has no window on screen (its last window
/// closed, all minimized, or the desktop clicked): pid, name, bundle path.
pub fn frontmost_app() -> Option<(u64, String, std::path::PathBuf)> {
    use objc2_app_kit::NSWorkspace;

    let app = NSWorkspace::sharedWorkspace().frontmostApplication()?;
    let pid = u64::try_from(app.processIdentifier()).ok()?;
    let name = app.localizedName().map(|name| name.to_string()).unwrap_or_default();
    let path = app
        .bundleURL()
        .and_then(|url| url.path())
        .map(|path| std::path::PathBuf::from(path.to_string()))
        .unwrap_or_default();
    Some((pid, name, path))
}

/// Whether the window with this number can be seen: open, not minimized, and on the Space in front.
pub fn window_on_screen(number: u32) -> bool {
    use objc2_core_graphics::{CGWindowListCreate, CGWindowListOption};

    let Some(windows) = CGWindowListCreate(CGWindowListOption::OptionOnScreenOnly, 0) else {
        return true;
    };
    // SAFETY: the index is in range. The array holds the numbers themselves, not objects.
    (0..windows.count()).any(|at| unsafe { windows.value_at_index(at) } as usize == number as usize)
}

/// Where the window with this number is, in the same points as `display_bounds`.
pub fn window_bounds(number: u32) -> Option<Bounds> {
    use objc2_core_foundation::{CFDictionary, CFString, CFType, CGRect};
    use objc2_core_graphics::{
        kCGWindowBounds, CGRectMakeWithDictionaryRepresentation, CGWindowListCopyWindowInfo, CGWindowListOption,
    };

    let windows = CGWindowListCopyWindowInfo(CGWindowListOption::OptionIncludingWindow, number)?;
    if windows.count() == 0 {
        return None;
    }
    let mut rect = CGRect::default();
    // SAFETY: the list holds a CFDictionary per window, with CFString keys and CF values, and
    // the rectangle written to is a local.
    let read = unsafe {
        let window = &*windows.value_at_index(0).cast::<CFDictionary<CFString, CFType>>();
        let bounds = window.get(kCGWindowBounds)?;
        CGRectMakeWithDictionaryRepresentation(bounds.downcast_ref::<CFDictionary>(), &mut rect)
    };
    read.then(|| rect.into())
}

/// Every display in use, menu bar and Dock included.
pub fn display_bounds() -> Vec<Bounds> {
    active_displays().into_iter().map(|display| objc2_core_graphics::CGDisplayBounds(display).into()).collect()
}

impl From<objc2_core_foundation::CGRect> for Bounds {
    fn from(rect: objc2_core_foundation::CGRect) -> Self {
        Self { x: rect.origin.x, y: rect.origin.y, width: rect.size.width, height: rect.size.height }
    }
}

/// Nobody is at this Mac: the lock screen is up, another user has the console (fast user
/// switching), or the display is asleep without a lock ("require password" set to later than
/// immediately). Like the Windows lock screen, each records nothing; the front window would
/// otherwise earn focused time for hours.
pub fn screen_locked() -> bool {
    use objc2_core_foundation::{CFBoolean, CFString};

    let Some(session) = objc2_core_graphics::CGSessionCopyCurrentDictionary() else {
        return false;
    };
    // SAFETY: a CFDictionary from CoreGraphics; the key and value are CF types.
    let session: &objc2_core_foundation::CFDictionary<CFString, objc2_core_foundation::CFType> =
        unsafe { &*(&*session as *const objc2_core_foundation::CFDictionary).cast() };
    let flag = |name: &'static str| {
        session
            .get(&CFString::from_static_str(name))
            .and_then(|value| value.downcast_ref::<CFBoolean>().map(CFBoolean::value))
    };
    flag("CGSSessionScreenIsLocked").unwrap_or(false)
        || flag("kCGSSessionOnConsoleKey") == Some(false)
        || display_asleep()
}

/// Every display is asleep. One asleep among several (a laptop lid closed while an external
/// screen is in use) is not nobody at the Mac.
fn display_asleep() -> bool {
    use objc2_core_graphics::{CGDisplayIsAsleep, CGMainDisplayID};

    let displays = active_displays();
    if displays.is_empty() {
        return CGDisplayIsAsleep(CGMainDisplayID());
    }
    displays.into_iter().all(CGDisplayIsAsleep)
}

fn active_displays() -> Vec<u32> {
    use objc2_core_graphics::{CGError, CGGetActiveDisplayList};

    let mut displays = [0u32; 16];
    let mut count = 0u32;
    // SAFETY: the pointers are to locals of the sizes given.
    let status = unsafe { CGGetActiveDisplayList(16, displays.as_mut_ptr(), &mut count) };
    if status != CGError::Success {
        return Vec::new();
    }
    displays[..count.min(16) as usize].to_vec()
}

/// A display's usable area (no menu bar, no Dock): in points, origin at the top left of the
/// main display, as window positions are given.
pub struct ScreenArea {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

/// The usable area of the display the pointer is on: where the user is looking, which is where
/// a card belongs. Points throughout, so two displays at different scales never mix. Main
/// thread only (AppKit's screen list); `None` elsewhere.
pub fn work_area_under_pointer() -> Option<ScreenArea> {
    use objc2_app_kit::{NSEvent, NSScreen};

    let mtm = objc2::MainThreadMarker::new()?;
    let point = NSEvent::mouseLocation();
    let screens = NSScreen::screens(mtm);
    // The first screen is the one with the menu bar; its frame starts at the origin.
    let main_height = screens.firstObject()?.frame().size.height;
    // mouseLocation's y runs from 1 to the screen's height, not 0 to height - 1, so the top
    // row of a screen is y == origin.y + height (NSMouseInRect's rule for unflipped points).
    let under_pointer = screens.iter().position(|screen| {
        let frame = screen.frame();
        point.x >= frame.origin.x
            && point.x < frame.origin.x + frame.size.width
            && point.y > frame.origin.y
            && point.y <= frame.origin.y + frame.size.height
    });
    let screen = screens.objectAtIndex(under_pointer.unwrap_or(0));
    let visible = screen.visibleFrame();
    Some(ScreenArea {
        x: visible.origin.x,
        y: main_height - (visible.origin.y + visible.size.height),
        width: visible.size.width,
        height: visible.size.height,
    })
}

/// `/System/Library/CoreServices` as macOS reports it: home of the Dock, Spotlight,
/// Notification Center, Control Center, Finder, and the login window.
pub fn core_services_dir() -> Option<&'static str> {
    static DIR: OnceLock<Option<String>> = OnceLock::new();
    DIR.get_or_init(|| {
        use objc2_foundation::{
            NSSearchPathDirectory, NSSearchPathDomainMask, NSSearchPathForDirectoriesInDomains,
        };

        NSSearchPathForDirectoriesInDomains(
            NSSearchPathDirectory::CoreServiceDirectory,
            NSSearchPathDomainMask::SystemDomainMask,
            true,
        )
        .firstObject()
        .map(|path| path.to_string())
    })
    .as_deref()
}

pub fn total_ram_bytes() -> Option<u64> {
    sysctl_u64("hw.memsize")
}

/// The kernel's dispatch levels: 1 normal, 2 warning, 4 critical. None if it does not report it.
pub fn memory_pressure_level() -> Option<u32> {
    sysctl_u32("kern.memorystatus_vm_pressure_level")
}

/// Memory macOS can hand out without swapping: free plus inactive (reclaimable cache) pages,
/// minus speculative pages, which are already counted as free. This is not Windows ullAvailPhys.
pub fn available_ram_bytes() -> Option<u64> {
    let stats = vm_statistics()?;
    let page_size = sysctl_u64("hw.pagesize")?;
    let pages = u64::from(stats.free_count) + u64::from(stats.inactive_count)
        - u64::from(stats.speculative_count).min(u64::from(stats.free_count));
    Some(pages.saturating_mul(page_size))
}

/// Memory macOS can hand out by dropping what it can read again: free pages, cached files and
/// what apps marked as purgeable. Unlike `available_ram_bytes` it leaves out what idle apps hold,
/// which has to be compressed or swapped out first.
pub fn droppable_ram_bytes() -> Option<u64> {
    let stats = vm_statistics()?;
    let pages = droppable_pages(
        stats.free_count.into(),
        stats.speculative_count.into(),
        stats.external_page_count.into(),
        stats.purgeable_count.into(),
    );
    Some(pages.saturating_mul(sysctl_u64("hw.pagesize")?))
}

/// No page counts twice. Speculative pages are file pages read ahead: `free` and `file_backed`
/// both hold them, so they are taken off once. Purgeable pages are apps' own memory, never a file's.
fn droppable_pages(free: u64, speculative: u64, file_backed: u64, purgeable: u64) -> u64 {
    free.saturating_sub(speculative) + file_backed + purgeable
}

fn vm_statistics() -> Option<libc::vm_statistics64> {
    #[allow(deprecated)]
    let host = unsafe { libc::mach_host_self() };
    let mut stats: libc::vm_statistics64 = unsafe { std::mem::zeroed() };
    let mut count = libc::HOST_VM_INFO64_COUNT;
    let status = unsafe {
        libc::host_statistics64(
            host,
            libc::HOST_VM_INFO64,
            (&mut stats as *mut libc::vm_statistics64).cast(),
            &mut count,
        )
    };
    unsafe { mach2::mach_port::mach_port_deallocate(mach2::traps::mach_task_self(), host) };
    (status == libc::KERN_SUCCESS).then_some(stats)
}

/// The memory Activity Monitor shows for a process ("physical footprint").
pub fn process_ram_bytes(pid: u32) -> Option<u64> {
    let mut info: libc::rusage_info_v2 = unsafe { std::mem::zeroed() };
    let status = unsafe {
        libc::proc_pid_rusage(
            pid as libc::c_int,
            libc::RUSAGE_INFO_V2,
            (&mut info as *mut libc::rusage_info_v2).cast(),
        )
    };
    (status == 0).then_some(info.ri_phys_footprint)
}

/// Free space as Finder counts it: purgeable space (local snapshots, cached iCloud files)
/// included, since macOS frees it as a download needs it. statvfs leaves it out.
pub fn available_disk_bytes(path: &std::path::Path) -> Option<u64> {
    important_usage_bytes(path).or_else(|| statvfs_available_bytes(path))
}

fn important_usage_bytes(path: &std::path::Path) -> Option<u64> {
    use objc2_foundation::{NSNumber, NSString, NSURL, NSURLVolumeAvailableCapacityForImportantUsageKey};

    let url = NSURL::fileURLWithPath(&NSString::from_str(&path.to_string_lossy()));
    let mut value = None;
    let key = unsafe { NSURLVolumeAvailableCapacityForImportantUsageKey };
    unsafe { url.getResourceValue_forKey_error(&mut value, key) }
        .ok()
        .and(value)
        .and_then(|value| value.downcast::<NSNumber>().ok())
        .and_then(|number| u64::try_from(number.longLongValue()).ok())
        .filter(|bytes| *bytes > 0)
}

fn statvfs_available_bytes(path: &std::path::Path) -> Option<u64> {
    use std::os::unix::ffi::OsStrExt;

    let path = CString::new(path.as_os_str().as_bytes()).ok()?;
    let mut stat: libc::statvfs = unsafe { std::mem::zeroed() };
    let status = unsafe { libc::statvfs(path.as_ptr(), &mut stat) };
    (status == 0).then(|| u64::from(stat.f_bavail).saturating_mul(stat.f_frsize))
}

fn sysctl_u32(name: &str) -> Option<u32> {
    let name = CString::new(name).ok()?;
    let mut value = 0u32;
    let mut len = std::mem::size_of::<u32>();
    let status = unsafe {
        libc::sysctlbyname(
            name.as_ptr(),
            (&mut value as *mut u32).cast(),
            &mut len,
            std::ptr::null_mut(),
            0,
        )
    };
    (status == 0 && len == std::mem::size_of::<u32>()).then_some(value)
}

fn sysctl_u64(name: &str) -> Option<u64> {
    let name = CString::new(name).ok()?;
    let mut value = 0u64;
    let mut len = std::mem::size_of::<u64>();
    let status = unsafe {
        libc::sysctlbyname(
            name.as_ptr(),
            (&mut value as *mut u64).cast(),
            &mut len,
            std::ptr::null_mut(),
            0,
        )
    };
    (status == 0 && len == std::mem::size_of::<u64>()).then_some(value)
}

/// macOS asks once per app. The webcam worker is our child process, so the answer given to
/// Supervisor covers it. Asking here makes the prompt name Supervisor, and lets us wait for it.
pub fn camera_access() -> Result<(), String> {
    let video = unsafe { objc2_av_foundation::AVMediaTypeVideo }
        .ok_or("macOS did not provide the video media type")?;
    media_access(
        video,
        "Camera access is off for Supervisor. Turn it on in System Settings > Privacy & Security > Camera, then try again.",
    )
}

/// The same for the microphone, before a voice sample is recorded. Without it a denied
/// microphone gives silence, not an error.
pub fn microphone_access() -> Result<(), String> {
    let audio = unsafe { objc2_av_foundation::AVMediaTypeAudio }
        .ok_or("macOS did not provide the audio media type")?;
    media_access(
        audio,
        "Microphone access is off for Supervisor. Turn it on in System Settings > Privacy & Security > Microphone, then record again.",
    )
}

fn media_access(kind: &objc2_av_foundation::AVMediaType, denied: &str) -> Result<(), String> {
    use block2::RcBlock;
    use objc2::runtime::Bool;
    use objc2_av_foundation::{AVAuthorizationStatus, AVCaptureDevice};

    let status = unsafe { AVCaptureDevice::authorizationStatusForMediaType(kind) };
    if status == AVAuthorizationStatus::Authorized {
        return Ok(());
    }
    if status != AVAuthorizationStatus::NotDetermined {
        return Err(denied.to_string());
    }

    let (sender, receiver) = std::sync::mpsc::channel();
    let handler = RcBlock::new(move |granted: Bool| {
        let _ = sender.send(granted.as_bool());
    });
    unsafe { AVCaptureDevice::requestAccessForMediaType_completionHandler(kind, &handler) };
    // A prompt left unanswered must not hang the command forever.
    match receiver.recv_timeout(std::time::Duration::from_secs(120)) {
        Ok(true) => Ok(()),
        _ => Err(denied.to_string()),
    }
}

static NEXT_IS_PANEL: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// The next window tao makes is a panel that leaves its app alone, for the timer window: an
/// ordinary window of an app with a Dock icon isn't let into another app's full screen, and a
/// click on it brings its app to the front. It has to be made as one: an ordinary window turned
/// into a panel later still brings its app along. tao has no option for it, so its window
/// class's `init` is answered here, once.
pub fn make_next_window_a_panel() {
    use objc2::{ffi, runtime::{AnyClass, AnyObject, Bool, Imp, Sel}, sel};
    use objc2_app_kit::NSWindowStyleMask;
    use objc2_core_foundation::CGRect;

    type Init = unsafe extern "C-unwind" fn(*mut AnyObject, Sel, CGRect, NSWindowStyleMask, usize, Bool) -> *mut AnyObject;
    static ANSWERED: std::sync::Once = std::sync::Once::new();
    ANSWERED.call_once(|| {
        let init = sel!(initWithContentRect:styleMask:backing:defer:);
        let Some(class) = AnyClass::get(c"TaoWindow") else { return };
        let Some(inherited) = class.instance_method(init) else { return };
        // SAFETY: the same signature as the method it stands in front of, whose types it is given.
        unsafe {
            let answer = std::mem::transmute::<Init, Imp>(init_window);
            ffi::class_addMethod((class as *const AnyClass).cast_mut(), init, answer, ffi::method_getTypeEncoding(inherited));
        }
    });
    NEXT_IS_PANEL.store(true, std::sync::atomic::Ordering::SeqCst);
}

unsafe extern "C-unwind" fn init_window(
    this: *mut objc2::runtime::AnyObject,
    _: objc2::runtime::Sel,
    content: objc2_core_foundation::CGRect,
    style: objc2_app_kit::NSWindowStyleMask,
    backing: usize,
    defer: objc2::runtime::Bool,
) -> *mut objc2::runtime::AnyObject {
    use objc2::{class, msg_send, runtime::AnyObject};

    if !NEXT_IS_PANEL.swap(false, std::sync::atomic::Ordering::SeqCst) {
        return msg_send![super(this, class!(NSWindow)), initWithContentRect: content, styleMask: style, backing: backing, defer: defer];
    }
    // `this` was never set up and is left as it is: one a run, for this one window.
    let style = style | objc2_app_kit::NSWindowStyleMask::NonactivatingPanel;
    let panel: *mut AnyObject = msg_send![panel_class(), alloc];
    let panel: *mut AnyObject = msg_send![panel, initWithContentRect: content, styleMask: style, backing: backing, defer: defer];
    // A panel goes away with its app's other windows unless told not to.
    let _: () = msg_send![panel, setHidesOnDeactivate: objc2::runtime::Bool::NO];
    panel
}

fn panel_class() -> &'static objc2::runtime::AnyClass {
    use objc2::{class, msg_send, runtime::{AnyClass, AnyObject, Bool, ClassBuilder, Sel}, sel};

    // tao shows a window with this. The card must not take the keyboard from the app in front.
    extern "C-unwind" fn order_front(this: &AnyObject, _: Sel, _: *mut AnyObject) {
        unsafe { msg_send![this, orderFrontRegardless] }
    }
    // Nor does a click on it: its buttons work without. Given back afterwards, the keyboard would
    // go by our main window first, which macOS then puts over the app the user is in.
    extern "C-unwind" fn can_become_key(_: &AnyObject, _: Sel) -> Bool {
        unsafe {
            let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
            msg_send![app, isActive]
        }
    }
    static CLASS: OnceLock<&'static AnyClass> = OnceLock::new();
    CLASS.get_or_init(|| {
        let mut class = ClassBuilder::new(c"SupervisorTimerPanel", class!(NSPanel)).expect("made once");
        // tao writes this into every window it makes.
        class.add_ivar::<Bool>(c"focusable");
        unsafe {
            class.add_method(sel!(makeKeyAndOrderFront:), order_front as extern "C-unwind" fn(_, _, _));
            class.add_method(sel!(canBecomeKeyWindow), can_become_key as extern "C-unwind" fn(_, _) -> _);
        }
        class.register()
    })
}

/// A card goes at the first click on its button, and the second click of a double click pressed
/// the app behind it. So as the timer window leaves from under the pointer, an unseen square stays
/// there and takes that click, for as long as macOS counts two clicks as one double click.
/// Call it before the window goes. A session can end on any thread, and windows are only made on
/// the main one, which hides the window after this, in turn.
pub fn catch_second_click(window: &tauri::WebviewWindow) {
    let card = window.clone();
    let _ = window.run_on_main_thread(move || second_click_square(&card));
}

fn second_click_square(window: &tauri::WebviewWindow) {
    use objc2::{class, msg_send, runtime::{AnyObject, Bool}, sel};
    use objc2_app_kit::NSWindowStyleMask;
    use objc2_core_foundation::{CGPoint, CGRect, CGSize};
    const REACH: f64 = 20.0;
    const BUFFERED: usize = 2; // NSBackingStoreBuffered

    let Ok(card) = window.ns_window() else { return };
    let card = card.cast::<AnyObject>();
    unsafe {
        let shown: Bool = msg_send![card, isVisible];
        let at: CGPoint = msg_send![class!(NSEvent), mouseLocation];
        let frame: CGRect = msg_send![card, frame];
        let inside = (frame.origin.x..frame.origin.x + frame.size.width).contains(&at.x)
            && (frame.origin.y..frame.origin.y + frame.size.height).contains(&at.y);
        if !shown.as_bool() || !inside {
            return;
        }
        let around = CGRect::new(CGPoint::new(at.x - REACH, at.y - REACH), CGSize::new(2.0 * REACH, 2.0 * REACH));
        // Without a title bar it can never have the keyboard, and as such a panel it leaves the
        // app in front alone.
        let square: *mut AnyObject = msg_send![class!(NSPanel), alloc];
        let square: *mut AnyObject = msg_send![square, initWithContentRect: around, styleMask: NSWindowStyleMask::NonactivatingPanel, backing: BUFFERED, defer: Bool::NO];
        let clear: *mut AnyObject = msg_send![class!(NSColor), clearColor];
        let level: isize = msg_send![card, level];
        let spaces: usize = msg_send![card, collectionBehavior];
        let _: () = msg_send![square, setOpaque: Bool::NO];
        let _: () = msg_send![square, setBackgroundColor: clear];
        let _: () = msg_send![square, setHasShadow: Bool::NO];
        let _: () = msg_send![square, setHidesOnDeactivate: Bool::NO];
        // Said outright: otherwise clicks go through where a window is clear.
        let _: () = msg_send![square, setIgnoresMouseEvents: Bool::NO];
        let _: () = msg_send![square, setLevel: level];
        let _: () = msg_send![square, setCollectionBehavior: spaces];
        let _: () = msg_send![square, orderFrontRegardless];
        // Closing it also lets go of it.
        let _: () = msg_send![square, setReleasedWhenClosed: Bool::YES];
        let time: f64 = msg_send![class!(NSEvent), doubleClickInterval];
        let nothing: *mut AnyObject = std::ptr::null_mut();
        let _: () = msg_send![square, performSelector: sel!(close), withObject: nothing, afterDelay: time];
    }
}

/// The Dock's Quit, or another app asking this one to, arrives as one Apple event. AppKit would end
/// the app at once; from here on `asked` hears of it instead. A log out, restart or shutdown sends
/// the same event with its reason, and must never wait for an answer: that ends the app as before.
/// Whoever sent it is told "received" as soon as this returns, whatever the person then chooses.
/// Call it once, after launch, when AppKit has put its own handler in.
pub fn on_quit_event(asked: impl Fn() + Send + Sync + 'static) {
    use objc2::{class, msg_send, runtime::{AnyObject, ClassBuilder, Sel}, sel};

    // Fixed codes in Apple's AERegistry.h: kCoreEventClass, kAEQuitApplication, kAEQuitReason.
    const CORE: u32 = u32::from_be_bytes(*b"aevt");
    const QUIT: u32 = u32::from_be_bytes(*b"quit");
    const REASON: u32 = u32::from_be_bytes(*b"why?");
    static ASKED: OnceLock<Box<dyn Fn() + Send + Sync>> = OnceLock::new();

    extern "C-unwind" fn quit_event(_: &AnyObject, _: Sel, event: &AnyObject, _reply: *mut AnyObject) {
        unsafe {
            let attribute: *mut AnyObject = msg_send![event, attributeDescriptorForKeyword: REASON];
            let parameter: *mut AnyObject = msg_send![event, paramDescriptorForKeyword: REASON];
            if attribute.is_null() && parameter.is_null() {
                if let Some(asked) = ASKED.get() {
                    asked();
                }
                return;
            }
            let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
            let _: () = msg_send![app, terminate: std::ptr::null_mut::<AnyObject>()];
        }
    }

    if ASKED.set(Box::new(asked)).is_err() {
        return;
    }
    let mut class = ClassBuilder::new(c"SupervisorQuitEvent", class!(NSObject)).expect("made once");
    unsafe {
        class.add_method(sel!(quitEvent:withReply:), quit_event as extern "C-unwind" fn(_, _, _, _));
        // Never released: the manager does not keep what it calls.
        let handler: *mut AnyObject = msg_send![class.register(), new];
        let manager: *mut AnyObject = msg_send![class!(NSAppleEventManager), sharedAppleEventManager];
        let _: () = msg_send![manager, setEventHandler: handler, andSelector: sel!(quitEvent:withReply:), forEventClass: CORE, andEventID: QUIT];
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn pages_read_ahead_from_files_count_once() {
        // One vm_stat of a real Mac. Its file-backed and anonymous pages add up to its active,
        // inactive and speculative ones, so the speculative pages are among the file-backed.
        let (free, active, inactive, speculative) = (11_518 + 2_471, 189_464, 186_866, 2_471);
        let (file_backed, anonymous, purgeable) = (220_457, 158_344, 1_728);
        assert_eq!(file_backed + anonymous, active + inactive + speculative);
        assert_eq!(super::droppable_pages(free, speculative, file_backed, purgeable), 11_518 + 220_457 + 1_728);
        assert!(super::droppable_ram_bytes().unwrap() < super::total_ram_bytes().unwrap());
    }

    #[test]
    fn free_space_counts_what_finder_counts() {
        let dir = std::env::temp_dir();
        assert!(super::important_usage_bytes(&dir).is_some(), "Finder's count was not read");
        let finder = super::available_disk_bytes(&dir).expect("free space");
        let strict = super::statvfs_available_bytes(&dir).expect("statvfs");
        // Purgeable space only adds; allow for files written between the two reads.
        assert!(finder + (64 << 20) >= strict, "{finder} < {strict}");
    }
}
