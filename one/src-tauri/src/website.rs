//! Website identity: which site a browser address belongs to, and what to call it.
//! Pure and platform-free; capture code only supplies the address text.

use std::net::{IpAddr, Ipv4Addr};
use url::{Host, Url};

/// One row for localhost, private IPs, and intranet names.
const LOCAL_NETWORK: &str = "local-network";

/// Windows exe stems and macOS app names, lowercased. Thorium is a book app, not a browser.
const BROWSERS: &[&str] = &[
    "chrome",
    "chromium",
    "msedge",
    "firefox",
    "brave",
    "opera",
    "vivaldi",
    "arc",
    "google chrome",
    "microsoft edge",
    "brave browser",
    "safari",
    // The other builds macOS names by their own app names (on Windows they share an exe).
    "google chrome beta",
    "google chrome dev",
    "google chrome canary",
    "microsoft edge beta",
    "microsoft edge dev",
    "microsoft edge canary",
    "brave browser beta",
    "brave browser nightly",
    "firefox developer edition",
    "firefox nightly",
    "safari technology preview",
    "opera gx",
    // Zen is Firefox underneath: zen.exe on Windows, "Zen Browser" on macOS.
    "zen",
    "zen browser",
    "orion",
    "duckduckgo",
    // Firefox forks, by the same name on Windows (librewolf.exe) and macOS.
    "librewolf",
    "waterfox",
    "floorp",
];

/// Browser New Tab titles, after the browser-name suffix is stripped. Safari calls it Start Page.
const NEW_TAB_TITLES: &[&str] = &["new tab", "start page"];

/// Schemes a browser shows for its own pages.
const BROWSER_PAGE_SCHEMES: &[&str] = &[
    "about",
    "chrome",
    "chrome-search",
    "chrome-untrusted",
    "edge",
    "brave",
    "opera",
    "vivaldi",
    "arc",
];

/// Non-web addresses: shown under the browser, never as a website.
const LOCAL_SCHEMES: &[&str] = &[
    "file",
    "data",
    "blob",
    "view-source",
    "chrome-extension",
    "extension",
    "moz-extension",
    "devtools",
];

/// Other domains that are the same site.
const ALIASES: &[(&str, &str)] = &[
    ("youtu.be", "youtube.com"),
    ("twitter.com", "x.com"),
    ("redd.it", "reddit.com"),
    ("fb.com", "facebook.com"),
];

/// Hand-verified labels. A title can name one of these sites only by the whole label.
/// Names people mostly use as desktop apps (Slack, Discord, Spotify) stay out, so a bare
/// "Spotify" rule means the app.
const SITES: &[(&str, &str)] = &[
    ("github.com", "GitHub"),
    ("stackoverflow.com", "Stack Overflow"),
    ("docs.google.com", "Google Docs"),
    ("drive.google.com", "Google Drive"),
    ("chatgpt.com", "ChatGPT"),
    ("wikipedia.org", "Wikipedia"),
    ("mail.google.com", "Gmail"),
    ("linkedin.com", "LinkedIn"),
    ("youtube.com", "YouTube"),
    ("netflix.com", "Netflix"),
    ("twitch.tv", "Twitch"),
    ("tiktok.com", "TikTok"),
    ("instagram.com", "Instagram"),
    ("reddit.com", "Reddit"),
    ("facebook.com", "Facebook"),
    ("x.com", "X"),
];

/// Names for display only. Unlike `SITES`, these never identify a site from a window title or a
/// typed word: "Max" or "Hulu" in a title is too often something else.
const NAMES_ONLY: &[(&str, &str)] = &[
    ("hulu.com", "Hulu"),
    ("disneyplus.com", "Disney+"),
    ("max.com", "Max"),
    ("primevideo.com", "Prime Video"),
    ("pinterest.com", "Pinterest"),
    ("snapchat.com", "Snapchat"),
];

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Address {
    Website(String),
    BrowserPage,
    Local,
    /// Search text, a partial entry, or anything else that is not a committed address.
    NotAddress,
}

/// `chrome#2` (a second Chrome install, such as Canary) is a browser too.
pub fn is_browser(app_id: &str) -> bool {
    BROWSERS.contains(&crate::app_identity::stem(app_id))
}

