use crate::activity;
use crate::app_identity::{self, AppKeys};
use crate::attribution::{Activity, PHONE_KEY, SUPERVISOR_KEY, UNKNOWN_KEY, UNKNOWN_LABEL};
use crate::focus::{starter_rules, AppRule, RuleTarget};
use crate::session::{utc_now, SessionSettings, SessionSummary, Strictness, SummarySegment, HISTORY_CACHE_LIMIT};
use crate::website;
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use std::cell::RefCell;
use std::collections::{BTreeSet, HashMap};
use std::path::{Path, PathBuf};

const SCHEMA_VERSION: i32 = 16;
/// Weeks the History card and the home page read; Trends itself reads every week.
const TREND_WEEK_COUNT: usize = 8;
const PHRASE_LIBRARY_KEY: &str = "voice.phrase_library";
/// Apps and sites the user said were work after a session, so they are never asked about again.
const KNOWN_WORK_KEY: &str = "review.known_work";
/// What a repair has to tell the user. Kept in the repaired file until they dismiss it, so an
/// app that stops right after the repair still says so at the next launch.
const RESET_KEY: &str = "storage.reset";
/// The version that ran last.
const LAST_VERSION_KEY: &str = "app.last_version";

/// How long a `session` row's timer actually ran. Sessions that never closed cleanly have no
/// timer value; their tracked span time is the best record of how long they ran.
const RUN_SECONDS_SQL: &str = "COALESCE(session.elapsed_seconds,
    (SELECT COALESCE(SUM(span.seconds), 0) FROM span WHERE span.session_id = session.id))";

pub struct SessionStorage {
    conn: Connection,
    failure: RefCell<Option<String>>,
    site_names: RefCell<HashMap<String, String>>,
    app_names: RefCell<HashMap<String, String>>,
    native_app_names: RefCell<HashMap<String, String>>,
    /// Which app key each native app identity was given (see `app_identity`).
    app_keys: RefCell<AppKeys>,
    /// Each identity's key and the latest label seen for it.
    identity_labels: RefCell<HashMap<String, (String, String)>>,
    /// Seconds of timeline holes filled at close. The recorder should keep this at zero.
    repaired_seconds: std::cell::Cell<u64>,
    /// The file was in use before this run opened it.
    had_data: bool,
}

/// What the user must be told about history storage for this run. Each `reason` is a short
/// plain clause from `plain_failure`; SQLite's own text goes to the log only.
#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum StorageNotice {
    /// The existing database was damaged; it was moved aside and a fresh one started. `kept`:
    /// the settings (lines and personalities among them) were copied over, with the rules and
    /// names where those could be read. `sessions`: how many of the past sessions were too.
    Reset { moved_to: String, kept: bool, sessions: SessionsKept },
    /// No database could be opened or created; history is not saved this run.
    Off { reason: String },
    /// A save or read failed during this run.
    Failed { reason: String },
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SessionsKept {
    All,
    /// Those that could be read.
    Some,
    None,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(default)]
pub struct StoredPhraseLibrary {
    pub custom_tones: Vec<String>,
    pub custom_phrases: Vec<StoredPhrase>,
    pub phrase_overrides: Vec<StoredPhrase>,
    /// Bundled phrase ids the user deleted. Older libraries have none.
    pub hidden_phrases: Vec<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct StoredPhrase {
    pub id: String,
    /// The personality the line belongs to.
    pub tone: String,
    pub text: String,
    /// When the line plays: `nudge`, `phone`, `roundover` or `sessionover`; `nudge` when missing.
    #[serde(default)]
    pub moment: String,
}

const RULE_NAMES_KEY: &str = "rules.names";

/// When a line plays. Back to work (`nudge`) covers drifting and a break ending.
const PHRASE_MOMENTS: [&str; 4] = ["nudge", "phone", "roundover", "sessionover"];

pub struct StoredState {
    pub settings: SessionSettings,
    pub rules: Vec<AppRule>,
    pub history: Vec<SessionSummary>,
}

pub fn open_or_reset(
    path: Result<PathBuf, String>,
) -> (Option<(SessionStorage, StoredState)>, Option<StorageNotice>) {
    let off = |what: &str, error: String| {
        eprintln!("supervisor storage: {what}: {error}");
        (None, Some(StorageNotice::Off { reason: plain_failure("open", &error).to_string() }))
    };
    let path = match path {
        Ok(path) => path,
        Err(error) => return off("no place for the database", error),
    };
    // The last run stopped while it was swapping a repaired file in.
    if beside(&path, REPAIRED).exists() {
        if let Err(error) = swap_in(&path) {
            return off("finish the repair", error.to_string());
        }
    }
    let opened = match open_with_retries(&path) {
        Err(error) if path.exists() && is_damage(&error) => {
            eprintln!("supervisor storage: repairing the database: {error}");
            repair(&path).and_then(|()| open_with_retries(&path))
        }
        opened => opened,
    };
    match opened {
        Ok((storage, state)) => {
            let notice = storage.reset_notice();
            (Some((storage, state)), notice)
        }
        Err(error) => off("open", error),
    }
}

/// The repaired copy while it is being built, and once it is whole and checked.
const REPAIRING: &str = "-repairing";
const REPAIRED: &str = "-repaired";

fn beside(path: &Path, suffix: &str) -> PathBuf {
    PathBuf::from(format!("{}{suffix}", path.display()))
}

/// Builds a fresh database beside the damaged one from all that can be read, and swaps it in
/// last. The damaged file stays where it is until the new one is whole and checked, so a repair
/// that stops (the app killed, the disk full) starts again at the next launch.
fn repair(path: &Path) -> Result<(), String> {
    // Makes the next launch check the file, should this one stop before the swap.
    let _ = std::fs::write(damage_mark(path), b"");
    step();
    let building = beside(path, REPAIRING);
    let built = match build_repaired(path, &building, true) {
        // Something copied over can't be read back after all: start with nothing kept.
        Err(error) if is_damage(&error) => {
            eprintln!("supervisor storage: the repaired file is no good: {error}");
            build_repaired(path, &building, false)
        }
        built => built,
    };
    if let Err(error) = built {
        let _ = remove_database(&building);
        return Err(error);
    }
    rename(&building, &beside(path, REPAIRED)).map_err(|error| error.to_string())?;
    step();
    swap_in(path).map_err(|error| error.to_string())
}

fn build_repaired(damaged: &Path, building: &Path, keep: bool) -> Result<(), String> {
    remove_database(building).map_err(|error| error.to_string())?;
    let (storage, _) = SessionStorage::open(building)?;
    step();
    let (kept, sessions) = if keep {
        storage.keep_from(damaged).map_err(|error| error.to_string())?
    } else {
        (false, SessionsKept::None)
    };
    let notice = StorageNotice::Reset { moved_to: aside_name(damaged).display().to_string(), kept, sessions };
    storage.set_setting(RESET_KEY, &serde_json::to_string(&notice).map_err(|error| error.to_string())?)?;
    step();
    drop(storage);
    // Read back as a launch would, with a full check.
    let (storage, _) = SessionStorage::open_checked(building, true)?;
    storage.checkpoint()?;
    drop(storage);
    step();
    // The rename to come moves one file, so nothing may be left in the -wal.
    match std::fs::metadata(beside(building, "-wal")) {
        Ok(wal) if wal.len() > 0 => Err("the repaired file is locked".to_string()),
        _ => Ok(()),
    }
}

/// Moves the damaged database aside and the repaired one into its place. The repaired file is
/// whole, so a swap that stops anywhere is finished by running this again.
fn swap_in(path: &Path) -> std::io::Result<()> {
    let repaired = beside(path, REPAIRED);
    let aside = match told_in(&repaired) {
        Some(StorageNotice::Reset { moved_to, .. }) => PathBuf::from(moved_to),
        _ => aside_name(path),
    };
    // The -wal and -shm first: beside the new file, they would be replayed into it.
    for suffix in ["-wal", "-shm", ""] {
        let part = beside(path, suffix);
        if part.exists() {
            rename(&part, &beside(&aside, suffix))?;
        }
        step();
    }
    rename(&repaired, path)?;
    step();
    let _ = std::fs::remove_file(damage_mark(path));
    step();
    Ok(())
}

/// The notice stored in a repaired file. Read as immutable, which leaves no -wal or -shm.
fn told_in(repaired: &Path) -> Option<StorageNotice> {
    let flags = rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_URI;
    let conn = Connection::open_with_flags(file_uri(repaired, "immutable=1"), flags).ok()?;
    let value: String = conn.query_row("SELECT value FROM setting WHERE key = ?1", [RESET_KEY], |row| row.get(0)).ok()?;
    serde_json::from_str(&value).ok()
}

fn file_uri(path: &Path, query: &str) -> String {
    let path = path.to_string_lossy().replace('\\', "/").replace('%', "%25").replace('?', "%3f").replace('#', "%23");
    format!("file:{}{path}?{query}", if path.starts_with('/') { "//" } else { "///" })
}

fn aside_name(path: &Path) -> PathBuf {
    path.with_file_name(format!("sessions.broken-{}.db", time::OffsetDateTime::now_utc().unix_timestamp()))
}

/// An antivirus scan can hold a file for a moment, more so one just written.
fn rename(from: &Path, to: &Path) -> std::io::Result<()> {
    for _ in 0..4 {
        if std::fs::rename(from, to).is_ok() {
            return Ok(());
        }
        std::thread::sleep(std::time::Duration::from_millis(250));
    }
    std::fs::rename(from, to)
}

fn remove_database(path: &Path) -> std::io::Result<()> {
    for suffix in ["-wal", "-shm", ""] {
        match std::fs::remove_file(beside(path, suffix)) {
            Err(error) if error.kind() != std::io::ErrorKind::NotFound => return Err(error),
            _ => {}
        }
    }
    Ok(())
}

/// A point in a repair where the tests end the process.
#[cfg(not(test))]
fn step() {}
#[cfg(test)]
use tests::step;

/// Whether an error means the file's contents are damaged, rather than out of reach.
fn is_damage(error: &str) -> bool {
    ["file is not a database", "database disk image is malformed", "malformed database schema", "database is damaged",
        // A value that is no longer text, or of its column's type.
        "Conversion error", "Invalid column type"]
        .iter().any(|start| error.starts_with(start))
}

/// Left beside a database found damaged: the next open checks it, and replaces it.
fn damage_mark(path: &Path) -> PathBuf {
    beside(path, "-damaged")
}

/// Whether an error says the disk is full or a file is held, not that what was read is damaged.
fn is_passing(error: &rusqlite::Error) -> bool {
    use rusqlite::ErrorCode::*;
    // Reads that fail on a bad sector: read, short read, checksum, damaged file system.
    const BAD_READS: [i32; 4] = [266, 522, 8202, 8458];
    error.sqlite_error().is_some_and(|error| match error.code {
        DiskFull | DatabaseBusy | DatabaseLocked | OutOfMemory | CannotOpen | ReadOnly | PermissionDenied => true,
        SystemIoFailure => !BAD_READS.contains(&error.extended_code),
        _ => false,
    })
}

/// Looks for damage a clean exit hid, on a connection and thread of its own: too slow with
/// years of history to do before the window shows. The next launch acts on what it finds.
pub fn look_for_damage(path: &Path) {
    let check = Connection::open_with_flags(path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)
        .and_then(|conn| conn.query_row("PRAGMA quick_check", [], |row| row.get::<_, String>(0)));
    let damage = match check {
        Ok(result) if result == "ok" => {
            let _ = std::fs::remove_file(damage_mark(path));
            return;
        }
        Ok(result) => result,
        Err(error) if is_damage(&error.to_string()) => error.to_string(),
        Err(_) => return,
    };
    eprintln!("supervisor storage: damaged, to be replaced at the next launch: {damage}");
    let _ = std::fs::write(damage_mark(path), b"");
}

/// An antivirus scan, an indexer or a sync tool can hold the file for a moment at launch; one
/// failed open would turn history off for the whole run. Up to five tries, a second apart, each
/// waiting a second on the hold: at worst nine seconds before history is given up on.
fn open_with_retries(path: &Path) -> Result<(SessionStorage, StoredState), String> {
    let mut tries = 0;
    loop {
        tries += 1;
        match SessionStorage::open(path) {
            Err(reason) if tries < 5 && should_retry(&reason) => {
                eprintln!("supervisor storage: open try {tries} failed: {reason}");
                std::thread::sleep(std::time::Duration::from_secs(1));
            }
            result => return result,
        }
    }
}

/// Whether an open error is the file being held by another program rather than damage. "Unable
/// to open" is not retried: that is a missing or read-only folder, which a second try won't fix.
fn should_retry(reason: &str) -> bool {
    let reason = reason.to_ascii_lowercase();
    ["locked", "busy"].iter().any(|word| reason.contains(word))
}

pub fn plain_failure(what: &str, error: &str) -> &'static str {
    let error = error.to_ascii_lowercase();
    if error.contains("full") {
        "the disk is full"
    } else if error.contains("locked") || error.contains("busy") {
        "the file is locked by another program"
    } else if what == "open" {
        "the file could not be opened"
    } else if what.starts_with("read") {
        "a read failed"
    } else {
        "a write failed"
    }
}

