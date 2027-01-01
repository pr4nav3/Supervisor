use crate::activity::ActivitySample;
use crate::attribution::{Activity, ActivityKind};
use crate::website;
use serde::{Deserialize, Serialize};
use std::time::Duration;

#[derive(Debug)]
pub struct FocusEngine {
    config: FocusConfig,
    rules: Vec<AppRule>,
    /// Distractions allowed for this session: a rule they name does not match.
    exceptions: Vec<AppRule>,
    /// The app or website in front; one place for all its windows and pages.
    place: Option<Activity>,
    window_started_at: Duration,
    /// Set while the place's clock is paused (idle, or Supervisor in front).
    held_since: Option<Duration>,
    last_nudge_at: Option<Duration>,
    /// This place has had its first nudge. The first nudge on a new distraction plays with
    /// its card whatever the cooldown; later ones on the same place wait out the cooldown.
    nudged_here: bool,
    /// Muted engines keep judging time but never ask for a nudge.
    muted: bool,
    /// From the webcam: nobody has been in view, without input, long enough to be away.
    camera_away: bool,
    /// The distractions left within the cooldown, oldest first, each with its clock, so a quick
    /// look elsewhere (a second on the work window, a new tab) is not a fresh arrival with a
    /// fresh grace and first reminder. One that has had no reminder is kept only while it is the
    /// last one left.
    left: Vec<LeftPlace>,
}

#[derive(Debug)]
struct LeftPlace {
    place: Activity,
    window_started_at: Duration,
    nudged_here: bool,
    left_at: Duration,
}

impl FocusEngine {
    pub fn new(config: FocusConfig, rules: Vec<AppRule>) -> Self {
        Self {
            config,
            rules,
            exceptions: Vec::new(),
            place: None,
            window_started_at: Duration::ZERO,
            held_since: None,
            last_nudge_at: None,
            nudged_here: false,
            muted: false,
            camera_away: false,
            left: Vec::new(),
        }
    }

    /// The timer runs per app or website, so new tabs and pages on one site keep counting.
    pub fn record_sample(
        &mut self,
        sample: &ActivitySample,
        activity: &Activity,
        now: Duration,
    ) -> FocusSnapshot {
        if self
            .place
            .as_ref()
            .is_none_or(|place| !place.same_place(activity))
        {
            // Leaving a distraction keeps its clock for a while; coming back inside the cooldown
            // carries on where it left off, the time away not counted, like a hold. A clock that
            // has had no reminder yet carries on in another distraction too, or going round a few
            // sites would never bring one. Otherwise this is a fresh arrival.
            let was_distracting = self.place_is_distracting();
            let just_left = self.place.take().filter(|_| was_distracting).map(|place| LeftPlace {
                place,
                window_started_at: self.window_started_at,
                nudged_here: self.nudged_here,
                // A pause or a look at Supervisor on the way is time away too.
                left_at: self.held_since.unwrap_or(now),
            });
            let recent = |left: &LeftPlace| elapsed_seconds(now, left.left_at) <= self.config.nudge_cooldown_seconds;
            let just_left = just_left.filter(recent);
            let mut left = std::mem::take(&mut self.left);
            left.retain(|left| {
                recent(left)
                    // Allowed or taken off the list since: its time was not a distraction after all.
                    && self.matching_rule(&left.place).is_some()
                    && (left.nudged_here || just_left.is_none() || left.place.same_place(activity))
            });
            left.extend(just_left);
            let back = if self.matching_rule(activity).is_none() {
                None
            } else {
                left.iter().position(|left| left.place.same_place(activity)).or_else(|| {
                    // A clock well past the wait ran while muted or unseen: it owes this place nothing.
                    // Just past, the wait ended between two looks, as the place changed.
                    let owed = |left: &LeftPlace| !left.nudged_here
                        && elapsed_seconds(left.left_at, left.window_started_at) < self.config.nudge_after_seconds + 3;
                    left.last().is_some_and(owed).then(|| left.len() - 1)
                })
            };
            let back = back.map(|at| left.remove(at));
            self.left = left;
            self.place = Some(activity.clone());
            self.held_since = None;
            match back {
                Some(left) => {
                    self.window_started_at = left.window_started_at + now.saturating_sub(left.left_at);
                    self.nudged_here = left.nudged_here;
                }
                None => {
                    self.window_started_at = now;
                    self.nudged_here = false;
                }
            }
        }

        if self.camera_away {
            self.hold(now);
            return self.snapshot(sample, activity, FocusState::Idle, None, false, None, now);
        }

        // Back on the same place: carry on where it left off, minus the held time.
        if let Some(since) = self.held_since.take() {
            self.window_started_at += now.saturating_sub(since);
        }

        let matched_rule = self.matching_rule(activity).cloned();
        let seconds_on_window = elapsed_seconds(now, self.window_started_at);
        let state = self.state_for_rule(matched_rule.is_some(), seconds_on_window);
        let next_nudge_in_seconds = if self.muted {
            None
        } else {
            self.next_nudge_in_seconds(state, seconds_on_window, now)
        };
        let should_nudge = next_nudge_in_seconds == Some(0);

        if should_nudge {
            self.last_nudge_at = Some(now);
            self.nudged_here = true;
        }

        self.snapshot(sample, activity, state, matched_rule, should_nudge, next_nudge_in_seconds, now)
    }

