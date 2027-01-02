use crate::activity::ActivitySample;
use crate::attribution::{Activity, ActivityKind, Resolver, Source};
use crate::focus::{
    starter_rules, AppRule, FocusConfig, FocusEngine, FocusSnapshot, FocusState,
    RuleTarget,
};
use crate::storage::{focus_state_from_key, focus_state_key, open_or_reset, plain_failure, SessionReport, SessionStorage, StorageNotice};
use crate::website;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::PathBuf;
use std::time::Duration;

pub const HISTORY_CACHE_LIMIT: usize = 20;
/// The ticker runs every second. A longer silence means the machine slept or froze.
pub const LOST_TIME_AFTER: Duration = Duration::from_secs(15);
/// The worker already smooths frames (k-of-n), so the phone counts from its first report. It
/// ends once the worker has not seen it for this long, so a dropped frame doesn't split it.
const PHONE_CLEAR_AFTER: Duration = Duration::from_secs(2);
/// No frame for this long means the camera is not watching (worker stopped or camera lost).
const CAMERA_STALE_AFTER: Duration = Duration::from_secs(3);
/// Nobody in view, and no input, for this long is Away (dated back to when they left).
const CAMERA_AWAY_AFTER: Duration = Duration::from_secs(60);
/// A span state of its own, apart from the focus states: the phone outranks the window.
const PHONE_STATE: &str = "phone";
/// The start source the Getting started practice sends.
const PRACTICE_SOURCE: &str = "practice";
/// The practice is short and the person is waiting for the reminder: distracted at five
/// seconds, the reminder at twenty, which is quick to see and still long enough to show the
/// yellow "open" stage before it.
const PRACTICE_FOCUS: FocusConfig = FocusConfig {
    distracted_after_seconds: 5,
    nudge_after_seconds: 20,
    nudge_cooldown_seconds: 90,
};
/// A browser whose address can't be read is named to the user after this long in front, and
/// the notice goes after another app has been in front this long, so a quick switch doesn't
/// flicker it.
const UNREADABLE_BROWSER_AFTER: Duration = Duration::from_secs(20);

pub struct SessionManager {
    settings: SessionSettings,
    persisted_rules: Vec<AppRule>,
    current: Option<Session>,
    history: Vec<SessionSummary>,
    /// `None` means history is off for this run; `startup_notice` says why.
    storage: Option<SessionStorage>,
    startup_notice: Option<StorageNotice>,
    /// Sessions that ended while nothing could be saved (a full disk), and when saving them
    /// was last tried.
    unfinished: Vec<EndedSession>,
    unfinished_tried_at: Duration,
    /// The ones saved since, not told to the main window yet.
    saved_late: Vec<u64>,
    /// Reminders were muted when the last session ended.
    ended_muted: bool,
    /// The rules in use could not be saved; tried again along with `unfinished`.
    rules_unsaved: bool,
}

impl SessionManager {
    pub fn open(database_path: Result<PathBuf, String>) -> Self {
        let (opened, startup_notice) = open_or_reset(database_path);
        match opened {
            Some((storage, state)) => Self {
                settings: state.settings,
                persisted_rules: state.rules,
                current: None,
                history: state.history,
                storage: Some(storage),
                startup_notice,
                unfinished: Vec::new(),
                unfinished_tried_at: Duration::ZERO,
                saved_late: Vec::new(),
                ended_muted: false,
                rules_unsaved: false,
            },
            None => Self::without_storage(startup_notice),
        }
    }

    fn without_storage(startup_notice: Option<StorageNotice>) -> Self {
        Self {
            settings: SessionSettings::default(),
            persisted_rules: starter_rules(),
            current: None,
            history: Vec::new(),
            storage: None,
            startup_notice,
            unfinished: Vec::new(),
            unfinished_tried_at: Duration::ZERO,
            saved_late: Vec::new(),
            ended_muted: false,
            rules_unsaved: false,
        }
    }

    #[cfg(test)]
    fn with_storage(storage: SessionStorage) -> Self {
        Self {
            storage: Some(storage),
            ..Self::without_storage(None)
        }
    }

    pub fn history(&self) -> Vec<SessionSummary> {
        self.history.clone()
    }

    pub fn session_report(&self, id: u64) -> Result<SessionReport, String> {
        self.storage()?.get_session_report(id)
    }

    pub fn delete_session(&mut self, id: u64) -> Result<(), String> {
        let waiting = |ended: &EndedSession| id > 0 && (ended.session.id == id || ended.session.row == id);
        if let Some(ended) = self.unfinished.iter_mut().find(|ended| waiting(ended)) {
            // Its row goes now, or with the next try once writes work again.
            ended.deleted = true;
            self.retry_unfinished();
            return Ok(());
        }
        self.storage()?.delete_session(id)?;
        self.refresh_history();
        Ok(())
    }

    /// Deletes every finished session. Returns the database file for
    /// `storage::finish_deleting_history`, to run once the sessions lock is released.
    pub fn delete_all_history(&mut self) -> Result<Option<PathBuf>, String> {
        let waiting: Vec<u64> = self.unfinished.iter().map(|ended| ended.session.row).collect();
        let path = self.storage()?.delete_all_history(&waiting)
            .map_err(|error| crate::plain("Supervisor couldn't delete the history. Nothing was deleted.", error))?;
        self.unfinished.clear();
        // The damaged file it names goes too.
        if matches!(self.startup_notice, Some(StorageNotice::Reset { .. })) {
            self.startup_notice = None;
        }
        self.refresh_history();
        Ok(path)
    }

    /// Folds the -wal file into sessions.db; run at exit.
    pub fn checkpoint(&self) -> Result<(), String> {
        self.storage()?.checkpoint()
    }

    /// Clears the "started a fresh database" card and a failed save; a later failure shows
    /// again. History being off stays: nothing the user dismisses fixes it.
    pub fn dismiss_storage_notice(&mut self, now: Duration) -> SessionSnapshot {
        if matches!(self.startup_notice, Some(StorageNotice::Reset { .. })) {
            self.startup_notice = None;
            // Not forgotten on a full disk: it shows again at the next launch, no harm done.
            let _ = self.storage().and_then(SessionStorage::forget_reset);
        }
        if let Some(storage) = self.storage.as_ref() {
            storage.clear_failure();
        }
        self.snapshot(now)
    }

    pub fn storage(&self) -> Result<&SessionStorage, String> {
        self.storage
            .as_ref()
            .ok_or_else(|| "History is off: Supervisor could not open its storage.".to_string())
    }

    fn storage_notice(&self) -> Option<StorageNotice> {
        match self.storage.as_ref().and_then(SessionStorage::failure) {
            Some(reason) => Some(StorageNotice::Failed { reason }),
            None => self.startup_notice.clone(),
        }
    }

    fn refresh_history(&mut self) {
        let Some(storage) = self.storage.as_ref() else {
            return;
        };
        match storage.list_history(HISTORY_CACHE_LIMIT) {
            Ok(history) => self.history = history,
            Err(error) => storage.record_failure("read history", error),
        }
    }

    fn save_settings(&self) {
        save(self.storage.as_ref(), "save settings", |storage| {
            storage.save_settings(&self.settings)
        });
    }

    /// Puts the rules in use and writes them. History is never rescored: what a session recorded
    /// stands. An error means they are in use but not saved yet.
    fn save_rules(&mut self, rules: Vec<AppRule>) -> Result<(), String> {
        if rules != self.persisted_rules {
            self.persisted_rules = rules;
            self.rules_unsaved = self.storage.is_some();
        }
        self.write_unsaved_rules();
        match self.storage.as_ref().and_then(SessionStorage::failure) {
            Some(reason) if self.rules_unsaved => Err(format!(
                "The change is in use, but it couldn't be saved because {reason}. Supervisor will keep trying."
            )),
            _ => Ok(()),
        }
    }

    fn write_unsaved_rules(&mut self) {
        if self.rules_unsaved {
            self.rules_unsaved = !save(self.storage.as_ref(), "save rules", |storage| storage.replace_rules(&self.persisted_rules));
        }
    }

    pub fn rules(&self) -> Vec<AppRule> {
        keep_current_rules(self.persisted_rules.clone())
    }

    /// Saves the rules and applies them to the running session from its next sample, saved or not.
    pub fn update_rules(&mut self, rules: Vec<AppRule>, now: Duration) -> Result<Vec<AppRule>, String> {
        let rules = checked_rules(rules)?;
        let saved = self.save_rules(rules.clone());
        if let Some(session) = self.current.as_mut() {
            session.set_rules(rules.clone(), now, self.storage.as_ref());
        }
        saved.map(|()| rules)
    }

    pub fn site_names(&self) -> HashMap<String, String> {
        match self.storage.as_ref() {
            Some(storage) => storage.site_names(),
            None => website::preset_name_map(),
        }
    }

    pub fn set_site_name(&mut self, key: &str, name: &str) -> Result<HashMap<String, String>, String> {
        self.storage()?.set_site_name(key, name)?;
        self.refresh_history();
        Ok(self.site_names())
    }

    pub fn set_app_name(&mut self, key: &str, name: &str) -> Result<HashMap<String, String>, String> {
        self.storage()?.set_app_name(key, name)?;
        self.refresh_history();
        self.storage()?.app_names()
    }

    /// What to ask about after a session: up to four apps or sites it counted as work for two
    /// minutes or more that are not on the list and were never answered "work". Browsers are
    /// never asked about (their sites are), nor Supervisor, the phone or untracked time.
    pub fn review_candidates(&self, id: u64) -> Result<Vec<crate::storage::RecapApp>, String> {
        let known = self.storage()?.known_work()?;
        let rules = self.rules();
        let mut apps: Vec<_> = self.session_report(id)?.apps.into_iter()
            .filter(|app| app.group == "Work" && app.seconds >= 120)
            .filter(|app| crate::storage::ratable(&app.kind, &app.key))
            // The empty desktop is Explorer or Finder too, and nobody means that by a distraction.
            .filter(|app| !["explorer", "finder"].contains(&app.key.as_str()))
            .filter(|app| !known.contains(&app.key))
            .filter(|app| !rules.iter().any(|rule| rule.value.eq_ignore_ascii_case(&app.key)))
            .collect();
        apps.sort_by_key(|app| std::cmp::Reverse(app.seconds));
        apps.truncate(4);
        Ok(apps)
    }

    /// After a session: the apps and sites named distractions go on the list and count as
    /// distracted time in that session; the ones named work are not asked about again.
    pub fn review_session(&mut self, id: u64, distractions: Vec<AppRule>, work: Vec<String>, now: Duration) -> Result<Vec<AppRule>, String> {
        let keys: Vec<(String, String)> = distractions
            .iter()
            .map(|rule| (rule.target.key().to_string(), rule.value.to_lowercase()))
            .collect();
        let mut rules = self.rules();
        rules.extend(distractions);
        // Refused before anything is written.
        let rules = checked_rules(rules)?;
        self.storage()?.review_session(id, &keys, &work)?;
        let saved = self.update_rules(rules, now);
        self.refresh_history();
        saved
    }

    /// From a report: one app's or site's time in that session counts as a distraction, or as
    /// work. That session only; the rules never move old sessions and this never moves the rules.
    pub fn reclassify_session_app(&mut self, id: u64, kind: String, key: String, distraction: bool) -> Result<SessionReport, String> {
        self.storage()?.set_session_app_distraction(id, &kind, &key, distraction)?;
        self.refresh_history();
        self.session_report(id)
    }
}

#[derive(Clone, Debug)]
pub struct SupervisorIdentity {
    pub process_id: u64,
    pub process_path: String,
}

impl SupervisorIdentity {
    pub fn matches(&self, sample: &ActivitySample) -> bool {
        sample.process_id == self.process_id || paths_match(&sample.process_path, &self.process_path)
    }
}

impl SessionManager {
    pub fn start(&mut self, input: StartSessionInput, now: Duration) {
        // A duplicate Start command must not orphan the session already being recorded.
        if self.current.is_some() {
            return;
        }
        let strictness = input.strictness;
        let pomodoro = input.pomodoro.map(|plan| Pomodoro {
            work_seconds: plan.work_minutes.clamp(5, 120) * 60,
            break_seconds: plan.break_minutes.clamp(1, 60) * 60,
            rounds: plan.rounds.clamp(1, 12),
            round: 1,
            break_until: None,
            break_over: false,
            break_over_at: 0,
            focused_at_round_start: 0,
            rounds_focused_seconds: Vec::new(),
            moments: 0,
        });
        // A Pomodoro session lasts its rounds' work; the breaks are held time, like a pause.
        let duration_seconds = match &pomodoro {
            Some(plan) => plan.work_seconds * u64::from(plan.rounds),
            None => input.duration_minutes.clamp(5, 180) * 60,
        };
        let goal = clean_goal(input.goal);
        let rules = self.rules();
        let exceptions = clean_rules(input.exceptions.unwrap_or_default());
        let started_at = utc_now();
        // Id 0 marks a session that is not in the database (history off or the insert failed;
        // then it is saved once writes work again).
        let session_id = match self.storage.as_ref() {
            Some(storage) => storage
                .insert_session(&goal, strictness, &started_at, duration_seconds)
                .unwrap_or_else(|error| {
                    storage.record_failure("start session", error);
                    0
                }),
            None => 0,
        };
        let practice = input.source.as_deref() == Some(PRACTICE_SOURCE);
        let mut session = Session::new(session_id, goal, duration_seconds, strictness, practice, rules, exceptions, now);
        session.started_at = started_at;
        session.persist_event(now, "start", input.source.as_deref(), self.storage.as_ref());
        for rule in session.exceptions.clone() {
            session.persist_event(now, "allowed", Some(&allowed_detail(&rule)), self.storage.as_ref());
        }
        if let Some(plan) = pomodoro {
            let detail = format!("{}/{}x{}", plan.work_seconds / 60, plan.break_seconds / 60, plan.rounds);
            session.persist_event(now, "pomodoro", Some(&detail), self.storage.as_ref());
            session.persist_event(now, "round_start", Some("1"), self.storage.as_ref());
            session.pomodoro = Some(plan);
        }
        self.current = Some(session);
        self.settings.status_window_on_top = true;
        self.save_settings();
    }

    pub fn record_sample(
        &mut self,
        sample: ActivitySample,
        now: Duration,
        supervisor: &SupervisorIdentity,
    ) -> Option<Beat> {
        self.tick_current(now);
        self.finish_expired(now);
        if let Some(session) = self.current.as_mut() {
            session.record_sample(sample, now, supervisor, self.storage.as_ref());
        }
        self.tick_current(now);
        self.finish_expired(now);
        self.current.as_ref().map(Session::beat)
    }

    /// The ticker went silent from `from` to `now` (sleep or a freeze): nobody observed it.
    pub fn record_lost_time(&mut self, from: Duration, now: Duration) {
        if let Some(session) = self.current.as_mut() {
            // A sleep that ran past the timer, or past the round's end, counts only up to there.
            let until = session.capped_at_round_end(now);
            if session.is_recording() && until > from {
                session.record_lost_time(from, until, self.storage.as_ref());
            } else if let Some(plan) = session.pomodoro.as_mut().filter(|plan| plan.break_over) {
                // Nobody could answer the break over card: its wait starts again.
                plan.break_over_at = now.as_secs();
            }
        }
    }

    pub fn record_capture_gap(&mut self, now: Duration) {
        if let Some(session) = self.current.as_mut() {
            session.record_capture_gap(now, self.storage.as_ref());
        }
    }

    /// The running session after this second, or `None` once none is running.
    pub fn tick(&mut self, now: Duration) -> Option<Beat> {
        self.save_unfinished(now);
        self.tick_current(now);
        self.finish_expired(now);
        self.current.as_ref().map(Session::beat)
    }

    /// One webcam reading (two a second, five while a phone may be in view). Ignored unless the
    /// user turned the webcam on.
    pub fn record_webcam(&mut self, phone: bool, present: bool, now: Duration) {
        if !self.settings.webcam_enabled {
            return;
        }
        if let Some(session) = self.current.as_mut() {
            session.record_webcam(phone, present, now, self.storage.as_ref());
        }
    }

    /// The webcam runs while a session records (Active or Muted) and the user turned it on.
    pub fn wants_webcam(&self) -> bool {
        self.settings.webcam_enabled && self.should_poll_activity()
    }

    pub fn should_poll_activity(&self) -> bool {
        self.current.as_ref().is_some_and(Session::is_recording)
    }

    pub fn has_current(&self) -> bool {
        self.current.is_some()
    }

    pub fn status_window_on_top(&self) -> bool {
        self.settings.status_window_on_top
    }

    pub fn status_window_enabled(&self) -> bool {
        self.settings.status_window_enabled
    }

    pub fn pause(&mut self, now: Duration) -> SessionSnapshot {
        if let Some(session) = self.current.as_mut() {
            session.pause(now, self.storage.as_ref());
        }
        self.snapshot(now)
    }

    pub fn resume(&mut self, now: Duration) -> SessionSnapshot {
        if let Some(session) = self.current.as_mut() {
            session.start_next_round(now, self.storage.as_ref());
        }
        self.snapshot(now)
    }

    pub fn snooze(&mut self, now: Duration, seconds: u64) -> SessionSnapshot {
        if let Some(session) = self.current.as_mut() {
            session.snooze(now, seconds, self.storage.as_ref());
        }
        self.snapshot(now)
    }

    pub fn stop(&mut self, now: Duration) -> SessionSnapshot {
        self.finish_current(now, "stopped");
        self.snapshot(now)
    }

    /// The timer's "Add to distractions": the app or site its button named (`rule`) becomes a
    /// distraction, for good, even when another window is in front by now.
    pub fn flag_current(&mut self, rule: AppRule, now: Duration) -> Result<SessionSnapshot, String> {
        let marked = match self.current.as_mut() {
            Some(session) => session.flag_current(&rule, now, self.storage.as_ref())?,
            None => None,
        };
        match marked {
            Some(rules) => self.save_rules(rules)?,
            None => {
                self.set_session_exception(rule.clone(), false, now);
                self.update_rules([vec![rule], self.rules()].concat(), now)?;
            }
        }
        Ok(self.snapshot(now))
    }

    /// The card's Allow once: its own distraction (`rule`) stops counting until the session
    /// ends, even when another window is in front by now. With no rule, the window in front.
    pub fn allow_current_for_session(&mut self, rule: Option<AppRule>, now: Duration) -> SessionSnapshot {
        let before = self.current.as_ref().map(|session| session.exceptions.clone()).unwrap_or_default();
        let in_front = rule.as_ref().is_none_or(|rule| {
            self.current.as_ref()
                .and_then(|session| session.latest_focus.as_ref())
                .is_some_and(|focus| rule.matches(&focus.activity))
        });
        match rule {
            Some(rule) if !in_front => {
                self.set_session_exception(rule, true, now);
            }
            _ => {
                if let Some(session) = self.current.as_mut() {
                    session.allow_current(now, self.storage.as_ref());
                }
            }
        }
        // A chip covers a website and an app under one name: allowing one allows the other.
        let added: Vec<AppRule> = self.current.as_ref()
            .map(|session| session.exceptions.iter().filter(|rule| !before.iter().any(|old| same_rule(old, rule))).cloned().collect())
            .unwrap_or_default();
        for rule in added {
            for partner in self.chip_partners(&rule) {
                self.set_session_exception(partner, true, now);
            }
        }
        self.snapshot(now)
    }

    /// The other saved rules on the same chip as `rule`: the screens show rules that share a
    /// name as one chip (rules.ts `ruleName`). The name is the chip's own, else the site's or
    /// the app's.
    fn chip_partners(&self, rule: &AppRule) -> Vec<AppRule> {
        let Some(storage) = self.storage.as_ref() else {
            return Vec::new();
        };
        let rule_names = storage.rule_names().unwrap_or_default();
        let site_names = storage.site_names();
        let app_names = storage.app_names().unwrap_or_default();
        let name = |rule: &AppRule| {
            let value = rule.value.trim().to_lowercase();
            rule_names
                .get(&format!("{}:{value}", rule.target.key()))
                .or_else(|| match rule.target {
                    RuleTarget::Website => site_names.get(&value),
                    RuleTarget::App => app_names.get(&value),
                })
                .cloned()
                .unwrap_or_else(|| rule.value.trim().to_string())
                .to_lowercase()
        };
        let wanted = name(rule);
        self.persisted_rules
            .iter()
            .filter(|other| !same_rule(other, rule) && name(other) == wanted)
            .cloned()
            .collect()
    }

