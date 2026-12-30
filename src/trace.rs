use regex::Regex;
use serde_json::{Map, Value, json};
use std::{
    env,
    fs::{self, File, OpenOptions},
    io::{BufWriter, Write},
    path::PathBuf,
    sync::{Mutex, OnceLock},
    time::{Instant, SystemTime, UNIX_EPOCH},
};

struct WriterState {
    file: BufWriter<File>,
}

static REDACTIONS: OnceLock<Vec<String>> = OnceLock::new();

fn parse_redactions(contents: &str) -> Vec<String> {
    let mut secrets: Vec<String> = contents
        .lines()
        .map(|line| line.trim_end_matches('\r'))
        .filter(|line| !line.is_empty())
        .map(str::to_owned)
        .collect();
    secrets.sort_by_key(|s| std::cmp::Reverse(s.len()));
    secrets
}

pub fn configure_redactions(contents: &str) {
    let _ = REDACTIONS.set(parse_redactions(contents));
}

fn redactions() -> &'static [String] {
    REDACTIONS
        .get_or_init(|| {
            let Some(path) = env::var_os("PINBALL_REDACT_FILE") else {
                return Vec::new();
            };
            if path.is_empty() {
                return Vec::new();
            }
            fs::read_to_string(path)
                .map(|contents| parse_redactions(&contents))
                .unwrap_or_default()
        })
        .as_slice()
}

fn url_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"https?://[^\s"'<>]+"#).expect("valid URL regex"))
}

fn sanitize_url(raw: &str) -> String {
    let Some(scheme_end) = raw.find("://") else {
        return "[URL]".to_owned();
    };
    let scheme = &raw[..scheme_end + 3];
    let rest = &raw[scheme_end + 3..];
    let path_or_end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
    let authority = &rest[..path_or_end];
    let host = match authority.rfind('@') {
        Some(idx) => &authority[idx + 1..],
        None => authority,
    };
    let tail = &rest[path_or_end..];
    let path_end = tail.find(['?', '#']).unwrap_or(tail.len());
    let path = &tail[..path_end];
    format!("{scheme}{host}{path}")
}

fn strip_query_and_fragment(raw: &str) -> &str {
    match raw.find(['?', '#']) {
        Some(idx) => &raw[..idx],
        None => raw,
    }
}

pub fn redact_str(value: &str, secrets: &[String]) -> String {
    let mut out = value.to_owned();
    for secret in secrets {
        if !secret.is_empty() {
            out = out.replace(secret.as_str(), "[REDACTED]");
        }
    }
    out.retain(|c| {
        let code = c as u32;
        !(code <= 0x08 || (0x0b..=0x1f).contains(&code) || code == 0x7f)
    });
    if out.contains("http://") || out.contains("https://") {
        out = url_regex()
            .replace_all(&out, |caps: &regex::Captures<'_>| sanitize_url(&caps[0]))
            .into_owned();
    }
    out
}

pub fn redact_value(value: Value, secrets: &[String]) -> Value {
    match value {
        Value::String(s) => Value::String(redact_str(&s, secrets)),
        Value::Array(items) => Value::Array(
            items
                .into_iter()
                .map(|item| redact_value(item, secrets))
                .collect(),
        ),
        Value::Object(map) => {
            let mut clean = Map::with_capacity(map.len());
            for (k, v) in map {
                let is_url_field = matches!(k.to_ascii_lowercase().as_str(), "path" | "url");
                let clean_key = redact_str(&k, secrets);
                let clean_val = match v {
                    Value::String(s) => {
                        let redacted = redact_str(&s, secrets);
                        if is_url_field {
                            Value::String(strip_query_and_fragment(&redacted).to_owned())
                        } else {
                            Value::String(redacted)
                        }
                    }
                    other => redact_value(other, secrets),
                };
                clean.insert(clean_key, clean_val);
            }
            Value::Object(clean)
        }
        other => other,
    }
}

fn open_trace_file(dir_path: &PathBuf) -> Option<File> {
    let mut builder = fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(dir_path).ok()?;
    let path = dir_path.join(format!("cli-{}.jsonl", std::process::id()));
    let mut options = OpenOptions::new();
    options.create(true).append(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    options.open(path).ok()
}

fn state() -> Option<&'static Mutex<WriterState>> {
    static STATE: OnceLock<Option<Mutex<WriterState>>> = OnceLock::new();
    STATE
        .get_or_init(|| {
            let dir = env::var_os("PINBALL_TRACE_DIR")?;
            if dir.is_empty() {
                return None;
            }
            let dir_path = PathBuf::from(dir);
            let file = open_trace_file(&dir_path)?;
            Some(Mutex::new(WriterState {
                file: BufWriter::new(file),
            }))
        })
        .as_ref()
}

pub fn enabled() -> bool {
    state().is_some()
}

pub fn now_us() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_micros() as u64)
        .unwrap_or(0)
}

pub fn record(cat: &str, name: &str, ts_us: u64, dur_us: u64, args: Value) {
    let Some(lock) = state() else {
        return;
    };
    let secrets = redactions();
    let line = json!({
        "cat": redact_str(cat, secrets),
        "name": redact_str(name, secrets),
        "ts_us": ts_us,
        "dur_us": dur_us,
        "pid": std::process::id(),
        "tid": 0,
        "args": redact_value(args, secrets),
    });
    if let Ok(mut guard) = lock.lock() {
        let _ = writeln!(guard.file, "{line}");
        let _ = guard.file.flush();
    }
}

pub struct Span {
    cat: &'static str,
    name: &'static str,
    ts_us: u64,
    start: Instant,
    args: Value,
}

impl Span {
    pub fn start(cat: &'static str, name: &'static str, args: Value) -> Option<Self> {
        if !enabled() {
            return None;
        }
        Some(Self {
            cat,
            name,
            ts_us: now_us(),
            start: Instant::now(),
            args,
        })
    }

    pub fn set_arg(&mut self, key: &str, value: Value) {
        if let Some(obj) = self.args.as_object_mut() {
            obj.insert(key.to_owned(), value);
        }
    }
}

impl Drop for Span {
    fn drop(&mut self) {
        let dur_us = self.start.elapsed().as_micros() as u64;
        record(
            self.cat,
            self.name,
            self.ts_us,
            dur_us,
            std::mem::take(&mut self.args),
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn redacts_secrets_longest_first_and_sanitizes_urls_and_controls() {
        let secrets = parse_redactions("tok\ntok-secret-123\nmy-branch\n");
        let input = json!({
            "test": "Login with tok-secret-123 and tok\u{0007}",
            "branch": "my-branch",
            "url": "https://user:pass@example.com:8443/api/items?key=abc#frag",
            "path": "/signin?session=xyz#top",
            "nested": ["http://localhost:8080/ok?a=1", { "tok": "val" }],
        });
        let cleaned = redact_value(input, &secrets);
        assert_eq!(cleaned["test"], "Login with [REDACTED] and [REDACTED]");
        assert_eq!(cleaned["branch"], "[REDACTED]");
        assert_eq!(cleaned["url"], "https://example.com:8443/api/items");
        assert_eq!(cleaned["path"], "/signin");
        assert_eq!(cleaned["nested"][0], "http://localhost:8080/ok");
        assert_eq!(cleaned["nested"][1]["[REDACTED]"], "val");
    }

    #[test]
    fn redacts_secret_even_when_embedded_in_url_query_or_path() {
        let secrets = parse_redactions("super-secret-path\n");
        assert_eq!(
            redact_str("https://user:pw@host/super-secret-path?foo=bar", &secrets),
            "https://host/[REDACTED]"
        );
    }
}