    pub fn replace_rules(&mut self, rules: Vec<AppRule>) {
        self.forget_place_if_newly_distracting(|engine| engine.rules = rules);
    }

    pub fn set_exceptions(&mut self, exceptions: Vec<AppRule>) {
        self.forget_place_if_newly_distracting(|engine| engine.exceptions = exceptions);
    }

    /// A place that a rule change (marked in front, saved in Settings, an allowance taken back)
    /// has just made a distraction is arrived at anew: its grace and first reminder count from
    /// the next sample, not from when the user got there as work.
    fn forget_place_if_newly_distracting(&mut self, change: impl FnOnce(&mut Self)) {
        let was_distracting = self.place_is_distracting();
        change(self);
        if !was_distracting && self.place_is_distracting() {
            self.place = None;
            self.left.clear();
        }
    }

    fn place_is_distracting(&self) -> bool {
        self.place.as_ref().is_some_and(|place| self.matching_rule(place).is_some())
    }

    /// The distraction rule for this activity, unless an exception for this session names it.
    fn matching_rule(&self, activity: &Activity) -> Option<&AppRule> {
        if matching_rule(&self.exceptions, activity).is_some() {
            return None;
        }
        matching_rule(&self.rules, activity)
    }

    /// Pauses the current place's clock from `since` (the earliest hold wins, and never before
    /// arriving). Coming back to the same place is not a new arrival, so it gets no second
    /// grace period and its nudge countdown resumes rather than restarts.
    pub fn hold(&mut self, since: Duration) {
        let since = since.max(self.window_started_at);
        self.held_since = Some(self.held_since.map_or(since, |held| held.min(since)));
    }

    pub fn set_muted(&mut self, muted: bool) {
        self.muted = muted;
    }

    pub fn is_muted(&self) -> bool {
        self.muted
    }

    pub fn set_camera_away(&mut self, away: bool) {
        self.camera_away = away;
    }

    /// A nudge from outside the engine (the phone) starts the shared cooldown.
    pub fn note_nudge(&mut self, now: Duration) {
        self.last_nudge_at = Some(now);
    }

    /// No rule is work. A distraction is Suspicious inside the grace, then Distracted.
    fn state_for_rule(&self, distracting: bool, seconds_on_window: u64) -> FocusState {
        if !distracting {
            FocusState::Focused
        } else if seconds_on_window < self.config.distracted_after_seconds {
            FocusState::Suspicious
        } else {
            FocusState::Distracted
        }
    }

    fn next_nudge_in_seconds(
        &self,
        state: FocusState,
        seconds_on_window: u64,
        now: Duration,
    ) -> Option<u64> {
        if state != FocusState::Distracted {
            return None;
        }

        let first_nudge_wait = self
            .config
            .nudge_after_seconds
            .saturating_sub(seconds_on_window);
        let cooldown_wait = self
            .last_nudge_at
            .filter(|_| self.nudged_here)
            .map(|last| {
                self.config
                    .nudge_cooldown_seconds
                    .saturating_sub(elapsed_seconds(now, last))
            })
            .unwrap_or(0);

        Some(first_nudge_wait.max(cooldown_wait))
    }

    fn snapshot(
        &self,
        sample: &ActivitySample,
        activity: &Activity,
        state: FocusState,
        matched_rule: Option<AppRule>,
        should_nudge: bool,
        next_nudge_in_seconds: Option<u64>,
        now: Duration,
    ) -> FocusSnapshot {
        FocusSnapshot {
            sample: sample.clone(),
            activity: activity.clone(),
            markable: is_markable(activity),
            state,
            distracting: matched_rule.is_some(),
            matched_rule,
            seconds_on_current_window: elapsed_seconds(now, self.window_started_at),
            interrupt: state == FocusState::Distracted
                && elapsed_seconds(now, self.window_started_at) >= self.config.nudge_after_seconds,
            should_nudge,
            next_nudge_in_seconds,
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct FocusConfig {
    pub distracted_after_seconds: u64,
    pub nudge_after_seconds: u64,
    pub nudge_cooldown_seconds: u64,
}

impl Default for FocusConfig {
    fn default() -> Self {
        Self {
            distracted_after_seconds: 8,
            nudge_after_seconds: 60,
            nudge_cooldown_seconds: 120,
        }
    }
}

#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct FocusSnapshot {
    #[serde(skip)]
    pub sample: ActivitySample,
    pub activity: Activity,
    /// Whether "mark current" can name exactly this (see `is_markable`).
    pub markable: bool,
    pub state: FocusState,
    /// A distraction rule matched (and no exception lifted it).
    pub distracting: bool,
    pub matched_rule: Option<AppRule>,
    pub seconds_on_current_window: u64,
    /// The distraction card is up: a distraction past the strictness's nudge time. Its first
    /// nudge plays with it.
    pub interrupt: bool,
    pub should_nudge: bool,
    pub next_nudge_in_seconds: Option<u64>,
}

#[derive(Clone, Copy, Debug, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum FocusState {
    Focused,
    Suspicious,
    Distracted,
    Idle,
}

/// A distraction: `value` is a website key ("youtube.com") or an app name ("Spotify").
#[derive(Clone, Debug, Deserialize, Serialize, PartialEq)]
pub struct AppRule {
    pub target: RuleTarget,
    pub value: String,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq, Hash)]