    /// From the live card's chips: allow a listed distraction for this session, or take that
    /// allowance back. The engine judges by it from the next sample.
    pub fn set_session_exception(&mut self, rule: AppRule, allowed: bool, now: Duration) -> SessionSnapshot {
        let storage = self.storage.as_ref();
        if let Some(session) = self.current.as_mut() {
            // The card's Allow once stores the rule as matched (lower case); the chip sends the
            // rule as typed. The same rule either way, or the allowance could never be taken back.
            let same = |exception: &AppRule| same_rule(exception, &rule);
            let had = session.exceptions.iter().any(same);
            session.exceptions.retain(|exception| !same(exception));
            if allowed {
                session.exceptions.push(rule.clone());
            }
            session.engine.set_exceptions(session.exceptions.clone());
            // Kept with the session, so its report can say what was allowed.
            if allowed != had {
                session.persist_event(now, if allowed { "allowed" } else { "unallowed" }, Some(&allowed_detail(&rule)), storage);
            }
        }
        self.snapshot(now)
    }

    pub fn settings(&self) -> SessionSettings {
        self.settings.clone()
    }

    /// A setting that can't be saved stays as it was: in use, it would look saved and be gone
    /// after a restart.
    pub fn update_settings(&mut self, update: SettingsUpdate) -> Result<SessionSettings, String> {
        let before = self.settings.clone();
        if let Some(strictness) = update.default_strictness {
            self.settings.default_strictness = strictness;
        }
        if let Some(enabled) = update.webcam_gpu {
            self.settings.webcam_gpu = enabled;
        }
        if let Some(enabled) = update.webcam_enabled {
            self.settings.webcam_enabled = enabled;
        }
        if let Some(camera) = update.webcam_camera {
            self.settings.webcam_camera = camera;
        }
        if let Some(voice_profile) = update.voice_profile {
            let voice_profile = voice_profile.trim();
            if !voice_profile.is_empty() {
                self.settings.voice_profile = voice_profile.chars().take(120).collect();
            }
        }
        if let Some(Err(error)) = self.storage.as_ref().map(|storage| storage.save_settings(&self.settings)) {
            self.settings = before;
            let reason = plain_failure("save settings", &error);
            return Err(crate::plain(&format!("That couldn't be saved because {reason}."), error));
        }
        Ok(self.settings.clone())
    }

    pub fn set_status_window_on_top(&mut self, enabled: bool, now: Duration) -> SessionSnapshot {
        self.settings.status_window_on_top = enabled;
        self.save_settings();
        self.snapshot(now)
    }

    pub fn set_status_window_enabled(&mut self, enabled: bool, now: Duration) -> SessionSnapshot {
        self.settings.status_window_enabled = enabled;
        self.save_settings();
        self.snapshot(now)
    }

    pub fn snapshot(&self, now: Duration) -> SessionSnapshot {
        SessionSnapshot {
            settings: self.settings.clone(),
            current: self.current.as_ref().map(|session| session.snapshot(now)),
            storage_notice: self.storage_notice(),
        }
    }

    fn finish_current(&mut self, now: Duration, reason: &str) {
        let Some(mut session) = self.current.take() else {
            return;
        };
        // A delayed tick (for example after sleep) must not credit time beyond the timer.
        let now = session.capped_at_end(now);
        self.ended_muted = session.snoozed_until_seconds.is_some_and(|until| now.as_secs() < until);
        session.finish(now, self.storage.as_ref());
        let elapsed_seconds = session.timer_elapsed_seconds(now);
        let mut ended = EndedSession { session, ended_at: utc_now(), reason: reason.to_string(), elapsed_seconds, deleted: false };
        if self.storage.as_ref().is_some_and(|storage| !ended.save(storage)) {
            self.unfinished.push(ended);
            self.unfinished_tried_at = now;
        }
        self.forget_failure_once_saved();
        self.refresh_history();
    }

    /// Tries again to save the sessions that ended, and the rules, while nothing could be saved.
    fn save_unfinished(&mut self, now: Duration) {
        let waiting = !self.unfinished.is_empty() || self.rules_unsaved;
        if waiting && now.saturating_sub(self.unfinished_tried_at) >= SAVE_EVERY {
            self.unfinished_tried_at = now;
            self.retry_unfinished();
            self.write_unsaved_rules();
        }
    }

    fn retry_unfinished(&mut self) {
        let Some(storage) = self.storage.as_ref() else {
            return;
        };
        let before = self.unfinished.len();
        let saved_late = &mut self.saved_late;
        self.unfinished.retain_mut(|ended| {
            let saved = ended.save(storage);
            if saved && !ended.deleted {
                saved_late.push(ended.session.row);
            }
            !saved
        });
        if self.unfinished.len() < before {
            self.forget_failure_once_saved();
            self.refresh_history();
        }
    }

    /// Whether reminders were muted when the last session ended: then its closing line stays silent.
    pub fn ended_muted(&self) -> bool {
        self.ended_muted
    }

    /// The sessions saved after their end since the last call, by id.
    pub fn take_saved_late(&mut self) -> Vec<u64> {
        std::mem::take(&mut self.saved_late)
    }

    /// The notice says this session may be missing from History. Once every session that ended
    /// is saved, and the running one has nothing waiting, none is.
    fn forget_failure_once_saved(&self) {
        let waiting = self.current.as_ref().is_some_and(|session| session.row == 0 || !session.unsaved.is_empty());
        if let Some(storage) = self.storage.as_ref().filter(|_| self.unfinished.is_empty() && !waiting) {
            storage.clear_failure();
        }
    }

    fn tick_current(&mut self, now: Duration) {
        if let Some(session) = self.current.as_mut() {
            session.tick(now, self.storage.as_ref());
        }
    }

    fn finish_expired(&mut self, now: Duration) {
        if self
            .current
            .as_ref()
            .is_some_and(|session| session.is_expired(now))
        {
            self.finish_current(now, "completed");
        }
    }
}

/// Runs a write against storage when history is on; a failure is recorded for the UI, never
/// allowed to stop the session. Whether it was written.
fn save(
    storage: Option<&SessionStorage>,
    what: &str,
    write: impl FnOnce(&SessionStorage) -> Result<(), String>,
) -> bool {
    let Some(storage) = storage else {
        return false;
    };
    write(storage).map_err(|error| storage.record_failure(what, error)).is_ok()
}

/// How often the open span is saved, and saves that failed are tried again.
const SAVE_EVERY: Duration = Duration::from_secs(15);

/// A piece of a session's timeline that is not in the database yet.
#[derive(Debug)]
enum Unsaved {
    Span { span: OpenSpan, seconds: u64 },
    Event { at: u64, kind: String, detail: Option<String> },
}

#[derive(Debug)]
struct EndedSession {
    session: Session,
    ended_at: String,
    reason: String,
    elapsed_seconds: u64,
    /// The user deleted it while it waited: its row, if it has one, is all that is left to go.
    deleted: bool,
}

impl EndedSession {
    fn save(&mut self, storage: &SessionStorage) -> bool {
        if self.deleted {
            return self.session.row == 0
                || save(Some(storage), "delete session", |storage| storage.delete_waiting(self.session.row));
        }
        // A practice is thrown away when it ends; one that never reached the database is gone.
        if self.session.row == 0 && self.session.practice {
            return true;
        }
        self.session.save_pending(Some(storage))
            && save(Some(storage), "close session", |storage| {
                storage.close_session(self.session.row, &self.ended_at, &self.reason, self.elapsed_seconds)
            })
    }
}

#[derive(Debug)]
struct Session {
    /// What the windows know the session by; it never changes while the session runs.
    id: u64,
    /// Its row in the database, 0 until it has one.
    row: u64,
    started_at: String,
    /// Oldest first, and written in that order: a later write can replace an earlier one.
    unsaved: Vec<Unsaved>,
    goal: String,
    duration_seconds: u64,
    strictness: Strictness,
    status: SessionStatus,
    started_at_seconds: u64,
    snoozed_until_seconds: Option<u64>,
    metrics: SessionMetrics,
    latest_focus: Option<FocusSnapshot>,
    /// The distractions, as saved; `exceptions` are the ones allowed for this session.
    rules: Vec<AppRule>,
    exceptions: Vec<AppRule>,
    engine: FocusEngine,
    /// The Getting started practice: its own timings, and the card's buttons end it.
    practice: bool,
    last_accounted_at: Duration,
    /// The state of Supervisor's own window while it is in front (Focused or Idle).
    supervisor_state: Option<FocusState>,
    timer_held_seconds: u64,
    timer_hold_started_at_seconds: Option<u64>,
    open_span: Option<OpenSpan>,
    last_window_sample: Option<ActivitySample>,
    resolver: Resolver,
    last_span_checkpoint: Duration,
    /// Session offset where the last span ended. Every span starts here, so the stored
    /// timeline tiles the session with no holes.
    recorded_until: u64,
    /// The last span written, so a short unclaimed tail can be given back to it.
    last_closed: Option<OpenSpan>,
    /// Last time the webcam saw someone (the session's start until it says otherwise); Away
    /// never starts earlier.
    seen_at: Duration,
    /// When window reads started failing, while they still are.
    capture_failing_since: Option<Duration>,
    camera: Camera,
    pomodoro: Option<Pomodoro>,
    unreadable: UnreadableBrowser,
}

/// A browser in front whose address can't be read (Vivaldi, Arc on Windows): its sites all
/// count as work, so the user is told rather than left wondering why nothing is caught.
#[derive(Debug, Default)]
struct UnreadableBrowser {
    /// The browser being read as nothing, and since when without a break.
    since: Option<(String, Duration)>,
    /// The browser named to the user.
    shown: Option<String>,
    /// While `shown` is set and another app is in front: since when.
    away_since: Option<Duration>,
}

#[derive(Debug)]
struct Pomodoro {
    work_seconds: u64,
    break_seconds: u64,
    rounds: u32,
    round: u32,
    /// While on a break: when it ends (same clock as `now`, in seconds).
    break_until: Option<u64>,
    break_over: bool,
    /// When the break was seen to be over (seconds on the session clock).
    break_over_at: u64,
    focused_at_round_start: u64,
    rounds_focused_seconds: Vec<u64>,
    moments: u64,
}

impl Pomodoro {
    fn phase(&self) -> &'static str {
        match self.break_until {
            Some(_) if self.break_over => "break_over",
            Some(_) => "break",
            None => "work",
        }
    }
}

/// What the webcam last said. Only flags and times: frames never reach the session.
#[derive(Debug, Default)]
struct Camera {
    last_frame_at: Option<Duration>,
    absent_since: Option<Duration>,
    /// While a phone is in view: when it was first seen. Its span is the open span.
    phone_since: Option<Duration>,
    phone_seen_at: Duration,
    /// The last phone reminder: the next waits a cooldown, even for a phone picked up again
    /// soon after, or a detector dropout would bring one every few seconds.
    last_phone_nudge_at: Option<Duration>,
}

impl Camera {
    /// A pause or time nobody saw: what was in view is no longer known. The last reminder still
    /// is, or the phone would get another first reminder right after.
    fn forget_view(&mut self) {
        *self = Self { last_phone_nudge_at: self.last_phone_nudge_at, ..Self::default() };
    }
}

#[derive(Clone, Debug)]
struct OpenSpan {
    activity: Activity,
    /// Lets an address read correct a title guess made in the same window.
    window_id: String,
    window_title: Option<String>,
    state: String,
    started_offset_seconds: u64,
}

impl Session {
    fn new(
        id: u64,
        goal: String,
        duration_seconds: u64,
        strictness: Strictness,
        practice: bool,
        rules: Vec<AppRule>,
        exceptions: Vec<AppRule>,
        now: Duration,
    ) -> Self {
        let config = if practice { PRACTICE_FOCUS } else { strictness.focus_config() };
        let mut engine = FocusEngine::new(config, rules.clone());
        engine.set_exceptions(exceptions.clone());
        Self {
            id,
            row: id,
            started_at: String::new(),
            unsaved: Vec::new(),
            goal,
            duration_seconds,
            strictness,
            practice,
            status: SessionStatus::Active,
            started_at_seconds: now.as_secs(),
            snoozed_until_seconds: None,
            metrics: SessionMetrics::default(),
            latest_focus: None,
            rules,
            exceptions,
            engine,
            last_accounted_at: now,
            supervisor_state: None,
            timer_held_seconds: 0,
            timer_hold_started_at_seconds: None,
            open_span: None,
            last_window_sample: None,
            resolver: Resolver::default(),
            last_span_checkpoint: now,
            recorded_until: 0,
            last_closed: None,
            seen_at: now,
            capture_failing_since: None,
            camera: Camera::default(),
            pomodoro: None,
            unreadable: UnreadableBrowser::default(),
        }
    }

    fn tick(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        self.tick_pomodoro(now, storage);
        if self.is_recording() {
            self.update_phone(now, storage);
        }
        if self.status == SessionStatus::Snoozed
            && self
                .snoozed_until_seconds
                .is_some_and(|until| now.as_secs() >= until)
        {
            self.unmute();
        }
    }

    fn tick_pomodoro(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        let elapsed = self.raw_timer_elapsed_seconds(now);
        let recording = self.is_recording();
        let Some(plan) = self.pomodoro.as_ref() else {
            return;
        };
        // The last round's end is the session's end (`is_expired`), not a break.
        if recording && plan.round < plan.rounds && elapsed >= plan.work_seconds * u64::from(plan.round) {
            // The round ended when its work ran out, which after a sleep is earlier than this
            // tick: the break starts there, so the time asleep is the break's, not the round's.
            let at = self.capped_at_round_end(now).max(self.last_accounted_at);
            // Pause first: it accounts the round's last second before its focus is read.
            self.pause(at, storage);
            let focused = self.metrics.focused_seconds;
            let Some(plan) = self.pomodoro.as_mut() else {
                return;
            };
            plan.rounds_focused_seconds.push(focused.saturating_sub(plan.focused_at_round_start));
            plan.break_until = Some(at.as_secs() + plan.break_seconds);
            plan.break_over = false;
            plan.moments += 1;
            let round = plan.round.to_string();
            self.persist_event(at, "round_over", Some(&round), storage);
            return;
        }
        let Some(plan) = self.pomodoro.as_mut() else {
            return;
        };
        let Some(until) = plan.break_until else {
            return;
        };
        if !plan.break_over && now.as_secs() >= until {
            plan.break_over = true;
            // From the break's end when the tick saw it in time; after a sleep through the
            // break, from now, so the user still gets the full wait before the round starts
            // itself.
            plan.break_over_at = if now.as_secs().saturating_sub(until) > LOST_TIME_AFTER.as_secs() { now.as_secs() } else { until };
            plan.moments += 1;
        } else if plan.break_over && now.as_secs() >= plan.break_over_at + plan.break_seconds {
            // Waited one more break's length with nobody back: the next round starts itself,
            // as the start screen's "Done around" promised.
            self.start_next_round(now, storage);
        }
    }

    /// Starts the next round after a break (early or on time). Elsewhere it is a plain resume.
    fn start_next_round(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        let focused = self.metrics.focused_seconds;
        let next = match self.pomodoro.as_mut() {
            Some(plan) if plan.break_until.is_some() => {
                plan.break_until = None;
                plan.break_over = false;
                plan.round += 1;
                plan.focused_at_round_start = focused;
                Some(plan.round.to_string())
            }
            _ => None,
        };
        self.resume(now, storage);
        if let Some(round) = next {
            self.persist_event(now, "round_start", Some(&round), storage);
        }
    }

    fn pomodoro_status(&self, now: Duration) -> Option<PomodoroStatus> {
        let plan = self.pomodoro.as_ref()?;
        let phase_remaining_seconds = match plan.break_until {
            // Break over: how long until the next round starts by itself.
            Some(_) if plan.break_over => (plan.break_over_at + plan.break_seconds).saturating_sub(now.as_secs()),
            Some(until) => until.saturating_sub(now.as_secs()),
            None => (plan.work_seconds * u64::from(plan.round)).saturating_sub(self.timer_elapsed_seconds(now)),
        };
        Some(PomodoroStatus {
            round: plan.round,
            rounds: plan.rounds,
            work_seconds: plan.work_seconds,
            break_seconds: plan.break_seconds,
            phase: plan.phase(),
            phase_remaining_seconds,
            rounds_focused_seconds: plan.rounds_focused_seconds.clone(),
            moments: plan.moments,
        })
    }

    /// Muted sessions record exactly like active ones; only nudges stop.
    fn is_recording(&self) -> bool {
        matches!(self.status, SessionStatus::Active | SessionStatus::Snoozed)
    }


    fn unmute(&mut self) {
        self.status = SessionStatus::Active;
        self.snoozed_until_seconds = None;
        self.engine.set_muted(false);
    }

    fn record_sample(
        &mut self,
        sample: ActivitySample,
        now: Duration,
        supervisor: &SupervisorIdentity,
        storage: Option<&SessionStorage>,
    ) {
        self.capture_failing_since = None;
        self.tick(now, storage);
        if !self.is_recording() {
            return;
        }

        // Alt-Tab, Start, Search, taskbar, and desktop stand in for the window the user came from.
        let sample = if sample.shell_surface {
            let Some(previous) = self.last_window_sample.clone() else {
                return;
            };
            ActivitySample {
                captured_at: sample.captured_at,
                idle_seconds: sample.idle_seconds,
                ..previous
            }
        } else {
            self.last_window_sample = Some(sample.clone());
            sample
        };

        // A phone in hand outranks the window in front until it is put down.
        if self.phone_active() {
            self.account_nothing(now);
            self.checkpoint_open_span(now, storage);
            return;
        }
        let camera_away = self.camera_away(&sample, now);
        self.engine.set_camera_away(camera_away);

        // Supervisor's own window is never a distraction: on task, or Away when the camera
        // says so, like any other window.
        if supervisor.matches(&sample) {
            let state = if camera_away { FocusState::Idle } else { FocusState::Focused };
            let span_at = if state == FocusState::Idle {
                self.backdate_away(now)
            } else {
                now
            };
            self.account_elapsed(now, state);
            self.supervisor_state = Some(state);
            // A glance at Supervisor pauses the site's clock; it doesn't restart it.
            self.engine.hold(now);
            self.sync_span(span_at, "", None, &Activity::supervisor(), state, storage);
            self.checkpoint_open_span(now, storage);
            return;
        }

        if let Some(state) = self.supervisor_state.take() {
            self.account(now, state);
        }

        let mut sample = sample;
        if let Some(storage) = storage {
            sample.app_key = Some(storage.app_key(&sample.app_identity, &sample.app_name, &sample.app_label));
        }
        let activity = self.resolver.resolve(&sample, now);
        self.track_unreadable_browser(&sample, &activity, now);
        let mut display_activity = activity.clone();
        if let (ActivityKind::Website, Some(storage)) = (activity.kind, storage) {
            display_activity.label = storage.site_label(&activity.key);
        }
        if let (ActivityKind::App, Some(storage)) = (activity.kind, storage) {
            display_activity.label = storage.app_label(&activity.key, &activity.label);
        }
        let focus = self.engine.record_sample(&sample, &display_activity, now);
        let span_at = if focus.state == FocusState::Idle {
            self.backdate_away(now)
        } else {
            now
        };
        self.account_elapsed(now, focus.state);
        self.sync_span(
            span_at,
            &sample.window_id,
            sample.window_title.as_deref(),
            &activity,
            focus.state,
            storage,
        );

        if focus.should_nudge {
            self.metrics.nudges += 1;
            self.persist_event(now, "nudge", Some("voice"), storage);
        }

        self.latest_focus = Some(focus);
        self.checkpoint_open_span(now, storage);
    }

    fn pause(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        if !self.is_recording() {
            return;
        }
        self.account_current(now);
        self.timer_hold_started_at_seconds = Some(now.as_secs());
        // A pause is cut out of the session: offsets stop with the timer, nothing is recorded.
        self.close_open_span(now, storage);
        self.camera.forget_view();
        // A mute keeps its wall-clock end through the pause; resume picks it back up if any is left.
        self.engine.set_muted(false);
        // The place in front keeps its clock through the pause: coming back is not a new
        // arrival with a new grace, and the reminder cooldown is not forgotten.
        self.engine.hold(now);
        self.status = SessionStatus::Paused;
        self.persist_event(now, "pause", None, storage);
    }