/// Edge puts the profile's name after the page's ("New tab - Work"), so the first part decides.
pub fn is_new_tab_title(title: &str) -> bool {
    let page = title.split(" - ").next().unwrap_or(title);
    NEW_TAB_TITLES.iter().any(|known| page.trim().eq_ignore_ascii_case(known))
}

pub fn classify_address(text: &str) -> Address {
    let text = text.trim();
    // Only the host tells search words from an address: Firefox shows a %20 after it as a space.
    // A scheme is only what the text begins with: a query can hold a whole address of its own.
    let after_scheme = text.split_once("://").filter(|(scheme, _)| !scheme.contains([':', '/', '?', '#'])).map(|(_, rest)| rest);
    let host = after_scheme.unwrap_or(text).split(['/', '?', '#']).next().unwrap_or("");
    if text.is_empty() || host.chars().any(char::is_whitespace) {
        return Address::NotAddress;
    }
    // Address bars often hide the scheme ("github.com/openai"). `localhost:3000` must not be
    // read as a "localhost" scheme, so only known schemes are taken as written.
    let parsed = Url::parse(text).ok();
    // A browser page with a scheme not listed ("favorites://", a new browser's own) is still
    // the browser's own page, not a site.
    if let Some(url) = parsed.as_ref().filter(|url| !is_known_scheme(url.scheme()) && after_scheme.is_some()) {
        if !matches!(url.scheme(), "http" | "https") {
            return Address::BrowserPage;
        }
    }
    let parsed = parsed.filter(|url| is_known_scheme(url.scheme()));
    let (url, typed_without_scheme) = match parsed {
        Some(url) => (url, false),
        // A login before the host is an email address ("mailto:x@gmail.com" reads as user
        // "mailto" on gmail.com), not a site.
        None => match Url::parse(&format!("https://{text}")) {
            Ok(url) if url.username().is_empty() && url.password().is_none() => (url, true),
            _ => return Address::NotAddress,
        },
    };

    match url.scheme() {
        "http" | "https" => {}
        scheme if BROWSER_PAGE_SCHEMES.contains(&scheme) => return Address::BrowserPage,
        _ => return Address::Local,
    }
    let Some(parsed_host) = url.host() else {
        return Address::NotAddress;
    };
    if typed_without_scheme && !looks_like_host(&parsed_host, host) {
        return Address::NotAddress;
    }
    let key = site_key(parsed_host);
    // Amazon's shops stream Prime Video from their own addresses, sometimes after a language
    // ("/-/en/gp/video").
    let mut path = url.path().trim_start_matches('/').split('/');
    if key.starts_with("amazon.") && path.clone().next() == Some("-") {
        path.nth(1);
    }
    if key.starts_with("amazon.") && path.next() == Some("gp") && path.next() == Some("video") {
        return Address::Website("primevideo.com".to_string());
    }
    Address::Website(key)
}

/// Rule input: an address, a host, or a verified site name. `None` means it is not a website.
pub fn website_from_input(text: &str) -> Option<String> {
    match classify_address(text) {
        Address::Website(key) => Some(key),
        _ => site_for_label(text).map(str::to_string),
    }
}

pub fn site_label(key: &str) -> String {
    if key == LOCAL_NETWORK {
        return "Local network".to_string();
    }
    preset_names()
        .find(|(site, _)| *site == key)
        .map(|(_, label)| label.to_string())
        .unwrap_or_else(|| key.to_string())
}

/// The built-in names, for sites the user has not named.
fn preset_names() -> impl Iterator<Item = (&'static str, &'static str)> {
    SITES.iter().chain(NAMES_ONLY).copied()
}

pub fn preset_name_map() -> std::collections::HashMap<String, String> {
    preset_names().map(|(key, label)| (key.to_string(), label.to_string())).collect()
}

/// Fallback when the address cannot be read: one outer title segment must equal a verified
/// site label. Two brand-like ends, or none, mean the site is unknown.
pub fn site_from_title(title: &str) -> Option<&'static str> {
    let title = title.trim();
    let Some((first, last)) = outer_segments(title) else {
        return site_for_label(title);
    };
    match (site_for_label(first), site_for_label(last)) {
        (Some(site), None) | (None, Some(site)) => Some(site),
        _ => None,
    }
}