#[serde(rename_all = "snake_case")]
pub enum RuleTarget {
    App,
    Website,
}

impl RuleTarget {
    /// How the target is stored and named: the same word serde uses.
    pub fn key(self) -> &'static str {
        match self {
            RuleTarget::App => "app",
            RuleTarget::Website => "website",
        }
    }
}

impl AppRule {
    pub fn app(value: &str) -> Self {
        Self { target: RuleTarget::App, value: value.trim().to_string() }
    }

    /// An app known only by its typed name. Typed in lower case it would read as an app's key
    /// (see `names_by_label`) and never match the name, so it gets a capital.
    fn unseen_app(name: &str) -> Self {
        let mut chars = name.chars();
        let first = chars.next().into_iter().flat_map(char::to_uppercase);
        Self::app(&first.chain(chars).collect::<String>())
    }

    pub fn website(key: &str) -> Self {
        Self { target: RuleTarget::Website, value: key.trim().to_lowercase() }
    }

    /// A typed rule: an address or verified site name becomes a website rule, a plain name an
    /// app rule. Anything else (a page title, a path) is refused rather than guessed at.
    fn from_input(text: &str) -> Option<Self> {
        let text = text.trim();
        if text.is_empty() {
            return None;
        }
        if let Some(key) = website::website_from_input(text) {
            return Some(Self::website(&key));
        }
        is_plain_name(text).then(|| Self::unseen_app(text))
    }

    /// Like `from_input`, but a known app's key or name becomes a rule on that app's key. A
    /// name two apps share is refused: a rule on it would rate both.
    pub fn from_input_with_apps(
        text: &str,
        names: &std::collections::HashMap<String, String>,
    ) -> Result<Self, String> {
        let text = without_exe(text.trim());
        if let Some(rule) = known_app(text, names)? {
            return Ok(rule);
        }
        Self::from_input(text).ok_or_else(|| {
            "Type a website like youtube.com or an app like Spotify.".to_string()
        })
    }

    /// What the App box holds: always an app, even when the name is also a site's ("Netflix").
    /// A known app's key or name becomes that app; any other plain name is caught by the name.
    pub fn app_from_input_with_apps(
        text: &str,
        names: &std::collections::HashMap<String, String>,
    ) -> Result<Self, String> {
        let text = without_exe(text.trim());
        if let Some(rule) = known_app(text, names)? {
            return Ok(rule);
        }
        if matches!(website::classify_address(text), website::Address::Website(_)) {
            return Err("That's a website address. Put it in the Website box.".to_string());
        }
        (!text.is_empty() && is_plain_name(text))
            .then(|| Self::unseen_app(text))
            .ok_or_else(|| "Type the app's name, like Spotify.".to_string())
    }

    /// No rule names a browser: sites are judged one by one, and a browser's own pages and
    /// unidentified sites are never distractions.
    pub fn names_a_browser(&self) -> bool {
        self.target == RuleTarget::App && website::is_browser(&self.value.trim().to_lowercase())
    }

    pub fn matches(&self, activity: &Activity) -> bool {
        let value = self.value.as_str();
        match self.target {
            RuleTarget::Website => {
                activity.kind == ActivityKind::Website && activity.key.eq_ignore_ascii_case(value)
            }
            RuleTarget::App => {
                activity.kind != ActivityKind::Website
                    && !website::is_browser(&activity.app_id)
                    && (activity.app_id.eq_ignore_ascii_case(value)
                        || (names_by_label(value, &activity.app_id)
                            && activity.app_label.eq_ignore_ascii_case(value)))
            }
        }
    }
}

/// Whether an app rule may match by the app's name. Keys are lowercase without spaces, so a
/// value like that names one app's key and never a second app that happens to share the name
/// ("code" is not every app labeled "Code"). A script without capitals ("微信") can't tell the
/// two apart, so there the name counts. Nor does a rule on `app` reach `app#2`.
fn names_by_label(value: &str, app_id: &str) -> bool {
    let key_shaped = value.chars().any(char::is_lowercase)
        && !value.chars().any(|ch| ch.is_uppercase() || ch.is_whitespace());
    !key_shaped && !crate::app_identity::stem(app_id).eq_ignore_ascii_case(value)
}

/// A website, or an app that isn't a browser. Browser pages and unidentified sites have no
/// rule that would mean only them.
pub fn is_markable(activity: &Activity) -> bool {
    match activity.kind {
        ActivityKind::Website => true,
        ActivityKind::App => !website::is_browser(&activity.app_id),
        ActivityKind::OtherWebsites => false,
    }
}