/// The rest of Delete all history, on a connection of its own so the sessions lock is free and
/// no window waits. The history is already gone; a failure here is only logged.
pub fn finish_deleting_history(path: &Path) {
    // Copies moved aside by earlier resets hold old history too.
    let folder = path.parent().unwrap_or(Path::new("."));
    let _ = remove_database(&beside(path, REPAIRING));
    match std::fs::read_dir(folder) {
        Ok(entries) => {
            for entry in entries.flatten() {
                let name = entry.file_name().to_string_lossy().into_owned();
                if name.starts_with("sessions.broken-") && [".db", ".db-wal", ".db-shm"].iter().any(|end| name.ends_with(end)) {
                    if let Err(error) = std::fs::remove_file(entry.path()) {
                        eprintln!("supervisor storage: remove {name}: {error}");
                    }
                }
            }
        }
        Err(error) => eprintln!("supervisor storage: list the database folder: {error}"),
    }
    // The settings page says deleting frees space, so the file has to shrink. In WAL mode
    // VACUUM's pages land in the -wal file, which keeps the deleted text and never shrinks
    // until checkpointed and truncated. VACUUM needs about the file's size in free disk.
    let compacted = Connection::open(path).and_then(|conn| {
        conn.busy_timeout(std::time::Duration::from_secs(5))?;
        conn.execute_batch("VACUUM; PRAGMA wal_checkpoint(TRUNCATE);")
    });
    if let Err(error) = compacted {
        eprintln!("supervisor storage: compact after deleting history: {error}");
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct ReportSpan {
    pub started_offset_seconds: u64,
    pub seconds: u64,
    pub kind: String,
    pub activity_key: String,
    pub label: String,
    pub state: String,
    /// The session was paused (or on a Pomodoro break) just before this span. Pauses are cut out
    /// of the timeline, so without this the spans on either side would read as one run.
    pub after_pause: bool,
}

#[derive(Clone, Debug, Serialize)]
pub struct ReportEvent {
    pub kind: String,
    pub detail: Option<String>,
}

#[derive(Clone, Debug, Serialize)]
pub struct SessionReport {
    pub id: u64,
    pub goal: String,
    pub strictness: String,
    pub started_at: String,
    pub ended_reason: Option<String>,
    pub duration_seconds: u64,
    pub focus_percent: u64,
    /// Time not on a distraction.
    pub focused_seconds: u64,
    pub phone_seconds: u64,
    pub nudge_count: u64,
    pub longest_stretch_seconds: u64,
    pub spans: Vec<ReportSpan>,
    /// Time per app/site, grouped like the timeline: Distractions, Work, Away.
    pub apps: Vec<RecapApp>,
    pub events: Vec<ReportEvent>,
}

#[cfg(test)]
impl SessionReport {
    /// Distracted time (`["suspicious", "distracted", "phone"]`) or Away (`["idle", "unknown"]`).
    pub fn seconds_in(&self, states: &[&str]) -> u64 {
        self.spans.iter().filter(|span| states.contains(&span.state.as_str())).map(|span| span.seconds).sum()
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct DailyFocus {
    pub date: String,
    pub focus_seconds: u64,
}

/// One calendar week (from Monday) or month (from the 1st), from every span recorded in it,
/// not averages of session averages. `start` is its first local day.
#[derive(Clone, Debug, Serialize)]
pub struct TrendPeriod {
    pub start: String,
    pub session_count: u64,
    pub focus_seconds: u64,
    pub median_stretch_seconds: u64,
    pub recovery_median_seconds: Option<u64>,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum TrendUnit {
    Week,
    Month,
}

impl TrendUnit {
    fn start_of(self, day: time::Date) -> time::Date {
        match self {
            TrendUnit::Week => monday_on_or_before(day),
            TrendUnit::Month => day.replace_day(1).unwrap_or(day),
        }
    }

    fn next(self, start: time::Date) -> time::Date {
        match self {
            TrendUnit::Week => start.saturating_add(time::Duration::days(7)),
            TrendUnit::Month => start.saturating_add(time::Duration::days(start.month().length(start.year()).into())),
        }
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct TrendsData {
    pub daily_focus: Vec<DailyFocus>,
    /// The last eight weeks, oldest first, ending with the current week; starts at the first of
    /// them with data.
    pub weeks: Vec<TrendPeriod>,
    /// Sessions exist before the first of those weeks; Trends has them.
    pub has_earlier: bool,
}

#[derive(Clone, Debug, Serialize)]
pub struct HistoryWeek {
    pub week_start: String,
    pub sessions: Vec<SessionSummary>,
    pub oldest_day: Option<String>,
}

#[derive(Clone, Debug, Serialize)]
pub struct RecapBucket {
    pub label: String,
    pub focus_seconds: u64,
}

#[derive(Clone, Debug, Serialize)]
pub struct RecapApp {
    pub group: String,
    pub kind: String,
    pub key: String,
    pub label: String,
    pub seconds: u64,
}

/// A calendar month for the share card: its focused time, sessions and longest run, and every
/// day's focused seconds in order (`days[i].label` is the day, "2026-10-01").
#[derive(Clone, Debug, Serialize)]
pub struct MonthRecap {
    pub start: String,
    pub focus_seconds: u64,
    pub session_count: u64,
    pub longest_stretch_seconds: u64,
    pub days: Vec<RecapBucket>,
}

#[derive(Clone, Debug, Serialize)]
pub struct WeekRecap {
    pub start: String,
    pub focus_seconds: u64,
    pub session_count: u64,
    pub buckets: Vec<RecapBucket>,
    pub longest_stretch_seconds: u64,
    /// Typical time from leaving focus to being back on task; `None` when nothing drifted.
    pub recovery_median_seconds: Option<u64>,
    pub apps: Vec<RecapApp>,
}

/// Attention figures pooled from the spans of every session in a period.
#[derive(Default)]
struct SpanStats {
    stretches: Vec<u64>,
    recoveries: Vec<u64>,
}

impl SpanStats {
    fn add(&mut self, spans: &[ReportSpan]) {
        self.stretches.extend(focused_stretches(spans));
        self.recoveries.extend(drift_recoveries(spans));
    }

    fn recovery_median(&self) -> Option<u64> {
        (!self.recoveries.is_empty()).then(|| median(&self.recoveries))
    }
}

struct RecapSession {
    id: u64,
    day: String,
    focused_seconds: u64,
    longest_stretch_seconds: u64,
}

impl SessionStorage {
    pub fn open(path: &Path) -> Result<(Self, StoredState), String> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|error| error.to_string())?;
        }
        // The app's exit empties the -wal; writes left in it mean the last run crashed, was
        // killed or lost power. Then, or when the last run found damage, the file is checked.
        let unclean = std::fs::metadata(format!("{}-wal", path.display())).is_ok_and(|meta| meta.len() > 0)
            || damage_mark(path).exists();
        Self::open_checked(path, unclean)
    }

    fn open_checked(path: &Path, check: bool) -> Result<(Self, StoredState), String> {
        let conn = Connection::open(path).map_err(|error| error.to_string())?;
        #[cfg(test)]
        tests::limit_pages(&conn);
        // Waits out a short hold by another program before the first PRAGMA fails on it.
        conn.busy_timeout(std::time::Duration::from_secs(1))
            .map_err(|error| error.to_string())?;
        let storage = Self::from_connection(conn, check)?;
        storage.recover_orphans()?;
        let state = StoredState {
            settings: storage.load_settings()?,
            rules: storage.load_rules()?,
            history: storage.list_history(HISTORY_CACHE_LIMIT)?,
        };
        Ok((storage, state))
    }

    #[cfg(test)]
    pub fn open_in_memory() -> Result<Self, String> {
        Self::from_connection(Connection::open_in_memory().map_err(|error| error.to_string())?, false)
    }

    fn from_connection(conn: Connection, check: bool) -> Result<Self, String> {
        let mut storage = Self {
            conn,
            failure: RefCell::new(None),
            site_names: RefCell::default(),
            app_names: RefCell::default(),
            native_app_names: RefCell::default(),
            app_keys: RefCell::default(),
            identity_labels: RefCell::default(),
            repaired_seconds: std::cell::Cell::new(0),
            had_data: false,
        };
        storage.apply_pragmas(check)?;
        storage.had_data = storage.schema_version()? > 0;
        storage.migrate()?;
        storage.load_names("site_name", &storage.site_names)?;
        storage.load_names("app_name", &storage.app_names)?;
        storage.load_app_identities()?;
        Ok(storage)
    }

    fn load_app_identities(&self) -> Result<(), String> {
        let mut stmt = self.conn.prepare("SELECT identity, key, label FROM app_identity ORDER BY rowid")
            .map_err(|error| error.to_string())?;
        let rows = stmt.query_map([], |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?, row.get::<_, String>(2)?)))
            .map_err(|error| error.to_string())?
            .collect::<Result<Vec<_>, _>>()
            .map_err(|error| error.to_string())?;
        let mut keys = AppKeys::default();
        let mut labels = HashMap::new();
        for (identity, key, label) in rows {
            if keys.insert(&identity, &key) {
                labels.insert(identity, (key, label));
            }
        }
        *self.app_keys.borrow_mut() = keys;
        *self.identity_labels.borrow_mut() = labels;
        Ok(())
    }

    /// The app key for a native identity, assigned on first sight and kept from then on. The
    /// first identity whose name fits the history already kept under its program name takes
    /// that name as its key, so old spans and rules carry on; any other gets `name#2`...
    pub fn app_key(&self, identity: &str, stem: &str, label: &str) -> String {
        let existing = self.app_keys.borrow().get(identity).map(str::to_string);
        if let Some(key) = existing {
            let stale = self.identity_labels.borrow().get(identity).is_none_or(|(_, seen)| seen != label);
            if stale && !label.is_empty() {
                if let Err(error) = self.conn.execute(
                    "UPDATE app_identity SET label = ?2 WHERE identity = ?1", params![identity, label],
                ) {
                    self.record_failure("save an app's name", error.to_string());
                }
                self.identity_labels.borrow_mut().insert(identity.to_string(), (key.clone(), label.to_string()));
            }
            return key;
        }
        let stem = app_identity::clean_stem(stem);
        let fits = match self.latest_app_label(&stem) {
            Ok(None) => true,
            Ok(Some(seen)) => seen.eq_ignore_ascii_case(label) || seen.eq_ignore_ascii_case(&stem),
            Err(error) => {
                self.record_failure("read app history", error);
                false
            }
        };
        let key = self.app_keys.borrow_mut().claim(identity, &stem, fits);
        if let Err(error) = self.conn.execute(
            "INSERT INTO app_identity (identity, key, label) VALUES (?1, ?2, ?3)",
            params![identity, key, label],
        ) {
            self.record_failure("save an app's identity", error.to_string());
        }
        self.identity_labels.borrow_mut().insert(identity.to_string(), (key.clone(), label.to_string()));
        key
    }

    /// The label most recently recorded under an app key.
    fn latest_app_label(&self, key: &str) -> Result<Option<String>, String> {
        self.conn.query_row(
            "SELECT label FROM span WHERE kind = 'app' AND source != 'none' AND activity_key = ?1
             ORDER BY id DESC LIMIT 1",
            [key],
            |row| row.get::<_, String>(0),
        ).optional().map_err(|error| error.to_string())
    }

    /// Fills `names` from `site_name` or `app_name`.
    fn load_names(&self, table: &str, names: &RefCell<HashMap<String, String>>) -> Result<(), String> {
        let mut stmt = self
            .conn
            .prepare(&format!("SELECT key, name FROM {table}"))
            .map_err(|error| error.to_string())?;
        let loaded = stmt
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
            .map_err(|error| error.to_string())?
            .collect::<Result<HashMap<String, String>, _>>()
            .map_err(|error| error.to_string())?;
        *names.borrow_mut() = loaded;
        Ok(())
    }

    /// Website labels are looked up at read time, so a rename reaches old history too.
    fn display_label(&self, kind: &str, key: &str, stored: String) -> String {
        match kind {
            "website" => self.site_label(key),
            "app" => self.app_label(key, self.native_app_names.borrow().get(key).map(String::as_str).unwrap_or(&stored)),
            _ => stored,
        }
    }

    fn refresh_native_app_names(&self) -> Result<(), String> {
        let mut stmt = self.conn.prepare(
            "SELECT activity_key, label FROM span WHERE id IN (
                 SELECT MAX(id) FROM span
                 WHERE kind = 'app' AND source != 'none' AND activity_key != ''
                 GROUP BY activity_key)",
        ).map_err(|error| error.to_string())?;
        let rows = stmt.query_map([], |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)))
            .map_err(|error| error.to_string())?
            .collect::<Result<Vec<_>, _>>()
            .map_err(|error| error.to_string())?;
        let mut names: HashMap<String, String> = rows.into_iter()
            .filter(|(key, _)| !legacy_unidentified_window(key))
            .collect();
        let identified: HashMap<String, String> = self.identity_labels.borrow().values()
            .filter(|(_, label)| !label.is_empty())
            .cloned()
            .collect();
        // A running process is found by program name, which names one app only while no
        // other identity shares it.
        let keys: Vec<String> = names.keys()
            .filter(|key| !identified.contains_key(*key) && !self.app_keys.borrow().stem_is_shared(key))
            .cloned()
            .collect();
        names.extend(activity::running_app_labels(&keys));
        names.extend(identified);
        *self.native_app_names.borrow_mut() = names;
        Ok(())
    }

    /// The user's name for an app, else `fallback`, marked when another app shares it.
    pub fn app_label(&self, key: &str, fallback: &str) -> String {
        self.app_names.borrow().get(key).cloned()
            .unwrap_or_else(|| app_identity::display_label(key, fallback))
    }

    /// Observed app labels plus the user's names, for rule chips and name editing.
    pub fn app_names(&self) -> Result<HashMap<String, String>, String> {
        // Holds every observed app's latest label, so no second pass over the spans is needed.
        self.refresh_native_app_names()?;
        let mut names = self.native_app_names.borrow().clone();
        for (key, label) in names.iter_mut() {
            *label = app_identity::display_label(key, label);
        }
        names.extend(self.app_names.borrow().iter()
            .filter(|(key, _)| !legacy_unidentified_window(key))
            .map(|(key, name)| (key.clone(), name.clone())));
        Ok(names)
    }

    pub fn set_app_name(&self, key: &str, name: &str) -> Result<(), String> {
        self.save_name("app_name", &self.app_names, key, name, |_| String::new())
    }

    /// The user's name for a site, then the built-in name, then the domain.
    pub fn site_label(&self, key: &str) -> String {
        self.site_names
            .borrow()
            .get(key)
            .cloned()
            .unwrap_or_else(|| website::site_label(key))
    }

    /// Every site with a name other than its domain: built-in names overlaid by the user's.
    pub fn site_names(&self) -> HashMap<String, String> {
        let mut names = website::preset_name_map();
        names.extend(self.site_names.borrow().clone());
        names
    }

    /// What each distraction's chip says, by `target:value` ("website:netflix.com"). A website
    /// and an app with the same name show as one chip. Only the chips read these: matching,
    /// reports and history never do.
    pub fn rule_names(&self) -> Result<HashMap<String, String>, String> {
        self.json_setting(RULE_NAMES_KEY)
    }

    pub fn set_rule_names(&self, names: HashMap<String, String>) -> Result<HashMap<String, String>, String> {
        let names: HashMap<String, String> = names
            .into_iter()
            .map(|(key, name)| (key.trim().to_lowercase(), name.trim().chars().take(60).collect::<String>()))
            .filter(|(key, name)| !key.is_empty() && !name.is_empty())
            .collect();
        let text = serde_json::to_string(&names).map_err(|error| error.to_string())?;
        self.set_setting(RULE_NAMES_KEY, &text)?;
        Ok(names)
    }

    pub fn set_site_name(&self, key: &str, name: &str) -> Result<(), String> {
        self.save_name("site_name", &self.site_names, key, name, website::site_label)
    }

    /// An empty name, or the built-in name, clears the user's name.
    fn save_name(
        &self,
        table: &str,
        names: &RefCell<HashMap<String, String>>,
        key: &str,
        name: &str,
        built_in: fn(&str) -> String,
    ) -> Result<(), String> {
        let key = key.trim().to_lowercase();
        let name: String = name.trim().chars().take(60).collect();
        if key.is_empty() {
            return Err("Nothing to name".to_string());
        }
        if name.is_empty() || name == built_in(&key) {
            self.conn
                .execute(&format!("DELETE FROM {table} WHERE key = ?1"), [&key])
                .map_err(|error| error.to_string())?;
            names.borrow_mut().remove(&key);
        } else {
            self.conn
                .execute(
                    &format!(
                        "INSERT INTO {table} (key, name) VALUES (?1, ?2)
                         ON CONFLICT(key) DO UPDATE SET name = excluded.name"
                    ),
                    [&key, &name],
                )
                .map_err(|error| error.to_string())?;
            names.borrow_mut().insert(key, name);
        }
        Ok(())
    }

    fn apply_pragmas(&self, check: bool) -> Result<(), String> {
        self.conn
            .execute_batch(
                "
                PRAGMA foreign_keys = ON;
                PRAGMA journal_mode = WAL;
                -- Safe from damage in WAL mode; a power cut can lose the latest writes.
                PRAGMA synchronous = NORMAL;
                PRAGMA secure_delete = ON;
                ",
            )
            .map_err(|error| error.to_string())?;
        if !check {
            return Ok(());
        }
        let check: String = self
            .conn
            .query_row("PRAGMA quick_check", [], |row| row.get(0))
            .map_err(|error| error.to_string())?;
        if check != "ok" {
            return Err(format!("database is damaged: {check}"));
        }
        Ok(())
    }

    /// Remembers the first failed save or read so the UI can say history isn't saving. The
    /// UI gets a plain reason; SQLite's own text goes to the log only.
    pub fn record_failure(&self, what: &str, error: String) {
        eprintln!("supervisor storage: {what}: {error}");
        self.failure
            .borrow_mut()
            .get_or_insert_with(|| plain_failure(what, &error).to_string());
    }

    pub fn failure(&self) -> Option<String> {
        self.failure.borrow().clone()
    }

    /// The user dismissed the notice; a later failure shows it again.
    pub fn clear_failure(&self) {
        self.failure.take();
    }

    fn schema_version(&self) -> Result<i32, String> {
        self.conn.query_row("PRAGMA user_version", [], |row| row.get(0)).map_err(|error| error.to_string())
    }

    fn migrate(&self) -> Result<(), String> {
        let version = self.schema_version()?;
        let has_sessions = || self.conn
            .query_row("SELECT COUNT(*) FROM sqlite_master WHERE name = 'session'", [], |row| row.get::<_, i64>(0))
            .map(|count| count > 0)
            .map_err(|error| error.to_string());
        // No release will ever number so high, and only an empty file has none.
        if !(0..=1000).contains(&version) || (version == 0 && has_sessions()?) {
            return Err(format!("database is damaged: version {version}"));
        }
        // Every release started at schema 14; anything from 1 to 13 is a pre-release build's.
        if version > SCHEMA_VERSION || (1..14).contains(&version) {
            return Err(format!("unsupported database schema version {version}"));
        }
        if version == 0 {
            // Schema 14 as the old upgrade steps left it, unused columns included, so a fresh
            // database matches an upgraded one. span.category has no default: inserts write ''.
            self.conn.execute_batch(
                "BEGIN;
                 CREATE TABLE session (
                   id INTEGER PRIMARY KEY,
                   goal TEXT NOT NULL,
                   strictness TEXT NOT NULL,
                   started_at TEXT NOT NULL,
                   ended_at TEXT,
                   planned_seconds INTEGER NOT NULL,
                   ended_reason TEXT,
                   focused_seconds INTEGER NOT NULL DEFAULT 0,
                   distracted_seconds INTEGER NOT NULL DEFAULT 0,
                   idle_seconds INTEGER NOT NULL DEFAULT 0,
                   away_seconds INTEGER NOT NULL DEFAULT 0,
                   phone_seconds INTEGER NOT NULL DEFAULT 0,
                   drift_count INTEGER NOT NULL DEFAULT 0,
                   nudge_count INTEGER NOT NULL DEFAULT 0,
                   longest_stretch_seconds INTEGER NOT NULL DEFAULT 0,
                   median_stretch_seconds INTEGER NOT NULL DEFAULT 0,
                   elapsed_seconds INTEGER
                 );
                 CREATE TABLE span (
                   id INTEGER PRIMARY KEY,
                   session_id INTEGER NOT NULL REFERENCES session(id) ON DELETE CASCADE,
                   app TEXT NOT NULL,
                   category TEXT NOT NULL,
                   state TEXT NOT NULL,
                   started_offset_seconds INTEGER NOT NULL,
                   seconds INTEGER NOT NULL,
                   kind TEXT NOT NULL DEFAULT 'app',
                   activity_key TEXT NOT NULL DEFAULT '',
                   label TEXT NOT NULL DEFAULT '',
                   source TEXT NOT NULL DEFAULT 'app'
                 );
                 CREATE INDEX span_session ON span(session_id, started_offset_seconds);
                 CREATE TABLE event (
                   id INTEGER PRIMARY KEY,
                   session_id INTEGER NOT NULL REFERENCES session(id) ON DELETE CASCADE,
                   at_offset_seconds INTEGER NOT NULL,
                   kind TEXT NOT NULL,
                   detail TEXT
                 );
                 CREATE TABLE setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                 CREATE TABLE rule (
                   id INTEGER PRIMARY KEY,
                   target TEXT NOT NULL,
                   value TEXT NOT NULL,
                   classification TEXT NOT NULL,
                   source TEXT NOT NULL
                 );
                 CREATE TABLE site_name (key TEXT PRIMARY KEY, name TEXT NOT NULL);
                 CREATE TABLE app_name (key TEXT PRIMARY KEY, name TEXT NOT NULL);
                 CREATE TABLE app_identity (
                   identity TEXT PRIMARY KEY,
                   key TEXT NOT NULL UNIQUE,
                   label TEXT NOT NULL DEFAULT ''
                 );
                 PRAGMA user_version = 14;
                 COMMIT;",
            ).map_err(|error| error.to_string())?;
        }
        if version < 15 {
            // Events were read per session with a full table scan: years of history held the
            // sessions lock for seconds on Trends and Delete all history. A fresh database
            // gets the index here too, since it runs every step.
            self.conn.execute_batch(
                "BEGIN;
                 CREATE INDEX IF NOT EXISTS event_session ON event(session_id, at_offset_seconds);
                 PRAGMA user_version = 15;
                 COMMIT;",
            ).map_err(|error| error.to_string())?;
        }
        if version < 16 {
            // Each app's latest label was found by scanning every span: a third of a second
            // with two years of history, twice at every launch (both windows ask).
            self.conn.execute_batch(
                "BEGIN;
                 CREATE INDEX IF NOT EXISTS span_app_latest ON span(activity_key, id) WHERE kind = 'app' AND source != 'none';
                 PRAGMA user_version = 16;
                 COMMIT;",
            ).map_err(|error| error.to_string())?;
        }
        Ok(())
    }

    fn load_settings(&self) -> Result<SessionSettings, String> {
        let mut settings = SessionSettings::default();
        let mut stmt = self
            .conn
            .prepare("SELECT key, value FROM setting")
            .map_err(|error| error.to_string())?;
        let rows = stmt
            .query_map([], |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)))
            .map_err(|error| error.to_string())?;
        for row in rows {
            let (key, value) = row.map_err(|error| error.to_string())?;
            match key.as_str() {
                "default_strictness" => {
                    settings.default_strictness = parse_strictness(&value);
                }
                "voice_profile" => {
                    if !value.trim().is_empty() {
                        settings.voice_profile = value;
                    }
                }
                "status_window_enabled" => {
                    settings.status_window_enabled = value == "true";
                }
                "status_window_on_top" => {
                    settings.status_window_on_top = value == "true";
                }
                "webcam_gpu" => {
                    settings.webcam_gpu = value == "true";
                }
                "webcam_enabled" => {
                    settings.webcam_enabled = value == "true";
                }
                "webcam_camera" => {
                    settings.webcam_camera = value.parse().unwrap_or(0);
                }
                _ => {}
            }
        }
        Ok(settings)
    }

    pub fn save_settings(&self, settings: &SessionSettings) -> Result<(), String> {
        // One transaction: six separate commits were six fsyncs per toggle.
        let tx = self.conn.unchecked_transaction().map_err(|error| error.to_string())?;
        self.set_setting("default_strictness", strictness_key(settings.default_strictness))?;
        self.set_setting("voice_profile", &settings.voice_profile)?;
        self.set_setting("status_window_enabled", &settings.status_window_enabled.to_string())?;
        self.set_setting("status_window_on_top", &settings.status_window_on_top.to_string())?;
        self.set_setting("webcam_gpu", &settings.webcam_gpu.to_string())?;
        self.set_setting("webcam_enabled", &settings.webcam_enabled.to_string())?;
        self.set_setting("webcam_camera", &settings.webcam_camera.to_string())?;
        tx.commit().map_err(|error| error.to_string())
    }

    fn set_setting(&self, key: &str, value: &str) -> Result<(), String> {
        self.conn
            .execute(
                "INSERT INTO setting (key, value) VALUES (?1, ?2)
                 ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                params![key, value],
            )
            .map_err(|error| error.to_string())?;
        Ok(())
    }

    fn setting(&self, key: &str) -> Result<Option<String>, String> {
        self.conn.query_row("SELECT value FROM setting WHERE key = ?1", [key], |row| row.get(0))
            .optional().map_err(|error| error.to_string())
    }

    /// Notes which version runs, and says whether this is its first start over an older one's
    /// data. Versions from before this was noted count as older. A failure is a no: said yes
    /// without being noted, it would be yes at every start.
    pub fn first_start_after_update(&self, version: &str) -> bool {
        match self.setting(LAST_VERSION_KEY) {
            Ok(last) if last.as_deref() != Some(version) => {
                self.set_setting(LAST_VERSION_KEY, version).is_ok() && (last.is_some() || self.had_data)
            }
            _ => false,
        }
    }

    /// A saved value kept as JSON. One that can't be read is an error once: it moves to
    /// `<key>.unreadable`, where no save writes over it, and the next read starts afresh.
    fn json_setting<T: serde::de::DeserializeOwned + Default>(&self, key: &str) -> Result<T, String> {
        let Some(text) = self.setting(key)? else {
            return Ok(T::default());
        };
        serde_json::from_str(&text).map_err(|error| {
            let moved = self.conn.execute("UPDATE OR REPLACE setting SET key = key || '.unreadable' WHERE key = ?1", [key]);
            crate::plain("Something Supervisor had saved was damaged, so it was set aside. Try again.", format!("{key}: {error}; set aside: {moved:?}"))
        })
    }

    /// Activity keys the user answered "work" for after a session.
    pub fn known_work(&self) -> Result<Vec<String>, String> {
        self.json_setting(KNOWN_WORK_KEY)
    }

    /// The answers to "were any of these a distraction?": this session's time on each named
    /// distraction becomes distracted time, and the rest is remembered as work.
    pub fn review_session(&self, session_id: u64, distractions: &[(String, String)], work: &[String]) -> Result<(), String> {
        // Before the transaction: one that can't be read is set aside, which must not be undone.
        let mut known = self.known_work()?;
        let tx = self.conn.unchecked_transaction().map_err(|error| error.to_string())?;
        for (kind, key) in distractions {
            tx.execute("UPDATE span SET state = 'distracted'
                        WHERE session_id = ?1 AND kind = ?2 AND activity_key = ?3 AND state = 'focused'",
                params![session_id, kind, key]).map_err(|error| error.to_string())?;
        }
        for key in work {
            if !known.contains(key) {
                known.push(key.clone());
            }
        }
        known.retain(|key| !distractions.iter().any(|(_, named)| named == key));
        self.set_setting(KNOWN_WORK_KEY, &serde_json::to_string(&known).map_err(|error| error.to_string())?)?;
        self.recompute_session_metrics(session_id)?;
        tx.commit().map_err(|error| error.to_string())
    }

    /// Moves one app's or site's time in a session between work and distraction, for that
    /// session only; the rules are untouched. Moved to work it is remembered as work, so the
    /// review never asks about it; moved to distraction it is forgotten as work.
    pub fn set_session_app_distraction(&self, session_id: u64, kind: &str, key: &str, distraction: bool) -> Result<(), String> {
        let mut known = self.known_work()?;
        let tx = self.conn.unchecked_transaction().map_err(|error| error.to_string())?;
        let sql = if distraction {
            "UPDATE span SET state = 'distracted'
             WHERE session_id = ?1 AND kind = ?2 AND activity_key = ?3 AND state = 'focused'"
        } else {
            "UPDATE span SET state = 'focused'
             WHERE session_id = ?1 AND kind = ?2 AND activity_key = ?3 AND state IN ('distracted', 'suspicious')"
        };
        tx.execute(sql, params![session_id, kind, key]).map_err(|error| error.to_string())?;
        known.retain(|item| item != key);
        if !distraction {
            known.push(key.to_string());
        }
        self.set_setting(KNOWN_WORK_KEY, &serde_json::to_string(&known).map_err(|error| error.to_string())?)?;
        self.recompute_session_metrics(session_id)?;
        tx.commit().map_err(|error| error.to_string())
    }

    pub fn load_phrase_library(&self) -> Result<StoredPhraseLibrary, String> {
        clean_phrase_library(self.json_setting(PHRASE_LIBRARY_KEY)?)
    }

    /// The bundled lines whose words the user changed. A line only moved to another moment or
    /// personality still says what it came with. `None` when the saved lines can't be read; the
    /// page's own read is the one that says so, and nothing is set aside here.
    pub fn rewritten_lines(&self) -> Option<BTreeSet<String>> {
        #[derive(Deserialize)]
        struct Bundled {
            phrases: Vec<StoredPhrase>,
        }
        let bundled: Bundled = serde_json::from_str(include_str!("../../scripts/starter_lines.json")).ok()?;
        let saved = match self.setting(PHRASE_LIBRARY_KEY).ok()? {
            Some(text) => Some(text),
            // The page may have read them first.
            None => self.setting(&format!("{PHRASE_LIBRARY_KEY}.unreadable")).ok()?,
        };
        let library: StoredPhraseLibrary = saved.map_or(Ok(Default::default()), |text| serde_json::from_str(&text)).ok()?;
        let rewritten = |line: &StoredPhrase| bundled.phrases.iter().any(|item| item.id == line.id && item.text != line.text);
        Some(library.phrase_overrides.into_iter().filter(rewritten).map(|line| line.id).collect())
    }

    pub fn save_phrase_library(
        &self,
        library: StoredPhraseLibrary,
    ) -> Result<StoredPhraseLibrary, String> {
        let library = clean_phrase_library(library)?;
        let value = serde_json::to_string(&library).map_err(|error| error.to_string())?;
        self.set_setting(PHRASE_LIBRARY_KEY, &value)?;
        Ok(library)
    }

    fn load_rules(&self) -> Result<Vec<AppRule>, String> {
        match self.saved_rules()? {
            Some(rules) => Ok(rules),
            None => {
                let starter = starter_rules();
                self.replace_rules(&starter)?;
                Ok(starter)
            }
        }
    }

    /// `None` until rules are first saved, so an emptied rule list stays empty.
    fn saved_rules(&self) -> Result<Option<Vec<AppRule>>, String> {
        let stored = self.read_rules()?;
        let initialized = self.setting("rules.initialized")?.is_some();
        Ok((initialized || !stored.is_empty()).then_some(stored))
    }

    pub fn read_rules(&self) -> Result<Vec<AppRule>, String> {
        let mut stmt = self
            .conn
            .prepare("SELECT target, value FROM rule ORDER BY id ASC")
            .map_err(|error| error.to_string())?;
        let rows = stmt
            .query_map([], |row| {
                Ok(AppRule { target: parse_rule_target(row.get(0)?), value: row.get(1)? })
            })
            .map_err(|error| error.to_string())?;
        rows.collect::<Result<Vec<_>, _>>()
            .map_err(|error| error.to_string())
    }

    /// Writes the rules. History is not touched: rules apply from the next sample on.
    pub fn replace_rules(&self, rules: &[AppRule]) -> Result<(), String> {
        let tx = self.conn.unchecked_transaction().map_err(|e| e.to_string())?;
        tx.execute("DELETE FROM rule", [])
            .map_err(|error| error.to_string())?;
        for rule in rules {
            tx.execute(
                "INSERT INTO rule (target, value, classification, source) VALUES (?1, ?2, 'distracting', 'user')",
                params![rule.target.key(), rule.value],
            )
            .map_err(|error| error.to_string())?;
        }
        self.set_setting("rules.initialized", "true")?;
        tx.commit().map_err(|error| error.to_string())
    }

    pub fn insert_session(
        &self,
        goal: &str,
        strictness: Strictness,
        started_at: &str,
        planned_seconds: u64,
    ) -> Result<u64, String> {
        self.conn
            .execute(
                "INSERT INTO session (goal, strictness, started_at, planned_seconds)
                 VALUES (?1, ?2, ?3, ?4)",
                params![goal, strictness_key(strictness), started_at, planned_seconds],
            )
            .map_err(|error| error.to_string())?;
        Ok(self.conn.last_insert_rowid() as u64)
    }

    pub fn close_session(
        &self,
        id: u64,
        ended_at: &str,
        ended_reason: &str,
        elapsed_seconds: u64,
    ) -> Result<(), String> {
        let tx = self.conn.unchecked_transaction().map_err(|error| error.to_string())?;
        tx
            .execute(
                "UPDATE session SET ended_at = ?1, ended_reason = ?2, elapsed_seconds = ?3
                 WHERE id = ?4",
                params![ended_at, ended_reason, elapsed_seconds, id],
            )
            .map_err(|error| error.to_string())?;
        self.fill_span_holes(id)?;
        self.recompute_session_metrics(id)?;
        tx.commit().map_err(|error| error.to_string())?;
        Ok(())
    }

    fn insert_span(
        &self,
        session_id: u64,
        activity: &Activity,
        state: &str,
        started_offset_seconds: u64,
        seconds: u64,
    ) -> Result<(), String> {
        if seconds == 0 {
            return Ok(());
        }
        // `app` and `category` are retired columns, kept so older databases stay readable.
        self.conn
            .execute(
                "INSERT INTO span (session_id, app, kind, activity_key, label, source, category, state,
                                   started_offset_seconds, seconds)
                 VALUES (?1, '', ?2, ?3, ?4, ?5, '', ?6, ?7, ?8)",
                params![
                    session_id,
                    activity.kind.key(),
                    activity.key,
                    activity.label,
                    activity.source.key(),
                    state,
                    started_offset_seconds,
                    seconds
                ],
            )
            .map_err(|error| error.to_string())?;
        Ok(())
    }

    pub fn insert_event(
        &self,
        session_id: u64,
        at_offset_seconds: u64,
        kind: &str,
        detail: Option<&str>,
    ) -> Result<(), String> {
        self.conn
            .execute(
                "INSERT INTO event (session_id, at_offset_seconds, kind, detail)
                 VALUES (?1, ?2, ?3, ?4)",
                params![session_id, at_offset_seconds, kind, detail],
            )
            .map_err(|error| error.to_string())?;
        Ok(())
    }

    /// Refresh the unfinished span in place; repeated checkpoints do not add history rows.
    pub fn checkpoint_span(
        &self,
        session_id: u64,
        activity: &Activity,
        state: &str,
        started_offset_seconds: u64,
        seconds: u64,
    ) -> Result<(), String> {
        if seconds == 0 {
            // A span closed where it began (Away dated back to its start) holds no time, but an
            // earlier checkpoint may have saved it with some; that row must go.
            self.conn.execute(
                "DELETE FROM span WHERE session_id = ?1 AND started_offset_seconds = ?2",
                params![session_id, started_offset_seconds],
            ).map_err(|error| error.to_string())?;
            return Ok(());
        }
        let changed = self.conn.execute(
            "UPDATE span SET kind = ?2, activity_key = ?3, label = ?4,
                 source = ?5, state = ?6, seconds = ?8
             WHERE session_id = ?1 AND started_offset_seconds = ?7",
            params![session_id, activity.kind.key(), activity.key,
                activity.label, activity.source.key(), state, started_offset_seconds, seconds],
        ).map_err(|error| error.to_string())?;
        if changed == 0 {
            self.insert_span(session_id, activity, state, started_offset_seconds, seconds)?;
        }
        Ok(())
    }

    /// Sessions a crash left open are ended, so History lists them. Nothing reads when they
    /// ended, only that they did; their run time is their spans' (`RUN_SECONDS_SQL`).
    pub fn recover_orphans(&self) -> Result<(), String> {
        let ids: Vec<i64> = {
            let mut stmt = self
                .conn
                .prepare("SELECT id FROM session WHERE ended_at IS NULL")
                .map_err(|error| error.to_string())?;
            let rows = stmt
                .query_map([], |row| row.get(0))
                .map_err(|error| error.to_string())?;
            rows.collect::<Result<Vec<_>, _>>()
                .map_err(|error| error.to_string())?
        };
        // All or nothing: a session marked ended without its totals would never get them.
        let tx = self.conn.unchecked_transaction().map_err(|error| error.to_string())?;
        for id in ids {
            self.conn
                .execute(
                    "UPDATE session SET ended_at = ?1, ended_reason = 'abandoned' WHERE id = ?2",
                    params![utc_now(), id],
                )
                .map_err(|error| error.to_string())?;
            self.fill_span_holes(id as u64)?;
            self.recompute_session_metrics(id as u64)?;
        }
        tx.commit().map_err(|error| error.to_string())
    }

    /// Safety net: a session's spans must tile it. Any hole left by a recorder bug becomes
    /// lost time instead of a blank in the report, and is logged so it gets fixed.
    fn fill_span_holes(&self, session_id: u64) -> Result<(), String> {
        let mut cursor = 0u64;
        for span in self.load_spans_for_session(session_id)? {
            if span.started_offset_seconds > cursor {
                let gap = span.started_offset_seconds - cursor;
                eprintln!("supervisor: session {session_id} had a {gap}s timeline hole at {cursor}s");
                self.repaired_seconds.set(self.repaired_seconds.get() + gap);
                self.insert_span(session_id, &Activity::unknown(), "unknown", cursor, gap)?;
            }
            cursor = cursor.max(span.started_offset_seconds + span.seconds);
        }
        Ok(())
    }

    /// Every write fails, as on a full disk, until turned off.
    #[cfg(test)]
    pub fn refuse_writes(&self, refuse: bool) {
        self.conn.execute_batch(&format!("PRAGMA query_only = {refuse}")).unwrap();
    }

    #[cfg(test)]
    pub fn repaired_seconds(&self) -> u64 {
        self.repaired_seconds.get()
    }

    fn recompute_session_metrics(&self, session_id: u64) -> Result<(), String> {
        let spans = self.load_spans_for_session(session_id)?;
        let events = self.load_events_for_session(session_id)?;

        // `distracted_seconds` stays 0: nothing reads it, and the spans hold it.
        let mut focused_seconds = 0u64;
        let mut idle_seconds = 0u64;
        let mut phone_seconds = 0u64;

        for span in &spans {
            match span.state.as_str() {
                "focused" => focused_seconds += span.seconds,
                "phone" => phone_seconds += span.seconds,
                "idle" | "unknown" => idle_seconds += span.seconds,
                _ => {}
            }
        }

        let nudge_count = events
            .iter()
            .filter(|event| event.kind == "nudge")
            .count() as u64;

        let stretches = focused_stretches(&spans);
        let longest_stretch_seconds = stretches.iter().copied().max().unwrap_or(0);

        self.conn
            .execute(
                "UPDATE session SET
                    focused_seconds = ?1,
                    idle_seconds = ?2,
                    nudge_count = ?3,
                    longest_stretch_seconds = ?4,
                    phone_seconds = ?5
                 WHERE id = ?6",
                params![
                    focused_seconds,
                    idle_seconds,
                    nudge_count,
                    longest_stretch_seconds,
                    phone_seconds,
                    session_id
                ],
            )
            .map_err(|error| error.to_string())?;
        Ok(())
    }

    pub fn list_history(&self, limit: usize) -> Result<Vec<SessionSummary>, String> {
        self.summaries("ORDER BY started_at DESC LIMIT ?1", [limit as i64], |_| true)
    }

    fn top_hints_for_session(&self, session_id: u64) -> Result<Vec<String>, String> {
        let mut stmt = self
            .conn
            .prepare(&format!(
                "SELECT kind, activity_key, MAX(label), SUM(seconds) AS total
                 FROM span
                 WHERE session_id = ?1 AND state NOT IN ('unknown', 'idle')
                   AND NOT (kind = 'app' AND activity_key IN ('{UNKNOWN_KEY}', '{SUPERVISOR_KEY}'))
                 GROUP BY kind, activity_key
                 ORDER BY total DESC, activity_key ASC
                 LIMIT 3"
            ))
            .map_err(|error| error.to_string())?;
        let rows = stmt
            .query_map([session_id], |row| {
                let kind: String = row.get(0)?;
                let key: String = row.get(1)?;
                let label: String = row.get(2)?;
                Ok(self.display_label(&kind, &key, label))
            })
            .map_err(|error| error.to_string())?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|error| error.to_string())
    }

    pub fn get_session_report(&self, id: u64) -> Result<SessionReport, String> {
        self.refresh_native_app_names()?;
        let row = self
            .conn
            .query_row(
                &format!(
                    "SELECT goal, strictness, started_at, ended_reason,
                            focused_seconds, idle_seconds, phone_seconds,
                            nudge_count, longest_stretch_seconds, {RUN_SECONDS_SQL}
                     FROM session WHERE id = ?1"
                ),
                [id],
                |row| {
                    Ok((
                        row.get::<_, String>(0)?,
                        row.get::<_, String>(1)?,
                        row.get::<_, String>(2)?,
                        row.get::<_, Option<String>>(3)?,
                        row.get::<_, i64>(4)?,
                        row.get::<_, i64>(5)?,
                        row.get::<_, i64>(6)?,
                        row.get::<_, i64>(7)?,
                        row.get::<_, i64>(8)?,
                        row.get::<_, i64>(9)? as u64,
                    ))
                },
            )
            .map_err(|error| error.to_string())?;

        let (
            goal,
            strictness,
            started_at,
            ended_reason,
            focused_seconds,
            idle_seconds,
            phone_seconds,
            nudge_count,
            longest_stretch_seconds,
            duration_seconds,
        ) = row;

        // Of the time at the desk: away and asleep time are neither work nor a distraction.
        let focus_percent = rounded_percent(
            focused_seconds as u64,
            duration_seconds.saturating_sub(idle_seconds.max(0) as u64),
        );

        let spans = self.load_spans_for_session(id)?;
        let apps = apps_from_spans(&spans);
        let events = self.load_events_for_session(id)?;

        Ok(SessionReport {
            id,
            goal,
            strictness,
            started_at,
            ended_reason,
            duration_seconds,
            focus_percent,
            focused_seconds: focused_seconds as u64,
            phone_seconds: phone_seconds as u64,
            nudge_count: nudge_count as u64,
            longest_stretch_seconds: longest_stretch_seconds as u64,
            spans,
            apps,
            events,
        })
    }

    /// Focused time per local day for `start` ≤ day < `end_exclusive` (both `YYYY-MM-DD`); days
    /// without a finished session are left out. Feeds the History week picker.
    pub fn get_focus_days(&self, start: &str, end_exclusive: &str) -> Result<Vec<DailyFocus>, String> {
        Ok(daily_focus(&self.recap_sessions(Some(parse_day(start)?), Some(parse_day(end_exclusive)?))?))
    }

    pub fn get_trends(&self) -> Result<TrendsData, String> {
        let sessions = self.recap_sessions(None, None)?;
        let today = local_today();
        let monday = monday_on_or_before(today);
        let oldest = monday.saturating_sub(time::Duration::days(((TREND_WEEK_COUNT - 1) * 7) as i64));
        let oldest_day = format_day(oldest);
        let has_earlier = sessions.iter().any(|session| session.day < oldest_day);
        let daily_focus = daily_focus(&sessions);

        let weeks = self.trend_periods(TrendUnit::Week, today, Some(oldest))?;
        Ok(TrendsData {
            daily_focus,
            weeks,
            has_earlier,
        })
    }

    pub fn get_history_week(&self, week_start: &str) -> Result<HistoryWeek, String> {
        let monday = monday_on_or_before(parse_day(week_start)?);
        let next_monday = monday.saturating_add(time::Duration::days(7));
        let (from, to) = padded_day_bounds(monday, next_monday);
        let (start, end) = (format_day(monday), format_day(next_monday));
        let sessions = self.summaries(
            "AND substr(started_at, 1, 10) >= ?1 AND substr(started_at, 1, 10) < ?2 ORDER BY started_at DESC",
            params![from, to],
            |summary| local_day_in(&summary.started_at, &start, &end),
        )?;
        // Start times are UTC and sort as text, so the first one is the oldest day.
        let oldest: Option<String> = self
            .conn
            .query_row("SELECT MIN(started_at) FROM session WHERE ended_at IS NOT NULL", [], |row| row.get(0))
            .map_err(|error| error.to_string())?;
        Ok(HistoryWeek {
            oldest_day: oldest.as_deref().map(local_day),
            week_start: start,
            sessions,
        })
    }

    /// The Monday-to-Sunday week containing `day`.
    pub fn get_week_recap(&self, day: &str) -> Result<WeekRecap, String> {
        self.refresh_native_app_names()?;
        let start = monday_on_or_before(parse_day(day)?);
        let end_exclusive = start.saturating_add(time::Duration::days(7));
        let sessions = self.recap_sessions(Some(start), Some(end_exclusive))?;
        let by_day = day_totals(&sessions);
        let mut stats = SpanStats::default();
        let mut all_spans = Vec::new();
        for session in &sessions {
            let spans = self.load_spans_for_session(session.id)?;
            stats.add(&spans);
            all_spans.extend(spans);
        }
        Ok(WeekRecap {
            start: format_day(start),
            focus_seconds: by_day.values().sum(),
            session_count: sessions.len() as u64,
            buckets: day_buckets(start, &by_day),
            longest_stretch_seconds: longest_stretch(&sessions),
            recovery_median_seconds: stats.recovery_median(),
            apps: apps_from_spans(&all_spans),
        })
    }

    /// The calendar month containing `day`.
    pub fn get_month_recap(&self, day: &str) -> Result<MonthRecap, String> {
        let start = TrendUnit::Month.start_of(parse_day(day)?);
        let end_exclusive = TrendUnit::Month.next(start);
        let sessions = self.recap_sessions(Some(start), Some(end_exclusive))?;
        let by_day = day_totals(&sessions);
        let mut days = Vec::new();
        let mut cursor = start;
        while cursor < end_exclusive {
            let label = format_day(cursor);
            days.push(RecapBucket {
                focus_seconds: *by_day.get(&label).unwrap_or(&0),
                label,
            });
            cursor = cursor.saturating_add(time::Duration::days(1));
        }
        Ok(MonthRecap {
            start: format_day(start),
            focus_seconds: by_day.values().sum(),
            session_count: sessions.len() as u64,
            longest_stretch_seconds: longest_stretch(&sessions),
            days,
        })
    }

    /// Finished sessions whose local day is in `start_day` ≤ day < `end_day`, oldest first. A
    /// `None` bound leaves that end open.
    fn recap_sessions(&self, start_day: Option<time::Date>, end_day: Option<time::Date>) -> Result<Vec<RecapSession>, String> {
        let from = start_day.map(|day| padded_day_bounds(day, day).0).unwrap_or_default();
        let to = end_day.map(|day| padded_day_bounds(day, day).1);
        let (start_day, end_day) = (start_day.map(format_day), end_day.map(format_day));
        let mut stmt = self
            .conn
            .prepare(
                "SELECT id, started_at, focused_seconds, longest_stretch_seconds
                 FROM session
                 WHERE ended_at IS NOT NULL
                   AND substr(started_at, 1, 10) >= ?1
                   AND (?2 IS NULL OR substr(started_at, 1, 10) < ?2)
                 ORDER BY started_at ASC",
            )
            .map_err(|error| error.to_string())?;
        let rows = stmt
            .query_map(params![from, to], |row| {
                Ok(RecapSession {
                    id: row.get::<_, i64>(0)? as u64,
                    day: local_day(&row.get::<_, String>(1)?),
                    focused_seconds: row.get::<_, i64>(2)?.max(0) as u64,
                    longest_stretch_seconds: row.get::<_, i64>(3)?.max(0) as u64,
                })
            })
            .map_err(|error| error.to_string())?;
        let mut sessions = Vec::new();
        for row in rows {
            let session = row.map_err(|error| error.to_string())?;
            if start_day.as_ref().is_none_or(|start| session.day >= *start)
                && end_day.as_ref().is_none_or(|end| session.day < *end)
            {
                sessions.push(session);
            }
        }
        Ok(sessions)
    }

    /// Finished sessions whose goal contains `query` (case-insensitive), newest first.
    pub fn search_sessions(&self, query: &str) -> Result<Vec<SessionSummary>, String> {
        let needle = query.trim().to_lowercase();
        if needle.is_empty() {
            return Ok(Vec::new());
        }
        // Matched here: SQLite's lower() knows only A to Z.
        let left = std::cell::Cell::new(100);
        self.summaries("ORDER BY started_at DESC", [], |summary| {
            let hit = left.get() > 0 && summary.goal.to_lowercase().contains(&needle);
            left.set(left.get() - usize::from(hit));
            hit
        })
    }

    /// Finished sessions matching `filter` (SQL after the WHERE), that `keep` accepts, filled in.
    fn summaries(
        &self,
        filter: &str,
        params: impl rusqlite::Params,
        keep: impl Fn(&SessionSummary) -> bool,
    ) -> Result<Vec<SessionSummary>, String> {
        let mut stmt = self
            .conn
            .prepare(&format!(
                "SELECT id, goal, started_at, focused_seconds, nudge_count, {RUN_SECONDS_SQL}
                 FROM session WHERE ended_at IS NOT NULL {filter}"
            ))
            .map_err(|error| error.to_string())?;
        let rows = stmt.query_map(params, summary_from_row).map_err(|error| error.to_string())?;
        let mut summaries = Vec::new();
        for row in rows {
            let summary = row.map_err(|error| error.to_string())?;
            if keep(&summary) {
                summaries.push(self.complete_summary(summary)?);
            }
        }
        Ok(summaries)
    }

    fn complete_summary(&self, mut summary: SessionSummary) -> Result<SessionSummary, String> {
        summary.top_hints = self.top_hints_for_session(summary.id)?;
        summary.segments = summary_segments(&self.load_spans_for_session(summary.id)?);
        Ok(summary)
    }

    /// Every week or month from the first one with a session through the current one, empty ones
    /// between included, oldest first. Trends pages through these itself.
    pub fn get_trend_periods(&self, unit: TrendUnit) -> Result<Vec<TrendPeriod>, String> {
        self.trend_periods(unit, local_today(), None)
    }

    /// The periods from the first with a session (on or after `since`) through the one holding
    /// `today`. One pass over the sessions; each session's spans feed its period's figures.
    fn trend_periods(
        &self,
        unit: TrendUnit,
        today: time::Date,
        since: Option<time::Date>,
    ) -> Result<Vec<TrendPeriod>, String> {
        let mut buckets = std::collections::BTreeMap::<time::Date, (u64, u64, SpanStats)>::new();
        for session in self.recap_sessions(since, None)? {
            let Ok(day) = parse_day(&session.day) else {
                continue;
            };
            let entry = buckets.entry(unit.start_of(day)).or_default();
            entry.0 += 1;
            entry.1 += session.focused_seconds;
            entry.2.add(&self.load_spans_for_session(session.id)?);
        }
        let Some(&first) = buckets.keys().next() else {
            return Ok(Vec::new());
        };
        let last = unit.start_of(today).max(*buckets.keys().next_back().unwrap_or(&first));
        let mut periods = Vec::new();
        let mut start = first;
        while start <= last {
            let (session_count, focus_seconds, stats) = buckets.remove(&start).unwrap_or_default();
            periods.push(TrendPeriod {
                start: format_day(start),
                session_count,
                focus_seconds,
                median_stretch_seconds: median(&stats.stretches),
                recovery_median_seconds: stats.recovery_median(),
            });
            let next = unit.next(start);
            // `next` saturates at the last representable date (a session from a broken
            // clock dated 9999); without this the loop never ends.
            if next <= start {
                break;
            }
            start = next;
        }
        Ok(periods)
    }

    pub fn delete_session(&self, id: u64) -> Result<(), String> {
        let ended_at = self.conn.query_row(
            "SELECT ended_at FROM session WHERE id = ?1",
            [id],
            |row| row.get::<_, Option<String>>(0),
        ).optional().map_err(|error| error.to_string())?;
        match ended_at {
            Some(None) => Err("Stop the session before deleting it.".to_string()),
            Some(Some(_)) => self.delete_waiting(id),
            None => Ok(()),
        }
    }

    /// Bytes the database uses; pages freed by deletes don't count, so this drops at once.
    pub fn history_bytes(&self) -> Result<u64, String> {
        self.conn
            .query_row(
                "SELECT (page_count - freelist_count) * page_size
                 FROM pragma_page_count(), pragma_freelist_count(), pragma_page_size()",
                [],
                |row| row.get::<_, i64>(0),
            )
            .map(|bytes| bytes.max(0) as u64)
            .map_err(|error| error.to_string())
    }

    /// Deletes a session whatever its row says: one that ended may still look open, its end unsaved.
    pub fn delete_waiting(&self, id: u64) -> Result<(), String> {
        self.conn.execute("DELETE FROM session WHERE id = ?1", [id]).map_err(|error| error.to_string())?;
        Ok(())
    }

    /// Deletes every finished session, all at once or not at all; `waiting` are those whose
    /// end is not saved yet. Returns the database file for `finish_deleting_history`, which
    /// the caller runs once the sessions lock is free.
    pub fn delete_all_history(&self, waiting: &[u64]) -> Result<Option<PathBuf>, String> {
        let tx = self.conn.unchecked_transaction().map_err(|error| error.to_string())?;
        for id in waiting {
            self.delete_waiting(*id)?;
        }
        // What the review learned belongs to that history. So do the names of every app and
        // site seen, except those a rule still points at (a rule's key must keep naming the
        // same app; app rules keep the case they were typed in, keys are lower case) and those
        // in the spans left, which are the running session's: forgetting its identities would
        // give an app a second key mid-session.
        tx.execute_batch(&format!(
            "DELETE FROM session WHERE ended_at IS NOT NULL;
             DELETE FROM setting WHERE key IN ('{KNOWN_WORK_KEY}', '{KNOWN_WORK_KEY}.unreadable', '{RESET_KEY}');
             DELETE FROM app_name WHERE key NOT IN (SELECT lower(value) FROM rule WHERE target = 'app')
                                    AND key NOT IN (SELECT activity_key FROM span);
             DELETE FROM app_identity WHERE key NOT IN (SELECT lower(value) FROM rule WHERE target = 'app')
                                        AND key NOT IN (SELECT activity_key FROM span);
             DELETE FROM site_name WHERE key NOT IN (SELECT value FROM rule WHERE target = 'website');",
        ))
        .map_err(|error| error.to_string())?;
        tx.commit().map_err(|error| error.to_string())?;
        // The delete stands either way: a failed reload is a failed read, not a failed delete.
        if let Err(error) = self.load_names("site_name", &self.site_names)
            .and_then(|()| self.load_names("app_name", &self.app_names))
            .and_then(|()| self.load_app_identities())
            .and_then(|()| self.refresh_native_app_names())
        {
            self.record_failure("read names", error);
        }
        Ok(self.conn.path().filter(|path| !path.is_empty()).map(PathBuf::from))
    }

    fn reset_notice(&self) -> Option<StorageNotice> {
        serde_json::from_str(&self.setting(RESET_KEY).ok()??).ok()
    }

    pub fn forget_reset(&self) -> Result<(), String> {
        self.conn.execute("DELETE FROM setting WHERE key = ?1", [RESET_KEY]).map_err(|error| error.to_string())?;
        Ok(())
    }

    /// In a repair: copies the user's own choices (settings, which hold the lines and
    /// personalities, rules and names) and the past sessions from the damaged file, all that
    /// can be read. A session whose timeline can't be read comes without it; its totals are
    /// its own. Whether the settings and the sessions came over; an error only when nothing
    /// could be written or the file was held, which another try may get past.
    fn keep_from(&self, damaged: &Path) -> rusqlite::Result<(bool, SessionsKept)> {
        // Without this, one damaged line in the file's table list makes SQLite refuse all of it.
        self.conn.execute_batch("PRAGMA writable_schema = ON")?;
        let kept = self.copy_from(damaged);
        self.conn.execute_batch("PRAGMA writable_schema = OFF")?;
        kept
    }

    fn copy_from(&self, damaged: &Path) -> rusqlite::Result<(bool, SessionsKept)> {
        // Read-only, so the damaged file stays as it was.
        if let Err(error) = self.conn.execute("ATTACH DATABASE ?1 AS old", [file_uri(damaged, "mode=ro")]) {
            if is_passing(&error) {
                return Err(error);
            }
            eprintln!("supervisor storage: read the damaged file: {error}");
            return Ok((false, SessionsKept::None));
        }
        let settings = self.copy_readable("setting", "1")?;
        for table in ["rule", "site_name", "app_name", "app_identity"] {
            self.copy_readable(table, "1")?;
        }
        step();
        let sessions = if self.copy_readable("session", "1")? { SessionsKept::All } else { self.copy_each_session()? };
        step();
        for table in ["span", "event"] {
            // The + keeps the damaged file's index out of it, which may be what is damaged.
            if !self.copy_readable(table, "+session_id IN (SELECT id FROM main.session)")? {
                for id in self.session_ids()? {
                    self.copy_readable(table, &format!("session_id = {id}"))?;
                }
            }
            step();
        }
        self.conn.execute_batch("DETACH DATABASE old")?;
        Ok((settings, sessions))
    }

    /// The sessions one at a time, for a table that can't be copied whole.
    fn copy_each_session(&self) -> rusqlite::Result<SessionsKept> {
        // A damaged page ends a read, so the ids come from both ends of the table, and from
        // the timelines for those in between.
        let mut ids = BTreeSet::new();
        for query in [
            "SELECT id FROM old.session NOT INDEXED ORDER BY id",
            "SELECT id FROM old.session NOT INDEXED ORDER BY id DESC",
            "SELECT session_id FROM old.event",
            "SELECT session_id FROM old.span",
        ] {
            if let Ok(mut stmt) = self.conn.prepare(query) {
                ids.extend(stmt.query_map([], |row| row.get::<_, i64>(0))?.flatten());
            }
        }
        for id in ids {
            self.copy_readable("session", &format!("id = {id}"))?;
        }
        Ok(if self.session_ids()?.is_empty() { SessionsKept::None } else { SessionsKept::Some })
    }

    fn session_ids(&self) -> rusqlite::Result<Vec<i64>> {
        self.conn.prepare("SELECT id FROM main.session")?.query_map([], |row| row.get(0))?.collect()
    }

    /// Replaces the matching rows of a table with the damaged file's. False, and nothing
    /// changed, when one can't be read or holds a value of the wrong type: that would make
    /// every later read of the table fail.
    fn copy_readable(&self, table: &str, rows: &str) -> rusqlite::Result<bool> {
        let copy = || -> rusqlite::Result<bool> {
            let tx = self.conn.unchecked_transaction()?;
            tx.execute_batch(&format!(
                "DELETE FROM main.{table} WHERE {rows}; INSERT INTO main.{table} SELECT * FROM old.{table} WHERE {rows};"
            ))?;
            let text: Vec<bool> = tx.prepare(&format!("SELECT type = 'TEXT' FROM pragma_table_info('{table}')"))?
                .query_map([], |row| row.get(0))?.collect::<rusqlite::Result<_>>()?;
            {
                let mut stmt = tx.prepare(&format!("SELECT * FROM main.{table} WHERE {rows}"))?;
                let mut copied = stmt.query([])?;
                while let Some(row) = copied.next()? {
                    for (index, text) in text.iter().enumerate() {
                        let sound = match row.get_ref(index)? {
                            rusqlite::types::ValueRef::Null => true,
                            rusqlite::types::ValueRef::Text(value) => *text && std::str::from_utf8(value).is_ok(),
                            rusqlite::types::ValueRef::Integer(_) => !text,
                            _ => false,
                        };
                        if !sound {
                            return Ok(false);
                        }
                    }
                }
            }
            tx.commit()?;
            Ok(true)
        };
        match copy() {
            Err(error) if is_passing(&error) => Err(error),
            Err(error) => {
                eprintln!("supervisor storage: {table} from the damaged file: {error}");
                Ok(false)
            }
            copied => Ok(copied.unwrap_or(false)),
        }
    }

    /// Moves everything in the -wal file into the database itself and empties the -wal. Run at
    /// exit, so a backup or sync of sessions.db alone is not days behind.
    pub fn checkpoint(&self) -> Result<(), String> {
        self.conn
            .execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")
            .map_err(|error| error.to_string())
    }

    /// A session's spans in order, labelled with the names the user sees now.
    fn load_spans_for_session(&self, session_id: u64) -> Result<Vec<ReportSpan>, String> {
        let mut stmt = self
            .conn
            .prepare(
                "SELECT started_offset_seconds, seconds, kind, activity_key, label, state
                 FROM span
                 WHERE session_id = ?1
                 ORDER BY started_offset_seconds ASC",
            )
            .map_err(|error| error.to_string())?;
        let rows = stmt
            .query_map([session_id], |row| {
                let kind: String = row.get(2)?;
                let mut activity_key: String = row.get(3)?;
                let stored: String = row.get(4)?;
                let legacy_shell = kind == "app" && legacy_unidentified_window(&activity_key);
                if legacy_shell {
                    activity_key = UNKNOWN_KEY.to_string();
                }
                let lost_time = kind == "app" && activity_key == UNKNOWN_KEY;
                let state = if lost_time { "unknown".to_string() } else { row.get(5)? };
                let label = if lost_time {
                    UNKNOWN_LABEL.to_string()
                } else {
                    self.display_label(&kind, &activity_key, stored)
                };
                Ok(ReportSpan {
                    started_offset_seconds: row.get::<_, i64>(0)? as u64,
                    seconds: row.get::<_, i64>(1)? as u64,
                    kind,
                    activity_key,
                    label,
                    state,
                    after_pause: false,
                })
            })
            .map_err(|error| error.to_string())?;
        let mut spans = rows.collect::<Result<Vec<_>, _>>().map_err(|error| error.to_string())?;
        let pauses = self.pause_offsets(session_id)?;
        for span in &mut spans {
            span.after_pause = span.started_offset_seconds > 0 && pauses.contains(&span.started_offset_seconds);
        }
        Ok(spans)
    }

    /// Where the session was paused, by hand or for a Pomodoro break: the offsets where the
    /// timeline was cut.
    fn pause_offsets(&self, session_id: u64) -> Result<Vec<u64>, String> {
        let mut stmt = self
            .conn
            .prepare("SELECT at_offset_seconds FROM event WHERE session_id = ?1 AND kind = 'pause'")
            .map_err(|error| error.to_string())?;
        let rows = stmt
            .query_map([session_id], |row| row.get::<_, i64>(0).map(|value| value.max(0) as u64))
            .map_err(|error| error.to_string())?;
        rows.collect::<Result<Vec<_>, _>>().map_err(|error| error.to_string())
    }

    fn load_events_for_session(&self, session_id: u64) -> Result<Vec<ReportEvent>, String> {
        let mut stmt = self
            .conn
            .prepare(
                "SELECT kind, detail
                 FROM event
                 WHERE session_id = ?1
                 ORDER BY at_offset_seconds ASC",
            )
            .map_err(|error| error.to_string())?;
        let rows = stmt
            .query_map([session_id], |row| {
                Ok(ReportEvent {
                    kind: row.get(0)?,
                    detail: row.get(1)?,
                })
            })
            .map_err(|error| error.to_string())?;
        rows.collect::<Result<Vec<_>, _>>()
            .map_err(|error| error.to_string())
    }
}