fn outer_segments(title: &str) -> Option<(&str, &str)> {
    const SEPARATORS: &[&str] = &[" - ", " — ", " – ", " | "];
    let first_end = SEPARATORS.iter().filter_map(|sep| title.find(sep)).min()?;
    let last_start = SEPARATORS
        .iter()
        .filter_map(|sep| title.rfind(sep).map(|at| at + sep.len()))
        .max()?;
    Some((&title[..first_end], &title[last_start..]))
}

fn site_for_label(text: &str) -> Option<&'static str> {
    let text = text.trim();
    // One- and two-letter labels ("X") are too easily ordinary words.
    if text.chars().count() < 3 {
        return None;
    }
    SITES
        .iter()
        .find(|(_, label)| label.eq_ignore_ascii_case(text))
        .map(|(site, _)| *site)
}

fn is_known_scheme(scheme: &str) -> bool {
    matches!(scheme, "http" | "https")
        || BROWSER_PAGE_SCHEMES.contains(&scheme)
        || LOCAL_SCHEMES.contains(&scheme)
}

/// `typed` is the host as it was written, port included.
fn looks_like_host(host: &Host<&str>, typed: &str) -> bool {
    match host {
        // "Discord.exe", copied from Task Manager, is a program.
        Host::Domain(domain) => (domain.contains('.') && !domain.ends_with(".exe")) || *domain == "localhost",
        // A lone number is an IP address to a URL ("2048" is 0.0.8.0), but nobody means it as one.
        Host::Ipv4(_) => typed.split(':').next().is_some_and(|ip| ip.parse::<Ipv4Addr>().is_ok()),
        Host::Ipv6(_) => true,
    }
}

fn site_key(host: Host<&str>) -> String {
    match host {
        Host::Ipv4(ip) => ip_key(IpAddr::V4(ip)),
        Host::Ipv6(ip) => ip_key(IpAddr::V6(ip)),
        Host::Domain(domain) => {
            let domain = domain.trim_end_matches('.');
            if is_local_name(domain) {
                return LOCAL_NETWORK.to_string();
            }
            let site = psl::domain_str(domain).unwrap_or(domain);
            // Google's subdomains are products of their own (Gmail, Docs, News, Play): a rule on
            // one must not catch Search. Every other subdomain joins its site.
            if site == "google.com" && domain != "www.google.com" {
                return domain.to_string();
            }
            ALIASES
                .iter()
                .find(|(alias, _)| *alias == site)
                .map_or(site, |(_, canonical)| canonical)
                .to_string()
        }
    }
}

fn is_local_name(domain: &str) -> bool {
    const LOCAL_SUFFIXES: &[&str] = &[".localhost", ".local", ".lan", ".internal", ".home.arpa"];
    domain == "localhost"
        || !domain.contains('.')
        || LOCAL_SUFFIXES.iter().any(|suffix| domain.ends_with(suffix))
}