    fn resume(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        if self.status == SessionStatus::Paused {
            self.finish_timer_hold(now);
            let still_muted = self.snoozed_until_seconds.is_some_and(|until| now.as_secs() < until);
            if !still_muted {
                self.snoozed_until_seconds = None;
            }
            self.status = if still_muted { SessionStatus::Snoozed } else { SessionStatus::Active };
            self.last_accounted_at = now;
            self.engine.set_muted(still_muted);
            self.persist_event(now, "resume", None, storage);
        } else if self.status == SessionStatus::Snoozed {
            self.unmute();
            self.persist_event(now, "unsnooze", None, storage);
        }
    }

    /// Mute is not a break: time keeps being recorded and judged. Pause is the break.
    fn snooze(&mut self, now: Duration, seconds: u64, storage: Option<&SessionStorage>) {
        if !self.is_recording() {
            return;
        }
        self.status = SessionStatus::Snoozed;
        self.snoozed_until_seconds = Some(now.as_secs() + seconds);
        self.engine.set_muted(true);
        if let Some(focus) = self.latest_focus.as_mut() {
            focus.should_nudge = false;
            focus.next_nudge_in_seconds = None;
        }
        self.persist_event(now, "snooze", Some(&seconds.to_string()), storage);
    }

    /// New rules from Settings: the open span closes on the old decision and the next sample
    /// is judged by the new set.
    fn set_rules(&mut self, rules: Vec<AppRule>, now: Duration, storage: Option<&SessionStorage>) {
        if self.is_recording() {
            self.account_current(now);
            if self.supervisor_state.is_none() && !self.phone_active() {
                self.close_open_span(now, storage);
            }
        }
        self.rules = rules;
        self.engine.replace_rules(self.rules.clone());
        // The cached focus stays: the next sample's second is still credited (a cleared
        // cache dropped one second per rule edit), and the sample replaces it at once.
        self.last_accounted_at = now;
    }

    /// The rule that would name the window in front, when a rule can (see `is_markable`).
    fn current_rule(&self) -> Option<(FocusSnapshot, AppRule)> {
        let focus = self.latest_focus.clone()?;
        if !focus.markable {
            return None;
        }
        let rule = match focus.activity.kind {
            ActivityKind::Website => AppRule::website(&focus.activity.key),
            _ => AppRule::app(&focus.activity.app_id),
        };
        Some((focus, rule))
    }

    /// The window in front joins the distractions, if it is the one `named`. Returns the rules
    /// to persist.
    fn flag_current(&mut self, named: &AppRule, now: Duration, storage: Option<&SessionStorage>) -> Result<Option<Vec<AppRule>>, String> {
        let Some((focus, rule)) = self.current_rule().filter(|(_, rule)| same_rule(rule, named)) else {
            return Ok(None);
        };
        // A double click asks twice; the report says it once.
        if focus.matched_rule.as_ref().is_some_and(|marked| same_rule(marked, &rule)) {
            return Ok(Some(self.rules.clone()));
        }
        self.rules = checked_rules([vec![rule.clone()], self.rules.clone()].concat())?;
        self.exceptions.retain(|exception| !exception.matches(&focus.activity));
        self.remark_current(&focus, Some(rule), now, storage, "marked_distracting", None);
        Ok(Some(self.rules.clone()))
    }

    /// The window in front is allowed until the session ends; the rule stays for next time.
    fn allow_current(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        let Some((focus, rule)) = self.current_rule() else {
            return;
        };
        let detail = allowed_detail(&rule);
        // The rule that caught it, which may be a typed name: its chip is what takes this back.
        let rule = focus.matched_rule.clone().unwrap_or(rule);
        if !self.exceptions.iter().any(|exception| same_rule(exception, &rule)) {
            self.exceptions.push(rule);
        }
        self.remark_current(&focus, None, now, storage, "allowed", Some(&detail));
    }

    /// After a rule change on the window in front: close the span under the old decision,
    /// judge the window by the new one from now, and record what happened.
    fn remark_current(
        &mut self,
        focus: &FocusSnapshot,
        matched_rule: Option<AppRule>,
        now: Duration,
        storage: Option<&SessionStorage>,
        event: &str,
        detail: Option<&str>,
    ) {
        if self.is_recording() {
            self.account_current(now);
        }
        // A phone span stays a phone span; the decision applies once it is put down.
        let on_phone = self.phone_active();
        let recorded_activity = self.open_span.as_ref().map(|span| span.activity.clone());
        // Nothing is open while paused.
        if !on_phone && self.is_recording() {
            self.close_open_span(now, storage);
        }
        self.engine.replace_rules(self.rules.clone());
        self.engine.set_exceptions(self.exceptions.clone());
        self.last_accounted_at = now;
        self.latest_focus = Some(marked_focus(focus, matched_rule));
        if self.is_recording() && self.supervisor_state.is_none() && !on_phone {
            if let (Some(activity), Some(marked)) = (recorded_activity, self.latest_focus.as_ref()) {
                self.sync_span(now, &focus.sample.window_id,
                    focus.sample.window_title.as_deref(), &activity, marked.state, storage);
            }
        }
        self.persist_event(now, event, detail, storage);
    }

    fn finish(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        self.close_open_span(now, storage);
        self.claim_tail(now, storage);
    }

    /// A read that fails during a switch (Alt-Tab to a minimised window, a virtual desktop
    /// change) stays with the window before, like any switch. Only a failure that lasts
    /// `LOST_TIME_AFTER` becomes lost time, dated from when it began.
    fn record_capture_gap(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        if !self.is_recording() || now <= self.last_accounted_at {
            return;
        }
        // The phone span doesn't need the window.
        if self.phone_active() {
            self.capture_failing_since = None;
            return;
        }
        let since = *self.capture_failing_since.get_or_insert(self.last_accounted_at);
        if now.saturating_sub(since) >= LOST_TIME_AFTER {
            self.record_lost_time(since, now, storage);
        }
    }

    /// Time from `from` to `now` that nobody observed: a failed capture, sleep, or a freeze.
    fn record_lost_time(&mut self, from: Duration, now: Duration, storage: Option<&SessionStorage>) {
        if !self.open_span_is_capture_gap() {
            if self.last_accounted_at < from {
                self.account_current(from);
            }
            self.close_open_span(from, storage);
            self.open_marker_span(Activity::unknown(), "unknown");
            self.last_accounted_at = self.last_accounted_at.max(from);
            self.camera.forget_view();
        }
        self.account_nothing(now);
            // Time nobody saw doesn't count toward the reminder of the site left in front.
            self.engine.hold(from);
        self.checkpoint_open_span(now, storage);
    }

    fn open_marker_span(&mut self, activity: Activity, state: &str) {
        self.open_span = Some(OpenSpan {
            activity,
            window_id: String::new(),
            window_title: None,
            state: state.to_string(),
            started_offset_seconds: self.recorded_until,
        });
    }

    /// Nothing may end the session unrecorded. A short unclaimed tail (a rule edit just before
    /// Stop) belongs to the span before it; anything else is lost time.
    fn claim_tail(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        let end = self.raw_timer_elapsed_seconds(now);
        if self.recorded_until >= end {
            return;
        }
        let gap = end - self.recorded_until;
        match self.last_closed.clone() {
            Some(span) if gap <= LOST_TIME_AFTER.as_secs() => self.open_span = Some(span),
            _ => self.open_marker_span(Activity::unknown(), "unknown"),
        }
        self.close_open_span(now, storage);
    }

    fn sync_span(
        &mut self,
        close_at: Duration,
        window_id: &str,
        window_title: Option<&str>,
        activity: &Activity,
        state: FocusState,
        storage: Option<&SessionStorage>,
    ) {
        let state_key = focus_state_key(state);
        if let Some(open) = self.open_span.as_mut() {
            // The address arrived for the page a title guessed at: the guess gives way.
            if open.activity.source == Source::Title
                && activity.source == Source::Address
                && open.window_id == window_id
                && open.window_title.as_deref() == window_title
            {
                open.activity = activity.clone();
            }
            if open.activity.same_place(activity) && open.state == state_key {
                return;
            }
        }
        self.close_open_span(close_at, storage);
        self.open_span = Some(OpenSpan {
            activity: activity.clone(),
            window_id: window_id.to_string(),
            window_title: window_title.map(str::to_string),
            state: state_key.to_string(),
            started_offset_seconds: self.recorded_until,
        });
    }

    fn close_open_span(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        let Some(open) = self.open_span.take() else {
            return;
        };
        let end_offset = self.raw_timer_elapsed_seconds(now).max(open.started_offset_seconds);
        let seconds = end_offset - open.started_offset_seconds;
        self.recorded_until = self.recorded_until.max(end_offset);
        if seconds > 0 {
            self.last_closed = Some(open.clone());
        }
        self.keep(Unsaved::Span { span: open, seconds }, storage);
    }

    fn checkpoint_open_span(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        if now.saturating_sub(self.last_span_checkpoint) < SAVE_EVERY {
            return;
        }
        self.last_span_checkpoint = now;
        if !self.save_pending(storage) {
            return;
        }
        let Some(open) = self.open_span.as_ref() else { return };
        let seconds = self.raw_timer_elapsed_seconds(now).saturating_sub(open.started_offset_seconds);
        save(storage, "checkpoint span", |storage| {
            storage.checkpoint_span(self.row, &open.activity, &open.state,
                open.started_offset_seconds, seconds)
        });
    }

    fn persist_event(
        &mut self,
        now: Duration,
        kind: &str,
        detail: Option<&str>,
        storage: Option<&SessionStorage>,
    ) {
        let at = self.raw_timer_elapsed_seconds(now);
        self.keep(Unsaved::Event { at, kind: kind.to_string(), detail: detail.map(str::to_string) }, storage);
    }

    fn keep(&mut self, piece: Unsaved, storage: Option<&SessionStorage>) {
        if storage.is_some() {
            self.unsaved.push(piece);
            self.save_pending(storage);
        }
    }

    /// Writes what is waiting, and the session itself if its start could not be saved. False
    /// while something still waits; it stays in memory until writes work again.
    fn save_pending(&mut self, storage: Option<&SessionStorage>) -> bool {
        if self.row == 0 {
            if self.practice {
                return false;
            }
            if !save(storage, "start session", |storage| {
                self.row = storage.insert_session(&self.goal, self.strictness, &self.started_at, self.duration_seconds)?;
                Ok(())
            }) {
                return false;
            }
        }
        let row = self.row;
        let saved = self.unsaved.iter().take_while(|piece| match piece {
            Unsaved::Span { span, seconds } => save(storage, "save span", |storage| {
                storage.checkpoint_span(row, &span.activity, &span.state, span.started_offset_seconds, *seconds)
            }),
            Unsaved::Event { at, kind, detail } => save(storage, "save event", |storage| {
                storage.insert_event(row, *at, kind, detail.as_deref())
            }),
        }).count();
        self.unsaved.drain(..saved);
        self.unsaved.is_empty()
    }

    fn beat(&self) -> Beat {
        Beat {
            id: self.id,
            nudges: self.metrics.nudges,
            pomodoro: self.pomodoro.as_ref().map(|plan| PomodoroBeat {
                phase: plan.phase(),
                moments: plan.moments,
            }),
        }
    }

    fn snapshot(&self, now: Duration) -> CurrentSession {
        let elapsed_seconds = self.timer_elapsed_seconds(now);
        CurrentSession {
            id: self.id,
            goal: self.goal.clone(),
            duration_seconds: self.duration_seconds,
            elapsed_seconds,
            remaining_seconds: self.duration_seconds.saturating_sub(elapsed_seconds),
            strictness: self.strictness,
            practice: self.practice,
            status: self.status,
            snoozed_until_seconds: self.snoozed_until_seconds,
            metrics: self.metrics.clone(),
            focus: self.latest_focus.clone(),
            supervisor_in_front: self.supervisor_state.is_some(),
            unreadable_browser: self.unreadable.shown.clone(),
            exceptions: self.exceptions.clone(),
            camera: self.camera_status(now),
            pomodoro: self.pomodoro_status(now),
        }
    }

    fn is_expired(&self, now: Duration) -> bool {
        self.raw_timer_elapsed_seconds(now) >= self.duration_seconds
    }

    /// `now`, or the moment the current round's work ran out if that came first (and never
    /// past the session's end). Outside a Pomodoro round it is `capped_at_end`.
    fn capped_at_round_end(&self, now: Duration) -> Duration {
        let now = self.capped_at_end(now);
        let Some(plan) = self.pomodoro.as_ref() else {
            return now;
        };
        if !self.is_recording() || plan.break_until.is_some() || plan.round >= plan.rounds {
            return now;
        }
        let boundary = plan.work_seconds * u64::from(plan.round);
        let elapsed = self.raw_timer_elapsed_seconds(now);
        if elapsed > boundary {
            now - Duration::from_secs(elapsed - boundary)
        } else {
            now
        }
    }

    /// `now`, or the moment the timer ran out if that came first.
    fn capped_at_end(&self, now: Duration) -> Duration {
        if self.is_expired(now) {
            Duration::from_secs(self.started_at_seconds + self.timer_held_seconds + self.duration_seconds)
        } else {
            now
        }
    }

    /// Credits time up to `now` to whatever was in front (or the phone in hand).
    fn account_current(&mut self, now: Duration) {
        if self.phone_active() {
            self.account_nothing(now);
            return;
        }
        match self.supervisor_state {
            Some(state) => self.account(now, state),
            None => self.account_latest(now),
        }
    }

    fn account_latest(&mut self, now: Duration) {
        if let Some(focus) = self.latest_focus.clone() {
            self.account(now, focus.state);
        } else {
            // No observation yet: do not claim the startup interval belonged to this app.
            self.last_accounted_at = now;
        }
    }

    fn account(&mut self, now: Duration, state: FocusState) {
        let delta = now.as_secs().saturating_sub(self.last_accounted_at.as_secs());
        if delta == 0 {
            return;
        }
        self.add_seconds(state, delta);
        self.last_accounted_at = now;
    }

    fn account_elapsed(&mut self, now: Duration, new_state: FocusState) {
        if self.open_span_is_capture_gap() || new_state == FocusState::Idle {
            self.account_nothing(now);
        } else {
            self.account_current(now);
        }
    }

    /// Moves the clock on without crediting anything: only focused time is counted live.
    fn account_nothing(&mut self, now: Duration) {
        self.account(now, FocusState::Idle);
    }

    fn open_span_is_capture_gap(&self) -> bool {
        self.open_span.as_ref().is_some_and(|span| span.state == "unknown")
    }

    /// Away starts when the camera last saw someone, not a minute later when it was noticed:
    /// the time since then credited to the window in front goes back to Away. Only within the
    /// current span. Returns where the Away span begins.
    fn backdate_away(&mut self, now: Duration) -> Duration {
        let boundary = self.last_accounted_at;
        let Some(span) = self.open_span.as_ref() else {
            return boundary;
        };
        // Already away, or a pause or lost-time marker: nothing was credited to give back.
        let Some(state) = focus_state_from_key(&span.state).filter(|state| *state != FocusState::Idle) else {
            return boundary;
        };
        let span_start = now.saturating_sub(Duration::from_secs(
            self.raw_timer_elapsed_seconds(now).saturating_sub(span.started_offset_seconds)));
        let left_at = Duration::from_secs(span_start.max(self.seen_at).as_secs());
        // The site's nudge clock stops at the same moment.
        self.engine.hold(left_at);
        let reclaimed = boundary.as_secs().saturating_sub(left_at.as_secs());
        if reclaimed == 0 {
            return boundary;
        }
        if state == FocusState::Focused {
            self.metrics.focused_seconds = self.metrics.focused_seconds.saturating_sub(reclaimed);
        }
        left_at
    }

    /// Only focused time is kept live (Pomodoro rounds read it); the report counts the rest.
    fn add_seconds(&mut self, state: FocusState, delta: u64) {
        if state == FocusState::Focused {
            self.metrics.focused_seconds += delta;
        }
    }

    /// Neither the address nor the title named the page: the browser can't be read here.
    /// Never on macOS: Accessibility reads every listed browser's address there, and while
    /// it is missing the Accessibility notice already says why websites aren't caught.
    fn track_unreadable_browser(&mut self, sample: &ActivitySample, activity: &Activity, now: Duration) {
        if cfg!(target_os = "macos") {
            return;
        }
        let label = &sample.app_label;
        let address_read = sample.browser.as_ref().is_some_and(|read| read.address.is_some());
        let unreadable = activity.kind == ActivityKind::OtherWebsites
            && activity.source == Source::None
            && sample.browser.is_some()
            && !address_read;
        let state = &mut self.unreadable;
        if unreadable {
            let since = match &state.since {
                Some((browser, at)) if browser == label => *at,
                _ => now,
            };
            state.since = Some((label.clone(), since));
            if now.saturating_sub(since) >= UNREADABLE_BROWSER_AFTER && state.shown.as_ref() != Some(label) {
                state.shown = Some(label.clone());
            }
        } else {
            state.since = None;
        }

        if state.shown.as_ref() == Some(label) {
            state.away_since = None;
            if address_read {
                state.shown = None;
            }
        } else if state.shown.is_some() {
            let away = *state.away_since.get_or_insert(now);
            if now.saturating_sub(away) >= UNREADABLE_BROWSER_AFTER {
                state.shown = None;
                state.away_since = None;
            }
        }
    }

    fn record_webcam(&mut self, phone: bool, present: bool, now: Duration, storage: Option<&SessionStorage>) {
        if !self.is_recording() {
            return;
        }
        // Frames and ticks take the lock in either order; never step back in time.
        let now = now.max(self.last_accounted_at);
        self.camera.last_frame_at = Some(now);
        // A phone counts only with someone in view: a phone on the desk of an empty chair is
        // nobody's distraction, and there is nobody to remind.
        let phone = phone && present;
        // Nothing has been in front yet but the desktop: that time is nobody's, not the phone's.
        // A sleep past the end, or past the round's, counts only up to there.
        let until = self.capped_at_round_end(now);
        let unclaimed = until.as_secs().saturating_sub(self.last_accounted_at.as_secs());
        if phone && self.open_span.is_none()
            && (unclaimed > LOST_TIME_AFTER.as_secs() || (unclaimed > 0 && self.last_closed.is_none()))
        {
            self.record_lost_time(self.last_accounted_at, until, storage);
            self.camera.last_frame_at = Some(now);
        }
        // The first frame after a sleep can come before the ticker has recorded the sleep, and
        // would make all of it phone time.
        if (phone || self.phone_active()) && now.saturating_sub(self.last_accounted_at) > LOST_TIME_AFTER {
            return;
        }
        if present {
            self.camera.absent_since = None;
            self.seen_at = self.seen_at.max(now);
        } else {
            self.camera.absent_since.get_or_insert(now);
        }
        if phone {
            self.camera.phone_seen_at = now;
            if self.camera.phone_since.is_none() {
                self.start_phone(now, storage);
            }
        }
        self.update_phone(now, storage);
    }

    fn phone_active(&self) -> bool {
        self.camera.phone_since.is_some()
    }

    fn camera_live(&self, now: Duration) -> bool {
        self.camera
            .last_frame_at
            .is_some_and(|at| now.saturating_sub(at) <= CAMERA_STALE_AFTER)
    }

    /// Nobody in view for `CAMERA_AWAY_AFTER`, and no input since they left. Input always wins:
    /// someone typing is there even if the camera misses them.
    fn camera_away(&self, sample: &ActivitySample, now: Duration) -> bool {
        let Some(since) = self.camera.absent_since.filter(|_| self.camera_live(now)) else {
            return false;
        };
        let gone = now.saturating_sub(since);
        gone >= CAMERA_AWAY_AFTER && sample.idle_seconds.unwrap_or(0.0) >= gone.as_secs_f64()
    }

    /// The phone gets a span of its own from the first frame that saw it.
    fn start_phone(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        if self.open_span_is_capture_gap() {
            self.account_nothing(now);
        } else {
            self.account_current(now);
        }
        self.supervisor_state = None;
        self.capture_failing_since = None;
        // Phone time doesn't count toward the site in front.
        self.engine.hold(now);
        self.close_open_span(now, storage);
        self.open_marker_span(Activity::phone(), PHONE_STATE);
        self.camera.phone_since = Some(now);
    }