/// The inverse of `focus_state_key`. `None` for markers that are not focus states
/// ("unknown", "phone").
pub fn focus_state_from_key(key: &str) -> Option<crate::focus::FocusState> {
    use crate::focus::FocusState;
    match key {
        "focused" => Some(FocusState::Focused),
        "suspicious" => Some(FocusState::Suspicious),
        "distracted" => Some(FocusState::Distracted),
        "idle" => Some(FocusState::Idle),
        _ => None,
    }
}

pub fn focus_state_key(state: crate::focus::FocusState) -> &'static str {
    use crate::focus::FocusState;
    match state {
        FocusState::Focused => "focused",
        FocusState::Suspicious => "suspicious",
        FocusState::Distracted => "distracted",
        FocusState::Idle => "idle",
    }
}

/// An app a rule could name: not a browser and not one of Supervisor's own markers.
pub fn ratable(kind: &str, key: &str) -> bool {
    match kind {
        "website" => true,
        "app" => ![SUPERVISOR_KEY, UNKNOWN_KEY, PHONE_KEY].contains(&key) && !website::is_browser(key),
        _ => false,
    }
}

/// Rows written by the old window-class fallback have no trustworthy app identity.
fn legacy_unidentified_window(key: &str) -> bool {
    [
        "xamlexplorerhostislandwindow",
        "shell_traywnd",
        "windows.ui.core.corewindow",
        "shellhost",
    ]
    .contains(&key.to_ascii_lowercase().as_str())
}