fn ip_key(ip: IpAddr) -> String {
    let local = match ip {
        IpAddr::V4(ip) => ip.is_private() || ip.is_loopback() || ip.is_link_local(),
        IpAddr::V6(ip) => ip.is_loopback() || ip.is_unique_local() || ip.is_unicast_link_local(),
    };
    if local {
        LOCAL_NETWORK.to_string()
    } else {
        ip.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn site(text: &str) -> Address {
        Address::Website(text.to_string())
    }

    #[test]
    fn a_browser_scheme_not_listed_is_the_browser_itself() {
        assert_eq!(classify_address("favorites://"), Address::BrowserPage);
        assert_eq!(classify_address("orion://settings"), Address::BrowserPage);
        // Not a scheme: a host with a port stays a site.
        assert_eq!(classify_address("localhost:3000"), site(LOCAL_NETWORK));
        assert!(is_browser("google chrome canary"));
        assert!(is_browser("safari technology preview"));
        // Zen's exe stem on Windows; without it every site opened in Zen counts as work.
        assert!(is_browser("zen"));
        for fork in ["librewolf", "waterfox", "floorp"] {
            assert!(is_browser(fork), "{fork}");
        }
        assert!(!is_browser("thorium"));
    }

    #[test]
    fn all_pages_on_a_site_share_its_key() {
        assert_eq!(classify_address("github.com/openai/codex/issues/42"), site("github.com"));
        assert_eq!(classify_address("https://github.com/openai/codex/pulls"), site("github.com"));
        assert_eq!(classify_address("https://www.youtube.com/watch?v=1"), site("youtube.com"));
        assert_eq!(classify_address("m.youtube.com"), site("youtube.com"));
        assert_eq!(classify_address("HTTPS://YouTube.com./feed"), site("youtube.com"));
    }

    #[test]
    fn registrable_domain_comes_from_the_suffix_list() {
        assert_eq!(classify_address("news.bbc.co.uk/sport"), site("bbc.co.uk"));
        assert_eq!(classify_address("alice.github.io/blog"), site("alice.github.io"));
    }

    #[test]
    fn alternate_domains_join_their_site() {
        assert_eq!(classify_address("https://youtu.be/abc"), site("youtube.com"));
        assert_eq!(classify_address("twitter.com/someone"), site("x.com"));
    }

    #[test]
    fn prime_video_on_amazon_is_prime_video() {
        assert_eq!(classify_address("https://www.amazon.com/gp/video/storefront"), site("primevideo.com"));
        assert_eq!(classify_address("amazon.co.uk/gp/video/detail/B0?ref=x"), site("primevideo.com"));
        assert_eq!(classify_address("amazon.de/gp/video"), site("primevideo.com"));
        // A shop read in another language.
        assert_eq!(classify_address("https://www.amazon.de/-/en/gp/video/storefront"), site("primevideo.com"));
        assert_eq!(classify_address("https://www.amazon.com/gp/videogames"), site("amazon.com"));
        assert_eq!(classify_address("amazon.com/s?k=/gp/video/"), site("amazon.com"));
        assert_eq!(classify_address("example.com/gp/video/"), site("example.com"));
    }

    #[test]
    fn distinct_google_products_stay_separate() {
        assert_eq!(classify_address("mail.google.com/mail/u/0"), site("mail.google.com"));
        assert_eq!(classify_address("docs.google.com/document/d/1"), site("docs.google.com"));
        assert_eq!(classify_address("drive.google.com"), site("drive.google.com"));
        assert_eq!(classify_address("www.google.com/search?q=x"), site("google.com"));
        assert_eq!(site_label("mail.google.com"), "Gmail");
    }

    #[test]
    fn a_google_product_as_a_distraction_leaves_search_alone() {
        assert_eq!(website_from_input("news.google.com").as_deref(), Some("news.google.com"));
        assert_eq!(classify_address("play.google.com/store/games"), site("play.google.com"));
        assert_eq!(classify_address("google.com/search?q=x"), site("google.com"));
        assert_eq!(classify_address("https://www.google.com/maps"), site("google.com"));
    }

    #[test]
    fn local_and_ip_hosts_are_explicit() {
        assert_eq!(classify_address("localhost:1420"), site(LOCAL_NETWORK));
        assert_eq!(classify_address("http://192.168.1.10/admin"), site(LOCAL_NETWORK));
        assert_eq!(classify_address("http://intranet/wiki"), site(LOCAL_NETWORK));
        assert_eq!(classify_address("http://[::1]:8080"), site(LOCAL_NETWORK));
        assert_eq!(classify_address("http://8.8.8.8"), site("8.8.8.8"));
    }

    #[test]
    fn an_address_inside_the_query_does_not_change_the_site() {
        assert_eq!(classify_address("localhost:3000/login?next=http://localhost:3000/a"), site(LOCAL_NETWORK));
        assert_eq!(classify_address("example.com:8080/?u=https://a.b/c"), site("example.com"));
        assert_eq!(classify_address("example.com/?u=https://foo bar/x"), site("example.com"));
        assert_eq!(classify_address("https://example.com/?u=https://foo bar/x"), site("example.com"));
        assert_eq!(classify_address("orion://open?u=https://a.b/c"), Address::BrowserPage);
    }

    #[test]
    fn internationalized_hosts_use_one_form() {
        assert_eq!(
            classify_address("https://bücher.de/x"),
            classify_address("https://xn--bcher-kva.de/y")
        );
    }

    #[test]
    fn browser_pages_and_non_web_addresses_are_not_websites() {
        assert_eq!(classify_address("chrome://history"), Address::BrowserPage);
        assert_eq!(classify_address("edge://settings/profiles"), Address::BrowserPage);
        assert_eq!(classify_address("about:preferences"), Address::BrowserPage);
        assert_eq!(classify_address("file:///C:/Users/me/notes.html"), Address::Local);
        assert_eq!(classify_address("data:text/html,hi"), Address::Local);
        assert_eq!(classify_address("chrome-extension://abc/popup.html"), Address::Local);
    }

    #[test]
    fn typed_search_text_is_not_an_address() {
        assert_eq!(classify_address("how to center a div"), Address::NotAddress);
        assert_eq!(classify_address("github"), Address::NotAddress);
        assert_eq!(classify_address(""), Address::NotAddress);
    }

    #[test]
    fn a_bare_number_is_not_an_address() {
        for number in ["2048", "3.14", "2048/", "127.1"] {
            assert_eq!(classify_address(number), Address::NotAddress, "{number}");
        }
        assert_eq!(classify_address("8.8.8.8"), site("8.8.8.8"));
        assert_eq!(classify_address("8.8.8.8:8080/x"), site("8.8.8.8"));
        assert_eq!(classify_address("192.168.1.10/admin"), site(LOCAL_NETWORK));
        // Written out as an address, it is one.
        assert_eq!(classify_address("http://2048/"), site("0.0.8.0"));
        // So the game can be added by its name.
        let game = crate::focus::AppRule::app_from_input_with_apps("2048", &Default::default()).unwrap();
        assert_eq!((game.target, game.value.as_str()), (crate::focus::RuleTarget::App, "2048"));
    }

    #[test]
    fn program_names_and_email_addresses_are_not_sites() {
        assert_eq!(classify_address("Discord.exe"), Address::NotAddress);
        assert_eq!(classify_address("mailto:x@gmail.com"), Address::NotAddress);
        assert_eq!(classify_address("x@gmail.com"), Address::NotAddress);
        assert_eq!(website_from_input("mailto:x@gmail.com"), None);
    }

    #[test]
    fn title_fallback_needs_one_whole_verified_outer_segment() {
        assert_eq!(site_from_title("Issue #42 - GitHub"), Some("github.com"));
        assert_eq!(site_from_title("GitHub"), Some("github.com"));
        assert_eq!(site_from_title("Article - Something"), None);
        assert_eq!(site_from_title("GitHub Actions - Docs"), None);
        assert_eq!(site_from_title("YouTube - GitHub"), None);
        assert_eq!(site_from_title("Dashboard"), None);
        assert_eq!(site_from_title("Post / X"), None);
    }

    #[test]
    fn rule_input_accepts_addresses_and_verified_names() {
        assert_eq!(website_from_input("YouTube").as_deref(), Some("youtube.com"));
        assert_eq!(website_from_input("https://www.reddit.com/r/rust").as_deref(), Some("reddit.com"));
        assert_eq!(website_from_input("Spotify"), None);
        assert_eq!(website_from_input("spotify.com").as_deref(), Some("spotify.com"));
    }

    #[test]
    fn a_space_after_the_host_is_still_an_address() {
        // Firefox shows a single %20 as a space.
        let site = |key: &str| Address::Website(key.to_string());
        assert_eq!(classify_address("x.com/search?q=funny cats&src=typed_query"), site("x.com"));
        assert_eq!(classify_address("https://www.tiktok.com/search?q=funny cats"), site("tiktok.com"));
        assert_eq!(classify_address("file:///C:/My notes/a.html"), Address::Local);
        assert_eq!(classify_address("how to/center a div"), Address::NotAddress);
        assert_eq!(classify_address("reddit.com best memes"), Address::NotAddress);
    }
}
