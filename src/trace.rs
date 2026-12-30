use serde_json::{Value, json};
use std::{
    env,
    fs::{File, OpenOptions, create_dir_all},
    io::{BufWriter, Write},
    path::PathBuf,
    sync::{Mutex, OnceLock},
    time::{Instant, SystemTime, UNIX_EPOCH},
};

struct WriterState {
    file: BufWriter<File>,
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
            create_dir_all(&dir_path).ok()?;
            let path = dir_path.join(format!("cli-{}.jsonl", std::process::id()));
            let file = OpenOptions::new()
                .create(true)
                .append(true)
                .open(path)
                .ok()?;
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
    let line = json!({
        "cat": cat,
        "name": name,
        "ts_us": ts_us,
        "dur_us": dur_us,
        "pid": std::process::id(),
        "tid": 0,
        "args": args,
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