fn rounded_percent(part: u64, total: u64) -> u64 {
    (part * 100 + total / 2).checked_div(total).unwrap_or(0)
}

fn day_buckets(monday: time::Date, by_day: &std::collections::BTreeMap<String, u64>) -> Vec<RecapBucket> {
    const LETTERS: [&str; 7] = ["M", "T", "W", "T", "F", "S", "S"];
    (0i64..7)
        .map(|index| {
            let day = monday.saturating_add(time::Duration::days(index));
            RecapBucket {
                label: LETTERS[index as usize].to_string(),
                focus_seconds: *by_day.get(&format_day(day)).unwrap_or(&0),
            }
        })
        .collect()
}

fn monday_on_or_before(date: time::Date) -> time::Date {
    date.saturating_sub(time::Duration::days(i64::from(
        date.weekday().number_days_from_monday(),
    )))
}

/// Seconds from leaving focus to being back on task, one entry per drift. Away and paused time neither starts nor
/// ends a drift and is not counted in it; a legacy hole forgets the drift.
fn drift_recoveries(spans: &[ReportSpan]) -> Vec<u64> {
    let mut recoveries = Vec::new();
    let mut drifting: Option<u64> = None;
    let mut was_focused = false;
    let mut previous_end = 0;
    for span in spans {
        if span.started_offset_seconds > previous_end || span.after_pause {
            drifting = None;
            was_focused = false;
        }
        previous_end = span.started_offset_seconds.saturating_add(span.seconds);
        match span.state.as_str() {
            "focused" => {
                if let Some(seconds) = drifting.take() {
                    recoveries.push(seconds);
                }
                was_focused = true;
            }
            "suspicious" | "distracted" | "phone" => match drifting.as_mut() {
                Some(seconds) => *seconds += span.seconds,
                None if was_focused => drifting = Some(span.seconds),
                None => {}
            },
            _ => {}
        }
    }
    recoveries
}

fn focused_stretches(spans: &[ReportSpan]) -> Vec<u64> {
    let mut stretches = Vec::new();
    let mut current = 0u64;
    let mut previous_end = 0;
    for span in spans {
        if (span.started_offset_seconds > previous_end || span.after_pause) && current > 0 {
            stretches.push(current);
            current = 0;
        }
        previous_end = span.started_offset_seconds.saturating_add(span.seconds);
        match span.state.as_str() {
            "focused" => current += span.seconds,
            "distracted" | "idle" | "suspicious" | "phone" | "unknown" if current > 0 => {
                stretches.push(current);
                current = 0;
            }
            _ => {}
        }
    }
    if current > 0 {
        stretches.push(current);
    }
    stretches
}

static DAY_FORMAT: std::sync::LazyLock<Vec<time::format_description::BorrowedFormatItem<'static>>> =
    std::sync::LazyLock::new(|| time::format_description::parse_borrowed::<1>("[year]-[month]-[day]").expect("day format"));

fn parse_day(value: &str) -> Result<time::Date, String> {
    time::Date::parse(value, &DAY_FORMAT).map_err(|_| "date must be YYYY-MM-DD".to_string())
}

fn format_day(date: time::Date) -> String {
    date.format(&DAY_FORMAT).unwrap_or_default()
}

static STARTUP_OFFSET: std::sync::OnceLock<time::UtcOffset> = std::sync::OnceLock::new();

/// Call before any thread starts. On macOS/Linux `time` refuses to read the local offset from
/// a multi-threaded process, and history days would silently fall back to UTC.
pub fn capture_local_offset() {
    if let Ok(offset) = time::UtcOffset::current_local_offset() {
        let _ = STARTUP_OFFSET.set(offset);
    }
}

/// Per-instant offset where the platform allows it (DST-correct); otherwise the startup one.
/// On macOS `time` refuses once threads exist, so the offset comes from `localtime_r`, which is
/// thread-safe and follows daylight saving and time-zone changes.
fn local_offset_at(instant: time::OffsetDateTime) -> time::UtcOffset {
    #[cfg(target_os = "macos")]
    {
        let seconds = instant.unix_timestamp() as libc::time_t;
        let mut tm: libc::tm = unsafe { std::mem::zeroed() };
        if !unsafe { libc::localtime_r(&seconds, &mut tm) }.is_null() {
            if let Ok(offset) = time::UtcOffset::from_whole_seconds(tm.tm_gmtoff as i32) {
                return offset;
            }
        }
    }
    time::UtcOffset::local_offset_at(instant)
        .ok()
        .or_else(|| STARTUP_OFFSET.get().copied())
        .unwrap_or(time::UtcOffset::UTC)
}

fn local_today() -> time::Date {
    let now = time::OffsetDateTime::now_utc();
    now.to_offset(local_offset_at(now)).date()
}

fn calendar_day(instant: time::OffsetDateTime, offset: time::UtcOffset) -> String {
    format_day(instant.to_offset(offset).date())
}