    /// Ends the phone once no frame has seen it for a moment (put down, or the camera
    /// stopped), else nudges when due: after the strictness grace, never while muted, and
    /// once per cooldown. Window reminders wait on that cooldown too.
    fn update_phone(&mut self, now: Duration, storage: Option<&SessionStorage>) {
        let Some(since) = self.camera.phone_since else {
            return;
        };
        self.account_nothing(now);
        if now.saturating_sub(self.camera.phone_seen_at) >= PHONE_CLEAR_AFTER {
            self.close_open_span(now, storage);
            self.camera.phone_since = None;
            return;
        }
        // A phone is a new distraction, so its first reminder plays with its card whatever the
        // window reminders' cooldown; but only once per cooldown, or a phone picked up again
        // (or a detector dropout) would bring a reminder every few seconds.
        let cooldown = self.focus_config().nudge_cooldown_seconds;
        let due = !self.engine.is_muted()
            && self.camera.last_phone_nudge_at.is_none_or(|at| now.saturating_sub(at).as_secs() >= cooldown);
        if now.saturating_sub(since).as_secs() >= self.phone_grace_seconds() && due {
            self.engine.note_nudge(now);
            self.camera.last_phone_nudge_at = Some(now);
            self.metrics.nudges += 1;
            self.persist_event(now, "nudge", Some("phone"), storage);
        }
    }

    /// A phone in hand is a distraction with no doubt about it, so it skips the long wait a
    /// site gets: it is distracted, and nudged, after the strictness's Slipping grace.
    fn phone_grace_seconds(&self) -> u64 {
        self.focus_config().distracted_after_seconds
    }

    fn focus_config(&self) -> FocusConfig {
        if self.practice { PRACTICE_FOCUS } else { self.strictness.focus_config() }
    }

    fn camera_status(&self, now: Duration) -> CameraStatus {
        let phone_seconds = self
            .camera
            .phone_since
            .map_or(0, |since| now.saturating_sub(since).as_secs());
        CameraStatus {
            live: self.camera_live(now),
            phone: self.phone_active(),
            phone_distracted: self.phone_active() && phone_seconds >= self.phone_grace_seconds(),
        }
    }

    fn finish_timer_hold(&mut self, now: Duration) {
        if let Some(started_at) = self.timer_hold_started_at_seconds.take() {
            self.timer_held_seconds += now.as_secs().saturating_sub(started_at);
        }
    }

    fn timer_elapsed_seconds(&self, now: Duration) -> u64 {
        self.raw_timer_elapsed_seconds(now)
            .min(self.duration_seconds)
    }

    /// Seconds into the session with pauses cut out, past the timer too: span offsets are
    /// this, so the spans are the timer's time only.
    fn raw_timer_elapsed_seconds(&self, now: Duration) -> u64 {
        let current_hold_seconds = self
            .timer_hold_started_at_seconds
            .map(|started_at| now.as_secs().saturating_sub(started_at))
            .unwrap_or(0);

        now.as_secs()
            .saturating_sub(self.started_at_seconds)
            .saturating_sub(self.timer_held_seconds + current_hold_seconds)
    }
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct StartSessionInput {
    pub goal: String,
    pub duration_minutes: u64,
    pub strictness: Strictness,
    /// Distractions allowed for this session.
    pub exceptions: Option<Vec<AppRule>>,
    /// Rounds of work with breaks between them; the session is the rounds' work time.
    pub pomodoro: Option<PomodoroInput>,
    /// What started it ("start screen", "Enter", "practice"): kept as the
    /// session's first event, so a session nobody remembers starting can be traced.
    pub source: Option<String>,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq)]
pub struct PomodoroInput {
    pub work_minutes: u64,
    pub break_minutes: u64,
    pub rounds: u32,
}

/// What the ticker needs from each second, in place of a whole snapshot: which session runs
/// and its reminder and Pomodoro counts (the events it sends come from these).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Beat {
    pub id: u64,
    pub nudges: u64,
    pub pomodoro: Option<PomodoroBeat>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct PomodoroBeat {
    /// As in `PomodoroStatus::phase`.
    pub phase: &'static str,
    pub moments: u64,
}

/// Where a Pomodoro session is. A break is a pause the session takes by itself: nothing is
/// judged or counted during it, and the timer holds. When the break runs out the session says
/// so and waits one more break's length for the user to start the next round; then it starts
/// the round itself, so the session still ends around the time the start screen promised.
#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct PomodoroStatus {
    pub round: u32,
    pub rounds: u32,
    pub work_seconds: u64,
    pub break_seconds: u64,
    /// "work", "break", or "break_over" (the break ran out; the next round starts by itself
    /// unless the user starts it first).
    pub phase: &'static str,
    /// Until the break (in a round), until the break ends (in a break), or until the next round
    /// starts by itself (break over).
    pub phase_remaining_seconds: u64,
    /// Focused seconds in each finished round, in order.
    pub rounds_focused_seconds: Vec<u64>,
    /// Counts each round end and break end, so the app plays one line per moment.
    pub moments: u64,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct SettingsUpdate {
    pub default_strictness: Option<Strictness>,
    pub voice_profile: Option<String>,
    pub webcam_gpu: Option<bool>,
    pub webcam_enabled: Option<bool>,
    pub webcam_camera: Option<u32>,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct SessionSettings {
    pub default_strictness: Strictness,
    pub voice_profile: String,
    pub status_window_enabled: bool,
    pub status_window_on_top: bool,
    pub webcam_gpu: bool,
    /// Runs the webcam during sessions (phone and presence). Off until the user turns it on.
    pub webcam_enabled: bool,
    /// Which camera the worker opens (OpenCV index; 0 is the default camera).
    pub webcam_camera: u32,
}

impl Default for SessionSettings {
    fn default() -> Self {
        Self {
            default_strictness: Strictness::Normal,
            voice_profile: "Starter voice".to_string(),
            status_window_enabled: true,
            status_window_on_top: true,
            webcam_gpu: false,
            webcam_enabled: false,
            webcam_camera: 0,
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Strictness {
    Gentle,
    Normal,
    Strict,
}

impl Strictness {
    fn focus_config(self) -> FocusConfig {
        match self {
            Strictness::Gentle => FocusConfig {
                distracted_after_seconds: 15,
                nudge_after_seconds: 90,
                nudge_cooldown_seconds: 180,
            },
            Strictness::Normal => FocusConfig::default(),
            Strictness::Strict => FocusConfig {
                distracted_after_seconds: 5,
                nudge_after_seconds: 30,
                nudge_cooldown_seconds: 90,
            },
        }
    }
}

#[derive(Clone, Copy, Debug, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum SessionStatus {
    Active,
    Paused,
    Snoozed,
}

#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct SessionSnapshot {
    pub settings: SessionSettings,
    pub current: Option<CurrentSession>,
    pub storage_notice: Option<StorageNotice>,
}


#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct CurrentSession {
    pub id: u64,
    pub goal: String,
    pub duration_seconds: u64,
    pub elapsed_seconds: u64,
    pub remaining_seconds: u64,
    pub strictness: Strictness,
    /// The Getting started practice: the card's buttons end it and bring Supervisor back.
    pub practice: bool,
    pub status: SessionStatus,
    pub snoozed_until_seconds: Option<u64>,
    pub metrics: SessionMetrics,
    pub focus: Option<FocusSnapshot>,
    /// Supervisor's own window is in front: `focus` is the place the user came from, with
    /// its clock held, and this time counts as work.
    pub supervisor_in_front: bool,
    /// The browser in front can't have its address read, so its sites count as work: its
    /// name, for the notice that says so.
    pub unreadable_browser: Option<String>,
    /// Distractions allowed for this session.
    pub exceptions: Vec<AppRule>,
    pub camera: CameraStatus,
    /// Present for Pomodoro sessions.
    pub pomodoro: Option<PomodoroStatus>,
}

#[derive(Clone, Debug, Default, Serialize, PartialEq)]
pub struct CameraStatus {
    /// Frames are arriving.
    pub live: bool,
    pub phone: bool,
    /// Past the grace: the popup shows and the phone is nudged when due.
    pub phone_distracted: bool,
}

#[derive(Clone, Debug, Default, Serialize, PartialEq)]
pub struct SessionMetrics {
    pub focused_seconds: u64,
    pub nudges: u64,
}

#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct SessionSummary {
    pub id: u64,
    pub goal: String,
    pub started_at: String,
    pub duration_seconds: u64,
    /// Time not on a distraction.
    pub focus_seconds: u64,
    pub nudges: u64,
    pub top_hints: Vec<String>,
    /// The session in order: runs of one state, with gaps where nothing was recorded.
    pub segments: Vec<SummarySegment>,
}

#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct SummarySegment {
    pub started_offset_seconds: u64,
    pub seconds: u64,
    pub state: String,
}

fn clean_goal(goal: String) -> String {
    let goal = goal.trim();
    if goal.is_empty() {
        "Do the work".to_string()
    } else {
        goal.chars().take(120).collect()
    }
}

/// The same rule however it was typed: matching ignores case.
fn same_rule(a: &AppRule, b: &AppRule) -> bool {
    a.target == b.target && a.value.trim().eq_ignore_ascii_case(b.value.trim())
}

/** The `detail` of an "allowed" or "unallowed" event: "website:youtube.com", "app:slack". */
fn allowed_detail(rule: &AppRule) -> String {
    format!("{}:{}", rule.target.key(), rule.value.trim().to_lowercase())
}

fn clean_rules(rules: Vec<AppRule>) -> Vec<AppRule> {
    keep_current_rules(
        rules
            .into_iter()
            .filter_map(|mut rule| {
                let value = rule.value.trim();
                if value.is_empty() {
                    return None;
                }
                rule.value = value.chars().take(160).collect();
                if rule.target == RuleTarget::Website {
                    rule.value = rule.value.to_lowercase();
                }
                Some(rule)
            })
            .collect(),
    )
}

const MAX_RULES: usize = 100;

/// `clean_rules`, refused past `MAX_RULES` rather than cut short without a word.
fn checked_rules(rules: Vec<AppRule>) -> Result<Vec<AppRule>, String> {
    let rules = clean_rules(rules);
    if rules.len() > MAX_RULES {
        return Err("That's the most distractions Supervisor can keep.".to_string());
    }
    Ok(rules)
}

/// The first rule per target wins; rules naming a browser are dropped (browsers are Neutral).
fn keep_current_rules(rules: Vec<AppRule>) -> Vec<AppRule> {
    let mut seen = std::collections::HashSet::new();
    rules
        .into_iter()
        .filter(|rule| !rule.names_a_browser())
        .filter(|rule| seen.insert((rule.target, rule.value.trim().to_lowercase())))
        .collect()
}

fn paths_match(left: &str, right: &str) -> bool {
    !left.trim().is_empty() && left.eq_ignore_ascii_case(right)
}

pub fn utc_now() -> String {
    time::OffsetDateTime::now_utc()
        .format(&time::format_description::well_known::Rfc3339)
        .expect("RFC 3339 formatting only fails for years outside 0000-9999")
}