fn matching_rule<'a>(rules: &'a [AppRule], activity: &Activity) -> Option<&'a AppRule> {
    rules.iter().find(|rule| rule.matches(activity))
}

/// A rule on a known app, by its key or by its name. Keys may contain dots (WhatsApp.Root), so
/// they are tried before anything is read as an address. A name two apps share is refused.
fn known_app(
    text: &str,
    names: &std::collections::HashMap<String, String>,
) -> Result<Option<AppRule>, String> {
    if let Some(key) = names.keys().find(|key| key.eq_ignore_ascii_case(text)) {
        return Ok(Some(AppRule::app(key)));
    }
    let matches: Vec<&String> = names
        .iter()
        .filter(|(_, name)| name.eq_ignore_ascii_case(text))
        .map(|(key, _)| key)
        .collect();
    match matches.as_slice() {
        [key] => Ok(Some(AppRule::app(key))),
        [] => Ok(None),
        _ => Err(format!(
            "More than one app is called {text}. Rename one of them from a session report first."
        )),
    }
}

/// "Discord.exe", as Task Manager shows it, is the app Discord.
fn without_exe(text: &str) -> &str {
    text.rsplit_once('.')
        .filter(|(stem, extension)| !stem.is_empty() && extension.eq_ignore_ascii_case("exe"))
        .map_or(text, |(stem, _)| stem)
}

fn is_plain_name(text: &str) -> bool {
    const SEPARATORS: &[&str] = &[" - ", " — ", " – ", " | ", "/", "\\", ":"];
    text.chars().count() <= 40 && !SEPARATORS.iter().any(|sep| text.contains(sep))
}

/// A fresh install's distractions: the big video and social sites. Rules match the site's own
/// domain, so twitter.com, which sends everyone to x.com, needs no rule of its own.
pub fn starter_rules() -> Vec<AppRule> {
    [
        "youtube.com", "netflix.com", "twitch.tv", "disneyplus.com", "primevideo.com",
        "tiktok.com", "instagram.com", "reddit.com", "x.com", "facebook.com",
    ]
    .into_iter()
    .map(AppRule::website)
    .collect()
}