#[cfg(test)]
thread_local! {
    /// How many times this thread turned a start time into a local day, for the cost tests.
    static LOCAL_DAYS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

fn local_day(started_at: &str) -> String {
    #[cfg(test)]
    LOCAL_DAYS.with(|count| count.set(count.get() + 1));
    let prefix = started_at.get(..10).unwrap_or(started_at).to_string();
    let Ok(instant) = time::OffsetDateTime::parse(
        started_at,
        &time::format_description::well_known::Rfc3339,
    ) else {
        return prefix;
    };
    calendar_day(instant, local_offset_at(instant))
}

/// Focused seconds per local day, oldest first.
fn day_totals(sessions: &[RecapSession]) -> std::collections::BTreeMap<String, u64> {
    let mut days = std::collections::BTreeMap::new();
    for session in sessions {
        *days.entry(session.day.clone()).or_insert(0) += session.focused_seconds;
    }
    days
}

fn daily_focus(sessions: &[RecapSession]) -> Vec<DailyFocus> {
    day_totals(sessions).into_iter().map(|(date, focus_seconds)| DailyFocus { date, focus_seconds }).collect()
}

fn longest_stretch(sessions: &[RecapSession]) -> u64 {
    sessions.iter().map(|session| session.longest_stretch_seconds).max().unwrap_or(0)
}

fn local_day_in(started_at: &str, start: &str, end_exclusive: &str) -> bool {
    let day = local_day(started_at);
    day.as_str() >= start && day.as_str() < end_exclusive
}

// ponytail: ±1 UTC day covers every real zone. Widen this if a zone ever exceeds 24 hours.
fn padded_day_bounds(start: time::Date, end_exclusive: time::Date) -> (String, String) {
    let day = time::Duration::days(1);
    (format_day(start.saturating_sub(day)), format_day(end_exclusive.saturating_add(day)))
}

fn median(values: &[u64]) -> u64 {
    if values.is_empty() {
        return 0;
    }
    let mut sorted = values.to_vec();
    sorted.sort_unstable();
    let mid = sorted.len() / 2;
    if sorted.len().is_multiple_of(2) {
        (sorted[mid - 1] + sorted[mid]) / 2
    } else {
        sorted[mid]
    }
}

/// Time per app/site and group. Groups follow span states, so they sum to the scores.
fn apps_from_spans(spans: &[ReportSpan]) -> Vec<RecapApp> {
    const GROUP_ORDER: [&str; 3] = ["Distractions", "Work", "Away"];
    let mut totals = std::collections::HashMap::<(&'static str, &str, &str), (&str, u64)>::new();
    for span in spans {
        let group = match span.state.as_str() {
            "focused" => "Work",
            "suspicious" | "distracted" | "phone" => "Distractions",
            _ => "Away",
        };
        totals
            .entry((group, &span.kind, &span.activity_key))
            .or_insert((&span.label, 0))
            .1 += span.seconds;
    }
    let mut apps: Vec<RecapApp> = totals
        .into_iter()
        .map(|((group, kind, key), (label, seconds))| RecapApp {
            group: group.to_string(),
            kind: kind.to_string(),
            key: key.to_string(),
            label: label.to_string(),
            seconds,
        })
        .collect();
    let rank = |group: &str| GROUP_ORDER.iter().position(|g| *g == group).unwrap_or(9);
    apps.sort_by(|a, b| {
        rank(&a.group)
            .cmp(&rank(&b.group))
            .then_with(|| b.seconds.cmp(&a.seconds))
            .then_with(|| a.label.cmp(&b.label))
    });
    apps
}

/// The session's spans as runs of one state, in order. Touching spans of the same state merge;
/// time with no span stays a gap, so the list draws as the report's bar does, only smaller.
fn summary_segments(spans: &[ReportSpan]) -> Vec<SummarySegment> {
    let mut segments: Vec<SummarySegment> = Vec::new();
    for span in spans {
        if span.seconds == 0 {
            continue;
        }
        let state = span.state.as_str();
        if let Some(last) = segments.last_mut() {
            let touching = last.started_offset_seconds + last.seconds >= span.started_offset_seconds;
            if last.state == state && touching {
                let end = span.started_offset_seconds + span.seconds;
                last.seconds = end.saturating_sub(last.started_offset_seconds).max(last.seconds);
                continue;
            }
        }
        segments.push(SummarySegment {
            started_offset_seconds: span.started_offset_seconds,
            seconds: span.seconds,
            state: state.to_string(),
        });
    }
    segments
}

/// Reads a row of `summaries`; `complete_summary` adds hints and segments.
fn summary_from_row(row: &rusqlite::Row) -> rusqlite::Result<SessionSummary> {
    Ok(SessionSummary {
        id: row.get::<_, i64>(0)? as u64,
        goal: row.get(1)?,
        started_at: row.get(2)?,
        duration_seconds: row.get::<_, i64>(5)? as u64,
        focus_seconds: row.get::<_, i64>(3)? as u64,
        nudges: row.get::<_, i64>(4)? as u64,
        top_hints: Vec::new(),
        segments: Vec::new(),
    })
}

fn strictness_key(strictness: Strictness) -> &'static str {
    match strictness {
        Strictness::Gentle => "gentle",
        Strictness::Normal => "normal",
        Strictness::Strict => "strict",
    }
}

fn parse_strictness(value: &str) -> Strictness {
    match value {
        "gentle" => Strictness::Gentle,
        "strict" => Strictness::Strict,
        _ => Strictness::Normal,
    }
}

fn parse_rule_target(value: String) -> RuleTarget {
    match value.as_str() {
        "website" => RuleTarget::Website,
        _ => RuleTarget::App,
    }
}

fn clean_block_suggestions(suggestions: &[String]) -> Vec<String> {
    let mut cleaned = Vec::new();
    for suggestion in suggestions {
        let value: String = suggestion.trim().chars().take(160).collect();
        if !value.is_empty()
            && !cleaned
                .iter()
                .any(|item: &String| item.eq_ignore_ascii_case(&value))
        {
            cleaned.push(value);
        }
        if cleaned.len() == 100 {
            break;
        }
    }
    cleaned
}

const MAX_STORED_PHRASES: usize = 1000;

fn clean_phrase_library(library: StoredPhraseLibrary) -> Result<StoredPhraseLibrary, String> {
    Ok(StoredPhraseLibrary {
        custom_tones: clean_block_suggestions(&library.custom_tones),
        custom_phrases: clean_stored_phrases(library.custom_phrases)?,
        phrase_overrides: clean_stored_phrases(library.phrase_overrides)?,
        hidden_phrases: clean_block_suggestions(&library.hidden_phrases),
    })
}

/// One of `PHRASE_MOMENTS`; anything else plays as a back to work line.
fn phrase_moment(moment: &str) -> String {
    PHRASE_MOMENTS.iter().find(|item| item.eq_ignore_ascii_case(moment)).unwrap_or(&"nudge").to_string()
}

fn clean_stored_phrases(phrases: Vec<StoredPhrase>) -> Result<Vec<StoredPhrase>, String> {
    let mut cleaned = Vec::new();
    for phrase in phrases {
        let id: String = phrase
            .id
            .trim()
            .chars()
            .filter(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '_' | '-'))
            .take(80)
            .collect();
        let tone: String = phrase.tone.trim().chars().take(80).collect();
        let text: String = phrase.text.trim().chars().take(140).collect();
        let moment = phrase_moment(phrase.moment.trim());
        if !id.is_empty()
            && !tone.is_empty()
            && !text.is_empty()
            && !cleaned
                .iter()
                .any(|item: &StoredPhrase| item.id.eq_ignore_ascii_case(&id))
        {
            cleaned.push(StoredPhrase { id, tone, text, moment });
        }
    }
    if cleaned.len() > MAX_STORED_PHRASES {
        return Err("That's the most lines Supervisor can keep.".to_string());
    }
    Ok(cleaned)
}

#[cfg(test)]
mod tests {
    use super::*;

    const DISTRACTED: &[&str] = &["suspicious", "distracted", "phone"];

    fn span_at(start: u64, seconds: u64, state: &str) -> ReportSpan {
        ReportSpan {
            started_offset_seconds: start,
            seconds,
            kind: "app".to_string(),
            activity_key: "code".to_string(),
            label: "VS Code".to_string(),
            state: state.to_string(),
            after_pause: false,
        }
    }

    #[test]
    fn summary_segments_merge_touching_runs_and_keep_gaps() {
        let spans = [
            span_at(0, 60, "focused"),
            span_at(60, 30, "focused"),
            span_at(90, 20, "distracted"),
            // A 10 s gap with nothing recorded, then work again.
            span_at(120, 40, "focused"),
            span_at(160, 0, "idle"),
        ];
        let segments = summary_segments(&spans);
        let flat: Vec<(u64, u64, &str)> = segments
            .iter()
            .map(|segment| (segment.started_offset_seconds, segment.seconds, segment.state.as_str()))
            .collect();
        assert_eq!(flat, vec![(0, 90, "focused"), (90, 20, "distracted"), (120, 40, "focused")]);
    }

    fn app(name: &str) -> Activity {
        Activity::app(name)
    }

    #[test]
    fn deleting_all_history_shrinks_the_files() {
        let dir = std::env::temp_dir().join(format!("supervisor-storage-size-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let path = dir.join("sessions.db");
        let (storage, _) = SessionStorage::open(&path).expect("open db");
        let id = storage.insert_session("Size", Strictness::Normal, "2026-09-22T12:00:00Z", 600).unwrap();
        for i in 0..2000 {
            storage.insert_span(id, &app("Code"), "focused", i, 1).unwrap();
        }
        storage.close_session(id, "2026-09-22T12:40:00Z", "stopped", 2000).unwrap();
        storage.checkpoint().unwrap();
        // What is on disk: the database and its -wal.
        let on_disk = || -> u64 {
            ["", "-wal"].iter()
                .map(|end| std::fs::metadata(format!("{}{end}", path.display())).map_or(0, |meta| meta.len()))
                .sum()
        };
        let full = on_disk();
        let path = storage.delete_all_history(&[]).unwrap().expect("a file");
        finish_deleting_history(&path);
        let after = on_disk();
        assert!(after * 2 < full, "{full} bytes before, {after} after");
        drop(storage);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn deleting_all_rules_does_not_restore_defaults() {
        let storage = SessionStorage::open_in_memory().unwrap();
        assert!(!storage.load_rules().unwrap().is_empty());
        storage.replace_rules(&[]).unwrap();
        assert!(storage.load_rules().unwrap().is_empty());
    }

    #[test]
    fn breaks_split_stretches_and_later_activity_stays_in_recap_halves() {
        let storage = SessionStorage::open_in_memory().unwrap();
        let id = storage.insert_session("Break", Strictness::Normal, "2026-09-22T12:00:00Z", 300).unwrap();
        storage.insert_span(id, &app("Editor"), "focused", 0, 60).unwrap();
        storage.insert_span(id, &app("Editor"), "focused", 180, 60).unwrap();
        let mut spans = storage.load_spans_for_session(id).unwrap();
        assert_eq!(focused_stretches(&spans), vec![60, 60]);
        spans[1].state = "distracted".into();
        // A legacy hole forgets the drift instead of guessing how it ended.
        assert!(drift_recoveries(&spans).is_empty());
    }

    #[test]
    fn recovery_counts_only_drifting_time_until_back_on_task() {
        let storage = SessionStorage::open_in_memory().unwrap();
        let id = storage.insert_session("Drift", Strictness::Normal, "2026-09-22T12:00:00Z", 900).unwrap();
        for (activity, state, start, seconds) in [
            (site("youtube.com"), "distracted", 0, 60), // before any focus: not a drift
            (app("Code"), "focused", 60, 120),
            (site("youtube.com"), "suspicious", 180, 20),
            (site("youtube.com"), "distracted", 200, 40),
            (site("youtube.com"), "distracted", 240, 30),
            (app("Notes"), "focused", 270, 60),
            (site("reddit.com"), "distracted", 330, 90), // still drifting at the end
        ] {
            storage.insert_span(id, &activity, state, start, seconds).unwrap();
        }
        let spans = storage.load_spans_for_session(id).unwrap();
        assert_eq!(drift_recoveries(&spans), vec![90]);
    }

    #[test]
    fn a_rule_added_later_leaves_the_report_alone() {
        let storage = SessionStorage::open_in_memory().unwrap();
        storage.replace_rules(&[]).unwrap();
        let id = storage.insert_session("Later", Strictness::Normal, "2026-09-22T12:00:00Z", 600).unwrap();
        storage.insert_span(id, &app("Notion"), "focused", 0, 120).unwrap();
        // Flagged during the session: the decision keeps.
        storage.insert_span(id, &app("Notion"), "distracted", 120, 60).unwrap();
        storage.insert_span(id, &app("Code"), "focused", 180, 120).unwrap();
        storage.close_session(id, "2026-09-22T12:05:00Z", "stopped", 300).unwrap();

        let before = storage.get_session_report(id).unwrap();
        assert_eq!((before.focused_seconds, before.seconds_in(DISTRACTED), before.focus_percent), (240, 60, 80));

        storage.replace_rules(&[AppRule::app("notion")]).unwrap();
        let after = storage.get_session_report(id).unwrap();
        assert_eq!((after.focused_seconds, after.seconds_in(DISTRACTED), after.focus_percent), (240, 60, 80));
        let groups: Vec<(&str, &str)> = after.apps.iter()
            .map(|row| (row.group.as_str(), row.key.as_str())).collect();
        assert_eq!(groups, vec![("Distractions", "notion"), ("Work", "code"), ("Work", "notion")]);
        assert_eq!(storage.list_history(10).unwrap()[0].focus_seconds, 240);
    }

    fn app_span(key: &str, label: &str) -> Activity {
        let mut activity = Activity::app(label);
        activity.key = key.to_string();
        activity.app_id = key.to_string();
        activity
    }

    #[test]
    fn app_identities_never_share_a_key_and_keep_it_across_restarts() {
        let storage = SessionStorage::open_in_memory().unwrap();
        let alpha = "exe:app|alpha ltd|alpha";
        let beta = "exe:app|beta inc|beta";
        assert_eq!(storage.app_key(alpha, "App", "Alpha"), "app");
        assert_eq!(storage.app_key(beta, "App", "Beta"), "app#2");
        assert_eq!(storage.app_key(alpha, "App", "Alpha 2"), "app");

        let reopened = SessionStorage::from_connection(storage.conn, true).unwrap();
        assert_eq!(reopened.app_key(beta, "App", "Beta"), "app#2");
        assert_eq!(reopened.app_key(alpha, "App", "Alpha 2"), "app");
        assert_eq!(reopened.app_key("path:c:\\gamma\\app.exe", "app", "App"), "app#3");
        let names = reopened.app_names().unwrap();
        assert_eq!((names["app"].as_str(), names["app#2"].as_str()), ("Alpha 2", "Beta (2)"));
        assert_eq!(reopened.app_label("app#3", "App"), "App (3)");
    }

    #[test]
    fn an_identity_takes_over_old_history_only_when_its_name_fits() {
        let storage = SessionStorage::open_in_memory().unwrap();
        storage.replace_rules(&[AppRule::app("tool")]).unwrap();
        let id = storage.insert_session("Old", Strictness::Normal, "2026-09-22T12:00:00Z", 300).unwrap();
        storage.insert_span(id, &app_span("tool", "Old Tool"), "focused", 0, 60).unwrap();
        storage.close_session(id, "2026-09-22T12:01:00Z", "stopped", 60).unwrap();

        // A different program that happens to share the file name does not inherit it.
        assert_eq!(storage.app_key("exe:tool|new co|new tool", "tool", "New Tool"), "tool#2");
        // The program the history belongs to does.
        assert_eq!(storage.app_key("exe:tool|old co|old tool", "tool", "Old Tool"), "tool");
        assert_eq!(storage.get_session_report(id).unwrap().focused_seconds, 60);
        // Shared hosts never inherit: their history may be several apps.
        storage.insert_span(id, &app_span("javaw", "Java(TM) Platform SE binary"), "focused", 60, 60).unwrap();
        assert_eq!(storage.app_key("exe:javaw|oracle|java|jar:a", "javaw", "Java(TM) Platform SE binary"), "javaw#2");
    }

    #[test]
    fn invalid_unicode_dates_return_an_error() {
        assert!(parse_day("abcé-1-23").is_err());
        for bad in ["2026-1-05", "20261-01-05", "2026-01-5", "2026-02-30", "2026-13-01", "2026-01-05 "] {
            assert!(parse_day(bad).is_err(), "{bad}");
        }
        assert_eq!(format_day(parse_day("0999-02-28").unwrap()), "0999-02-28");
    }

    fn site(key: &str) -> Activity {
        Activity::website("chrome", key)
    }

    fn insert_fixture_spans(storage: &SessionStorage, id: u64) {
        for (activity, state, start, seconds) in [
            (app("Code"), "focused", 0, 300),
            (site("youtube.com"), "distracted", 300, 120),
            (app("Code"), "focused", 420, 180),
        ] {
            storage
                .insert_span(id, &activity, state, start, seconds)
                .expect("insert span");
        }
    }

    #[test]
    fn recompute_session_metrics_matches_fixture() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage
            .insert_session("Ship storage", Strictness::Normal, "2026-09-22T12:00:00Z", 3600)
            .expect("insert session");
        insert_fixture_spans(&storage, id);
        storage
            .insert_event(id, 310, "nudge", Some("voice"))
            .expect("insert event");
        storage
            .close_session(id, "2026-09-22T13:00:00Z", "completed", 600)
            .expect("close session");

        let report = storage.get_session_report(id).expect("report");
        assert_eq!(report.focused_seconds, 480);
        assert_eq!(report.seconds_in(DISTRACTED), 120);
        assert_eq!(report.nudge_count, 1);
        assert_eq!(report.longest_stretch_seconds, 300);
        assert_eq!(report.focus_percent, 80);
    }

    #[test]
    fn delete_all_history_forgets_names_a_rule_does_not_use() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        storage.set_site_name("nytimes.com", "NYT").expect("name");
        storage.set_site_name("youtube.com", "Videos").expect("name");
        storage.set_app_name("code", "Editor").expect("name");
        let key = storage.app_key("path:c:/apps/zed/zed.exe", "zed", "Zed");
        // A second Code (a different install) got the key code#2, and the running session has it
        // on its timeline: that key must still name the same program after the delete.
        let live = storage.insert_session("Live", Strictness::Normal, "2026-09-22T12:00:00Z", 600).expect("live");
        let second = storage.app_key("path:d:/other/code.exe", "code", "Code");
        storage.insert_span(live, &app("Code"), "focused", 0, 60).expect("span");
        let other_code = Activity { key: second.clone(), ..app("Code") };
        storage.insert_span(live, &other_code, "focused", 60, 60).expect("span");
        let ended = storage.insert_session("Over", Strictness::Normal, "2026-09-21T12:00:00Z", 600).expect("ended");
        storage.insert_span(ended, &app("zed"), "focused", 0, 60).expect("span");
        storage.close_session(ended, "2026-09-21T12:10:00Z", "completed", 600).expect("close");
        storage
            .replace_rules(&[AppRule { target: RuleTarget::Website, value: "youtube.com".to_string() }])
            .expect("rules");
        storage.delete_all_history(&[]).expect("delete");
        assert_eq!(storage.site_names().get("youtube.com").map(String::as_str), Some("Videos"));
        assert!(!storage.site_names().contains_key("nytimes.com"));
        assert_eq!(storage.app_label("code", "code"), "Editor", "a name on the live session's timeline stays");
        assert_eq!(storage.app_key("path:d:/other/code.exe", "code", "Code"), second);
        assert_eq!(storage.app_keys.borrow().get("path:d:/other/code.exe"), Some(second.as_str()));
        // A forgotten identity is assigned afresh on its next sighting.
        assert!(storage.app_keys.borrow().get("path:c:/apps/zed/zed.exe").is_none());
        assert_eq!(storage.app_key("path:c:/apps/zed/zed.exe", "zed", "Zed"), key);
    }

    #[test]
    fn delete_all_history_keeps_the_names_of_an_app_rule_typed_in_another_case() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let key = storage.app_key("path:c:/windows/notepad.exe", "notepad", "Notepad");
        storage.set_app_name(&key, "Scratch pad").expect("name");
        storage.replace_rules(&[AppRule::app("Notepad")]).expect("rules");
        storage.delete_all_history(&[]).expect("delete");
        assert_eq!(storage.app_label(&key, "notepad"), "Scratch pad");
        assert_eq!(storage.app_keys.borrow().get("path:c:/windows/notepad.exe"), Some(key.as_str()));
    }