/// The cached focus right after the window in front was marked or allowed. A place just marked
/// is arrived at anew (the engine starts its clock over too), so it begins in the grace: no
/// card, no reminder, until the strictness's own waits have passed.
fn marked_focus(focus: &FocusSnapshot, matched_rule: Option<AppRule>) -> FocusSnapshot {
    let state = match matched_rule {
        None => FocusState::Focused,
        Some(_) => FocusState::Suspicious,
    };
    FocusSnapshot {
        distracting: matched_rule.is_some(),
        matched_rule,
        sample: focus.sample.clone(),
        activity: focus.activity.clone(),
        markable: focus.markable,
        state,
        seconds_on_current_window: 0,
        interrupt: false,
        should_nudge: false,
        next_nudge_in_seconds: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const DISTRACTED: &[&str] = &["suspicious", "distracted", "phone"];
    const AWAY: &[&str] = &["idle", "unknown"];
    use crate::activity::{Bounds, CapturePermissions, PermissionState};

    fn test_manager() -> SessionManager {
        SessionManager::with_storage(SessionStorage::open_in_memory().expect("open db"))
    }

    #[test]
    fn start_pause_resume_stop_creates_history() {
        let mut manager = test_manager();
        manager
            .start(
                input("Write tests", Strictness::Normal),
                seconds(0),
            );
        record(&mut manager, sample("Code", "Supervisor", 0.0), seconds(1));
        manager.pause(seconds(11));
        manager.resume(seconds(20));
        record(&mut manager, sample("Code", "Supervisor", 0.0), seconds(30));
        let snapshot = manager.stop(seconds(40));

        assert_eq!(status(&snapshot), None);
        assert_eq!(manager.history().len(), 1);
        assert_eq!(manager.history()[0].goal, "Write tests");
        assert!(manager.history()[0].focus_seconds > 0);
    }

    #[test]
    fn flagging_an_app_never_rewrites_past_sessions() {
        let mut manager = test_manager();
        manager.start(input("Past", Strictness::Normal), seconds(0));
        record(&mut manager, sample("Notion", "Plan", 0.0), seconds(0));
        record(&mut manager, sample("Notion", "Plan", 0.0), seconds(30));
        manager.stop(seconds(60));
        let past = manager.history()[0].id;

        manager.start(input("Now", Strictness::Normal), seconds(100));
        record(&mut manager, sample("Notion", "Plan", 0.0), seconds(100));
        manager.flag_current(AppRule::app("notion"), seconds(110)).unwrap();
        assert!(manager.rules().iter().any(|rule| rule.value == "notion"));
        // The past session keeps its 60s of work; only this session judges Notion from now.
        assert_eq!(manager.history()[0].focus_seconds, 60);
        assert_eq!(manager.session_report(past).unwrap().focused_seconds, 60);
        assert_eq!(manager.session_report(past).unwrap().seconds_in(DISTRACTED), 0);
    }

    #[test]
    fn coming_back_to_the_same_site_resumes_instead_of_restarting() {
        let mut manager = webcam_manager();
        manager.start(input("Back", Strictness::Normal), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        for t in 0..=20 {
            manager.record_webcam(false, true, seconds(t));
            record(&mut manager, site("youtube.com", 0.0), seconds(t));
        }
        // A 3s glance at Supervisor, then a walk away from 30s: neither counts toward YouTube.
        manager.record_sample(sample_with_pid("Supervisor", "Supervisor", 7, 0.0), seconds(20), &identity());
        let back = record(&mut manager, site("youtube.com", 0.0), seconds(23)).current.unwrap().focus.unwrap();
        assert_eq!(back.state, FocusState::Distracted);
        manager.record_webcam(false, true, seconds(30));
        record(&mut manager, site("youtube.com", 0.0), seconds(30));
        manager.record_webcam(false, false, seconds(31));
        manager.record_webcam(false, false, seconds(210));
        record(&mut manager, site("youtube.com", 180.0), seconds(210));
        manager.record_webcam(false, true, seconds(220));
        let resumed = record(&mut manager, site("youtube.com", 0.0), seconds(220)).current.unwrap().focus.unwrap();
        assert_eq!(resumed.state, FocusState::Distracted);
        // 27s on YouTube so far (0-20, 23-30), so the 60s nudge is 33s away, not 60.
        assert_eq!(resumed.next_nudge_in_seconds, Some(33));

        manager.stop(seconds(225));
        let slipping = manager.session_report(id).unwrap().spans.iter()
            .filter(|span| span.state == "suspicious").count();
        assert_eq!(slipping, 1);
    }

    #[test]
    fn allowing_a_distraction_is_kept_with_the_session() {
        let mut manager = test_manager();
        let mut start = input("Allow", Strictness::Normal);
        start.exceptions = Some(vec![AppRule::website("reddit.com")]);
        manager.start(start, seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        manager.set_session_exception(AppRule::website("youtube.com"), true, seconds(5));
        // Already allowed: nothing new to record.
        manager.set_session_exception(AppRule::website("youtube.com"), true, seconds(6));
        manager.set_session_exception(AppRule::website("reddit.com"), false, seconds(7));
        manager.stop(seconds(10));
        let events: Vec<(String, Option<String>)> = manager.session_report(id).unwrap().events.into_iter()
            .filter(|event| event.kind.ends_with("allowed"))
            .map(|event| (event.kind, event.detail))
            .collect();
        assert_eq!(events, vec![
            ("allowed".to_string(), Some("website:reddit.com".to_string())),
            ("allowed".to_string(), Some("website:youtube.com".to_string())),
            ("unallowed".to_string(), Some("website:reddit.com".to_string())),
        ]);
    }

    #[test]
    fn duplicate_start_keeps_the_running_session() {
        let mut manager = test_manager();
        manager.start(input("Original", Strictness::Normal), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        manager.start(input("Replacement", Strictness::Strict), seconds(10));
        let current = manager.snapshot(seconds(10)).current.unwrap();
        assert_eq!(current.id, id);
        assert_eq!(current.goal, "Original");
    }

    #[test]
    fn a_delayed_expiry_cannot_record_more_time_than_the_session_timer() {
        let mut manager = test_manager();
        manager.start(input_minutes("Deadline", Strictness::Normal, 5), seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        manager.tick(seconds(1000));
        let report = manager.session_report(id).unwrap();
        assert_eq!(report.duration_seconds, 300);
        assert_eq!(report.focused_seconds, 300);
    }

    #[test]
    fn marking_an_app_changes_the_saved_state_at_the_mark_time() {
        let mut manager = test_manager();
        manager.start(input("Mark", Strictness::Normal), seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(10));
        manager.flag_current(AppRule::app("code"), seconds(12)).unwrap();
        let id = manager.snapshot(seconds(12)).current.unwrap().id;
        manager.stop(seconds(20));
        let report = manager.session_report(id).unwrap();
        let bounds: Vec<_> = report.spans.iter().map(|span| (span.started_offset_seconds, span.seconds)).collect();
        assert_eq!(bounds, vec![(0, 12), (12, 8)]);
        // The time before the mark was work and stays work.
        assert_eq!((report.focused_seconds, report.seconds_in(DISTRACTED)), (12, 8));
    }

    #[test]
    fn app_and_website_rules_with_the_same_text_are_distinct() {
        let rules = clean_rules(vec![AppRule::app("example.com"), AppRule::website("example.com")]);
        assert_eq!(rules.len(), 2);
    }

    #[test]
    fn checkpoints_recover_a_long_open_span_without_duplicate_rows() {
        let mut manager = test_manager();
        manager.start(input("Checkpoint", Strictness::Normal), seconds(0));
        for at in [0, 15, 30, 44] {
            record(&mut manager, sample("Code", "Plan", 0.0), seconds(at));
        }
        let id = manager.snapshot(seconds(44)).current.unwrap().id;
        // Simulate the recovery path without finishing the in-memory session.
        manager.storage.as_ref().unwrap().recover_orphans().unwrap();
        let recovered = manager.session_report(id).unwrap();
        assert_eq!(recovered.spans.len(), 1);
        assert_eq!(recovered.focused_seconds, 30);
        assert_eq!(recovered.ended_reason.as_deref(), Some("abandoned"));
        manager.stop(seconds(45));
        let finished = manager.session_report(id).unwrap();
        assert_eq!(finished.spans.len(), 1);
        assert_eq!(finished.spans[0].seconds, 45);
    }

    #[test]
    fn fractional_ticks_and_capture_recovery_agree_with_saved_time() {
        let mut manager = test_manager();
        manager.start(input("Timing", Strictness::Normal), seconds(0));
        for millis in [0, 1100, 2200, 3300, 4400, 5500, 6600, 7700, 8800, 9900, 11000] {
            record(&mut manager, sample("Code", "Plan", 0.0), Duration::from_millis(millis));
        }
        // Reads fail from 11s; at 30s that has lasted long enough to be lost time.
        manager.record_capture_gap(seconds(30));
        let snapshot = record(&mut manager, sample("Code", "Plan", 0.0), seconds(35));
        let current = snapshot.current.unwrap();
        assert_eq!(current.metrics.focused_seconds, 11);
        manager.stop(seconds(35));
        let report = manager.session_report(current.id).unwrap();
        assert_eq!(report.focused_seconds, 11);
        assert_eq!(report.seconds_in(AWAY), 24);
    }

    #[test]
    fn a_failed_read_during_alt_tab_stays_with_the_window_before() {
        let mut manager = test_manager();
        manager.start(input("Switch", Strictness::Normal), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        for t in 0..=10 {
            record(&mut manager, sample("Code", "Plan", 0.0), seconds(t));
        }
        // A minimised window in front for a moment while switching.
        manager.record_capture_gap(seconds(11));
        manager.record_capture_gap(seconds(12));
        record(&mut manager, sample("Notes", "Todo", 0.0), seconds(13));
        manager.stop(seconds(20));

        let report = manager.session_report(id).unwrap();
        let bounds: Vec<_> = report.spans.iter()
            .map(|span| (span.started_offset_seconds, span.seconds, span.activity_key.as_str()))
            .collect();
        assert_eq!(bounds, vec![(0, 13, "code"), (13, 7, "notes")]);
        assert_eq!(report.seconds_in(AWAY), 0);
    }

    #[test]
    fn changing_tabs_does_not_rewrite_a_previous_title_guess() {
        let mut manager = test_manager();
        manager.start(input("Tabs", Strictness::Normal), seconds(0));
        let unread = sample("chrome", "Issue - GitHub", 0.0);
        record(&mut manager, unread.clone(), seconds(0));
        record(&mut manager, unread, seconds(1));
        let id = manager.snapshot(seconds(1)).current.unwrap().id;
        record(&mut manager, site("example.com", 0.0), seconds(10));
        manager.stop(seconds(20));
        let report = manager.session_report(id).unwrap();
        assert!(report.spans.iter().any(|span| span.activity_key == "github.com" && span.seconds == 9));
    }

    #[test]
    fn starting_session_pins_status_window_again() {
        let mut manager = test_manager();
        manager
            .set_status_window_on_top(false, seconds(0));
        manager
            .start(
                input("Write tests", Strictness::Normal),
                seconds(1),
            );

        assert!(manager.snapshot(seconds(1)).settings.status_window_on_top);
    }

    #[test]
    fn side_window_enabled_setting_is_independent_from_pinning() {
        let mut manager = test_manager();
        manager
            .set_status_window_enabled(false, seconds(0));
        manager
            .set_status_window_on_top(false, seconds(0));
        manager
            .start(
                input("Write tests", Strictness::Normal),
                seconds(1),
            );
        let settings = manager.snapshot(seconds(1)).settings;

        assert!(!settings.status_window_enabled);
        assert!(settings.status_window_on_top);
    }

    #[test]
    fn session_start_uses_the_exceptions_for_that_session_only() {
        let mut manager = test_manager();
        manager.start(
            StartSessionInput {
                goal: "Research".to_string(),
                duration_minutes: 25,
                strictness: Strictness::Strict,
                exceptions: Some(vec![AppRule::website("youtube.com")]),
                pomodoro: None,
                source: None,
            },
            seconds(0),
        );
        let focus = record(&mut manager, site("youtube.com", 0.0), seconds(10)).current.unwrap().focus.unwrap();
        assert_eq!(focus.state, FocusState::Focused);
        assert!(!focus.distracting);
        // The rule itself is untouched.
        assert!(manager.rules().iter().any(|rule| rule.value == "youtube.com"));
        manager.stop(seconds(20));

        manager.start(input("Next", Strictness::Strict), seconds(100));
        let focus = record(&mut manager, site("youtube.com", 0.0), seconds(110)).current.unwrap().focus.unwrap();
        assert!(focus.distracting);
    }

    #[test]
    fn snooze_prevents_nudges_until_expiry() {
        let mut manager = test_manager();
        manager.start(
            input("Focus", Strictness::Strict),
            seconds(0),
        );
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        manager.snooze(seconds(1), 300);

        let snoozed = record(&mut manager, site("youtube.com", 0.0), seconds(40));
        assert_eq!(status(&snoozed), Some(SessionStatus::Snoozed));
        let current = snoozed.current.unwrap();
        assert!(!current.focus.unwrap().should_nudge);
        assert_eq!(current.metrics.nudges, 0);

        // Still drifting when the mute runs out: the nudge it held back arrives.
        let resumed = record(&mut manager, site("youtube.com", 0.0), seconds(301));
        assert_eq!(status(&resumed), Some(SessionStatus::Active));
        assert!(resumed.current.unwrap().focus.unwrap().should_nudge);
    }

    #[test]
    fn muted_time_is_still_recorded() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Strict), seconds(0));
        record(&mut manager, site("docs.google.com", 0.0), seconds(0));
        manager.snooze(seconds(10), 300);
        record(&mut manager, site("youtube.com", 0.0), seconds(20));
        record(&mut manager, site("youtube.com", 0.0), seconds(60));
        manager.stop(seconds(90));
        let history = manager.history();
        let session = &history[0];
        let report = manager.session_report(session.id).unwrap();

        assert_eq!(session.duration_seconds, 90);
        assert_eq!(report.seconds_in(AWAY), 0);
        assert_eq!(session.focus_seconds + report.seconds_in(DISTRACTED), 90);
        assert!(report.seconds_in(DISTRACTED) >= 30);
        assert_eq!(session.nudges, 0);
    }

    #[test]
    fn away_does_not_accumulate_distracted_time() {
        let mut manager = webcam_manager();
        manager.start(
            input("Focus", Strictness::Strict),
            seconds(0),
        );
        // YouTube left open in front of an empty chair.
        manager.record_webcam(false, false, seconds(0));
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        manager.record_webcam(false, false, seconds(200));
        let snapshot = record(
            &mut manager,
            site("youtube.com", 200.0),
            seconds(200),
        );
        manager.stop(seconds(200));
        let report = manager.session_report(snapshot.current.unwrap().id).unwrap();

        assert_eq!(report.seconds_in(DISTRACTED), 0);
        assert_eq!(report.seconds_in(AWAY), 200);
    }

    #[test]
    fn a_thinking_pause_stays_with_the_window_in_front() {
        let mut manager = test_manager();
        manager.start(input("Think", Strictness::Strict), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        for t in 0..=60 {
            record(&mut manager, sample("Code", "plan.md", 0.0), seconds(t));
        }
        // Two and a half minutes reading without touching anything, then typing again.
        for t in 61..=210 {
            record(&mut manager, sample("Code", "plan.md", (t - 60) as f64), seconds(t));
        }
        record(&mut manager, sample("Code", "plan.md", 0.0), seconds(211));
        manager.stop(seconds(220));

        let report = manager.session_report(id).unwrap();
        assert_eq!(report.seconds_in(AWAY), 0);
        assert!(report.spans.iter().all(|span| span.state != "idle"));
    }

    fn webcam_manager() -> SessionManager {
        let mut manager = test_manager();
        manager.update_settings(SettingsUpdate {
            default_strictness: None,
            voice_profile: None,
            webcam_gpu: None,
            webcam_enabled: Some(true),
            webcam_camera: None,
        }).unwrap();
        manager
    }

    fn bounds(manager: &SessionManager, id: u64) -> Vec<(u64, u64, String, String)> {
        manager.session_report(id).unwrap().spans.into_iter()
            .map(|span| (span.started_offset_seconds, span.seconds, span.activity_key, span.state))
            .collect()
    }

    fn span(start: u64, seconds: u64, key: &str, state: &str) -> (u64, u64, String, String) {
        (start, seconds, key.to_string(), state.to_string())
    }

    #[test]
    fn a_phone_interrupts_the_window_from_its_first_frame() {
        let mut manager = webcam_manager();
        manager.start(input("Phone", Strictness::Normal), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        for t in 0..=30 {
            manager.record_webcam((10..20).contains(&t), true, seconds(t));
            record(&mut manager, sample("Code", "plan.md", 0.0), seconds(t));
        }
        manager.stop(seconds(30));

        // Last seen at 19s; gone for two seconds at 21s.
        assert_eq!(bounds(&manager, id), vec![
            span(0, 10, "code", "focused"),
            span(10, 11, "phone", "phone"),
            span(21, 9, "code", "focused"),
        ]);
        let report = manager.session_report(id).unwrap();
        assert_eq!(report.phone_seconds, 11);
        assert_eq!(report.seconds_in(DISTRACTED), 11);
        // Normal: nudged eight seconds in.
        assert_eq!(report.nudge_count, 1);
        assert!(report.events.iter().any(|event| event.kind == "nudge"
            && event.detail.as_deref() == Some("phone")));
        assert!(report.apps.iter().any(|app| app.group == "Distractions" && app.key == "phone"));
    }

    #[test]
    fn the_phone_shows_live_and_is_distracted_after_the_strictness_grace() {
        let mut manager = webcam_manager();
        manager.start(input("Phone", Strictness::Strict), seconds(0));
        record(&mut manager, sample("Code", "plan.md", 0.0), seconds(0));
        manager.record_webcam(true, true, seconds(1));
        let camera = manager.snapshot(seconds(1)).current.unwrap().camera;
        assert!(camera.live && camera.phone && !camera.phone_distracted);
        for t in 2..=6 {
            manager.record_webcam(true, true, seconds(t));
        }
        let current = manager.snapshot(seconds(6)).current.unwrap();
        assert!(current.camera.phone_distracted);
        assert_eq!(current.metrics.nudges, 1);
        manager.stop(seconds(6));
        assert_eq!(manager.session_report(current.id).unwrap().phone_seconds, 5);
    }

    #[test]
    fn a_phone_with_nobody_in_view_is_neither_a_phone_nor_a_person() {
        let mut manager = webcam_manager();
        manager.start(input("Phone", Strictness::Strict), seconds(0));
        record(&mut manager, sample("Code", "plan.md", 0.0), seconds(0));
        for t in 1..=6 {
            manager.record_webcam(true, false, seconds(t));
        }
        let current = manager.snapshot(seconds(6)).current.unwrap();
        assert!(!current.camera.phone && !current.camera.phone_distracted);
        assert_eq!(current.metrics.nudges, 0);
        manager.stop(seconds(6));
        assert_eq!(manager.session_report(current.id).unwrap().phone_seconds, 0);
    }

    #[test]
    fn a_muted_session_records_the_phone_but_never_nudges() {
        let mut manager = webcam_manager();
        manager.start(input("Phone", Strictness::Strict), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        record(&mut manager, sample("Code", "plan.md", 0.0), seconds(0));
        manager.snooze(seconds(0), 300);
        for t in 1..=60 {
            manager.record_webcam(true, true, seconds(t));
            record(&mut manager, sample("Code", "plan.md", 0.0), seconds(t));
        }
        manager.stop(seconds(61));
        assert_eq!(manager.history()[0].nudges, 0);
        assert_eq!(manager.session_report(id).unwrap().phone_seconds, 60);
    }

    #[test]
    fn each_new_distraction_speaks_with_its_card_then_nudges_share_the_cooldown() {
        let mut manager = webcam_manager();
        manager.start(input("Phone", Strictness::Strict), seconds(0));
        let nudges = |manager: &SessionManager, t| manager.snapshot(seconds(t)).current.unwrap().metrics.nudges;
        for t in 0..=210 {
            // Strict: YouTube's card and voice at 30s; the phone in view from 31s to 125s.
            manager.record_webcam((31..=125).contains(&t), true, seconds(t));
            record(&mut manager, site("youtube.com", 0.0), seconds(t));
            match t {
                30 => assert_eq!(nudges(&manager, t), 1),
                // The phone is a new distraction: its card speaks after the 5s grace, cooldown or not.
                35 => assert_eq!(nudges(&manager, t), 1),
                36 => assert_eq!(nudges(&manager, t), 2),
                // Its next nudge waits out the 90s cooldown...
                125 => assert_eq!(nudges(&manager, t), 2),
                126 => assert_eq!(nudges(&manager, t), 3),
                // ...and YouTube, the same place it was, waits out the phone's.
                210 => assert_eq!(nudges(&manager, t), 3),
                _ => {}
            }
        }
    }

    #[test]
    fn frames_are_ignored_while_the_webcam_is_off_or_the_session_paused() {
        let mut manager = test_manager();
        manager.start(input("Off", Strictness::Strict), seconds(0));
        manager.record_webcam(true, true, seconds(1));
        assert!(!manager.snapshot(seconds(1)).current.unwrap().camera.phone);
        assert!(!manager.wants_webcam());

        let mut manager = webcam_manager();
        manager.start(input("Paused", Strictness::Strict), seconds(0));
        assert!(manager.wants_webcam());
        manager.record_webcam(true, true, seconds(1));
        manager.pause(seconds(2));
        assert!(!manager.wants_webcam());
        manager.record_webcam(true, true, seconds(3));
        assert!(!manager.snapshot(seconds(3)).current.unwrap().camera.phone);
    }

    #[test]
    fn the_phone_ends_two_seconds_after_the_last_frame_that_saw_it() {
        let mut manager = webcam_manager();
        manager.start(input("Lost", Strictness::Normal), seconds(0));
        for t in 0..=2 {
            manager.record_webcam(true, true, seconds(t));
        }
        // The camera stops sending.
        manager.tick(seconds(3));
        assert!(manager.snapshot(seconds(3)).current.unwrap().camera.phone);
        manager.tick(seconds(4));
        assert!(!manager.snapshot(seconds(4)).current.unwrap().camera.phone);
    }

    #[test]
    fn someone_in_view_is_present_without_input_and_leaving_is_away_sooner() {
        let mut manager = webcam_manager();
        manager.start(input("Read", Strictness::Normal), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        // Reading for five minutes without touching anything, in view the whole time.
        for t in 0..=300 {
            manager.record_webcam(false, true, seconds(t));
            record(&mut manager, sample("Code", "plan.md", t as f64), seconds(t));
        }
        // Typing until 320s, in view until 340s, then gone; Away a minute later, from 340s.
        for t in 301..=500 {
            manager.record_webcam(false, t <= 340, seconds(t));
            let idle = if t <= 320 { 0.0 } else { (t - 320) as f64 };
            record(&mut manager, sample("Code", "plan.md", idle), seconds(t));
        }
        manager.stop(seconds(500));
        assert_eq!(bounds(&manager, id), vec![
            span(0, 340, "code", "focused"),
            span(340, 160, "code", "idle"),
        ]);
    }

    /// Without a camera there is no Away: a long read, a video or a think stays with the window.
    #[test]
    fn no_input_without_a_camera_stays_with_the_window_in_front() {
        let mut manager = test_manager();
        manager.start(input("Read", Strictness::Normal), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        for t in 0..=60 {
            record(&mut manager, sample("Code", "plan.md", 0.0), seconds(t));
        }
        // Last input at 60s, nothing for twenty minutes.
        for t in 61..=1200 {
            record(&mut manager, sample("Code", "plan.md", (t - 60) as f64), seconds(t));
        }
        manager.stop(seconds(1200));

        let report = manager.session_report(id).unwrap();
        let bounds: Vec<_> = report.spans.iter()
            .map(|span| (span.started_offset_seconds, span.seconds, span.state.as_str()))
            .collect();
        assert_eq!(bounds, vec![(0, 1200, "focused")]);
        assert_eq!(report.seconds_in(AWAY), 0);
    }

    #[test]
    fn supervisor_foreground_freezes_after_accounting_previous_window() {
        let mut manager = test_manager();
        manager.start(
            input("Focus", Strictness::Strict),
            seconds(0),
        );
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        record(&mut manager, site("youtube.com", 0.0), seconds(10));
        let supervisor = identity();
        manager.record_sample(
            sample_with_pid("Supervisor", "Supervisor", 7, 0.0),
            seconds(20),
            &supervisor,
        );
        let snapshot = record(&mut manager, sample_with_pid("Supervisor", "Supervisor", 7, 0.0), seconds(60));
        let current = snapshot.current.unwrap();
        manager.stop(seconds(60));
        let report = manager.session_report(current.id).unwrap();

        // YouTube keeps its 20s; the 40s in Supervisor is work, never judged.
        assert_eq!(report.seconds_in(DISTRACTED), 20);
        assert_eq!(current.metrics.focused_seconds, 40);
        assert_eq!(current.metrics.nudges, 0);
    }

    #[test]
    fn supervisor_time_is_a_work_row() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        record(&mut manager, sample_with_pid("Supervisor", "Supervisor", 7, 0.0), seconds(1));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(30));
        record(&mut manager, sample_with_pid("Supervisor", "Supervisor", 7, 0.0), seconds(40));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(45));
        manager.stop(seconds(60));
        let report = manager.session_report(id).expect("report");

        let supervisor: Vec<_> = report.apps.iter().filter(|app| app.key == "supervisor").collect();
        assert_eq!(supervisor.len(), 1);
        assert_eq!(supervisor[0].group, "Work");
        assert_eq!(supervisor[0].seconds, 35);
        assert!(report.spans.iter().filter(|span| span.activity_key == "supervisor")
            .all(|span| span.state == "focused"));
        assert_eq!(report.focused_seconds, 60);
    }

    #[test]
    fn leaving_supervisor_in_front_goes_away_from_when_the_camera_lost_them() {
        let mut manager = webcam_manager();
        manager.start(input("Left it open", Strictness::Normal), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        manager.record_webcam(false, true, seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(0));
        // Opens History at 30s, reads it until 60s, then walks away.
        for t in 30..=60 {
            manager.record_webcam(false, true, seconds(t));
            record(&mut manager, sample_with_pid("Supervisor", "Supervisor", 7, 0.0), seconds(t));
        }
        for t in 61..=400 {
            manager.record_webcam(false, false, seconds(t));
            record(&mut manager, sample_with_pid("Supervisor", "Supervisor", 7, (t - 60) as f64), seconds(t));
        }
        manager.stop(seconds(400));

        let report = manager.session_report(id).unwrap();
        let supervisor: Vec<_> = report.spans.iter()
            .filter(|span| span.activity_key == "supervisor")
            .map(|span| (span.started_offset_seconds, span.seconds, span.state.as_str()))
            .collect();
        assert_eq!(supervisor, vec![(30, 30, "focused"), (60, 340, "idle")]);
        assert_eq!(report.seconds_in(AWAY), 340);
    }

    #[test]
    fn resuming_reads_as_what_was_last_in_front() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        record(&mut manager, sample_with_pid("Supervisor", "Supervisor", 7, 0.0), seconds(1));
        manager.pause(seconds(5));
        // Supervisor was in front: the timer goes from Paused to On task, not to a blank state
        // until the next sample.
        let current = manager.resume(seconds(9)).current.unwrap();
        assert!(current.supervisor_in_front);
    }

    #[test]
    fn paused_time_is_cut_out_of_the_session() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(0));
        manager.pause(seconds(30));
        manager.resume(seconds(90));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(91));
        manager.stop(seconds(120));
        let report = manager.session_report(id).expect("report");

        let spans: Vec<_> = report.spans.iter()
            .map(|span| (span.started_offset_seconds, span.seconds, span.state.as_str())).collect();
        assert_eq!(spans, vec![(0, 30, "focused"), (30, 30, "focused")]);
        assert_eq!(report.duration_seconds, 60);
        assert_eq!(report.focused_seconds, 60);
    }

    #[test]
    fn sleep_is_recorded_as_lost_time_not_the_last_app() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        record(&mut manager, site("youtube.com", 0.0), seconds(10));
        manager.record_lost_time(seconds(10), seconds(610));
        record(&mut manager, site("youtube.com", 0.0), seconds(610));
        manager.stop(seconds(620));
        let report = manager.session_report(id).expect("report");

        let lost: u64 = report.spans.iter().filter(|span| span.label == "Device asleep / unknown")
            .map(|span| span.seconds).sum();
        assert_eq!(lost, 600);
        assert_eq!(report.seconds_in(DISTRACTED), 20);
    }

    #[test]
    fn a_sleep_past_the_end_counts_only_up_to_the_end() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(1200));
        manager.record_lost_time(seconds(1200), seconds(7200));
        let id = manager.snapshot(seconds(7200)).current.expect("still current").id;
        manager.stop(seconds(7200));

        let report = manager.session_report(id).unwrap();
        assert_eq!(report.spans.iter().map(|span| span.seconds).sum::<u64>(), 1500);
    }

    /// The core promise of the report: from Start to Stop, every unpaused second belongs to exactly one
    /// recorded segment. Random event sequences must never leave a hole or an overlap.
    #[test]
    fn every_second_of_a_session_is_recorded() {
        let mut seeds_with_phone = 0;
        let mut seeds_past_a_round = 0;
        for seed in 1..=300u64 {
            let mut state = seed;
            let mut next = move |n: u64| {
                state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                (state >> 33) % n
            };
            let mut manager = webcam_manager();
            let mut start = input_minutes("Fuzz", Strictness::Strict, 180);
            // Every other seed runs Pomodoro rounds: round ends, breaks and early returns.
            if seed % 2 == 0 {
                start.pomodoro = Some(PomodoroInput { work_minutes: 5, break_minutes: 1, rounds: 12 });
            }
            manager.start(start, seconds(0));
            let id = manager.snapshot(seconds(0)).current.unwrap().id;
            let mut now = 0u64;
            for _ in 0..160 {
                now += 1 + next(4);
                let t = seconds(now);
                match next(19) {
                    0..=3 => {
                        let app = ["Code", "Slack", "Notes"][next(3) as usize];
                        record(&mut manager, sample(app, "window", 0.0), t);
                    }
                    4 | 5 => {
                        let address = ["youtube.com", "github.com"][next(2) as usize];
                        record(&mut manager, site(address, 0.0), t);
                    }
                    6 => {
                        record(&mut manager, sample("Code", "window", 500.0), t);
                    }
                    7 => {
                        record(&mut manager, sample_with_pid("Supervisor", "Supervisor", 7, 0.0), t);
                    }
                    8 => {
                        record(&mut manager, shell_sample(), t);
                    }
                    9 => {
                        if next(2) == 0 {
                            manager.pause(t);
                        } else {
                            manager.resume(t);
                        }
                    }
                    10 => {
                        manager.snooze(t, 300);
                    }
                    11 => {
                        match next(2) {
                            0 => match manager.current.as_ref().and_then(Session::current_rule) {
                                Some((_, rule)) => manager.flag_current(rule, t).unwrap(),
                                None => manager.snapshot(t),
                            },
                            _ => manager.allow_current_for_session(None, t),
                        };
                    }
                    12 => {
                        manager.record_capture_gap(t);
                    }
                    13 => {
                        let rules = manager.rules();
                        manager.update_rules(rules, t).unwrap();
                    }
                    // Webcam readings arrive between ticks, a few a second.
                    14 | 15 => {
                        for quarter in 0..1 + next(8) {
                            manager.record_webcam(true, true, t + Duration::from_millis(250 * quarter));
                        }
                    }
                    16 => {
                        manager.record_webcam(false, true, t + Duration::from_millis(500));
                    }
                    17 => {
                        manager.record_webcam(false, false, t + Duration::from_millis(750));
                    }
                    _ => {
                        now += 20 + next(100);
                        manager.record_lost_time(t, seconds(now));
                    }
                }
                manager.tick(seconds(now));
                // A break starts where its round's work ran out, even after a sleep across it.
                // Not to the second: a webcam frame, a rule edit or a click handled between two
                // ticks is credited before the next tick sees the round end, so the break can
                // begin that late (here up to a step, four seconds; in the app about one).
                if let Some(current) = manager.snapshot(seconds(now)).current {
                    if let Some(plan) = current.pomodoro.filter(|plan| plan.phase != "work") {
                        let end = plan.work_seconds * u64::from(plan.round);
                        let off = current.elapsed_seconds.abs_diff(end);
                        assert!(off <= 4, "seed {seed}: a break began {off} s off its round's end");
                    }
                }
            }
            let rules = manager.rules();
            manager.update_rules(rules, seconds(now)).unwrap();
            now += 1;
            // Pauses are cut out: the timeline is the timer's time, not the wall clock's.
            let current = manager.snapshot(seconds(now)).current.unwrap();
            let ran = current.elapsed_seconds;
            seeds_past_a_round += u64::from(current.pomodoro.is_some_and(|plan| plan.round > 1));
            manager.stop(seconds(now));

            let report = manager.session_report(id).expect("report");
            let spans = report.spans;
            let mut cursor = 0;
            for span in &spans {
                assert_eq!(span.started_offset_seconds, cursor, "seed {seed}: hole or overlap at {cursor}s");
                cursor += span.seconds;
            }
            assert_eq!(cursor, ran, "seed {seed}: timeline ends at {cursor}s, session ran {ran}s");
            assert_eq!(manager.storage.as_ref().unwrap().repaired_seconds(), 0, "seed {seed}: holes were repaired");
            let phone: u64 = spans.iter().filter(|span| span.state == "phone").map(|span| span.seconds).sum();
            assert_eq!(report.phone_seconds, phone, "seed {seed}");
            seeds_with_phone += u64::from(phone > 0);
        }
        assert!(seeds_with_phone > 100, "only {seeds_with_phone} seeds recorded a phone");
        assert!(seeds_past_a_round > 50, "only {seeds_past_a_round} seeds finished a Pomodoro round");
    }

    #[test]
    fn timer_advances_while_supervisor_foreground_without_accounting_it() {
        let mut manager = test_manager();
        manager.start(
            input("Focus", Strictness::Strict),
            seconds(0),
        );
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        record(&mut manager, site("youtube.com", 0.0), seconds(10));
        let supervisor = identity();
        manager.record_sample(
            sample_with_pid("Supervisor", "Supervisor", 7, 0.0),
            seconds(20),
            &supervisor,
        );

        let current = ticked(&mut manager, seconds(60)).current.unwrap();

        assert_eq!(current.elapsed_seconds, 60);
        assert_eq!(current.remaining_seconds, 24 * 60);
        assert_eq!(current.metrics.focused_seconds, 0, "Supervisor's 40 s wait for the next sample");
    }

    #[test]
    fn timer_holds_while_paused_but_not_snoozed() {
        let mut manager = test_manager();
        manager.start(
            input("Focus", Strictness::Strict),
            seconds(0),
        );
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        manager.pause(seconds(10));

        assert_eq!(
            ticked(&mut manager, seconds(70)).current.unwrap().elapsed_seconds,
            10
        );

        manager.resume(seconds(70));
        assert_eq!(
            ticked(&mut manager, seconds(80)).current.unwrap().elapsed_seconds,
            20
        );

        manager.snooze(seconds(80), 300);
        assert_eq!(
            ticked(&mut manager, seconds(200)).current.unwrap().elapsed_seconds,
            140
        );
    }

    #[test]
    fn clock_expiry_finishes_session_even_on_supervisor_window() {
        let mut manager = test_manager();
        manager.start(
            input_minutes("Focus", Strictness::Strict, 5),
            seconds(0),
        );
        record(&mut manager, site("docs.google.com", 0.0), seconds(0));
        let supervisor = identity();
        manager.record_sample(
            sample_with_pid("Supervisor", "Supervisor", 7, 0.0),
            seconds(1),
            &supervisor,
        );

        let snapshot = ticked(&mut manager, seconds(300));

        assert_eq!(status(&snapshot), None);
        assert_eq!(manager.history().len(), 1);
        assert_eq!(manager.history()[0].duration_seconds, 300);
    }

    #[test]
    fn muting_while_paused_keeps_the_break() {
        let mut manager = test_manager();
        manager.start(
            input("Focus", Strictness::Strict),
            seconds(0),
        );
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        record(&mut manager, site("youtube.com", 0.0), seconds(6));
        manager.pause(seconds(10));
        assert_eq!(status(&manager.snooze(seconds(70), 300)), Some(SessionStatus::Paused));
        manager.stop(seconds(80));

        let report = manager.session_report(manager.history()[0].id).unwrap();
        assert_eq!(report.seconds_in(DISTRACTED), 10);
        assert_eq!(manager.history()[0].duration_seconds, 10);
    }

    #[test]
    fn app_switch_does_not_nudge_immediately_inside_session() {
        let mut manager = test_manager();
        manager.start(
            input("Focus", Strictness::Normal),
            seconds(0),
        );
        assert!(
            !record(&mut manager, site("youtube.com", 0.0), seconds(0))
                .current
                .unwrap()
                .focus
                .unwrap()
                .should_nudge
        );
        assert!(
            !record(&mut manager, site("youtube.com", 0.0), seconds(59))
                .current
                .unwrap()
                .focus
                .unwrap()
                .should_nudge
        );
        assert!(
            record(&mut manager, site("youtube.com", 0.0), seconds(60))
                .current
                .unwrap()
                .focus
                .unwrap()
                .should_nudge
        );
    }

    #[test]
    fn shell_surfaces_keep_the_previous_window() {
        let mut manager = test_manager();
        manager
            .start(input("Focus", Strictness::Normal), seconds(0));
        let before = record(&mut manager, sample("Code", "main.rs", 0.0), seconds(1))
            .current
            .unwrap()
            .focus
            .unwrap();
        let during = record(&mut manager, shell_sample(), seconds(5))
            .current
            .unwrap()
            .focus
            .unwrap();

        assert_eq!(during.sample.app_name, "Code");
        assert_eq!(during.sample.window_title.as_deref(), Some("main.rs"));
        assert_eq!(during.state, before.state);
        assert_eq!(during.distracting, before.distracting);
    }

    #[test]
    fn alt_tab_does_not_delay_or_hide_a_nudge() {
        let mut manager = test_manager();
        manager
            .start(input("Focus", Strictness::Normal), seconds(0));
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        for at in [30, 40, 50] {
            let focus = record(&mut manager, shell_sample(), seconds(at))
                .current
                .unwrap()
                .focus
                .unwrap();
            assert_eq!(focus.activity.key, "youtube.com");
            assert!(focus.distracting);
        }
        let nudge = record(&mut manager, shell_sample(), seconds(60))
            .current
            .unwrap()
            .focus
            .unwrap();

        assert!(nudge.should_nudge);
    }

    #[test]
    fn shell_surface_before_any_window_is_skipped() {
        let mut manager = test_manager();
        manager
            .start(input("Focus", Strictness::Normal), seconds(0));
        let snapshot = record(&mut manager, shell_sample(), seconds(1));

        assert!(snapshot.current.unwrap().focus.is_none());
    }

    #[test]
    fn allowing_once_from_the_card_allows_the_whole_chip() {
        let mut manager = test_manager();
        let rules = vec![AppRule::website("netflix.com"), AppRule::app("Netflix"), AppRule::app("Steam")];
        manager.update_rules(rules, seconds(0)).unwrap();
        manager.storage().unwrap().set_rule_names(HashMap::from([
            ("website:netflix.com".to_string(), "Netflix".to_string()),
            ("app:netflix".to_string(), "Netflix".to_string()),
        ])).unwrap();
        manager.start(input("Focus", Strictness::Strict), seconds(1));
        record(&mut manager, site("netflix.com/browse", 0.0), seconds(1));
        let allowed = manager.allow_current_for_session(None, seconds(2)).current.unwrap().exceptions;
        assert_eq!(allowed.len(), 2, "{allowed:?}");
        assert!(allowed.iter().any(|rule| rule.target == RuleTarget::App && rule.value == "Netflix"));

        // A rule sent by the card for something no longer in front pairs the same way.
        manager.set_session_exception(AppRule::website("netflix.com"), false, seconds(3));
        manager.set_session_exception(AppRule::app("Netflix"), false, seconds(3));
        let allowed = manager.allow_current_for_session(Some(AppRule::app("netflix")), seconds(4)).current.unwrap().exceptions;
        assert_eq!(allowed.len(), 2, "{allowed:?}");
        // A chip of its own allows only itself.
        let allowed = manager.allow_current_for_session(Some(AppRule::app("Steam")), seconds(5)).current.unwrap().exceptions;
        assert_eq!(allowed.len(), 3, "{allowed:?}");
    }

    #[test]
    fn allowing_for_the_session_beats_starter_rules_and_keeps_them() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Strict), seconds(0));
        record(&mut manager, site("youtube.com/watch", 0.0), seconds(0));
        let allowed = manager.allow_current_for_session(None, seconds(1));
        assert_eq!(allowed.current.as_ref().unwrap().focus.as_ref().unwrap().state, FocusState::Focused);
        assert_eq!(allowed.current.unwrap().exceptions, vec![AppRule::website("youtube.com")]);

        let snapshot = record(&mut manager, site("youtube.com/watch", 0.0), seconds(40));
        assert_eq!(snapshot.current.unwrap().focus.unwrap().state, FocusState::Focused);
        assert!(manager.rules().iter().any(|rule| rule.value == "youtube.com"));
        manager.stop(seconds(50));

        // The next session starts from the rules again.
        manager.start(input("Again", Strictness::Strict), seconds(100));
        let focus = record(&mut manager, site("youtube.com/watch", 0.0), seconds(101)).current.unwrap().focus.unwrap();
        assert!(focus.distracting);
    }

    #[test]
    fn rules_saved_mid_session_apply_from_the_next_sample() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Strict), seconds(0));
        record(&mut manager, sample("Slack", "General", 0.0), seconds(0));
        assert!(!record(&mut manager, sample("Slack", "General", 0.0), seconds(5)).current.unwrap().focus.unwrap().distracting);

        let mut rules = manager.rules();
        rules.push(AppRule::app("slack"));
        manager.update_rules(rules, seconds(6)).unwrap();
        let focus = record(&mut manager, sample("Slack", "General", 0.0), seconds(7)).current.unwrap().focus.unwrap();
        assert!(focus.distracting);
        let id = manager.snapshot(seconds(7)).current.unwrap().id;
        manager.stop(seconds(10));
        let report = manager.session_report(id).unwrap();
        // The seconds before the save stay work.
        assert_eq!(report.focused_seconds, 6);
        assert_eq!(report.seconds_in(DISTRACTED), 4);
    }

    #[test]
    fn mark_current_distracting_refreshes_cached_focus_immediately() {
        let mut manager = test_manager();
        manager.start(
            input("Focus", Strictness::Strict),
            seconds(0),
        );
        record(&mut manager, sample("Notes", "Plan", 0.0), seconds(0));
        record(&mut manager, sample("Notes", "Plan", 0.0), seconds(10));

        let current = manager.flag_current(AppRule::app("notes"), seconds(11)).unwrap().current.unwrap();
        let (id, focus) = (current.id, current.focus.unwrap());

        // Marked, but only just arrived as a distraction: the grace runs from here.
        assert_eq!(focus.state, FocusState::Suspicious);
        assert!(focus.distracting);
        assert!(!focus.interrupt);
        assert_eq!(focus.matched_rule.unwrap().value, "notes");

        // The second click of a double click adds nothing.
        manager.flag_current(AppRule::app("notes"), seconds(11)).unwrap();
        assert_eq!(manager.session_report(id).unwrap().events.iter().filter(|event| event.kind == "marked_distracting").count(), 1);
        assert_eq!(manager.rules().iter().filter(|rule| rule.value == "notes").count(), 1);

        // Strict: distracted after 5 s, the first reminder after 30 s, counted from the mark.
        let soon = record(&mut manager, sample("Notes", "Plan", 0.0), seconds(12));
        let soon = soon.current.unwrap().focus.unwrap();
        assert_eq!(soon.state, FocusState::Suspicious);
        assert!(!soon.should_nudge);
        let later = record(&mut manager, sample("Notes", "Plan", 0.0), seconds(20));
        let later = later.current.unwrap().focus.unwrap();
        assert_eq!(later.state, FocusState::Distracted);
        assert!(!later.should_nudge && !later.interrupt);
        assert!(!record(&mut manager, sample("Notes", "Plan", 0.0), seconds(41)).current.unwrap().focus.unwrap().should_nudge);
        let reminded = record(&mut manager, sample("Notes", "Plan", 0.0), seconds(42));
        assert!(reminded.current.unwrap().focus.unwrap().should_nudge);
    }

    #[test]
    fn the_distraction_added_is_the_one_the_button_named() {
        let mut manager = test_manager();
        manager.update_rules(Vec::new(), seconds(0)).unwrap();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        // The button said Hacker News; by the click a New Tab, which no rule can name, is in front.
        record(&mut manager, site("news.ycombinator.com", 0.0), seconds(1));
        record(&mut manager, ActivitySample { browser: None, ..sample("chrome", "New Tab", 0.0) }, seconds(2));
        manager.flag_current(AppRule::website("ycombinator.com"), seconds(2)).unwrap();
        assert_eq!(manager.rules(), [AppRule::website("ycombinator.com")]);

        // Or another site is, which is left alone.
        record(&mut manager, sample("Slack", "General", 0.0), seconds(3));
        record(&mut manager, site("github.com", 0.0), seconds(4));
        manager.flag_current(AppRule::app("slack"), seconds(4)).unwrap();
        let rules = [AppRule::app("slack"), AppRule::website("ycombinator.com")];
        assert_eq!(manager.rules(), rules);
        assert!(!record(&mut manager, site("github.com", 0.0), seconds(5)).current.unwrap().focus.unwrap().distracting);
        assert!(record(&mut manager, sample("Slack", "General", 0.0), seconds(6)).current.unwrap().focus.unwrap().distracting);

        // It was allowed for this session: it counts again.
        manager.set_session_exception(AppRule::app("slack"), true, seconds(7));
        record(&mut manager, site("github.com", 0.0), seconds(8));
        let current = manager.flag_current(AppRule::app("slack"), seconds(8)).unwrap().current.unwrap();
        assert_eq!(current.exceptions, []);

        // Or the session has just ended.
        manager.stop(seconds(9));
        manager.flag_current(AppRule::app("steam"), seconds(9)).unwrap();
        assert!(manager.rules().contains(&AppRule::app("steam")));
    }

    #[test]
    fn a_rule_saved_mid_session_gives_the_window_in_front_its_grace() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Strict), seconds(0));
        record(&mut manager, sample("Slack", "General", 0.0), seconds(0));
        record(&mut manager, sample("Slack", "General", 0.0), seconds(100));

        let mut rules = manager.rules();
        rules.push(AppRule::app("slack"));
        manager.update_rules(rules, seconds(101)).unwrap();
        let focus = record(&mut manager, sample("Slack", "General", 0.0), seconds(102)).current.unwrap().focus.unwrap();
        assert_eq!(focus.state, FocusState::Suspicious);
        assert!(!focus.should_nudge);
        assert!(!record(&mut manager, sample("Slack", "General", 0.0), seconds(131)).current.unwrap().focus.unwrap().should_nudge);
        assert!(record(&mut manager, sample("Slack", "General", 0.0), seconds(132)).current.unwrap().focus.unwrap().should_nudge);
    }

    #[test]
    fn mark_current_uses_latest_external_window_after_supervisor_focus() {
        let mut manager = test_manager();
        manager.start(
            input("Focus", Strictness::Strict),
            seconds(0),
        );
        record(
            &mut manager,
            site("youtube.com/watch", 0.0),
            seconds(0),
        );
        let supervisor = identity();
        manager.record_sample(
            sample_with_pid("Supervisor", "Supervisor", 7, 0.0),
            seconds(1),
            &supervisor,
        );
        manager.allow_current_for_session(None, seconds(2));
        let snapshot = record(
            &mut manager,
            site("youtube.com/watch", 0.0),
            seconds(3),
        );

        assert_eq!(
            snapshot.current.unwrap().focus.unwrap().state,
            FocusState::Focused
        );
    }

    #[test]
    fn focus_records_decision_metadata() {
        let mut manager = test_manager();
        manager.start(
            input("Focus", Strictness::Strict),
            seconds(0),
        );
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        let snapshot = record(&mut manager, site("youtube.com", 0.0), seconds(10));
        let current = snapshot.current.unwrap();
        let focus = current.focus.unwrap();

        assert_eq!(focus.activity.label, "YouTube");
        assert_eq!(focus.state, FocusState::Distracted);
        assert_eq!(focus.matched_rule.unwrap().value, "youtube.com");
        assert!(!focus.should_nudge && focus.next_nudge_in_seconds.is_some());
    }

    #[test]
    fn history_cache_refreshes_after_close_and_delete() {
        let mut manager = test_manager();
        manager.start(input("Cache test", Strictness::Normal), seconds(0));
        record(&mut manager, sample("Code", "main.rs", 0.0), seconds(10));
        manager.stop(seconds(11));

        let history = manager.history();
        assert_eq!(history.len(), 1);

        manager.delete_session(history[0].id).expect("delete session");
        assert!(manager.history().is_empty());
        assert_eq!(manager.snapshot(seconds(11)).storage_notice, None);
    }

    #[test]
    fn app_switch_keeps_elapsed_time_on_previous_app() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Strict), seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(10));
        let metrics = record(&mut manager, site("youtube.com", 0.0), seconds(25))
            .current
            .unwrap()
            .metrics;
        assert_eq!(metrics.focused_seconds, 25);
    }

    #[test]
    fn capture_gap_does_not_extend_the_last_app() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Strict), seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(10));
        manager.record_capture_gap(seconds(40));
        let id = manager.snapshot(seconds(40)).current.unwrap().id;
        manager.stop(seconds(40));
        let report = manager.session_report(id).expect("report");
        let code_seconds: u64 = report
            .spans
            .iter()
            .filter(|span| span.label == "Code")
            .map(|span| span.seconds)
            .sum();
        let gap_seconds: u64 = report
            .spans
            .iter()
            .filter(|span| span.label == "Device asleep / unknown")
            .map(|span| span.seconds)
            .sum();
        assert_eq!(code_seconds, 10);
        assert_eq!(gap_seconds, 30);
        assert_eq!(report.seconds_in(AWAY), 30);
    }

    #[test]
    fn a_hundred_and_first_distraction_is_refused_not_dropped() {
        let mut manager = test_manager();
        let full: Vec<AppRule> = (0..100).map(|i| AppRule::app(&format!("game{i}"))).collect();
        let refused = Err("That's the most distractions Supervisor can keep.".to_string());
        manager.update_rules(full.clone(), seconds(0)).expect("a hundred fit");
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        record(&mut manager, sample("Notes", "Plan", 0.0), seconds(1));
        assert_eq!(manager.flag_current(AppRule::app("notes"), seconds(2)).map(|_| ()), refused);
        let flagged = manager.rules();
        // The next Settings save sends the list back as it was shown.
        manager.update_rules(flagged.clone(), seconds(3)).expect("same list");
        assert_eq!(manager.rules(), flagged, "a save drops nothing");
        let over = [full.clone(), vec![AppRule::app("one more")]].concat();
        assert_eq!(manager.update_rules(over, seconds(4)).map(|_| ()), refused);
        assert_eq!(manager.rules(), full);
    }

    #[test]
    fn delete_all_history_keeps_the_active_session() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        record(&mut manager, sample("Code", "Plan", 0.0), seconds(10));
        let id = manager.snapshot(seconds(10)).current.unwrap().id;
        assert!(manager
            .delete_session(id)
            .unwrap_err()
            .contains("Stop the session"));
        manager.delete_all_history().unwrap();
        manager.stop(seconds(11));
        let report = manager.session_report(id).expect("active session survives");
        assert_eq!(report.ended_reason.as_deref(), Some("stopped"));
        manager.delete_all_history().unwrap();
        assert!(manager.session_report(id).is_err());
    }

    #[test]
    fn history_off_still_runs_sessions() {
        let notice = StorageNotice::Off { reason: "the disk is full".to_string() };
        let mut manager = SessionManager::without_storage(Some(notice.clone()));
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        record(&mut manager, sample("Code", "main.rs", 0.0), seconds(10));
        assert!(manager.snapshot(seconds(10)).current.is_some());

        let snapshot = manager.stop(seconds(11));
        assert_eq!(status(&snapshot), None);
        assert!(manager.history().is_empty());
        assert_eq!(snapshot.storage_notice, Some(notice.clone()));
        assert!(manager.storage().is_err());
        assert_eq!(manager.dismiss_storage_notice(seconds(12)).storage_notice, Some(notice));
    }

    #[test]
    fn reset_notice_is_dismissible() {
        let notice = StorageNotice::Reset {
            moved_to: "sessions.broken-1.db".to_string(),
            kept: true,
            sessions: crate::storage::SessionsKept::All,
        };
        let mut manager = SessionManager {
            startup_notice: Some(notice),
            ..test_manager()
        };
        assert!(manager.snapshot(seconds(0)).storage_notice.is_some());
        assert_eq!(manager.dismiss_storage_notice(seconds(0)).storage_notice, None);
    }

    #[test]
    fn failed_save_notice_is_plain_and_dismissible() {
        let mut manager = test_manager();
        let storage = manager.storage.as_ref().unwrap();
        storage.record_failure("save span", "database or disk is full".to_string());
        storage.record_failure("save span", "database is locked".to_string());
        let failed = |reason: &str| Some(StorageNotice::Failed { reason: reason.to_string() });
        assert_eq!(manager.snapshot(seconds(0)).storage_notice, failed("the disk is full"));
        assert_eq!(manager.dismiss_storage_notice(seconds(0)).storage_notice, None);
        manager.storage.as_ref().unwrap().record_failure("save span", "database is locked".to_string());
        assert_eq!(manager.snapshot(seconds(0)).storage_notice, failed("the file is locked by another program"));
    }

    #[test]
    fn stop_summary_includes_top_hints_and_nudges() {
        let mut manager = test_manager();
        manager.start(
            input("Focus", Strictness::Strict),
            seconds(0),
        );
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        record(&mut manager, site("youtube.com", 0.0), seconds(30));
        manager.stop(seconds(31));

        assert_eq!(manager.history()[0].top_hints, vec!["YouTube"]);
        assert_eq!(manager.history()[0].nudges, 1);
    }

    fn input(goal: &str, strictness: Strictness) -> StartSessionInput {
        input_minutes(goal, strictness, 25)
    }

    #[test]
    fn the_practice_reminds_at_twenty_seconds_whatever_the_strictness_says() {
        let mut manager = test_manager();
        let mut input = input("Practice: open YouTube", Strictness::Gentle);
        input.source = Some("practice".to_string());
        manager.start(input, seconds(0));
        assert!(manager.snapshot(seconds(0)).current.unwrap().practice);
        record(&mut manager, site("youtube.com", 0.0), seconds(0));
        let open = record(&mut manager, site("youtube.com", 0.0), seconds(3)).current.unwrap().focus.unwrap();
        assert_eq!(open.state, FocusState::Suspicious);
        let distracted = record(&mut manager, site("youtube.com", 0.0), seconds(6)).current.unwrap().focus.unwrap();
        assert_eq!(distracted.state, FocusState::Distracted);
        assert!(!distracted.should_nudge);
        let reminded = record(&mut manager, site("youtube.com", 0.0), seconds(20)).current.unwrap().focus.unwrap();
        assert!(reminded.should_nudge);
    }

    fn input_minutes(
        goal: &str,
        strictness: Strictness,
        duration_minutes: u64,
    ) -> StartSessionInput {
        StartSessionInput {
            goal: goal.to_string(),
            duration_minutes,
            strictness,
            exceptions: None,
            pomodoro: None,
            source: None,
        }
    }

    #[test]
    fn a_break_that_runs_out_starts_the_next_round_after_one_more_break_length() {
        let mut manager = test_manager();
        let mut plan = input("Lab", Strictness::Normal);
        plan.pomodoro = Some(PomodoroInput { work_minutes: 5, break_minutes: 1, rounds: 2 });
        manager.start(plan, seconds(0));
        for t in 0..=300 {
            record(&mut manager, sample("Code", "lab.md", 0.0), seconds(t));
        }
        // Break from 300 to 360; nobody comes back. At 361 the status says 59 s until round 2.
        manager.tick(seconds(361));
        let waiting = manager.snapshot(seconds(361)).current.unwrap().pomodoro.unwrap();
        assert_eq!((waiting.phase, waiting.phase_remaining_seconds), ("break_over", 59));
        manager.tick(seconds(419));
        assert_eq!(status(&manager.snapshot(seconds(419))), Some(SessionStatus::Paused));
        manager.tick(seconds(420));
        let snapshot = manager.snapshot(seconds(420));
        assert_eq!(status(&snapshot), Some(SessionStatus::Active));
        assert_eq!(snapshot.current.unwrap().pomodoro.unwrap().round, 2);
    }

    #[test]
    fn a_mute_outlives_a_pause() {
        let mut manager = test_manager();
        manager.start(input("Mute", Strictness::Normal), seconds(0));
        manager.snooze(seconds(10), 5 * 60);
        manager.pause(seconds(20));
        manager.resume(seconds(80));
        assert_eq!(status(&manager.snapshot(seconds(80))), Some(SessionStatus::Snoozed), "four minutes of mute are left");
        // Past the mute's end, a resume comes back unmuted.
        manager.pause(seconds(90));
        manager.resume(seconds(400));
        assert_eq!(status(&manager.snapshot(seconds(400))), Some(SessionStatus::Active));
    }

    #[test]
    fn a_session_says_whether_it_ended_muted() {
        // Stopped, 5 minutes of mute from 0:10: still muted, paused meanwhile, run out, not muted.
        for (muted, pause, end, expected) in [(true, None, 40, true), (true, Some(20), 40, true), (true, None, 400, false), (true, Some(20), 400, false), (false, None, 40, false)] {
            let mut manager = test_manager();
            manager.start(input("Mute", Strictness::Normal), seconds(0));
            if muted {
                manager.snooze(seconds(10), 5 * 60);
            }
            if let Some(at) = pause {
                manager.pause(seconds(at));
            }
            manager.stop(seconds(end));
            assert_eq!(manager.ended_muted(), expected, "muted {muted}, paused {pause:?}, ended at {end}");
        }
        // Run out by itself after 25 min, with the mute still on and with it over.
        for (from, expected) in [(1400, true), (1000, false)] {
            let mut manager = test_manager();
            manager.start(input("Mute", Strictness::Normal), seconds(0));
            manager.snooze(seconds(from), 5 * 60);
            assert!(manager.tick(seconds(1500)).is_none());
            assert_eq!(manager.ended_muted(), expected, "muted from {from}");
        }
    }

    #[test]
    fn a_pomodoro_breaks_between_rounds_and_waits_for_the_next_one() {
        let mut manager = test_manager();
        let mut plan = input("Lab", Strictness::Normal);
        plan.pomodoro = Some(PomodoroInput { work_minutes: 5, break_minutes: 1, rounds: 2 });
        manager.start(plan, seconds(0));
        let pomodoro = |manager: &SessionManager, t| manager.snapshot(seconds(t)).current.unwrap().pomodoro.unwrap();
        for t in 0..300 {
            record(&mut manager, sample("Code", "lab.md", 0.0), seconds(t));
        }
        assert_eq!(pomodoro(&manager, 299).phase, "work");
        // Round 1 ends at 5 min: the break starts by itself and holds the timer.
        record(&mut manager, sample("Code", "lab.md", 0.0), seconds(300));
        let at_break = pomodoro(&manager, 300);
        assert_eq!((at_break.phase, at_break.round, at_break.moments), ("break", 1, 1));
        assert_eq!(at_break.rounds_focused_seconds, vec![300]);
        assert_eq!(status(&manager.snapshot(seconds(300))), Some(SessionStatus::Paused));
        // Distractions during the break are not judged.
        for t in 301..400 {
            record(&mut manager, site("youtube.com", 0.0), seconds(t));
        }
        let waiting = pomodoro(&manager, 400);
        assert_eq!((waiting.phase, waiting.moments), ("break_over", 2));
        assert_eq!(manager.snapshot(seconds(400)).current.unwrap().metrics.focused_seconds, 300);
        // The next round starts when asked, and the session ends with it.
        manager.resume(seconds(400));
        assert_eq!(pomodoro(&manager, 401).round, 2);
        for t in 400..=700 {
            record(&mut manager, sample("Code", "lab.md", 0.0), seconds(t));
        }
        let snapshot = manager.snapshot(seconds(701));
        assert!(snapshot.current.is_none(), "the last round ends the session");
        assert_eq!(manager.history()[0].focus_seconds, 600);
    }

    #[test]
    fn a_sleep_across_a_round_boundary_ends_the_round_there() {
        let mut manager = test_manager();
        let mut plan = input("Lab", Strictness::Normal);
        plan.pomodoro = Some(PomodoroInput { work_minutes: 5, break_minutes: 1, rounds: 2 });
        manager.start(plan, seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        for t in 0..=240 {
            record(&mut manager, sample("Code", "lab.md", 0.0), seconds(t));
        }
        // The lid closes at 4 min and opens at 15 min: the round ended at 5 min, its break ran
        // out at 6, and the session has been waiting since.
        manager.record_lost_time(seconds(240), seconds(900));
        manager.tick(seconds(900));
        manager.tick(seconds(901));
        let current = manager.snapshot(seconds(901)).current.unwrap();
        let pomodoro = current.pomodoro.unwrap();
        assert_eq!((pomodoro.phase, pomodoro.round), ("break_over", 1));
        assert_eq!(pomodoro.rounds_focused_seconds, vec![240]);
        assert_eq!(current.elapsed_seconds, 300, "the sleep past the round is not the round's");

        // Round 2 is a full round, and the session ends with it.
        manager.resume(seconds(901));
        for t in 901..=1201 {
            record(&mut manager, sample("Code", "lab.md", 0.0), seconds(t));
        }
        assert!(manager.snapshot(seconds(1202)).current.is_none());
        let report = manager.session_report(id).unwrap();
        assert_eq!(report.duration_seconds, 600);
        let unknown: u64 = report.spans.iter().filter(|span| span.state == "unknown").map(|span| span.seconds).sum();
        assert_eq!(unknown, 60, "asleep from 4 to 5 min is the round's unknown minute");
        let mut cursor = 0;
        for span in &report.spans {
            assert_eq!(span.started_offset_seconds, cursor);
            cursor += span.seconds;
        }
        assert_eq!(cursor, 600);
    }

    fn ticked(manager: &mut SessionManager, now: Duration) -> SessionSnapshot {
        manager.tick(now);
        manager.snapshot(now)
    }

    fn record(
        manager: &mut SessionManager,
        sample: ActivitySample,
        now: Duration,
    ) -> SessionSnapshot {
        manager.record_sample(sample, now, &identity());
        manager.snapshot(now)
    }

    fn identity() -> SupervisorIdentity {
        SupervisorIdentity {
            process_id: 7,
            process_path: "/Applications/Supervisor.app".to_string(),
        }
    }

    #[test]
    fn another_app_named_supervisor_is_tracked() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Strict), seconds(0));
        let other = ActivitySample {
            process_path: "/Applications/Other/Supervisor.app".to_string(),
            app_identity: "path:/applications/other/supervisor.app".to_string(),
            ..sample("Supervisor", "Someone else's app", 0.0)
        };
        let snapshot = record(&mut manager, other, seconds(5));

        let focus = snapshot.current.unwrap().focus.unwrap();
        // Never filed under Supervisor's own row.
        assert_eq!(focus.activity.key, "supervisor#2");
    }

    #[test]
    fn two_programs_with_one_name_are_two_apps_and_keep_their_keys() {
        let mut manager = test_manager();
        manager.update_rules(vec![AppRule::app("app")], seconds(0)).unwrap();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        let alpha = ActivitySample {
            process_path: "/Vendors/Alpha/App.app".to_string(),
            app_identity: "path:/vendors/alpha/app.app".to_string(),
            ..sample("App", "Alpha", 0.0)
        };
        let beta = ActivitySample {
            process_path: "/Vendors/Beta/App.app".to_string(),
            app_identity: "path:/vendors/beta/app.app".to_string(),
            ..sample("App", "Beta", 0.0)
        };
        let focus = |snapshot: SessionSnapshot| snapshot.current.unwrap().focus.unwrap();
        let a = focus(record(&mut manager, alpha.clone(), seconds(0)));
        let b = focus(record(&mut manager, beta, seconds(5)));
        assert_eq!((a.activity.key.as_str(), a.distracting), ("app", true));
        // The rule on the first app does not reach the second, and the two never look alike.
        assert_eq!((b.activity.key.as_str(), b.distracting), ("app#2", false));
        assert_eq!(b.activity.label, "App (2)");
        assert_eq!(focus(record(&mut manager, alpha, seconds(10))).activity.key, "app");
    }

    fn sample(app_name: &str, title: &str, idle_seconds: f64) -> ActivitySample {
        sample_with_pid(app_name, title, 42, idle_seconds)
    }

    fn site(address: &str, idle_seconds: f64) -> ActivitySample {
        ActivitySample {
            browser: Some(crate::activity::BrowserRead {
                address: Some(address.to_string()),
                editing: false,
            }),
            ..sample("chrome", address, idle_seconds)
        }
    }

    #[test]
    fn a_browser_that_cannot_be_read_is_named_after_20_seconds_except_on_a_mac() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        let unread = ActivitySample {
            window_title: None,
            app_label: "Vivaldi".to_string(),
            browser: Some(crate::activity::BrowserRead { address: None, editing: false }),
            ..sample("vivaldi", "", 0.0)
        };
        let named = |snapshot: SessionSnapshot| snapshot.current.unwrap().unreadable_browser;
        if cfg!(target_os = "macos") {
            // No address on a Mac means no Accessibility, which has its own notice.
            for t in 0..30 {
                assert_eq!(named(record(&mut manager, unread.clone(), seconds(t))), None, "at {t} s");
            }
            return;
        }
        for t in 0..20 {
            assert_eq!(named(record(&mut manager, unread.clone(), seconds(t))), None, "at {t} s");
        }
        for t in 20..25 {
            assert_eq!(named(record(&mut manager, unread.clone(), seconds(t))).as_deref(), Some("Vivaldi"));
        }

        let read = ActivitySample {
            browser: Some(crate::activity::BrowserRead {
                address: Some("youtube.com".to_string()),
                editing: false,
            }),
            ..unread
        };
        assert_eq!(named(record(&mut manager, read, seconds(25))), None);
    }

    #[test]
    fn a_title_guess_is_corrected_when_the_address_arrives() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        let unread = sample("chrome", "Issue #42 - GitHub", 0.0);
        record(&mut manager, unread.clone(), seconds(0));
        let guess = record(&mut manager, unread.clone(), seconds(1));
        assert_eq!(guess.current.unwrap().focus.unwrap().activity.key, "github.com");

        let confirmed = ActivitySample {
            browser: Some(crate::activity::BrowserRead {
                address: Some("example.com/issues/42".to_string()),
                editing: false,
            }),
            ..unread
        };
        record(&mut manager, confirmed, seconds(5));
        let id = manager.snapshot(seconds(5)).current.unwrap().id;
        manager.stop(seconds(10));

        let labels: Vec<String> = manager
            .session_report(id)
            .expect("report")
            .spans
            .into_iter()
            .map(|span| span.label)
            .collect();
        assert!(!labels.iter().any(|label| label == "GitHub"), "{labels:?}");
    }

    fn sample_with_pid(
        app_name: &str,
        title: &str,
        process_id: u64,
        idle_seconds: f64,
    ) -> ActivitySample {
        ActivitySample {
            captured_at: "2026-08-12T00:00:00Z".to_string(),
            app_name: app_name.to_string(),
            app_label: app_name.to_string(),
            process_path: format!("/Applications/{app_name}.app"),
            app_identity: format!("path:/applications/{}.app", app_name.to_lowercase()),
            app_key: None,
            process_id,
            window_title: Some(title.to_string()),
            window_id: title.to_string(),
            bounds: Bounds {
                x: 0.0,
                y: 0.0,
                width: 1440.0,
                height: 900.0,
            },
            idle_seconds: Some(idle_seconds),
            permissions: CapturePermissions {
                screen_recording: PermissionState::Granted,
                accessibility: PermissionState::NotRequired,
            },
            shell_surface: false,
            browser: None,
        }
    }

    fn shell_sample() -> ActivitySample {
        ActivitySample {
            app_name: "explorer".to_string(),
            process_path: "C:\\Windows\\explorer.exe".to_string(),
            process_id: 99,
            window_title: None,
            window_id: "shell".to_string(),
            shell_surface: true,
            ..sample("unused", "unused", 0.0)
        }
    }

    fn seconds(value: u64) -> Duration {
        Duration::from_secs(value)
    }

    #[test]
    fn a_pause_keeps_the_distraction_clock_and_the_cooldown() {
        let mut manager = test_manager();
        manager.start(input_minutes("A", Strictness::Normal, 60), seconds(0));
        // Normal: distracted after 8 s, first reminder at 60 s, cooldown 120 s.
        for t in 100..=160 {
            record(&mut manager, site("youtube.com", 0.0), seconds(t));
        }
        assert_eq!(manager.snapshot(seconds(160)).current.unwrap().metrics.nudges, 1);
        manager.pause(seconds(171));
        manager.resume(seconds(172));
        let back = record(&mut manager, site("youtube.com", 0.0), seconds(173)).current.unwrap().focus.unwrap();
        // Still distracted, no new grace, and the next reminder waits out the cooldown.
        assert_eq!(back.state, FocusState::Distracted);
        for t in 174..=278 {
            assert!(!record(&mut manager, site("youtube.com", 0.0), seconds(t)).current.unwrap().focus.unwrap().should_nudge, "at {t}");
        }
        // 120 s after the reminder at 160: the cooldown is wall-clock time.
        let next = (279..=285).find(|t| record(&mut manager, site("youtube.com", 0.0), seconds(*t)).current.unwrap().focus.unwrap().should_nudge);
        assert_eq!(next, Some(280));
    }

    #[test]
    fn phone_reminders_share_the_cooldown() {
        let mut manager = webcam_manager();
        manager.start(input_minutes("A", Strictness::Strict, 60), seconds(0));
        let mut reminders = Vec::new();
        let mut last = 0;
        // Phone seen for 6 s then missed for 3 s, over and over, two frames a second.
        for half in 0..(240 * 2) {
            let t = Duration::from_millis(half * 500);
            let sec = half / 2;
            manager.record_webcam(sec % 9 < 6, true, t);
            if half % 2 == 0 {
                let n = record(&mut manager, sample("Code", "x", 0.0), t).current.unwrap().metrics.nudges;
                if n != last {
                    reminders.push(sec);
                    last = n;
                }
            }
        }
        // Strict: first after the 5 s grace, then never inside the 90 s cooldown.
        assert_eq!(reminders.first(), Some(&5));
        for pair in reminders.windows(2) {
            assert!(pair[1] - pair[0] >= 90, "reminders at {reminders:?}");
        }
    }

    #[test]
    fn a_pause_or_a_sleep_does_not_forget_the_last_phone_reminder() {
        for sleep in [false, true] {
            let mut manager = webcam_manager();
            manager.start(input_minutes("A", Strictness::Strict, 60), seconds(0));
            let mut reminders = Vec::new();
            // The phone is in hand throughout, but for a second's pause or 20 s asleep at 10 s.
            for t in (0..=10).chain(if sleep { 30..=120 } else { 11..=120 }) {
                if t == 30 && sleep {
                    manager.record_lost_time(seconds(10), seconds(30));
                }
                manager.record_webcam(true, true, seconds(t));
                if record(&mut manager, sample("Code", "x", 0.0), seconds(t)).current.unwrap().metrics.nudges > reminders.len() as u64 {
                    reminders.push(t);
                }
                if t == 10 && !sleep {
                    manager.pause(seconds(10));
                    manager.resume(seconds(11));
                }
            }
            // Strict: first after the 5 s grace, the next when the 90 s cooldown is over.
            assert_eq!(reminders, [5, 95], "sleep {sleep}");
        }
    }

    #[test]
    fn a_setting_that_could_not_be_saved_does_not_look_saved() {
        let mut manager = test_manager();
        let strict = || SettingsUpdate {
            default_strictness: Some(Strictness::Strict),
            voice_profile: None,
            webcam_gpu: None,
            webcam_enabled: None,
            webcam_camera: None,
        };
        manager.storage().unwrap().refuse_writes(true);
        assert_eq!(manager.update_settings(strict()).unwrap_err(), "That couldn't be saved because a write failed.");
        assert_eq!(manager.settings().default_strictness, Strictness::Normal, "it would be back to this after a restart");
        manager.storage().unwrap().refuse_writes(false);
        manager.update_settings(strict()).unwrap();
        assert_eq!(manager.settings().default_strictness, Strictness::Strict);
    }

    #[test]
    fn the_page_is_not_sent_the_raw_window() {
        let mut manager = test_manager();
        manager.start(input("Write tests", Strictness::Normal), seconds(0));
        let snapshot = record(&mut manager, sample("Code", "plan.md", 0.0), seconds(1));
        let json = serde_json::to_value(snapshot).unwrap();
        let focus = &json["current"]["focus"];
        assert_eq!(focus["activity"]["key"], "code");
        assert!(focus.get("sample").is_none(), "its path and process id cross over every second: {focus}");
    }

    #[test]
    fn the_snapshot_leaves_the_history_to_get_history() {
        let mut manager = test_manager();
        manager.start(input("Write tests", Strictness::Normal), seconds(0));
        manager.stop(seconds(60));
        assert_eq!(manager.history().len(), 1);
        let json = serde_json::to_value(manager.snapshot(seconds(61))).unwrap();
        assert!(json.get("history").is_none(), "every poll would carry the history: {json}");
    }

    #[test]
    fn the_ticker_gets_a_beat_not_a_snapshot() {
        let mut manager = test_manager();
        assert_eq!(manager.tick(seconds(0)), None);
        let mut input = input_minutes("A", Strictness::Normal, 100);
        input.pomodoro = Some(PomodoroInput { work_minutes: 25, break_minutes: 5, rounds: 4 });
        manager.start(input, seconds(0));
        for t in 0..=1500 {
            let beat: Option<Beat> = manager.record_sample(sample("Code", "x", 0.0), seconds(t), &identity());
            assert!(beat.is_some());
        }
        let beat: Beat = manager.tick(seconds(1501)).unwrap();
        let current = manager.snapshot(seconds(1501)).current.unwrap();
        let pomodoro = current.pomodoro.unwrap();
        assert_eq!(beat.id, current.id);
        assert_eq!(beat.nudges, current.metrics.nudges);
        assert_eq!(beat.pomodoro, Some(PomodoroBeat { phase: "break", moments: pomodoro.moments }));
        assert_eq!(pomodoro.phase, "break");
        manager.stop(seconds(1502));
        assert_eq!(manager.tick(seconds(1503)), None);
    }

    #[test]
    fn a_break_slept_through_still_waits_before_the_next_round() {
        let mut manager = test_manager();
        let mut input = input_minutes("A", Strictness::Normal, 100);
        input.pomodoro = Some(PomodoroInput { work_minutes: 25, break_minutes: 5, rounds: 4 });
        manager.start(input, seconds(0));
        for t in 0..=1500 {
            record(&mut manager, sample("Code", "x", 0.0), seconds(t));
        }
        let on_break = manager.snapshot(seconds(1501)).current.unwrap().pomodoro.unwrap();
        assert_eq!(on_break.phase, "break");
        // The machine sleeps from 1600 until 9000; the first tick after waking.
        let woke = ticked(&mut manager, seconds(9000)).current.unwrap().pomodoro.unwrap();
        assert_eq!(woke.phase, "break_over");
        assert_eq!(woke.phase_remaining_seconds, 300);
        assert_eq!(ticked(&mut manager, seconds(9001)).current.unwrap().pomodoro.unwrap().phase, "break_over");
        assert_eq!(ticked(&mut manager, seconds(9299)).current.unwrap().pomodoro.unwrap().phase, "break_over");
        let started = ticked(&mut manager, seconds(9300)).current.unwrap().pomodoro.unwrap();
        assert_eq!(started.phase, "work");
        assert_eq!(started.round, 2);
    }

    #[test]
    fn an_allowance_from_the_card_can_be_taken_back_from_the_chip() {
        let mut manager = test_manager();
        manager.start(input("A", Strictness::Strict), seconds(0));
        manager.update_rules(vec![AppRule::app("Notepad")], seconds(0)).unwrap();
        for t in 1..=40 {
            record(&mut manager, sample("Notepad", "x", 0.0), seconds(t));
        }
        // The card's Allow once keeps the rule as it was matched.
        let allowed = manager.allow_current_for_session(None, seconds(41));
        assert_eq!(allowed.current.unwrap().exceptions.len(), 1);
        // The chip sends the rule as the user typed it.
        let back = manager.set_session_exception(AppRule::app("Notepad"), false, seconds(42));
        assert!(back.current.unwrap().exceptions.is_empty());
        assert_eq!(record(&mut manager, sample("Notepad", "x", 0.0), seconds(50)).current.unwrap().focus.unwrap().state, FocusState::Suspicious);
    }

    #[test]
    fn allow_once_allows_the_cards_distraction_not_the_window_in_front() {
        let mut manager = test_manager();
        manager.start(input("A", Strictness::Strict), seconds(0));
        manager.update_rules(vec![AppRule::app("TextEdit"), AppRule::website("youtube.com")], seconds(0)).unwrap();
        for t in 1..=40 {
            record(&mut manager, sample("TextEdit", "x", 0.0), seconds(t));
        }
        // The card is for TextEdit; by the click, YouTube is in front.
        record(&mut manager, site("youtube.com/watch", 0.0), seconds(41));
        let allowed = manager.allow_current_for_session(Some(AppRule::app("TextEdit")), seconds(42));
        let current = allowed.current.unwrap();
        let id = current.id;
        assert_eq!(current.exceptions, vec![AppRule::app("TextEdit")]);
        assert!(current.focus.unwrap().distracting);
        assert!(!record(&mut manager, sample("TextEdit", "x", 0.0), seconds(50)).current.unwrap().focus.unwrap().distracting);

        // Still in front: the same as before, judged again at once.
        let allowed = manager.allow_current_for_session(Some(AppRule::app("TextEdit")), seconds(51));
        assert_eq!(allowed.current.unwrap().exceptions.len(), 1);
        manager.stop(seconds(60));
        assert!(manager.session_report(id).unwrap().events.iter().any(|event| event.kind == "allowed"));
    }

    fn status(snapshot: &SessionSnapshot) -> Option<SessionStatus> {
        snapshot.current.as_ref().map(|current| current.status)
    }

    #[test]
    fn time_asleep_does_not_count_toward_the_reminder() {
        let mut manager = test_manager();
        manager.start(input("Sleep", Strictness::Normal), seconds(0));
        for t in 0..=5 {
            record(&mut manager, site("youtube.com", 0.0), seconds(t));
        }
        manager.record_lost_time(seconds(5), seconds(605));
        let focus = record(&mut manager, site("youtube.com", 0.0), seconds(605)).current.unwrap().focus.unwrap();
        assert!(!focus.should_nudge && !focus.interrupt, "5 s on YouTube, not 605");
        assert_eq!(focus.state, FocusState::Suspicious);
        // Nor does it on another distraction in front after waking, whatever the length.
        for (asleep, counted) in [(30, 5), (600, 0)] {
            let mut manager = test_manager();
            manager.start(input("Sleep", Strictness::Normal), seconds(0));
            for t in 0..=5 {
                record(&mut manager, site("youtube.com", 0.0), seconds(t));
            }
            manager.record_lost_time(seconds(5), seconds(5 + asleep));
            let focus = record(&mut manager, site("reddit.com", 0.0), seconds(5 + asleep)).current.unwrap().focus.unwrap();
            assert_eq!((focus.should_nudge, focus.seconds_on_current_window), (false, counted));
        }
    }

    #[test]
    fn a_sleep_while_the_break_is_over_restarts_the_wait() {
        let mut manager = test_manager();
        let mut input = input_minutes("A", Strictness::Normal, 100);
        input.pomodoro = Some(PomodoroInput { work_minutes: 25, break_minutes: 5, rounds: 4 });
        manager.start(input, seconds(0));
        for t in 0..=1500 {
            record(&mut manager, sample("Code", "x", 0.0), seconds(t));
        }
        for t in 1501..=1850 {
            manager.tick(seconds(t));
        }
        // What the ticker does on its first turn after waking.
        manager.record_lost_time(seconds(1850), seconds(9000));
        let woke = ticked(&mut manager, seconds(9000)).current.unwrap().pomodoro.unwrap();
        assert_eq!((woke.phase, woke.round, woke.phase_remaining_seconds), ("break_over", 1, 300));
    }

    #[test]
    fn a_frame_that_beats_the_ticker_after_a_sleep_does_not_make_it_phone_time() {
        // Whether the frame shows them still there or gone.
        for present in [true, false] {
            let mut manager = webcam_manager();
            manager.start(input_minutes("Phone", Strictness::Normal, 90), seconds(0));
            let id = manager.snapshot(seconds(0)).current.unwrap().id;
            for t in 0..=10 {
                manager.record_webcam(t >= 5, true, seconds(t));
                record(&mut manager, sample("Code", "x", 0.0), seconds(t));
            }
            // Asleep from 10 to 3610; a frame lands before the ticker's first turn.
            manager.record_webcam(false, present, seconds(3610));
            manager.record_lost_time(seconds(10), seconds(3610));
            record(&mut manager, sample("Code", "x", 0.0), seconds(3610));
            manager.stop(seconds(3620));
            let report = manager.session_report(id).unwrap();
            assert_eq!((report.phone_seconds, report.seconds_in(AWAY)), (5, 3600));
        }
    }

    #[test]
    fn an_allowance_for_an_app_typed_by_name_can_be_taken_back() {
        let mut manager = test_manager();
        manager.update_rules(vec![AppRule::app("WhatsApp")], seconds(0)).unwrap();
        manager.start(input("A", Strictness::Strict), seconds(0));
        let chat = || ActivitySample { app_label: "WhatsApp".into(), ..sample("WhatsApp.Root", "x", 0.0) };
        assert!(record(&mut manager, chat(), seconds(1)).current.unwrap().focus.unwrap().distracting);
        manager.allow_current_for_session(Some(AppRule::app("WhatsApp")), seconds(2));
        let back = manager.set_session_exception(AppRule::app("WhatsApp"), false, seconds(3));
        assert_eq!(back.current.unwrap().exceptions, vec![]);
        assert!(record(&mut manager, chat(), seconds(4)).current.unwrap().focus.unwrap().distracting);
    }

    /// A 25-minute session of three apps, 20 s each, with every write failing from `from` to `to`.
    fn session_with_a_full_disk(from: u64, to: u64) -> SessionManager {
        let mut manager = test_manager();
        for t in 0..=1530 {
            if t == from {
                manager.storage().unwrap().refuse_writes(true);
            }
            if t == to {
                manager.storage().unwrap().refuse_writes(false);
            }
            if t == 0 {
                manager.start(input("A", Strictness::Normal), seconds(0));
            }
            if t <= 1500 {
                let app = ["Code", "Word", "Excel"][(t / 20 % 3) as usize];
                record(&mut manager, sample(app, "x", 0.0), seconds(t));
            }
            manager.tick(seconds(t));
        }
        manager
    }

    #[test]
    fn a_disk_full_for_a_while_loses_no_time_once_there_is_room() {
        let saved = |manager: &SessionManager| {
            let row = manager.history()[0].clone();
            let report = manager.session_report(row.id).unwrap();
            let spans: Vec<_> = report.spans.iter()
                .map(|span| (span.started_offset_seconds, span.seconds, span.label.clone(), span.state.clone())).collect();
            (manager.history().len(), row.focus_seconds, row.duration_seconds, spans, report.events.len())
        };
        let whole = saved(&session_with_a_full_disk(9999, 9999));
        assert_eq!((whole.0, whole.1), (1, 1500));
        // In the middle, from before the start, and past the end.
        for (from, to) in [(100, 400), (0, 60), (1400, 1510), (0, 1510)] {
            assert_eq!(saved(&session_with_a_full_disk(from, to)), whole, "full from {from} to {to}");
        }
    }

    #[test]
    fn the_failed_save_notice_goes_once_the_session_is_saved_in_full() {
        let notice = |manager: &SessionManager| manager.snapshot(seconds(1530)).storage_notice;
        // Room again during the session, and only after its end.
        for to in [400, 1510] {
            assert_eq!(notice(&session_with_a_full_disk(0, to)), None, "full until {to}");
        }
        assert!(notice(&session_with_a_full_disk(0, 9999)).is_some(), "still full");
    }

    #[test]
    fn a_session_saved_after_its_end_is_told_once() {
        for (to, late) in [(1510, true), (400, false), (9999, false)] {
            let mut manager = session_with_a_full_disk(0, to);
            let ids: Vec<u64> = manager.history().iter().map(|item| item.id).collect();
            assert_eq!(manager.take_saved_late(), if late { ids } else { Vec::new() }, "full until {to}");
            assert!(manager.take_saved_late().is_empty());
        }
    }

    #[test]
    fn a_distraction_added_on_a_full_disk_is_saved_once_there_is_room() {
        let mut manager = test_manager();
        manager.start(input("Focus", Strictness::Normal), seconds(0));
        record(&mut manager, sample("Notes", "Plan", 0.0), seconds(1));
        let on_disk = |manager: &SessionManager| manager.storage().unwrap().read_rules().unwrap();
        let full = |manager: &SessionManager, full: bool| manager.storage().unwrap().refuse_writes(full);
        let with = |manager: &SessionManager, name: &str| [vec![AppRule::app(name)], manager.rules()].concat();

        // Tried again by itself, and used in the meantime.
        full(&manager, true);
        let told = manager.update_rules(with(&manager, "steam"), seconds(2)).map(|_| ());
        assert!(manager.rules().contains(&AppRule::app("steam")));
        full(&manager, false);
        manager.tick(seconds(20));
        assert_eq!(on_disk(&manager), manager.rules());
        assert_eq!(told, Err("The change is in use, but it couldn't be saved because a write failed. Supervisor will keep trying.".to_string()));

        // Or by the user, saving the same list again.
        full(&manager, true);
        let rules = with(&manager, "slack");
        assert!(manager.update_rules(rules.clone(), seconds(21)).is_err());
        assert!(manager.update_rules(rules.clone(), seconds(22)).is_err(), "still full");
        full(&manager, false);
        assert_eq!(manager.update_rules(rules.clone(), seconds(23)).map(|_| ()), Ok(()));
        assert_eq!(on_disk(&manager), rules);
        assert_eq!(manager.update_rules(rules, seconds(24)).map(|_| ()), Ok(()), "nothing left to save");
    }

    /// Ran 100 s and was stopped on a disk full since `from`; there is room again now.
    fn ended_on_a_full_disk(from: u64, source: Option<&str>) -> (SessionManager, u64) {
        let mut manager = test_manager();
        if from == 0 {
            manager.storage().unwrap().refuse_writes(true);
        }
        let mut start = input("Secret", Strictness::Normal);
        start.source = source.map(str::to_string);
        manager.start(start, seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        for t in 0..=100 {
            if t == from {
                manager.storage().unwrap().refuse_writes(true);
            }
            record(&mut manager, sample("Code", "x", 0.0), seconds(t));
        }
        manager.stop(seconds(100));
        (manager, id)
    }

    /// Nothing comes back, this run or at the next launch.
    fn assert_gone(mut manager: SessionManager, what: &str) {
        manager.storage().unwrap().refuse_writes(false);
        manager.tick(seconds(130));
        assert!(manager.history().is_empty(), "{what}");
        manager.storage().unwrap().recover_orphans().unwrap();
        manager.refresh_history();
        assert!(manager.history().is_empty(), "{what}, at the next launch");
    }

    #[test]
    fn delete_all_history_takes_a_session_waiting_to_be_saved() {
        for from in [0, 50] {
            let (mut manager, _) = ended_on_a_full_disk(from, None);
            assert!(manager.delete_all_history().is_err(), "the disk is still full");
            manager.storage().unwrap().refuse_writes(false);
            manager.delete_all_history().unwrap();
            assert_gone(manager, &format!("full from {from}"));
        }
    }

    #[test]
    fn a_session_deleted_while_its_end_waits_stays_gone() {
        for source in [Some(PRACTICE_SOURCE), None] {
            // Deleted while the disk is full, and once there is room again.
            for room in [false, true] {
                let (mut manager, id) = ended_on_a_full_disk(50, source);
                manager.storage().unwrap().refuse_writes(!room);
                assert_eq!(manager.delete_session(id), Ok(()));
                assert_gone(manager, &format!("{source:?}, room {room}"));
            }
        }
    }

    #[test]
    fn a_phone_counts_from_when_it_is_seen_with_only_the_desktop_in_front() {
        // Seen soon after the start, and past the wait for lost time.
        for seen in [10, 20] {
            let mut manager = webcam_manager();
            manager.start(input_minutes("Phone", Strictness::Normal, 90), seconds(0));
            let id = manager.snapshot(seconds(0)).current.unwrap().id;
            for t in 0..=60 {
                manager.record_webcam(t >= seen, true, seconds(t));
                record(&mut manager, ActivitySample { shell_surface: true, ..sample("Explorer", "Desktop", 0.0) }, seconds(t));
            }
            assert!(manager.snapshot(seconds(60)).current.unwrap().camera.live);
            manager.stop(seconds(60));
            let report = manager.session_report(id).unwrap();
            assert_eq!((report.phone_seconds, report.seconds_in(AWAY)), (60 - seen, seen));
        }
    }

    #[test]
    fn a_sleep_with_only_the_desktop_in_front_is_never_phone_time() {
        let mut manager = webcam_manager();
        manager.start(input_minutes("Phone", Strictness::Normal, 90), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        let desktop = || ActivitySample { shell_surface: true, ..sample("Explorer", "Desktop", 0.0) };
        record(&mut manager, desktop(), seconds(5));
        // Asleep from 5 to 3605; a frame with a phone lands before the ticker's first turn.
        manager.record_webcam(true, true, seconds(3605));
        manager.record_lost_time(seconds(5), seconds(3605));
        for t in 3605..=3625 {
            manager.record_webcam(true, true, seconds(t));
            record(&mut manager, desktop(), seconds(t));
        }
        manager.stop(seconds(3625));
        let report = manager.session_report(id).unwrap();
        assert_eq!((report.phone_seconds, report.seconds_in(AWAY)), (20, 3605));
    }

    #[test]
    fn a_sleep_past_the_end_with_only_the_desktop_in_front_stops_at_the_end() {
        let mut manager = webcam_manager();
        manager.start(input_minutes("Phone", Strictness::Normal, 25), seconds(0));
        let id = manager.snapshot(seconds(0)).current.unwrap().id;
        let desktop = ActivitySample { shell_surface: true, ..sample("Explorer", "Desktop", 0.0) };
        record(&mut manager, desktop, seconds(5));
        // Asleep from 5 to 3605, past the end at 1500; the frame lands before the ticker.
        manager.record_webcam(true, true, seconds(3605));
        manager.record_lost_time(seconds(5), seconds(3605));
        manager.tick(seconds(3605));
        let report = manager.session_report(id).unwrap();
        assert_eq!((report.duration_seconds, report.phone_seconds, report.seconds_in(AWAY)), (1500, 0, 1500));
    }
}