fn elapsed_seconds(now: Duration, since: Duration) -> u64 {
    now.saturating_sub(since).as_secs()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::activity::{Bounds, CapturePermissions, PermissionState};

    #[test]
    fn known_dotted_app_keys_are_not_websites() {
        let names = std::collections::HashMap::from([
            ("whatsapp.root".to_string(), "WhatsApp".to_string()),
        ]);
        for text in ["WhatsApp.Root", "WhatsApp"] {
            let rule = AppRule::from_input_with_apps(text, &names).unwrap();
            assert_eq!(rule.target, RuleTarget::App);
            assert_eq!(rule.value, "whatsapp.root");
        }
        assert_eq!(AppRule::from_input_with_apps("https://whatsapp.com", &names)
            .unwrap().target, RuleTarget::Website);
    }

    #[test]
    fn the_app_box_always_makes_an_app_rule() {
        let names = std::collections::HashMap::from([("steam".to_string(), "Steam".to_string())]);
        // A site's name typed in the App box is the app of that name, not the site.
        assert_eq!(AppRule::from_input_with_apps("Netflix", &names).unwrap().target, RuleTarget::Website);
        let netflix = AppRule::app_from_input_with_apps("Netflix", &names).unwrap();
        assert_eq!((netflix.target, netflix.value.as_str()), (RuleTarget::App, "Netflix"));
        // A known app resolves to its key, as it does in the one-box form.
        assert_eq!(AppRule::app_from_input_with_apps("steam", &names).unwrap().value, "steam");
        assert_eq!(AppRule::app_from_input_with_apps(" Steam ", &names).unwrap().value, "steam");
        // An address or a title is not an app.
        assert!(AppRule::app_from_input_with_apps("netflix.com", &names).is_err());
        assert!(AppRule::app_from_input_with_apps("https://netflix.com/browse", &names).is_err());
        assert!(AppRule::app_from_input_with_apps("Inbox - Gmail", &names).is_err());
        assert!(AppRule::app_from_input_with_apps("   ", &names).is_err());
    }

    #[test]
    fn a_program_name_copied_from_task_manager_is_the_app() {
        let names = std::collections::HashMap::from([("discord".to_string(), "Discord".to_string())]);
        for rule in [
            AppRule::from_input_with_apps("Discord.exe", &names),
            AppRule::app_from_input_with_apps("Discord.EXE", &names),
        ] {
            let rule = rule.unwrap();
            assert_eq!((rule.target, rule.value.as_str()), (RuleTarget::App, "discord"));
        }
        // An app not seen yet is still an app, under the name it runs as.
        let slack = AppRule::from_input_with_apps("Slack.exe", &Default::default()).unwrap();
        assert_eq!((slack.target, slack.value.as_str()), (RuleTarget::App, "Slack"));
        assert!(slack.matches(&Activity::app("slack")));
    }

    #[test]
    fn a_name_two_apps_share_is_refused() {
        let names = std::collections::HashMap::from([
            ("gl".to_string(), "Game Launcher".to_string()),
            ("gamelauncher".to_string(), "Game Launcher".to_string()),
        ]);
        assert!(AppRule::from_input_with_apps("Game Launcher", &names).is_err());
        // Each key still names exactly one.
        let rule = AppRule::from_input_with_apps("GL", &names).unwrap();
        assert_eq!(rule.value, "gl");
    }

    #[test]
    fn a_rule_on_one_app_never_reaches_another_with_the_same_name() {
        let first = AppRule::app("app");
        let mut second = Activity::app("App");
        second.app_id = "app#2".into();
        second.key = "app#2".into();
        assert!(first.matches(&Activity::app("App")));
        assert!(!first.matches(&second));
        // Even a name rule written in the app's own case stays off the second app.
        assert!(!AppRule::app("App").matches(&second));
        assert!(AppRule::app("app#2").matches(&second));

        // A key rule never matches a different program that is merely labeled the same.
        let mut codium = Activity::app("Code");
        codium.app_id = "vscodium".into();
        codium.key = "vscodium".into();
        assert!(!AppRule::app("code").matches(&codium));
    }

    #[test]
    fn a_second_browser_install_is_still_a_browser() {
        let mut canary = Activity::app("Google Chrome Canary");
        canary.app_id = "chrome#2".into();
        canary.key = "chrome#2".into();
        assert!(!is_markable(&canary));
        assert!(AppRule::app("chrome#2").names_a_browser());
        assert!(!AppRule::app("chrome#2").matches(&canary));
    }

    #[test]
    fn no_rule_is_work_and_a_rule_is_a_distraction() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com")]);

        let work = observe(&mut engine, &Activity::app("Code"), 0.0, 0);
        assert_eq!(work.state, FocusState::Focused);
        assert!(!work.distracting);
        assert_eq!(work.matched_rule, None);

        let youtube = observe(&mut engine, &Activity::website("chrome", "youtube.com"), 0.0, 1);
        assert!(youtube.distracting);
        assert_eq!(youtube.matched_rule.unwrap().value, "youtube.com");
    }

    #[test]
    fn an_exception_lifts_a_rule_for_the_session() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com"), AppRule::app("Slack")]);
        engine.set_exceptions(vec![AppRule::website("youtube.com")]);

        let youtube = observe(&mut engine, &Activity::website("chrome", "youtube.com"), 0.0, 0);
        assert_eq!(youtube.state, FocusState::Focused);
        assert!(!youtube.distracting);
        assert_eq!(observe(&mut engine, &Activity::app("Slack"), 0.0, 1).state, FocusState::Suspicious);

        engine.set_exceptions(Vec::new());
        assert!(observe(&mut engine, &Activity::website("chrome", "youtube.com"), 0.0, 2).distracting);
    }

    #[test]
    fn browser_rules_never_apply_only_site_rules_do() {
        let rules = vec![
            AppRule::app("Google Chrome"),
            AppRule::website("youtube.com"),
        ];
        let mut youtube = Activity::website("chrome", "youtube.com");
        youtube.app_label = "Google Chrome".to_string();
        assert_eq!(matching_rule(&rules, &youtube).map(|rule| rule.value.as_str()), Some("youtube.com"));

        let mut github = Activity::website("chrome", "github.com");
        github.app_label = "Google Chrome".to_string();
        assert_eq!(matching_rule(&rules, &github), None);

        // No rule reaches a browser: the Chrome rule covers neither its pages nor
        // unidentified sites.
        let mut other = github.clone();
        other.kind = ActivityKind::OtherWebsites;
        other.key = "other-websites".to_string();
        assert_eq!(matching_rule(&rules, &other), None);
        let mut pages = github.clone();
        pages.kind = ActivityKind::App;
        pages.key = "chrome".to_string();
        assert_eq!(matching_rule(&rules, &pages), None);
        assert!(rules[0].names_a_browser());
    }

    #[test]
    fn app_rules_match_the_id_or_the_label() {
        let rule = AppRule::app("Visual Studio Code");
        let mut code = Activity::app("Code");
        assert!(!rule.matches(&code));
        code.app_label = "Visual Studio Code".to_string();
        assert!(rule.matches(&code));
        assert!(AppRule::app("code").matches(&code));
    }

    #[test]
    fn typed_rules_become_sites_apps_or_nothing() {
        let rule = |text| AppRule::from_input(text);
        assert_eq!(rule("YouTube").map(|r| (r.target, r.value)), Some((RuleTarget::Website, "youtube.com".into())));
        assert_eq!(rule("https://m.reddit.com/r/x").map(|r| r.value), Some("reddit.com".into()));
        assert_eq!(rule("Spotify").map(|r| r.target), Some(RuleTarget::App));
        assert_eq!(rule("Watch Later - YouTube"), None);
        assert_eq!(rule("C:\\Games\\game.exe"), None);
    }

    #[test]
    fn distracting_rule_moves_through_suspicious_before_distracted() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com")]);
        let youtube = Activity::website("chrome", "youtube.com");

        let first = observe(&mut engine, &youtube, 0.0, 0);
        let later = observe(&mut engine, &youtube, 0.0, 4);
        let distracted = observe(&mut engine, &youtube, 0.0, 5);

        assert_eq!(first.state, FocusState::Suspicious);
        assert_eq!(later.state, FocusState::Suspicious);
        assert_eq!(distracted.state, FocusState::Distracted);
    }

    #[test]
    fn app_switch_does_not_nudge_immediately() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com")]);
        let youtube = Activity::website("chrome", "youtube.com");

        assert!(!observe(&mut engine, &youtube, 0.0, 100).should_nudge);
        assert!(!observe(&mut engine, &youtube, 0.0, 109).should_nudge);
        assert!(observe(&mut engine, &youtube, 0.0, 110).should_nudge);
    }

    #[test]
    fn away_samples_do_not_nudge_or_count_toward_the_site() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com")]);
        let youtube = Activity::website("chrome", "youtube.com");

        engine.set_camera_away(true);
        let idle = observe(&mut engine, &youtube, 200.0, 100);
        engine.set_camera_away(false);
        let returned = observe(&mut engine, &youtube, 0.0, 101);

        assert_eq!(idle.state, FocusState::Idle);
        assert!(!idle.should_nudge);
        assert_eq!(returned.state, FocusState::Suspicious);
        assert!(!returned.should_nudge);
    }

    #[test]
    fn a_quick_look_elsewhere_does_not_restart_a_distraction() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com")]);
        let youtube = Activity::website("chrome", "youtube.com");
        let docs = Activity::website("chrome", "docs.google.com");
        // 25 s on YouTube, 1 s on the work page, repeated: the clock must carry on, so the
        // first reminder still comes (here: nudge after 10 s of the place's own time).
        observe(&mut engine, &youtube, 0.0, 0);
        assert_eq!(observe(&mut engine, &youtube, 0.0, 8).state, FocusState::Distracted);
        observe(&mut engine, &docs, 0.0, 9);
        let back = observe(&mut engine, &youtube, 0.0, 10);
        // The second away is not counted; the grace is not restarted.
        assert_eq!(back.state, FocusState::Distracted);
        assert_eq!(back.seconds_on_current_window, 9);
        assert!(observe(&mut engine, &youtube, 0.0, 11).should_nudge);
        // Away longer than the cooldown (30 s here): a fresh arrival with a fresh grace.
        observe(&mut engine, &docs, 0.0, 12);
        let fresh = observe(&mut engine, &youtube, 0.0, 50);
        assert_eq!(fresh.state, FocusState::Suspicious);
        assert_eq!(fresh.seconds_on_current_window, 0);
    }

    #[test]
    fn coming_back_inside_the_cooldown_keeps_the_cooldown() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com")]);
        let youtube = Activity::website("chrome", "youtube.com");
        let docs = Activity::website("chrome", "docs.google.com");
        observe(&mut engine, &youtube, 0.0, 0);
        assert!(observe(&mut engine, &youtube, 0.0, 10).should_nudge);
        observe(&mut engine, &docs, 0.0, 15);
        // Back at 20: not a second first reminder; the cooldown (30 s from 10) still runs.
        for at in 20..40 {
            assert!(!observe(&mut engine, &youtube, 0.0, at).should_nudge, "at {at}");
        }
        assert!(observe(&mut engine, &youtube, 0.0, 40).should_nudge);
    }

    #[test]
    fn a_reminder_is_remembered_past_two_other_distractions() {
        let sites = ["youtube.com", "reddit.com", "x.com"];
        // Seconds at which YouTube is reminded: there from 0, away from 61 to 70, then back.
        let reminded = |away: fn(u64) -> usize| {
            let mut engine = FocusEngine::new(FocusConfig::default(), sites.map(AppRule::website).to_vec());
            (0..=200u64)
                .filter(|at| {
                    let place = sites[if (61..71).contains(at) { away(*at) } else { 0 }];
                    observe(&mut engine, &Activity::website("chrome", place), 0.0, *at).should_nudge
                })
                .collect::<Vec<_>>()
        };
        // Normal: the first at 60 s, the next once the 120 s cooldown is over.
        assert_eq!(reminded(|_| 1), [60, 180], "Reddit in between");
        assert_eq!(reminded(|at| if at < 66 { 1 } else { 2 }), [60, 180], "Reddit, then X");
        assert_eq!(reminded(|at| 1 + (at % 2) as usize), [60, 180], "back and forth between them");
    }

    #[test]
    fn a_reminder_due_as_the_distraction_changes_comes_on_the_next_one() {
        let sites = ["youtube.com", "reddit.com", "x.com"];
        for each in [1, 2, 3, 10, 20] {
            let mut engine = FocusEngine::new(FocusConfig::default(), sites.map(AppRule::website).to_vec());
            let first = (0..=200u64).find(|at| {
                let place = Activity::website("chrome", sites[(at / each % 3) as usize]);
                observe(&mut engine, &place, 0.0, *at).should_nudge
            });
            assert_eq!(first, Some(60), "another one every {each} s");
        }
        // No look for ten minutes, 10 s into YouTube: Reddit gets its own full wait.
        let mut engine = FocusEngine::new(FocusConfig::default(), sites.map(AppRule::website).to_vec());
        observe(&mut engine, &Activity::website("chrome", sites[0]), 0.0, 0);
        observe(&mut engine, &Activity::website("chrome", sites[0]), 0.0, 10);
        let reddit = observe(&mut engine, &Activity::website("chrome", sites[1]), 0.0, 610);
        assert_eq!((reddit.should_nudge, reddit.seconds_on_current_window), (false, 0));
    }

    #[test]
    fn a_place_just_made_a_distraction_gets_its_grace_from_now() {
        let mut engine = test_engine(Vec::new());
        let notes = Activity::app("Notes");
        observe(&mut engine, &notes, 0.0, 0);
        assert_eq!(observe(&mut engine, &notes, 0.0, 100).state, FocusState::Focused);

        engine.replace_rules(vec![AppRule::app("Notes")]);
        let marked = observe(&mut engine, &notes, 0.0, 101);
        assert_eq!(marked.state, FocusState::Suspicious);
        assert_eq!(marked.seconds_on_current_window, 0);
        assert!(!observe(&mut engine, &notes, 0.0, 110).should_nudge);
        assert!(observe(&mut engine, &notes, 0.0, 111).should_nudge);

        // An allowance taken back is the same arrival; one kept changes nothing.
        engine.set_exceptions(vec![AppRule::app("Notes")]);
        assert_eq!(observe(&mut engine, &notes, 0.0, 120).state, FocusState::Focused);
        engine.set_exceptions(Vec::new());
        assert_eq!(observe(&mut engine, &notes, 0.0, 121).seconds_on_current_window, 0);
        engine.replace_rules(vec![AppRule::app("Notes"), AppRule::website("reddit.com")]);
        assert_eq!(observe(&mut engine, &notes, 0.0, 125).seconds_on_current_window, 4);
    }

    #[test]
    fn nudge_cooldown_blocks_repeated_nudges() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com")]);
        let youtube = Activity::website("chrome", "youtube.com");

        assert!(!observe(&mut engine, &youtube, 0.0, 0).should_nudge);
        assert!(observe(&mut engine, &youtube, 0.0, 10).should_nudge);
        let cooled_down = observe(&mut engine, &youtube, 0.0, 12);
        assert!(!cooled_down.should_nudge);
        assert_eq!(cooled_down.next_nudge_in_seconds, Some(28));
        assert!(observe(&mut engine, &youtube, 0.0, 40).should_nudge);
    }

    #[test]
    fn a_new_distraction_speaks_with_its_card_even_inside_the_cooldown() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com"), AppRule::website("reddit.com")]);
        let youtube = Activity::website("chrome", "youtube.com");
        let reddit = Activity::website("chrome", "reddit.com");

        observe(&mut engine, &youtube, 0.0, 0);
        assert!(!observe(&mut engine, &youtube, 0.0, 9).interrupt);
        let card = observe(&mut engine, &youtube, 0.0, 10);
        assert!(card.interrupt && card.should_nudge);
        // Reddit right after: no card, no voice until its own nudge time...
        let early = observe(&mut engine, &reddit, 0.0, 15);
        assert!(!early.interrupt && !early.should_nudge);
        // ...then both together, though YouTube's nudge was only 15 s ago.
        let second = observe(&mut engine, &reddit, 0.0, 25);
        assert!(second.interrupt && second.should_nudge);
        // Staying put, the next nudge waits out the cooldown.
        assert!(!observe(&mut engine, &reddit, 0.0, 40).should_nudge);
        assert!(observe(&mut engine, &reddit, 0.0, 55).should_nudge);
    }

    #[test]
    fn moving_between_distractions_does_not_escape_the_reminder() {
        let sites = ["youtube.com", "reddit.com", "x.com"];
        let mut engine = test_engine(sites.iter().map(|site| AppRule::website(site)).collect());
        // 7 s on each in turn, a new tab for a second in between; one site alone is reminded at 10 s.
        let new_tab = Activity::app("Chrome");
        let reminded = (0..60u64).find(|at| {
            let place = if at % 8 == 7 { new_tab.clone() } else { Activity::website("chrome", sites[(*at as usize / 8) % 3]) };
            observe(&mut engine, &place, 0.0, *at).should_nudge
        });
        assert_eq!(reminded, Some(11));
    }

    #[test]
    fn looking_at_two_work_windows_does_not_restart_a_distraction() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com")]);
        let youtube = Activity::website("chrome", "youtube.com");
        observe(&mut engine, &youtube, 0.0, 0);
        observe(&mut engine, &youtube, 0.0, 8);
        observe(&mut engine, &Activity::app("Code"), 0.0, 9);
        observe(&mut engine, &Activity::app("Slack"), 0.0, 10);
        assert_eq!(observe(&mut engine, &youtube, 0.0, 11).seconds_on_current_window, 9);
        assert!(observe(&mut engine, &youtube, 0.0, 12).should_nudge);
        // Work for longer than the cooldown is a real return to work.
        observe(&mut engine, &Activity::app("Code"), 0.0, 13);
        observe(&mut engine, &Activity::app("Slack"), 0.0, 30);
        assert_eq!(observe(&mut engine, &youtube, 0.0, 50).seconds_on_current_window, 0);
    }

    #[test]
    fn time_on_a_site_since_allowed_does_not_count_toward_the_next() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com"), AppRule::website("reddit.com")]);
        observe(&mut engine, &Activity::website("chrome", "youtube.com"), 0.0, 0);
        observe(&mut engine, &Activity::website("chrome", "youtube.com"), 0.0, 9);
        observe(&mut engine, &Activity::app("Code"), 0.0, 10);
        engine.set_exceptions(vec![AppRule::website("youtube.com")]);
        assert_eq!(observe(&mut engine, &Activity::website("chrome", "reddit.com"), 0.0, 12).seconds_on_current_window, 0);
    }

    #[test]
    fn a_long_break_gives_the_next_distraction_its_full_wait() {
        let sites = vec![AppRule::website("youtube.com"), AppRule::website("reddit.com")];
        let youtube = Activity::website("chrome", "youtube.com");
        let reddit = Activity::website("chrome", "reddit.com");
        // 8 s on YouTube, then a break of 5 or 600 s (a pause, Supervisor in front), then Reddit.
        for (back, waited) in [(13, 8), (608, 0)] {
            let mut engine = test_engine(sites.clone());
            observe(&mut engine, &youtube, 0.0, 0);
            observe(&mut engine, &youtube, 0.0, 8);
            engine.hold(Duration::from_secs(8));
            assert_eq!(observe(&mut engine, &reddit, 0.0, back).seconds_on_current_window, waited);
        }
    }

    #[test]
    fn time_spent_muted_brings_no_reminder_the_moment_another_site_opens() {
        let mut engine = test_engine(vec![AppRule::website("youtube.com"), AppRule::website("reddit.com")]);
        engine.set_muted(true);
        observe(&mut engine, &Activity::website("chrome", "youtube.com"), 0.0, 0);
        observe(&mut engine, &Activity::website("chrome", "youtube.com"), 0.0, 40);
        observe(&mut engine, &Activity::app("Code"), 0.0, 41);
        engine.set_muted(false);
        let reddit = Activity::website("chrome", "reddit.com");
        assert!(!observe(&mut engine, &reddit, 0.0, 45).should_nudge);
        assert!(observe(&mut engine, &reddit, 0.0, 55).should_nudge);
    }

    fn test_engine(rules: Vec<AppRule>) -> FocusEngine {
        FocusEngine::new(
            FocusConfig {
                distracted_after_seconds: 5,
                nudge_after_seconds: 10,
                nudge_cooldown_seconds: 30,
            },
            rules,
        )
    }

    fn observe(engine: &mut FocusEngine, activity: &Activity, idle_seconds: f64, at: u64) -> FocusSnapshot {
        let sample = ActivitySample {
            captured_at: "2026-08-12T00:00:00Z".to_string(),
            app_name: activity.app_id.clone(),
            app_label: activity.app_label.clone(),
            process_path: format!("/Applications/{}.app", activity.app_id),
            app_identity: String::new(),
            app_key: None,
            process_id: 42,
            window_title: None,
            window_id: "window-1".to_string(),
            bounds: Bounds { x: 0.0, y: 0.0, width: 1440.0, height: 900.0 },
            idle_seconds: Some(idle_seconds),
            permissions: CapturePermissions { screen_recording: PermissionState::Granted, accessibility: PermissionState::NotRequired },
            shell_surface: false,
            browser: None,
        };
        engine.record_sample(&sample, activity, Duration::from_secs(at))
    }

    #[test]
    fn an_unseen_app_typed_in_lower_case_is_caught_by_its_name() {
        let mut whatsapp = Activity::app("WhatsApp");
        whatsapp.app_id = "whatsapp.root".into();
        whatsapp.key = "whatsapp.root".into();
        let none = Default::default();
        assert!(AppRule::app_from_input_with_apps("whatsapp", &none).unwrap().matches(&whatsapp));
        assert!(AppRule::from_input_with_apps("whatsapp", &none).unwrap().matches(&whatsapp));
        // Nor does a name in a script without capitals read as a key.
        let mut wechat = Activity::app("微信");
        wechat.app_id = "weixin".into();
        wechat.key = "weixin".into();
        assert!(AppRule::app_from_input_with_apps("微信", &none).unwrap().matches(&wechat));
        assert!(AppRule::from_input_with_apps("微信", &none).unwrap().matches(&wechat));
    }
}