    #[test]
    fn delete_all_history_deletes_nothing_when_a_delete_fails() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage.insert_session("Kept", Strictness::Normal, "2026-09-22T12:00:00Z", 600).unwrap();
        storage.insert_span(id, &app("Code"), "focused", 0, 60).unwrap();
        storage.close_session(id, "2026-09-22T12:01:00Z", "stopped", 60).unwrap();
        storage.set_site_name("nytimes.com", "NYT").unwrap();
        storage.conn.execute_batch(
            "CREATE TEMP TRIGGER refuse BEFORE DELETE ON site_name BEGIN SELECT RAISE(ABORT, 'refused'); END;",
        ).unwrap();
        assert!(storage.delete_all_history(&[]).is_err());
        assert_eq!(storage.list_history(10).unwrap().len(), 1, "the sessions are still there");
    }

    #[test]
    fn delete_all_history_removes_old_damaged_copies() {
        let dir = std::env::temp_dir().join(format!("supervisor-storage-copies-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let path = dir.join("sessions.db");
        let (storage, _) = SessionStorage::open(&path).expect("open db");
        for name in ["sessions.broken-1.db", "sessions.broken-1.db-wal", "sessions.broken-1.db-shm", "sessions.broken-2.db", "notes.txt"] {
            std::fs::write(dir.join(name), b"old").unwrap();
        }
        let path = storage.delete_all_history(&[]).expect("delete").expect("a file");
        finish_deleting_history(&path);
        let mut left: Vec<String> = std::fs::read_dir(&dir).unwrap()
            .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned())
            .filter(|name| !name.starts_with("sessions.db"))
            .collect();
        left.sort();
        assert_eq!(left, ["notes.txt"]);
        drop(storage);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn site_names_rename_history_and_outlive_rules() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage
            .insert_session("Names", Strictness::Normal, "2026-09-22T12:00:00Z", 600)
            .expect("insert session");
        storage
            .insert_span(id, &site("nytimes.com"), "focused", 0, 60)
            .expect("insert span");
        storage
            .insert_span(id, &site("youtube.com"), "distracted", 60, 60)
            .expect("insert span");
        let labels = |storage: &SessionStorage| -> Vec<String> {
            storage
                .load_spans_for_session(id)
                .expect("spans")
                .into_iter()
                .map(|span| span.label)
                .collect()
        };
        assert_eq!(labels(&storage), ["nytimes.com", "YouTube"]);

        storage.set_site_name("nytimes.com", "  NYT ").expect("name");
        storage.set_site_name("youtube.com", "Videos").expect("name");
        storage.replace_rules(&[]).expect("clear rules");
        assert_eq!(labels(&storage), ["NYT", "Videos"]);
        assert_eq!(storage.site_names().get("youtube.com").map(String::as_str), Some("Videos"));

        storage.set_site_name("youtube.com", "").expect("clear");
        assert_eq!(labels(&storage), ["NYT", "YouTube"]);
    }

    #[test]
    fn app_names_change_old_history_without_changing_identity() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage.insert_session("Names", Strictness::Normal, "2026-09-22T12:00:00Z", 600)
            .expect("insert session");
        storage.insert_span(id, &app("WhatsApp.Root"), "focused", 0, 60)
            .expect("insert span");
        storage.set_app_name("whatsapp.root", "WhatsApp").expect("rename");
        let span = storage.load_spans_for_session(id).expect("spans").remove(0);
        assert_eq!(span.activity_key, "whatsapp.root");
        assert_eq!(span.label, "WhatsApp");
        storage.set_app_name("whatsapp.root", "").expect("reset");
        assert_eq!(storage.load_spans_for_session(id).expect("spans")[0].label, "WhatsApp.Root");
    }

    #[test]
    fn native_names_refresh_old_history_and_legacy_shell_rows_become_untracked() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage.insert_session("Names", Strictness::Normal, "2026-09-22T12:00:00Z", 600)
            .expect("insert session");
        storage.insert_span(id, &app("WhatsApp.Root"), "focused", 0, 60)
            .expect("app span");
        storage.insert_span(id, &app("XamlExplorerHostIslandWindow"), "focused", 60, 60)
            .expect("shell span");
        storage.native_app_names.borrow_mut().insert("whatsapp.root".into(), "WhatsApp".into());
        let spans = storage.load_spans_for_session(id).expect("spans");
        assert_eq!(spans[0].label, "WhatsApp");
        assert_eq!(spans[1].label, "Device asleep / unknown");
        assert_eq!(spans[1].activity_key, "untracked");
        storage.set_app_name("whatsapp.root", "Messages").expect("custom name");
        assert_eq!(storage.load_spans_for_session(id).expect("spans")[0].label, "Messages");
    }

    #[test]
    fn newest_observed_app_name_relabels_older_spans() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage.insert_session("Names", Strictness::Normal, "2026-09-22T12:00:00Z", 600)
            .expect("insert session");
        storage.insert_span(id, &app("Draftpadtest"), "focused", 0, 30)
            .expect("old span");
        let mut newer = app("Draftpadtest");
        newer.app_label = "Draft Pad".into();
        newer.label = "Draft Pad".into();
        storage.insert_span(id, &newer, "focused", 30, 30)
            .expect("new span");
        storage.refresh_native_app_names().expect("refresh names");
        let spans = storage.load_spans_for_session(id).expect("spans");
        assert_eq!(spans[0].label, "Draft Pad");
        assert_eq!(spans[1].label, "Draft Pad");
    }

    #[test]
    fn metrics_survive_close_and_reopen() {
        let dir = std::env::temp_dir().join(format!(
            "supervisor-storage-test-{}",
            std::process::id()
        ));
        let path = dir.join("sessions.db");
        let _ = std::fs::remove_dir_all(&dir);

        let id = {
            let (storage, _) = SessionStorage::open(&path).expect("open db");
            let id = storage
                .insert_session("Persist", Strictness::Normal, "2026-09-22T12:00:00Z", 600)
                .expect("insert session");
            insert_fixture_spans(&storage, id);
            storage
                .close_session(id, "2026-09-22T12:30:00Z", "stopped", 1800)
                .expect("close session");
            id
        };

        let (storage, state) = SessionStorage::open(&path).expect("reopen db");
        let report = storage.get_session_report(id).expect("report");
        assert_eq!(report.focused_seconds, 480);
        assert_eq!(report.seconds_in(DISTRACTED), 120);
        assert_eq!(state.history.len(), 1);
        drop(storage);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn daily_score_uses_time_actually_run() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage
            .insert_session("Hour plan", Strictness::Normal, "2026-09-22T12:00:00Z", 3600)
            .expect("insert session");
        storage
            .insert_span(id, &app("Code"), "focused", 0, 1500)
            .expect("insert span");
        storage
            .insert_span(id, &site("youtube.com"), "distracted", 1500, 300)
            .expect("insert span");
        storage
            .close_session(id, "2026-09-22T12:30:00Z", "stopped", 1800)
            .expect("close session");

        let trends = storage.get_trends().expect("trends");
        assert_eq!(trends.daily_focus.len(), 1);
        assert_eq!(trends.daily_focus[0].focus_seconds, 1500);
        // Of the 30 minutes run, not the hour planned.
        assert_eq!(storage.get_session_report(id).unwrap().focus_percent, 83);
    }

    #[test]
    fn trend_weeks_start_at_first_data_week() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let empty = storage.get_trends().expect("empty trends");
        assert!(empty.weeks.is_empty());

        let started = utc_now();
        let id = storage
            .insert_session("Now", Strictness::Normal, &started, 3600)
            .expect("insert session");
        storage
            .insert_span(id, &app("Code"), "focused", 0, 600)
            .expect("insert span");
        storage
            .close_session(id, &utc_now(), "stopped", 600)
            .expect("close session");

        let trends = storage.get_trends().expect("trends");
        assert_eq!(trends.weeks.len(), 1);
        assert_eq!(trends.weeks[0].session_count, 1);
        assert_eq!(trends.weeks[0].median_stretch_seconds, 600);
    }

    #[test]
    fn trend_periods_run_from_the_first_session_through_today_with_gaps_kept() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let today = parse_day("2026-10-28").unwrap();
        assert!(storage.trend_periods(TrendUnit::Week, today, None).unwrap().is_empty());
        // Noon UTC is the same local day in every real zone.
        for (started, focused) in [("2026-03-03T12:00:00Z", 600), ("2026-03-05T12:00:00Z", 300), ("2026-05-20T12:00:00Z", 900)] {
            let id = storage.insert_session("Work", Strictness::Normal, started, 3600).unwrap();
            storage.insert_span(id, &app("Code"), "focused", 0, focused).unwrap();
            storage.close_session(id, started, "stopped", focused).unwrap();
        }

        let months = storage.trend_periods(TrendUnit::Month, today, None).unwrap();
        let starts: Vec<&str> = months.iter().map(|month| month.start.as_str()).collect();
        assert_eq!(starts, ["2026-03-01", "2026-04-01", "2026-05-01", "2026-06-01", "2026-07-01", "2026-08-01", "2026-09-01", "2026-10-01"]);
        assert_eq!((months[0].session_count, months[0].focus_seconds), (2, 900));
        assert_eq!(months[0].median_stretch_seconds, 450);
        assert_eq!(months[1].session_count, 0);
        assert_eq!(months[2].focus_seconds, 900);

        let weeks = storage.trend_periods(TrendUnit::Week, today, None).unwrap();
        assert_eq!(weeks.first().unwrap().start, "2026-03-02");
        assert_eq!(weeks.last().unwrap().start, "2026-10-26");
        assert_eq!(weeks.len(), 35);
        assert_eq!(weeks[0].session_count, 2);
        assert_eq!(weeks.iter().map(|week| week.session_count).sum::<u64>(), 3);

        // `since` starts at the first period with data on or after it.
        let recent = storage.trend_periods(TrendUnit::Week, today, parse_day("2026-05-01").ok()).unwrap();
        assert_eq!(recent.first().unwrap().start, "2026-05-18");
        assert_eq!(recent.last().unwrap().start, "2026-10-26");

        // A December runs into the next year's January.
        assert_eq!(TrendUnit::Month.next(parse_day("2026-12-01").unwrap()), parse_day("2027-01-01").unwrap());
    }

    #[test]
    fn recap_uses_inclusive_start_and_exclusive_end() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let first = storage
            .insert_session("First", Strictness::Normal, "2026-09-01T08:00:00Z", 1800)
            .expect("insert first");
        storage
            .insert_span(first, &app("Code"), "focused", 0, 600)
            .expect("span");
        storage
            .close_session(first, "2026-09-01T08:10:00Z", "stopped", 600)
            .expect("close");
        let second = storage
            .insert_session("Second", Strictness::Normal, "2026-09-30T08:00:00Z", 1800)
            .expect("insert second");
        storage
            .insert_span(second, &app("Code"), "focused", 0, 900)
            .expect("span");
        storage
            .close_session(second, "2026-09-30T08:15:00Z", "stopped", 900)
            .expect("close");
        let october = storage
            .insert_session("October", Strictness::Normal, "2026-10-01T08:00:00Z", 1800)
            .expect("insert october");
        storage
            .insert_span(october, &app("Code"), "focused", 0, 120)
            .expect("span");
        storage
            .close_session(october, "2026-10-01T08:02:00Z", "stopped", 120)
            .expect("close");

        let september = storage.get_month_recap("2026-09-15").expect("september recap");
        assert_eq!(september.start, "2026-09-01");
        assert_eq!(september.session_count, 2);
        assert_eq!(september.focus_seconds, 1500);

        let week = storage.get_week_recap("2026-10-01").expect("week recap");
        assert_eq!(week.session_count, 2);
        assert_eq!(week.focus_seconds, 1020);
    }

    #[test]
    fn week_recap_splits_days_and_reports_recovery() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage
            .insert_session("Split", Strictness::Normal, "2026-09-23T12:00:00Z", 1200)
            .expect("insert");
        storage
            .insert_span(id, &app("Cursor"), "focused", 0, 600)
            .expect("first half");
        storage
            .insert_span(id, &site("example.com"), "distracted", 600, 600)
            .expect("second half");
        storage
            .close_session(id, "2026-09-23T12:20:00Z", "stopped", 1200)
            .expect("close");

        let recap = storage
            .get_week_recap("2026-09-23")
            .expect("week recap");
        assert_eq!(recap.start, "2026-09-21");
        assert_eq!(recap.session_count, 1);
        assert_eq!(recap.focus_seconds, 600);
        assert_eq!(recap.buckets.len(), 7);
        assert_eq!(recap.buckets[2].label, "W");
        assert_eq!(recap.buckets[2].focus_seconds, 600);
        assert_eq!(recap.buckets[0].focus_seconds, 0);
        assert_eq!(recap.recovery_median_seconds, None);
        assert_eq!(
            recap
                .apps
                .iter()
                .map(|app| (app.group.as_str(), app.label.as_str(), app.seconds))
                .collect::<Vec<_>>(),
            vec![
                ("Distractions", "example.com", 600),
                ("Work", "Cursor", 600),
            ]
        );
    }

    #[test]
    fn month_recap_covers_the_calendar_month() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        for (started, ended, focused) in [
            ("2026-09-01T12:00:00Z", "2026-09-01T12:30:00Z", 1800),
            ("2026-09-30T12:00:00Z", "2026-09-30T12:10:00Z", 600),
            ("2026-10-01T12:00:00Z", "2026-10-01T12:20:00Z", 1200),
        ] {
            let id = storage
                .insert_session("Month", Strictness::Normal, started, focused)
                .expect("insert");
            storage
                .insert_span(id, &app("Code"), "focused", 0, focused)
                .expect("span");
            storage
                .close_session(id, ended, "stopped", focused)
                .expect("close");
        }

        let recap = storage.get_month_recap("2026-09-15").expect("month recap");
        assert_eq!(recap.start, "2026-09-01");
        assert_eq!(recap.days.len(), 30);
        assert_eq!(recap.session_count, 2);
        assert_eq!(recap.focus_seconds, 2400);
        assert_eq!(recap.longest_stretch_seconds, 1800);
        assert_eq!((recap.days[0].label.as_str(), recap.days[0].focus_seconds), ("2026-09-01", 1800));
        assert_eq!(recap.days[1].focus_seconds, 0);
        assert_eq!((recap.days[29].label.as_str(), recap.days[29].focus_seconds), ("2026-09-30", 600));

        // October has its own day and nothing of September's.
        let october = storage.get_month_recap("2026-10-20").expect("october");
        assert_eq!((october.session_count, october.focus_seconds, october.days.len()), (1, 1200, 31));
    }

    #[test]
    fn week_recap_groups_apps_like_their_scores() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        storage
            .replace_rules(&[AppRule::website("youtube.com")])
            .expect("rules");
        let id = storage
            .insert_session("Grouped", Strictness::Normal, "2026-09-23T12:00:00Z", 250)
            .expect("insert");
        storage
            .insert_span(id, &app("Cursor"), "focused", 0, 100)
            .expect("focus");
        storage
            .insert_span(id, &app("Slack"), "focused", 100, 50)
            .expect("work");
        storage
            .insert_span(id, &site("youtube.com"), "distracted", 150, 80)
            .expect("distract");
        storage
            .insert_span(id, &app("Notepad"), "focused", 230, 20)
            .expect("misc");
        storage
            .close_session(id, "2026-09-23T12:04:10Z", "stopped", 250)
            .expect("close");

        let recap = storage
            .get_week_recap("2026-09-23")
            .expect("week recap");
        assert_eq!(
            recap
                .apps
                .iter()
                .map(|app| (app.group.as_str(), app.label.as_str(), app.seconds))
                .collect::<Vec<_>>(),
            vec![
                ("Distractions", "YouTube", 80),
                ("Work", "Cursor", 100),
                ("Work", "Slack", 50),
                ("Work", "Notepad", 20),
            ]
        );
    }

    #[test]
    fn the_oldest_day_does_not_read_every_session() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        for day in 1..=30 {
            let started_at = format!("2026-09-{day:02}T12:00:00Z");
            let id = storage.insert_session("Old", Strictness::Normal, &started_at, 600).unwrap();
            storage.close_session(id, &format!("2026-09-{day:02}T12:10:00Z"), "stopped", 600).unwrap();
        }
        LOCAL_DAYS.with(|count| count.set(0));
        let week = storage.get_history_week("2026-11-02").expect("history week");
        assert_eq!(week.oldest_day.as_deref(), Some("2026-09-01"));
        assert!(week.sessions.is_empty());
        let read = LOCAL_DAYS.with(std::cell::Cell::get);
        assert!(read <= 1, "the oldest day read {read} sessions; one query finds it");
    }

    #[test]
    fn history_week_keeps_sessions_on_that_monday_week() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let in_week = storage
            .insert_session("In week", Strictness::Normal, "2026-09-22T12:00:00Z", 1800)
            .expect("insert in week");
        storage
            .insert_span(in_week, &app("Code"), "focused", 0, 600)
            .expect("span");
        storage
            .close_session(in_week, "2026-09-22T12:10:00Z", "stopped", 600)
            .expect("close");
        let later = storage
            .insert_session("Later", Strictness::Normal, "2026-10-06T12:00:00Z", 1800)
            .expect("insert later");
        storage
            .insert_span(later, &app("Code"), "focused", 0, 300)
            .expect("span");
        storage
            .close_session(later, "2026-10-06T12:05:00Z", "stopped", 300)
            .expect("close");

        let week = storage
            .get_history_week("2026-09-21")
            .expect("history week");
        assert_eq!(week.week_start, "2026-09-21");
        assert_eq!(week.sessions.len(), 1);
        assert_eq!(week.sessions[0].goal, "In week");
        assert_eq!(week.oldest_day.as_deref(), Some("2026-09-22"));

        let empty = storage
            .get_history_week("2026-09-07")
            .expect("empty week");
        assert!(empty.sessions.is_empty());
        assert!(storage.get_history_week("09-21-2026").is_err());
    }

    #[test]
    fn search_matches_goals_case_insensitively_and_escapes_wildcards() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        for (goal, at) in [
            ("Thesis intro", "2026-09-22T12:00:00Z"),
            ("Read chapter 7", "2026-09-23T12:00:00Z"),
            ("100% thesis", "2026-09-24T12:00:00Z"),
        ] {
            let id = storage
                .insert_session(goal, Strictness::Normal, at, 1800)
                .expect("insert");
            storage.insert_span(id, &app("Code"), "focused", 0, 600).expect("span");
            storage.close_session(id, at, "stopped", 600).expect("close");
        }
        let open = storage
            .insert_session("thesis still running", Strictness::Normal, "2026-09-25T12:00:00Z", 1800)
            .expect("insert open");
        let _ = open;

        let found: Vec<String> = storage
            .search_sessions("THESIS")
            .expect("search")
            .into_iter()
            .map(|s| s.goal)
            .collect();
        assert_eq!(found, vec!["100% thesis", "Thesis intro"]);
        assert_eq!(storage.search_sessions("%").expect("search").len(), 1);
        assert!(storage.search_sessions("   ").expect("search").is_empty());
    }

    #[test]
    fn focus_days_cover_the_asked_range_only_and_sum_a_day() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        for (goal, at, focus) in [
            ("Before", "2026-09-30T12:00:00Z", 100),
            ("First", "2026-10-01T09:00:00Z", 600),
            ("First again", "2026-10-01T15:00:00Z", 300),
            ("Last", "2026-10-31T12:00:00Z", 60),
            ("After", "2026-11-01T12:00:00Z", 100),
        ] {
            let id = storage.insert_session(goal, Strictness::Normal, at, 1800).expect("insert");
            storage.insert_span(id, &app("Code"), "focused", 0, focus).expect("span");
            storage.close_session(id, at, "stopped", focus).expect("close");
        }
        let running = storage
            .insert_session("Running", Strictness::Normal, "2026-10-15T12:00:00Z", 1800)
            .expect("insert open");
        let _ = running;

        let days = storage.get_focus_days("2026-10-01", "2026-11-01").expect("days");
        let seen: Vec<(&str, u64)> = days.iter().map(|d| (d.date.as_str(), d.focus_seconds)).collect();
        assert_eq!(seen, vec![("2026-10-01", 900), ("2026-10-31", 60)]);
        assert!(storage.get_focus_days("2026-10-01", "10/11/2026").is_err());
    }

    #[test]
    fn sunday_stays_in_the_week_already_underway() {
        let sunday = parse_day("2026-10-11").expect("sunday");
        assert_eq!(format_day(monday_on_or_before(sunday)), "2026-10-05");

        let instant = time::OffsetDateTime::parse(
            "2026-10-12T03:26:00Z",
            &time::format_description::well_known::Rfc3339,
        )
        .expect("parse");
        let central = time::UtcOffset::from_hms(-5, 0, 0).expect("offset");
        assert_eq!(calendar_day(instant, central), "2026-10-11");

        let storage = SessionStorage::open_in_memory().expect("open db");
        let recap = storage
            .get_week_recap("2026-10-11")
            .expect("week of sunday");
        assert_eq!(recap.start, "2026-10-05");
        let history = storage
            .get_history_week("2026-10-11")
            .expect("history week");
        assert_eq!(history.week_start, "2026-10-05");
    }

    #[test]
    fn corrupt_database_is_moved_aside_and_replaced() {
        let dir = std::env::temp_dir().join(format!(
            "supervisor-storage-corrupt-{}",
            std::process::id()
        ));
        let path = dir.join("sessions.db");
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("create dir");
        std::fs::write(&path, b"this is not a sqlite database, just garbage bytes").expect("write");

        let (opened, notice) = open_or_reset(Ok(path.clone()));

        // Nothing in garbage can be read, so nothing is kept.
        let Some(StorageNotice::Reset { moved_to, kept: false, sessions: SessionsKept::None }) = notice else {
            panic!("expected a reset notice, got {notice:?}");
        };
        assert!(std::path::Path::new(&moved_to).exists());
        let (storage, state) = opened.expect("fresh database");
        assert!(state.history.is_empty());
        storage
            .insert_session("After reset", Strictness::Normal, "2026-09-28T00:00:00Z", 600)
            .expect("fresh database accepts writes");
        drop(storage);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_reset_keeps_settings_rules_and_names_when_they_can_be_read() {
        let dir = std::env::temp_dir().join(format!("supervisor-storage-keep-{}", std::process::id()));
        let path = dir.join("sessions.db");
        let _ = std::fs::remove_dir_all(&dir);
        let settings = SessionSettings {
            default_strictness: Strictness::Strict,
            voice_profile: "Custom".to_string(),
            ..SessionSettings::default()
        };
        {
            let (storage, _) = SessionStorage::open(&path).expect("open db");
            storage.save_settings(&settings).unwrap();
            storage.replace_rules(&[AppRule::app("Steam")]).unwrap();
            storage.set_site_name("example.com", "Example").unwrap();
            storage.set_app_name("code", "Editor").unwrap();
            let id = storage.insert_session("Lost", Strictness::Normal, "2026-09-22T12:00:00Z", 600).unwrap();
            storage.insert_span(id, &app("Code"), "focused", 0, 60).unwrap();
            storage.close_session(id, "2026-09-22T12:01:00Z", "stopped", 60).unwrap();
            storage.checkpoint().unwrap();
        }
        // The history's spans are damaged; the settings, rules and names are not.
        let conn = Connection::open(&path).unwrap();
        let (page, size): (u64, u64) = conn
            .query_row(
                "SELECT rootpage, (SELECT page_size FROM pragma_page_size) FROM sqlite_master WHERE name = 'span'",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .unwrap();
        drop(conn);
        {
            use std::io::{Seek, SeekFrom, Write};
            let mut file = std::fs::OpenOptions::new().write(true).open(&path).unwrap();
            file.seek(SeekFrom::Start((page - 1) * size)).unwrap();
            file.write_all(&[0xFF; 8]).unwrap();
        }

        let (opened, notice) = open_or_reset(Ok(path.clone()));

        assert!(matches!(notice, Some(StorageNotice::Reset { kept: true, .. })), "{notice:?}");
        let (storage, state) = opened.expect("fresh database");
        // The session's own totals stand, without its timeline.
        assert_eq!(state.history[0].focus_seconds, 60);
        assert_eq!(state.settings, settings);
        assert_eq!(state.rules, [AppRule::app("Steam")]);
        assert_eq!(storage.site_label("example.com"), "Example");
        assert_eq!(storage.app_label("code", "code"), "Editor");
        drop(storage);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn unusable_location_turns_history_off() {
        let (opened, notice) = open_or_reset(Err("no app data folder".to_string()));
        assert!(opened.is_none());
        assert!(matches!(notice, Some(StorageNotice::Off { .. })));

        let dir = std::env::temp_dir().join(format!(
            "supervisor-storage-blocked-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("create dir");
        let blocker = dir.join("not-a-folder");
        std::fs::write(&blocker, b"file where a folder should be").expect("write");

        let (opened, notice) = open_or_reset(Ok(blocker.join("sessions.db")));
        assert!(opened.is_none());
        assert!(matches!(notice, Some(StorageNotice::Off { .. })));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_newer_or_pre_release_database_is_preserved_instead_of_reset() {
        // Pre-release builds left schemas 1 to 13; they are refused like a newer one.
        for version in [999, SCHEMA_VERSION + 1, 13] {
            let path = std::env::temp_dir().join(format!("supervisor-schema-{version}-{}.db", std::process::id()));
            let conn = Connection::open(&path).unwrap();
            conn.execute_batch(&format!("PRAGMA user_version = {version}; CREATE TABLE IF NOT EXISTS keep_me (value TEXT);")).unwrap();
            drop(conn);
            let (opened, notice) = open_or_reset(Ok(path.clone()));
            assert!(opened.is_none());
            assert_eq!(notice, Some(StorageNotice::Off { reason: "the file could not be opened".to_string() }));
            let conn = Connection::open(&path).unwrap();
            assert_eq!(conn.query_row("PRAGMA user_version", [], |row| row.get::<_, i32>(0)).unwrap(), version);
            assert_eq!(conn.query_row("SELECT COUNT(*) FROM keep_me", [], |row| row.get::<_, i64>(0)).unwrap(), 0);
            drop(conn);
            std::fs::remove_file(path).unwrap();
        }
    }

    #[test]
    fn orphan_session_recovers_as_abandoned() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage
            .insert_session("Crash", Strictness::Strict, "2026-09-22T08:00:00Z", 1500)
            .expect("insert session");
        storage
            .insert_span(id, &app("Code"), "focused", 0, 90)
            .expect("insert span");
        storage
            .insert_span(id, &app("Code"), "focused", 90, 30)
            .expect("insert span");
        // A second crashed session with nothing recorded can only end "now".
        let empty = storage
            .insert_session("Crash too", Strictness::Strict, "2026-09-22T09:00:00Z", 1500)
            .expect("insert session");

        storage.recover_orphans().expect("recover");

        let report = storage.get_session_report(id).expect("report");
        assert_eq!(report.ended_reason.as_deref(), Some("abandoned"));
        // Ended: finished sessions are the only ones History lists.
        assert_eq!(storage.list_history(10).expect("history").len(), 2);
        assert_eq!(report.focused_seconds, 120);
        // Its run time is what it recorded, not the time until the next launch found it.
        assert_eq!(report.duration_seconds, 120);
        assert_eq!(storage.get_session_report(empty).expect("report").duration_seconds, 0);
    }

    #[test]
    fn a_checkpoint_empties_the_wal_file() {
        let dir = std::env::temp_dir().join(format!("supervisor-storage-wal-{}", std::process::id()));
        let path = dir.join("sessions.db");
        let _ = std::fs::remove_dir_all(&dir);
        let (storage, _) = SessionStorage::open(&path).expect("open db");
        storage
            .insert_session("Checkpoint", Strictness::Normal, "2026-09-22T08:00:00Z", 600)
            .expect("insert session");
        let wal = path.with_file_name("sessions.db-wal");
        assert!(std::fs::metadata(&wal).is_ok_and(|meta| meta.len() > 0), "the write lands in the -wal first");

        storage.checkpoint().expect("checkpoint");

        assert_eq!(std::fs::metadata(&wal).map(|meta| meta.len()).unwrap_or(0), 0);
        drop(storage);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn only_a_launch_after_an_unclean_exit_checks_the_file() {
        let dir = std::env::temp_dir().join(format!("supervisor-storage-check-{}", std::process::id()));
        let path = dir.join("sessions.db");
        let _ = std::fs::remove_dir_all(&dir);
        drop(SessionStorage::open(&path).expect("create db"));
        // A table nothing reads at launch, its one page then damaged: only the check can see it.
        let conn = Connection::open(&path).unwrap();
        conn.execute_batch("CREATE TABLE scratch (value TEXT); INSERT INTO scratch VALUES ('x');").unwrap();
        let (page, size): (u64, u64) = conn
            .query_row(
                "SELECT rootpage, (SELECT page_size FROM pragma_page_size) FROM sqlite_master WHERE name = 'scratch'",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .unwrap();
        drop(conn);
        {
            use std::io::{Seek, SeekFrom, Write};
            let mut file = std::fs::OpenOptions::new().write(true).open(&path).unwrap();
            file.seek(SeekFrom::Start((page - 1) * size)).unwrap();
            file.write_all(&[0xFF; 8]).unwrap();
        }

        // Closed cleanly, twice: no check, so the damage goes unseen.
        drop(SessionStorage::open(&path).expect("a clean close skips the check"));
        drop(SessionStorage::open(&path).expect("a clean close skips the check"));
        // The app's own exit: a checkpoint, then the process ends without closing the file.
        let (storage, _) = SessionStorage::open(&path).expect("open");
        storage.insert_session("Exit", Strictness::Normal, "2026-09-22T08:00:00Z", 600).unwrap();
        storage.checkpoint().unwrap();
        std::mem::forget(storage);
        let (storage, _) = SessionStorage::open(&path).expect("the exit checkpoint skips the check");

        // A crash: writes still in the -wal. The next launch checks, and refuses the damaged file.
        storage.insert_session("Crash", Strictness::Normal, "2026-09-22T09:00:00Z", 600).unwrap();
        std::mem::forget(storage);
        let reason = SessionStorage::open(&path).err().expect("the check refuses the damaged file");
        assert!(reason.starts_with("database is damaged"), "{reason}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn only_a_held_file_counts_as_worth_retrying() {
        assert!(should_retry("database is locked"));
        assert!(should_retry("database table is locked"));
        assert!(should_retry("database is busy"));
        assert!(!should_retry("unable to open database file"));
        assert!(!should_retry("file is not a database"));
        assert!(!should_retry("database disk image is malformed"));
        assert!(!should_retry("database is damaged: row 3 missing"));
        assert!(!should_retry("unsupported database schema version 999"));
    }

    #[test]
    fn a_file_held_by_another_program_opens_once_it_is_released() {
        let dir = std::env::temp_dir().join(format!("supervisor-storage-held-{}", std::process::id()));
        let path = dir.join("sessions.db");
        let _ = std::fs::remove_dir_all(&dir);
        drop(SessionStorage::open(&path).expect("create db"));
        // Exclusive locking in WAL mode keeps every other connection out until this one closes.
        let holder = Connection::open(&path).expect("second connection");
        holder
            .execute_batch("PRAGMA locking_mode = EXCLUSIVE; BEGIN; SELECT count(*) FROM session;")
            .expect("hold the file");
        assert!(SessionStorage::open(&path).is_err_and(|reason| should_retry(&reason)));
        let release = std::thread::spawn(move || {
            std::thread::sleep(std::time::Duration::from_millis(1500));
            drop(holder);
        });
        let started = std::time::Instant::now();
        let opened = open_with_retries(&path);
        release.join().expect("release thread");
        assert!(opened.is_ok(), "{:?}", opened.err());
        assert!(started.elapsed() < std::time::Duration::from_secs(8));
        drop(opened);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_pause_ends_a_stretch_of_work() {
        let storage = SessionStorage::open_in_memory().unwrap();
        let id = storage.insert_session("Pomodoro", Strictness::Normal, "2026-09-22T12:00:00Z", 3000).unwrap();
        // Two rounds of 25 minutes with a break between: the timeline has no gap, only a pause event.
        storage.insert_span(id, &app("Code"), "focused", 0, 1500).unwrap();
        storage.insert_event(id, 1500, "pause", None).unwrap();
        storage.insert_span(id, &app("Code"), "focused", 1500, 1500).unwrap();
        storage.close_session(id, "2026-09-22T13:00:00Z", "completed", 3000).unwrap();
        let report = storage.get_session_report(id).unwrap();
        assert_eq!(report.longest_stretch_seconds, 1500, "a break ends a stretch");
        assert!(report.spans[1].after_pause && !report.spans[0].after_pause);
    }

    #[test]
    fn an_app_moves_between_work_and_distraction_for_one_session_only() {
        let storage = SessionStorage::open_in_memory().unwrap();
        let id = storage.insert_session("Move", Strictness::Normal, "2026-09-22T12:00:00Z", 900).unwrap();
        storage.insert_span(id, &app("Spotify"), "focused", 0, 300).unwrap();
        storage.insert_span(id, &app("Code"), "focused", 300, 600).unwrap();
        storage.close_session(id, "2026-09-22T12:15:00Z", "stopped", 900).unwrap();
        let other = storage.insert_session("Other", Strictness::Normal, "2026-09-23T12:00:00Z", 300).unwrap();
        storage.insert_span(other, &app("Spotify"), "focused", 0, 300).unwrap();
        storage.close_session(other, "2026-09-23T12:05:00Z", "stopped", 300).unwrap();

        storage.set_session_app_distraction(id, "app", "spotify", true).unwrap();
        let report = storage.get_session_report(id).unwrap();
        assert_eq!((report.focused_seconds, report.seconds_in(DISTRACTED)), (600, 300));
        assert_eq!(report.apps.iter().find(|app| app.key == "spotify").unwrap().group, "Distractions");
        assert_eq!(storage.get_session_report(other).unwrap().focused_seconds, 300, "other sessions keep their record");
        assert!(storage.read_rules().unwrap().iter().all(|rule| rule.value != "spotify"), "the list is untouched");

        storage.set_session_app_distraction(id, "app", "spotify", false).unwrap();
        let report = storage.get_session_report(id).unwrap();
        assert_eq!((report.focused_seconds, report.seconds_in(DISTRACTED)), (900, 0));
        assert_eq!(storage.known_work().unwrap(), vec!["spotify".to_string()]);
    }

    #[test]
    fn review_makes_named_distractions_distracted_and_remembers_work() {
        let storage = SessionStorage::open_in_memory().unwrap();
        let id = storage.insert_session("Review", Strictness::Normal, "2026-09-22T12:00:00Z", 900).unwrap();
        storage.insert_span(id, &app("Spotify"), "focused", 0, 300).unwrap();
        storage.insert_span(id, &app("Code"), "focused", 300, 600).unwrap();
        storage.close_session(id, "2026-09-22T12:15:00Z", "stopped", 900).unwrap();
        storage.review_session(id, &[("app".to_string(), "spotify".to_string())], &["code".to_string()]).unwrap();
        let report = storage.get_session_report(id).unwrap();
        assert_eq!((report.focused_seconds, report.seconds_in(DISTRACTED)), (600, 300));
        assert_eq!(storage.known_work().unwrap(), vec!["code".to_string()]);
    }

    #[test]
    fn version_fifteen_indexes_events_by_session() {
        let has_index = |storage: &SessionStorage| -> bool {
            let mut stmt = storage.conn.prepare("SELECT name FROM pragma_index_list('event')").unwrap();
            let names: Vec<String> = stmt.query_map([], |row| row.get(0)).unwrap().map(Result::unwrap).collect();
            names.iter().any(|name| name == "event_session")
        };
        let version = |storage: &SessionStorage| -> i32 {
            storage.conn.query_row("PRAGMA user_version", [], |row| row.get(0)).unwrap()
        };
        let storage = SessionStorage::open_in_memory().unwrap();
        assert!(has_index(&storage));
        let id = storage.insert_session("Kept", Strictness::Normal, "2026-11-01T12:00:00Z", 600).unwrap();
        storage.insert_span(id, &app("Code"), "focused", 0, 60).unwrap();
        storage.insert_event(id, 30, "nudge", None).unwrap();
        storage.close_session(id, "2026-11-01T12:01:00Z", "stopped", 60).unwrap();
        storage.conn.execute_batch("DROP INDEX event_session; PRAGMA user_version = 14;").unwrap();
        let reopened = SessionStorage::from_connection(storage.conn, true).unwrap();
        assert!(has_index(&reopened));
        assert_eq!(version(&reopened), SCHEMA_VERSION);
        // A current database opens as it is.
        let again = SessionStorage::from_connection(reopened.conn, true).unwrap();
        assert_eq!(version(&again), SCHEMA_VERSION);
        let report = again.get_session_report(id).unwrap();
        assert_eq!((report.focused_seconds, report.events.len()), (60, 1));
    }

    #[test]
    fn version_sixteen_finds_app_labels_through_an_index() {
        let storage = SessionStorage::open_in_memory().unwrap();
        let id = storage.insert_session("Kept", Strictness::Normal, "2026-11-01T12:00:00Z", 600).unwrap();
        storage.insert_span(id, &app("Code"), "focused", 0, 60).unwrap();
        storage.close_session(id, "2026-11-01T12:01:00Z", "stopped", 60).unwrap();
        let names = storage.app_names().unwrap();
        storage.conn.execute_batch("DROP INDEX span_app_latest; PRAGMA user_version = 15;").unwrap();
        let reopened = SessionStorage::from_connection(storage.conn, true).unwrap();
        let plan: Vec<String> = reopened.conn
            .prepare("EXPLAIN QUERY PLAN SELECT MAX(id) FROM span WHERE kind = 'app' AND source != 'none' AND activity_key != '' GROUP BY activity_key")
            .unwrap()
            .query_map([], |row| row.get(3))
            .unwrap()
            .map(Result::unwrap)
            .collect();
        assert!(plan.iter().any(|step| step.contains("span_app_latest")), "{plan:?}");
        assert_eq!(reopened.app_names().unwrap(), names);
        assert_eq!(names.get("code").map(String::as_str), Some("Code"));
    }

    #[test]
    fn trend_periods_end_at_the_last_representable_date() {
        let storage = SessionStorage::open_in_memory().unwrap();
        let id = storage.insert_session("Broken clock", Strictness::Normal, "9999-12-30T00:00:00Z", 60).unwrap();
        storage.close_session(id, "9999-12-30T00:01:00Z", "stopped", 60).unwrap();
        let today = parse_day("9999-12-30").unwrap();
        for unit in [TrendUnit::Week, TrendUnit::Month] {
            assert_eq!(storage.trend_periods(unit, today, None).unwrap().len(), 1);
        }
    }

    #[test]
    fn recap_puts_away_time_in_away_not_the_app_rule() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        storage.replace_rules(&[]).unwrap();
        let id = storage
            .insert_session("Away", Strictness::Normal, "2026-09-22T12:00:00Z", 3600)
            .expect("insert session");
        storage.insert_span(id, &app("Code"), "focused", 0, 300).unwrap();
        storage.insert_span(id, &app("Code"), "idle", 300, 600).unwrap();
        storage.close_session(id, "2026-09-22T12:15:00Z", "stopped", 900).unwrap();
        let apps = storage.get_week_recap("2026-09-22").unwrap().apps;
        let group = |name: &str| apps.iter().filter(|app| app.group == name).map(|app| app.seconds).sum::<u64>();

        assert_eq!(group("Work"), 300);
        assert_eq!(group("Away"), 600);
    }

    #[test]
    fn session_report_groups_apps_like_the_timeline() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage
            .insert_session("Ship storage", Strictness::Normal, "2026-09-22T12:00:00Z", 3600)
            .expect("insert session");
        insert_fixture_spans(&storage, id);
        let rows: Vec<(String, String, u64)> = storage
            .get_session_report(id)
            .expect("report")
            .apps
            .into_iter()
            .map(|app| (app.group, app.key, app.seconds))
            .collect();
        assert_eq!(
            rows,
            vec![
                ("Distractions".to_string(), "youtube.com".to_string(), 120),
                ("Work".to_string(), "code".to_string(), 480),
            ]
        );
    }

    #[test]
    fn a_line_without_a_known_moment_plays_as_back_to_work() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let library: StoredPhraseLibrary = serde_json::from_str(
            r#"{"custom_tones":["coach"],"custom_phrases":[
                {"id":"c","tone":"coach","text":"Next rep."},
                {"id":"d","tone":"coach","text":"Rest.","moment":"Roundover"},
                {"id":"e","tone":"mom","text":"Huh.","moment":"bogus"}
            ],"phrase_overrides":[]}"#,
        )
        .expect("library");
        let saved = storage.save_phrase_library(library).expect("save");
        let got: Vec<&str> = saved.custom_phrases.iter().map(|phrase| phrase.moment.as_str()).collect();
        assert_eq!(got, vec!["nudge", "roundover", "nudge"]);
    }

    #[test]
    fn rule_names_are_kept_cleaned_and_replaced_whole() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        assert!(storage.rule_names().unwrap().is_empty());
        let saved = storage
            .set_rule_names(HashMap::from([
                ("Website:Netflix.com ".to_string(), " Netflix ".to_string()),
                ("app:netflix".to_string(), "Netflix".to_string()),
                ("app:empty".to_string(), "  ".to_string()),
            ]))
            .unwrap();
        assert_eq!(saved.len(), 2);
        assert_eq!(storage.rule_names().unwrap()["website:netflix.com"], "Netflix");
        storage.set_rule_names(HashMap::from([("app:steam".to_string(), "Steam".to_string())])).unwrap();
        assert_eq!(storage.rule_names().unwrap().len(), 1);
    }

    #[test]
    fn the_starter_sites_have_names_that_never_identify_a_site() {
        let names = SessionStorage::open_in_memory().expect("open db").site_names();
        assert_eq!(names["primevideo.com"], "Prime Video");
        assert_eq!(names["disneyplus.com"], "Disney+");
        for key in crate::focus::starter_rules().iter().map(|rule| rule.value.clone()) {
            assert!(names.contains_key(&key), "{key} has no name");
        }
        assert_eq!(crate::website::website_from_input("Hulu"), None);
        assert_eq!(crate::website::site_from_title("Watch something - Max"), None);
    }

    /// What was set aside for `key`.
    fn aside(storage: &SessionStorage, key: &str) -> Option<String> {
        storage.setting(&format!("{key}.unreadable")).unwrap()
    }

    #[test]
    fn lines_that_cannot_be_read_do_not_lock_editing_for_good() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        storage.set_setting(PHRASE_LIBRARY_KEY, "{\"custom_phrases\":[{").unwrap();
        // Said once, so the page can tell the user; the restart it asks for then helps.
        assert!(storage.load_phrase_library().is_err());
        let library = storage.load_phrase_library().expect("a fresh start");
        assert!(library.custom_phrases.is_empty());
        storage.save_phrase_library(library).expect("save");
        assert_eq!(aside(&storage, PHRASE_LIBRARY_KEY).as_deref(), Some("{\"custom_phrases\":[{"), "nothing is thrown away");
    }

    #[test]
    fn only_a_line_with_other_words_counts_as_rewritten() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        assert_eq!(storage.rewritten_lines(), Some(BTreeSet::new()), "nothing saved yet");
        let library: StoredPhraseLibrary = serde_json::from_str(
            r#"{"phrase_overrides":[
                {"id":"gentle_come_on_back","tone":"gentle","moment":"nudge","text":"Back to your essay."},
                {"id":"gentle_itll_keep","tone":"mom","moment":"phone","text":"Leave that for later, it'll keep."},
                {"id":"a_line_no_longer_bundled","tone":"mom","moment":"nudge","text":"Still here."}
            ]}"#,
        ).unwrap();
        storage.save_phrase_library(library).expect("save");
        assert_eq!(storage.rewritten_lines(), Some(BTreeSet::from(["gentle_come_on_back".to_string()])));

        // Lines that can't be read are not taken for none, whoever reads them first.
        storage.set_setting(PHRASE_LIBRARY_KEY, "{\"phrase_overrides\":[{").unwrap();
        assert_eq!(storage.rewritten_lines(), None);
        assert!(storage.load_phrase_library().is_err(), "the page still hears about it");
        assert_eq!(storage.rewritten_lines(), None);
    }

    #[test]
    fn names_that_cannot_be_read_are_not_taken_for_none() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        storage.set_setting(RULE_NAMES_KEY, "{\"website:x.com\":").unwrap();
        // Taken for none, the next name saved would be written over them.
        assert!(storage.rule_names().is_err());
        assert!(storage.rule_names().expect("a fresh start").is_empty());
        storage.set_rule_names(HashMap::from([("app:steam".to_string(), "Steam".to_string())])).unwrap();
        assert_eq!(aside(&storage, RULE_NAMES_KEY).as_deref(), Some("{\"website:x.com\":"), "nothing is thrown away");
    }

    #[test]
    fn work_answers_that_cannot_be_read_do_not_lock_a_report_for_good() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let id = storage.insert_session("Move", Strictness::Normal, "2026-09-22T12:00:00Z", 300).unwrap();
        storage.insert_span(id, &app("Spotify"), "focused", 0, 300).unwrap();
        storage.close_session(id, "2026-09-22T12:05:00Z", "stopped", 300).unwrap();
        for from_history in [true, false] {
            let answer = || {
                if from_history {
                    storage.set_session_app_distraction(id, "app", "spotify", false)
                } else {
                    storage.review_session(id, &[], &["spotify".to_string()])
                }
            };
            storage.set_setting(KNOWN_WORK_KEY, "[\"code").unwrap();
            assert!(answer().is_err());
            answer().expect("the next try works");
            assert_eq!(storage.known_work().unwrap(), vec!["spotify".to_string()]);
            assert_eq!(aside(&storage, KNOWN_WORK_KEY).as_deref(), Some("[\"code"), "nothing is thrown away");
        }
        storage.delete_all_history(&[]).unwrap();
        assert_eq!(aside(&storage, KNOWN_WORK_KEY), None, "but Delete all history means all of it");
    }

    #[test]
    fn deleted_bundled_phrases_round_trip_and_old_libraries_still_load() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let old: StoredPhraseLibrary = serde_json::from_str(
            r#"{"custom_tones":[],"custom_phrases":[],"phrase_overrides":[]}"#,
        ).expect("old shape");
        assert!(old.hidden_phrases.is_empty());
        let saved = storage
            .save_phrase_library(StoredPhraseLibrary {
                hidden_phrases: vec![" mom_again ".into(), "mom_again".into(), "".into()],
                ..old
            })
            .expect("save");
        assert_eq!(saved.hidden_phrases, vec!["mom_again"]);
        assert_eq!(storage.load_phrase_library().expect("load").hidden_phrases, vec!["mom_again"]);
    }

    #[test]
    fn the_thousand_and_first_line_is_refused_not_dropped() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let line = |i: usize| StoredPhrase {
            id: format!("line_{i}"),
            tone: "gentle".into(),
            text: "Back to it.".into(),
            moment: "nudge".into(),
        };
        let full = StoredPhraseLibrary {
            custom_phrases: (0..MAX_STORED_PHRASES).map(line).collect(),
            ..StoredPhraseLibrary::default()
        };
        assert_eq!(storage.save_phrase_library(full).expect("save").custom_phrases.len(), MAX_STORED_PHRASES);
        let over = StoredPhraseLibrary {
            custom_phrases: (0..=MAX_STORED_PHRASES).map(line).collect(),
            ..StoredPhraseLibrary::default()
        };
        assert_eq!(
            storage.save_phrase_library(over).unwrap_err(),
            "That's the most lines Supervisor can keep."
        );
        assert_eq!(storage.load_phrase_library().expect("load").custom_phrases.len(), MAX_STORED_PHRASES);
    }

    #[test]
    fn trends_say_whether_older_weeks_exist() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        assert!(!storage.get_trends().expect("trends").has_earlier);
        let id = storage
            .insert_session("Now", Strictness::Normal, &utc_now(), 600)
            .expect("insert");
        storage.close_session(id, &utc_now(), "stopped", 600).expect("close");
        assert!(!storage.get_trends().expect("trends").has_earlier);
        let id = storage
            .insert_session("Old", Strictness::Normal, "2020-01-06T12:00:00Z", 600)
            .expect("insert");
        storage.close_session(id, "2020-01-06T12:10:00Z", "stopped", 600).expect("close");
        assert!(storage.get_trends().expect("trends").has_earlier);
    }

    #[test]
    fn only_the_first_start_of_a_new_version_follows_an_update() {
        let path = std::env::temp_dir().join(format!("supervisor-last-version-{}.db", std::process::id()));
        let _ = std::fs::remove_file(&path);
        let start = |version: &str| SessionStorage::open(&path).unwrap().0.first_start_after_update(version);
        assert!(!start("1.1.0"), "a first install");
        assert!(!start("1.1.0"), "its next start");
        assert!(start("1.2.0"), "an update");
        assert!(!start("1.2.0"), "the start after that");

        // The published version notes nothing.
        SessionStorage::open(&path).unwrap().0.conn
            .execute("DELETE FROM setting WHERE key = ?1", [LAST_VERSION_KEY]).unwrap();
        assert!(start("1.2.0"), "an update from it");
        assert!(!start("1.2.0"));

        // It can't be noted: not an update, or every start would be one.
        let (storage, _) = SessionStorage::open(&path).unwrap();
        storage.conn.execute_batch("PRAGMA query_only = ON").unwrap();
        assert!(!storage.first_start_after_update("1.3.0"));
        drop(storage);
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn settings_and_rules_round_trip() {
        let storage = SessionStorage::open_in_memory().expect("open db");
        let settings = SessionSettings {
            default_strictness: Strictness::Strict,
            voice_profile: "Custom".to_string(),
            status_window_enabled: false,
            status_window_on_top: false,
            webcam_gpu: true,
            webcam_enabled: true,
            webcam_camera: 2,
        };
        storage.save_settings(&settings).expect("save settings");
        let loaded = storage.load_settings().expect("load settings");
        assert_eq!(loaded, settings);

        let rules = vec![AppRule::app("Code"), AppRule::website("github.com")];
        storage.replace_rules(&rules).expect("save rules");
        let loaded_rules = storage.load_rules().expect("load rules");
        assert_eq!(loaded_rules, rules);
    }

    #[test]
    fn search_finds_names_with_accented_and_non_latin_capitals() {
        let storage = SessionStorage::open_in_memory().unwrap();
        for goal in ["École maths", "Übung", "Математика"] {
            let id = storage.insert_session(goal, Strictness::Normal, "2026-09-22T12:00:00Z", 600).unwrap();
            storage.close_session(id, "2026-09-22T12:10:00Z", "completed", 600).unwrap();
        }
        for (query, goal) in [("École", "École maths"), ("école", "École maths"), ("übung", "Übung"), ("Математика", "Математика")] {
            let found: Vec<String> = storage.search_sessions(query).unwrap().into_iter().map(|item| item.goal).collect();
            assert_eq!(found, [goal], "{query}");
        }
    }

    #[test]
    fn a_damaged_schema_is_moved_aside_too() {
        let dir = std::env::temp_dir().join(format!("supervisor-storage-schema-{}", std::process::id()));
        let path = dir.join("sessions.db");
        let _ = std::fs::remove_dir_all(&dir);
        drop(SessionStorage::open(&path).expect("open db"));
        let conn = Connection::open(&path).unwrap();
        conn.execute_batch(
            "PRAGMA writable_schema = ON; UPDATE sqlite_master SET sql = 'CREATE TABLE span (' WHERE name = 'span';",
        ).unwrap();
        drop(conn);
        let (opened, notice) = open_or_reset(Ok(path.clone()));
        assert!(matches!(notice, Some(StorageNotice::Reset { .. })), "history stayed off");
        assert!(opened.is_some());
        drop(opened);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_recovery_that_fails_halfway_is_finished_next_time() {
        let storage = SessionStorage::open_in_memory().unwrap();
        let id = storage.insert_session("Crashed", Strictness::Normal, "2026-09-22T12:00:00Z", 1500).unwrap();
        storage.insert_span(id, &app("Code"), "focused", 0, 600).unwrap();
        storage.conn.execute_batch(
            "CREATE TEMP TRIGGER refuse BEFORE UPDATE OF focused_seconds ON session
             BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END;",
        ).unwrap();
        assert!(storage.recover_orphans().is_err());
        storage.conn.execute_batch("DROP TRIGGER refuse").unwrap();
        storage.recover_orphans().unwrap();
        assert_eq!(storage.list_history(10).unwrap()[0].focus_seconds, 600);
    }

    /// Two finished sessions on disk, with the app closed cleanly.
    fn two_sessions(name: &str) -> (PathBuf, PathBuf) {
        let dir = std::env::temp_dir().join(format!("supervisor-storage-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let path = dir.join("sessions.db");
        let (storage, _) = SessionStorage::open(&path).unwrap();
        storage.replace_rules(&[AppRule::app("Steam")]).unwrap();
        for goal in ["One", "Two"] {
            let id = storage.insert_session(goal, Strictness::Normal, "2026-09-22T12:00:00Z", 600).unwrap();
            storage.insert_span(id, &app("Code"), "focused", 0, 600).unwrap();
            storage.close_session(id, "2026-09-22T12:10:00Z", "stopped", 600).unwrap();
        }
        storage.checkpoint().unwrap();
        (dir, path)
    }

    #[test]
    fn damage_behind_a_clean_exit_is_repaired_at_the_next_launch_and_keeps_the_sessions() {
        let (dir, path) = two_sessions("quiet-damage");
        let (page, size): (usize, usize) = Connection::open(&path).unwrap()
            .query_row(
                "SELECT rootpage, (SELECT page_size FROM pragma_page_size) FROM sqlite_master WHERE name = 'event'",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .unwrap();
        let mut bytes = std::fs::read(&path).unwrap();
        bytes[(page - 1) * size..page * size].fill(0);
        std::fs::write(&path, bytes).unwrap();

        // This launch opens it, and the look afterwards finds the damage.
        let (opened, notice) = open_or_reset(Ok(path.clone()));
        assert!(opened.is_some() && notice.is_none());
        look_for_damage(&path);
        drop(opened);
        let (opened, notice) = open_or_reset(Ok(path.clone()));

        assert!(matches!(notice, Some(StorageNotice::Reset { kept: true, sessions: SessionsKept::All, .. })), "{notice:?}");
        let (storage, state) = opened.unwrap();
        assert_eq!(state.history.iter().map(|row| row.focus_seconds).collect::<Vec<_>>(), [600, 600]);
        assert_eq!(state.rules, [AppRule::app("Steam")]);
        assert!(storage.get_session_report(1).is_ok());
        // Healed: once the user has dismissed it, the launch after has nothing to say.
        look_for_damage(&path);
        storage.forget_reset().unwrap();
        drop(storage);
        assert!(open_or_reset(Ok(path)).1.is_none());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_damaged_name_does_not_turn_history_off() {
        let (dir, path) = two_sessions("damaged-name");
        Connection::open(&path).unwrap()
            .execute_batch("INSERT INTO app_name (key, name) VALUES ('code', CAST(x'ff41' AS TEXT))").unwrap();

        let (opened, notice) = open_or_reset(Ok(path));

        assert!(matches!(notice, Some(StorageNotice::Reset { kept: true, sessions: SessionsKept::All, .. })), "{notice:?}");
        assert_eq!(opened.unwrap().1.history.len(), 2);
        let _ = std::fs::remove_dir_all(&dir);
    }

    thread_local! {
        static PAGE_LIMIT: std::cell::Cell<Option<u32>> = const { std::cell::Cell::new(None) };
    }

    /// Stands in for a full disk: SQLite gives the same error at a page limit.
    pub fn limit_pages(conn: &Connection) {
        if let Some(pages) = PAGE_LIMIT.get() {
            conn.query_row(&format!("PRAGMA max_page_count = {pages}"), [], |_| Ok(())).unwrap();
        }
    }

    const STOP_AT: &str = "SUPERVISOR_TEST_STOP_AT";
    const STOP_PATH: &str = "SUPERVISOR_TEST_STOP_PATH";

    /// Ends the process at the numbered step, as a kill would: nothing is closed or tidied.
    pub fn step() {
        static STEPS: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(1);
        if let Ok(stop) = std::env::var(STOP_AT) {
            if stop == STEPS.fetch_add(1, std::sync::atomic::Ordering::Relaxed).to_string() {
                std::process::exit(9);
            }
        }
    }

    fn damage_a_name(path: &Path) {
        Connection::open(path).unwrap()
            .execute_batch("INSERT INTO app_name (key, name) VALUES ('code', CAST(x'ff41' AS TEXT))").unwrap();
    }

    fn files_in(dir: &Path) -> Vec<String> {
        let mut names: Vec<String> = std::fs::read_dir(dir).unwrap()
            .map(|entry| entry.unwrap().file_name().to_string_lossy().into_owned()).collect();
        names.sort();
        names
    }

    fn all_kept(notice: &Option<StorageNotice>) -> bool {
        matches!(notice, Some(StorageNotice::Reset { kept: true, sessions: SessionsKept::All, .. }))
    }

    #[test]
    fn a_repair_stopped_at_any_step_is_finished_at_the_next_launch() {
        if let Ok(path) = std::env::var(STOP_PATH) {
            let _ = open_or_reset(Ok(PathBuf::from(path)));
            std::process::exit(0);
        }
        let mut stop = 1;
        loop {
            let (dir, path) = two_sessions(&format!("stop-{stop}"));
            damage_a_name(&path);
            let ended = std::process::Command::new(std::env::current_exe().unwrap())
                .args(["--exact", "storage::tests::a_repair_stopped_at_any_step_is_finished_at_the_next_launch"])
                .env(STOP_AT, stop.to_string())
                .env(STOP_PATH, &path)
                .output().unwrap().status.code();

            let (opened, notice) = open_or_reset(Ok(path.clone()));

            assert!(all_kept(&notice), "stopped at step {stop}: {notice:?}");
            let (storage, state) = opened.unwrap();
            assert_eq!(state.history.len(), 2, "stopped at step {stop}");
            assert_eq!(state.rules, [AppRule::app("Steam")]);
            assert_eq!(storage.load_spans_for_session(1).unwrap().len(), 1);
            drop(storage);
            // One whole copy of the damaged file, and no half-made one.
            let Some(StorageNotice::Reset { moved_to, .. }) = notice else { unreachable!() };
            let kept: i64 = Connection::open(&moved_to).unwrap()
                .query_row("SELECT COUNT(*) FROM span", [], |row| row.get(0)).unwrap();
            assert_eq!(kept, 2, "stopped at step {stop}");
            let names = files_in(&dir);
            assert_eq!(names.iter().filter(|name| name.ends_with(".db")).count(), 2, "stopped at step {stop}: {names:?}");
            assert!(!names.iter().any(|name| name.contains("-repair")), "stopped at step {stop}: {names:?}");
            let _ = std::fs::remove_dir_all(&dir);
            if ended == Some(0) {
                break;
            }
            assert_eq!(ended, Some(9));
            stop += 1;
        }
        assert!(stop > 12, "only {stop} steps");
    }

    #[test]
    fn a_repair_on_a_full_disk_leaves_the_file_for_the_next_launch() {
        let mut full = 0;
        for pages in 1.. {
            let (dir, path) = two_sessions(&format!("full-{pages}"));
            {
                let storage = SessionStorage::open(&path).unwrap().0;
                for at in 600..900 {
                    storage.insert_span(1, &app("Code"), "focused", at, 1).unwrap();
                }
            }
            damage_a_name(&path);
            let before = std::fs::read(&path).unwrap();

            PAGE_LIMIT.set(Some(pages));
            let (opened, notice) = open_or_reset(Ok(path.clone()));
            PAGE_LIMIT.set(None);

            let fits = opened.is_some();
            drop(opened);
            if !fits {
                full += 1;
                assert_eq!(notice, Some(StorageNotice::Off { reason: "the disk is full".to_string() }), "{pages} pages");
                assert!(std::fs::read(&path).unwrap() == before, "{pages} pages: the damaged file changed");
                assert!(!files_in(&dir).iter().any(|name| name.contains("-repair")));
            }
            let (opened, notice) = open_or_reset(Ok(path));
            assert!(all_kept(&notice), "{pages} pages: {notice:?}");
            assert_eq!(opened.unwrap().0.load_spans_for_session(1).unwrap().len(), 301);
            let _ = std::fs::remove_dir_all(&dir);
            if fits {
                break;
            }
        }
        assert!(full > 10, "{full}");
    }

    #[test]
    fn the_wal_and_shm_move_aside_with_their_database() {
        let (dir, path) = two_sessions("sidecars");
        std::fs::copy(&path, beside(&path, REPAIRED)).unwrap();
        for suffix in ["", "-wal", "-shm"] {
            std::fs::write(beside(&path, suffix), format!("old{suffix}")).unwrap();
        }
        swap_in(&path).unwrap();
        let names = files_in(&dir);
        let aside = dir.join(names.iter().find(|name| name.ends_with(".db") && name.contains("broken")).unwrap());
        for suffix in ["", "-wal", "-shm"] {
            assert_eq!(std::fs::read_to_string(beside(&aside, suffix)).unwrap(), format!("old{suffix}"));
        }
        assert_eq!(names.len(), 4, "{names:?}");
        assert_eq!(SessionStorage::open(&path).unwrap().1.history.len(), 2);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn one_unreadable_session_does_not_take_the_others_with_it() {
        let (dir, path) = two_sessions("bad-goal");
        Connection::open(&path).unwrap()
            .execute_batch("UPDATE session SET goal = CAST(x'ff41' AS TEXT) WHERE id = 1").unwrap();
        let (opened, notice) = open_or_reset(Ok(path));
        assert!(matches!(notice, Some(StorageNotice::Reset { kept: true, sessions: SessionsKept::Some, .. })), "{notice:?}");
        let (storage, state) = opened.unwrap();
        assert_eq!(state.history.iter().map(|row| row.goal.as_str()).collect::<Vec<_>>(), ["Two"]);
        assert_eq!(storage.load_spans_for_session(2).unwrap().len(), 1);
        drop(storage);
        let _ = std::fs::remove_dir_all(&dir);
    }

    fn zero_page_of(path: &Path, name: &str) {
        let (page, size): (usize, usize) = Connection::open(path).unwrap()
            .query_row("SELECT rootpage, (SELECT page_size FROM pragma_page_size) FROM sqlite_master WHERE name = ?1",
                [name], |row| Ok((row.get(0)?, row.get(1)?))).unwrap();
        let mut bytes = std::fs::read(path).unwrap();
        bytes[(page - 1) * size..page * size].fill(0);
        std::fs::write(path, bytes).unwrap();
        std::fs::write(damage_mark(path), b"").unwrap();
    }

    #[test]
    fn a_damaged_index_does_not_take_the_timelines_with_it() {
        for index in ["span_session", "event_session", "span_app_latest"] {
            let (dir, path) = two_sessions(index);
            zero_page_of(&path, index);
            let (opened, notice) = open_or_reset(Ok(path));
            assert!(all_kept(&notice), "{index}: {notice:?}");
            let storage = opened.unwrap().0;
            for id in [1, 2] {
                assert_eq!(storage.load_spans_for_session(id).unwrap().len(), 1, "{index}");
            }
            drop(storage);
            let _ = std::fs::remove_dir_all(&dir);
        }
    }

    #[test]
    fn a_damaged_line_in_the_table_list_does_not_take_the_sessions_with_it() {
        for name in ["app_name", "rule", "event", "span", "span_session", "event_session"] {
            let (dir, path) = two_sessions(&format!("table-list-{name}"));
            Connection::open(&path).unwrap()
                .execute_batch(&format!("PRAGMA writable_schema = ON; UPDATE sqlite_master SET sql = 'CREATE (' WHERE name = '{name}';")).unwrap();
            let before = std::fs::read(&path).unwrap();

            let (opened, notice) = open_or_reset(Ok(path));

            assert!(all_kept(&notice), "{name}: {notice:?}");
            let (storage, state) = opened.unwrap();
            assert_eq!(state.history.len(), 2, "{name}");
            let check: String = storage.conn.query_row("PRAGMA integrity_check", [], |row| row.get(0)).unwrap();
            assert_eq!(check, "ok", "{name}");
            let Some(StorageNotice::Reset { moved_to, .. }) = notice else { unreachable!() };
            assert!(std::fs::read(moved_to).unwrap() == before, "{name}: the damaged file was written to");
            drop(storage);
            let _ = std::fs::remove_dir_all(&dir);
        }
    }

    #[test]
    fn a_damaged_version_number_does_not_turn_history_off() {
        // The version is the four bytes from 60; 0 is what a new, empty file has.
        for (at, value) in [(60, 0xFF), (60, 7), (61, 7), (62, 7), (63, 0)] {
            let (dir, path) = two_sessions(&format!("version-{at}-{value}"));
            let mut bytes = std::fs::read(&path).unwrap();
            bytes[at] = value;
            std::fs::write(&path, bytes).unwrap();
            let (opened, notice) = open_or_reset(Ok(path));
            assert!(all_kept(&notice), "{at} {value}: {notice:?}");
            assert_eq!(opened.unwrap().1.history.len(), 2);
            let _ = std::fs::remove_dir_all(&dir);
        }
    }
}
