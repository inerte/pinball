use anyhow::{Context, Result, bail};
use serde_json::{Value, json};
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::Command,
};

pub fn project_config(root: &Path) -> Result<toml::Table> {
    let path = root.join("pinball.toml");
    if path.exists() {
        Ok(fs::read_to_string(path)?.parse()?)
    } else {
        Ok(toml::Table::new())
    }
}

pub fn parse_mocks_config(root: &Path, config: &toml::Table) -> Result<Option<Value>> {
    let Some(raw) = config.get("mocks") else {
        return Ok(None);
    };
    let table = raw
        .as_table()
        .context("pinball.toml: [mocks] must be a table")?;
    for key in table.keys() {
        if !matches!(key.as_str(), "dir" | "guest_port" | "services") {
            bail!("pinball.toml: unknown [mocks] key {key:?}");
        }
    }
    let dir_str = match table.get("dir") {
        None => "mocks/cassettes",
        Some(value) => value
            .as_str()
            .filter(|s| !s.is_empty())
            .context("pinball.toml: [mocks].dir must be a nonempty relative path string")?,
    };
    let dir_path = Path::new(dir_str);
    if dir_path.is_absolute()
        || dir_path
            .components()
            .any(|c| matches!(c, std::path::Component::ParentDir))
    {
        bail!("pinball.toml: [mocks].dir must be a relative path inside the project root");
    }
    let guest_port = match table.get("guest_port") {
        None => 9300_u64,
        Some(value) => value
            .as_integer()
            .filter(|n| (1..=65535).contains(n))
            .context("pinball.toml: [mocks].guest_port must be between 1 and 65535")?
            as u64,
    };
    let mut services = serde_json::Map::new();
    if let Some(raw_services) = table.get("services") {
        let services_table = raw_services
            .as_table()
            .context("pinball.toml: [mocks.services] must be a table")?;
        for (name, raw_service) in services_table {
            let valid_name = !name.is_empty()
                && name.as_bytes()[0].is_ascii_alphanumeric()
                && name.bytes().all(|b| {
                    b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-' || b == b'_'
                });
            if !valid_name {
                bail!(
                    "pinball.toml: invalid mock service name {name:?} (use lowercase letters, digits, '-' or '_')"
                );
            }
            let service = raw_service.as_table().with_context(|| {
                format!("pinball.toml: [mocks.services.{name}] must be a table")
            })?;
            for key in service.keys() {
                if !matches!(
                    key.as_str(),
                    "upstream" | "upstream_headers" | "redact_headers"
                ) {
                    bail!("pinball.toml: unknown key {key:?} in [mocks.services.{name}]");
                }
            }
            let mut entry = serde_json::Map::new();
            if let Some(raw_upstream) = service.get("upstream") {
                let upstream = raw_upstream.as_str().with_context(|| {
                    format!("pinball.toml: [mocks.services.{name}].upstream must be a string")
                })?;
                if !upstream.starts_with("http://") && !upstream.starts_with("https://") {
                    bail!(
                        "pinball.toml: [mocks.services.{name}].upstream must start with http:// or https://"
                    );
                }
                entry.insert("upstream".into(), json!(upstream));
            }
            if let Some(raw_headers) = service.get("upstream_headers") {
                let headers = raw_headers.as_table().with_context(|| {
                    format!(
                        "pinball.toml: [mocks.services.{name}].upstream_headers must be a table"
                    )
                })?;
                let mut map = serde_json::Map::new();
                for (k, v) in headers {
                    let s = v.as_str().with_context(|| {
                        format!(
                            "pinball.toml: [mocks.services.{name}].upstream_headers.{k} must be a string"
                        )
                    })?;
                    map.insert(k.clone(), json!(s));
                }
                entry.insert("upstream_headers".into(), Value::Object(map));
            }
            if let Some(raw_redact) = service.get("redact_headers") {
                let redact = raw_redact.as_array().with_context(|| {
                    format!("pinball.toml: [mocks.services.{name}].redact_headers must be an array")
                })?;
                let mut list = Vec::with_capacity(redact.len());
                for item in redact {
                    let s = item.as_str().with_context(|| {
                        format!(
                            "pinball.toml: [mocks.services.{name}].redact_headers entries must be strings"
                        )
                    })?;
                    list.push(json!(s));
                }
                entry.insert("redact_headers".into(), Value::Array(list));
            }
            services.insert(name.clone(), Value::Object(entry));
        }
    }
    Ok(Some(json!({
        "dir": root.join(dir_path),
        "guest_host": "10.0.2.100",
        "guest_port": guest_port,
        "services": services,
    })))
}

pub fn validate_mocks_in_ir(config: &toml::Table, ir: &Value) -> Result<()> {
    let parsed = parse_mocks_config(Path::new("."), config)?;
    let services = parsed
        .as_ref()
        .and_then(|v| v.get("services"))
        .and_then(Value::as_object);
    fn check_node(value: &Value, services: Option<&serde_json::Map<String, Value>>) -> Result<()> {
        if let Some(op) = value.get("op").and_then(Value::as_str)
            && op.starts_with("mock.")
        {
            let Some(declared) = services else {
                bail!("{op} requires [mocks] configuration in pinball.toml");
            };
            if let Some(service) = value.get("service").and_then(Value::as_str)
                && !declared.contains_key(service)
            {
                bail!("{op} references undeclared mock service {service:?}");
            }
        }
        if let Some(obj) = value.as_object() {
            for item in obj.values() {
                check_node(item, services)?;
            }
        } else if let Some(arr) = value.as_array() {
            for item in arr {
                check_node(item, services)?;
            }
        }
        Ok(())
    }
    if let Some(branches) = ir.get("branches").and_then(Value::as_object) {
        for branch in branches.values() {
            check_node(&branch["groups"], services)?;
        }
    }
    if let Some(tests) = ir.get("tests").and_then(Value::as_array) {
        for test in tests {
            check_node(&test["groups"], services)?;
        }
    }
    Ok(())
}

pub fn validate_environment_config(config: &toml::Table) -> Result<()> {
    if config.get("fixture").is_some() {
        bail!("pinball.toml: fixture is no longer supported; configure [environment.qemu]");
    }
    if let Some(other) = config
        .get("environment")
        .and_then(|v| v.get("provider"))
        .and_then(toml::Value::as_str)
        && other != "qemu"
    {
        bail!(
            "pinball.toml: unsupported environment.provider {other:?}; Pinball uses QEMU snapshot environments"
        );
    }
    if let Some(share) = config
        .get("environment")
        .and_then(|v| v.get("qemu"))
        .and_then(|v| v.get("share_snapshots_across_devices"))
        && !share.is_bool()
    {
        bail!("pinball.toml: environment.qemu.share_snapshots_across_devices must be a boolean");
    }
    parse_mocks_config(Path::new("."), config)?;
    Ok(())
}

pub fn project_matrix(
    config: &toml::Table,
) -> Result<std::collections::BTreeMap<String, Vec<String>>> {
    let mut matrix = std::collections::BTreeMap::new();
    let Some(raw) = config.get("matrix") else {
        return Ok(matrix);
    };
    let table = raw
        .as_table()
        .context("pinball.toml: [matrix] must be a table")?;
    for (key, value) in table {
        if !matches!(key.as_str(), "browser" | "appearance" | "device") {
            bail!("pinball.toml: unknown [matrix] dimension {key:?}");
        }
        let items = value
            .as_array()
            .filter(|items| !items.is_empty())
            .with_context(|| format!("pinball.toml: [matrix].{key} must be a non-empty array"))?;
        let mut values = Vec::with_capacity(items.len());
        for item in items {
            let text = item
                .as_str()
                .with_context(|| format!("pinball.toml: [matrix].{key} entries must be strings"))?;
            match key.as_str() {
                "browser" if !matches!(text, "Chromium" | "Firefox") => {
                    bail!("pinball.toml: invalid [matrix].browser value {text:?}");
                }
                "appearance" if !matches!(text, "light" | "dark") => {
                    bail!("pinball.toml: invalid [matrix].appearance value {text:?}");
                }
                "device" if !crate::devices::is_known_device(text) => {
                    bail!("pinball.toml: unknown Playwright device {text:?}");
                }
                _ => {}
            }
            if values.iter().any(|existing: &String| existing == text) {
                bail!("pinball.toml: duplicate [matrix].{key} value {text:?}");
            }
            values.push(text.to_owned());
        }
        matrix.insert(key.clone(), values);
    }
    Ok(matrix)
}

fn qemu_host_supported() -> bool {
    cfg!(any(
        all(target_os = "macos", target_arch = "aarch64"),
        all(target_os = "linux", target_arch = "x86_64")
    ))
}

fn host_guest_arch() -> &'static str {
    if cfg!(target_arch = "aarch64") {
        "arm64"
    } else {
        "x86_64"
    }
}

pub fn qemu_settings(root: &Path, config: &toml::Value) -> Result<Value> {
    let mut settings = serde_json::to_value(config)?;
    let options = settings
        .as_object_mut()
        .context("missing [environment.qemu] configuration")?;
    let Some(image) = options.remove("managed_image") else {
        return Ok(settings);
    };
    let path = image
        .as_str()
        .filter(|path| !path.is_empty())
        .context("environment.qemu.managed_image must be a nonempty path")?;
    let directory = root.join(path);
    let guest: Value =
        serde_json::from_slice(&fs::read(directory.join("guest.json")).with_context(|| {
            format!(
                "managed guest missing at {}; prepare the application bundle first",
                directory.display()
            )
        })?)?;
    if guest["schema"] != 1 {
        bail!("unsupported managed guest manifest schema");
    }
    if let Some(arch) = guest.get("arch").and_then(Value::as_str)
        && arch != host_guest_arch()
    {
        bail!(
            "managed guest architecture {arch:?} does not match host architecture {:?}",
            host_guest_arch()
        );
    }
    let kernel_args = guest.get("kernel_args").and_then(Value::as_str).unwrap_or(
        if host_guest_arch() == "arm64" {
            "console=ttyAMA0 rdinit=/pinball-init quiet"
        } else {
            "console=ttyS0 rdinit=/pinball-init quiet"
        },
    );

    let mut managed = vec![
        ("kernel", json!(directory.join("vmlinuz"))),
        ("initrd", json!(directory.join("initrd"))),
        ("disk", json!(directory.join("root.qcow2"))),
        ("kernel_args", json!(kernel_args)),
        ("cdp_port", json!(9223)),
    ];
    if guest["browser_version"].is_string() {
        managed.push(("browser_version", guest["browser_version"].clone()));
    }
    for (key, value) in managed {
        if options.insert(key.into(), value).is_some() {
            bail!("environment.qemu.{key} is supplied by the managed image");
        }
    }
    Ok(settings)
}

pub fn qemu_config(
    root: &Path,
    config: &toml::Table,
    ir: &Value,
    run: &Path,
    args: &[String],
    mock_mode: &str,
) -> Result<Value> {
    validate_environment_config(config)?;
    validate_mocks_in_ir(config, ir)?;
    if !qemu_host_supported() {
        bail!("the QEMU provider requires macOS on Apple Silicon or Linux x86_64 with KVM");
    }
    let qemu = config
        .get("environment")
        .and_then(|value| value.get("qemu"))
        .context("missing [environment.qemu] configuration")?;
    let mut settings = qemu_settings(root, qemu)?;
    let settings_object = settings
        .as_object_mut()
        .context("missing [environment.qemu] configuration")?;
    let any_browser = ir["tests"]
        .as_array()
        .unwrap()
        .iter()
        .any(|test| test["browser"] == true);
    let mut required = vec!["kernel", "initrd", "disk", "kernel_args", "ready_path"];
    if any_browser {
        required.push("browser_version");
    }
    for key in required {
        if settings_object
            .get(key)
            .and_then(Value::as_str)
            .is_none_or(str::is_empty)
        {
            bail!("environment.qemu.{key} must be a nonempty string");
        }
    }
    for key in ["ready_path", "restore_path", "quiesce_path"] {
        if settings_object.get(key).is_some_and(|value| {
            value
                .as_str()
                .is_none_or(|path| !path.starts_with('/') || path.starts_with("//"))
        }) {
            bail!("environment.qemu.{key} requires an absolute path on the guest application");
        }
    }
    if !settings_object
        .get("fingerprint_inputs")
        .and_then(Value::as_array)
        .is_some_and(|entries| !entries.is_empty() && entries.iter().all(Value::is_string))
    {
        bail!("environment.qemu.fingerprint_inputs must list all application build inputs");
    }
    for (key, default, max) in [
        ("memory_mib", 2048, 8192),
        ("cpus", 2, 8),
        ("max_concurrent", 2, 5),
        ("timeout_seconds", 120, 900),
        ("minimum_free_gib", 6, 1024),
        ("max_cache_gib", 8, 4096),
        ("cdp_port", 9223, 65535),
        ("app_port", 8080, 65535),
    ] {
        let value = settings_object.entry(key).or_insert(json!(default));
        if value.as_u64().is_none_or(|n| n == 0 || n > max) {
            bail!("environment.qemu.{key} must be between 1 and {max}");
        }
    }
    let share = settings_object
        .entry("share_snapshots_across_devices")
        .or_insert(json!(false));
    if !share.is_boolean() {
        bail!("environment.qemu.share_snapshots_across_devices must be a boolean");
    }
    let guest_adapter = settings_object.get("guest_adapter_port").is_some();
    if guest_adapter
        && settings_object["guest_adapter_port"]
            .as_u64()
            .is_none_or(|port| port == 0 || port > 65535)
    {
        bail!("environment.qemu.guest_adapter_port must be a TCP port");
    }
    fn supports(value: &Value) -> bool {
        value["op"]
            .as_str()
            .is_none_or(|op| !op.starts_with("fs.") && !op.starts_with("sqlite."))
            && value.as_object().is_none_or(|o| o.values().all(supports))
            && value.as_array().is_none_or(|a| a.iter().all(supports))
    }
    for test in ir["tests"].as_array().unwrap() {
        if test["environments"]
            .as_array()
            .unwrap()
            .iter()
            .any(|env| env["browser"] == "firefox")
        {
            bail!("QEMU physical browser snapshots support Chromium only");
        }
        if !guest_adapter
            && (!supports(&test["groups"])
                || test["ancestors"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|name| !supports(&ir["branches"][name.as_str().unwrap()]["groups"])))
        {
            bail!(
                "QEMU SQLite and filesystem operations require environment.qemu.guest_adapter_port"
            );
        }
    }
    let cache = project_cache(root, settings_object.get("cache").and_then(Value::as_str));
    settings_object.insert("cache".into(), json!(cache));
    settings_object.insert("root".into(), json!(root));
    settings_object.insert("run_id".into(), json!(run));
    settings_object.insert(
        "no_cache".into(),
        json!(
            args.iter()
                .take_while(|arg| *arg != "--")
                .any(|arg| arg == "--no-cache")
        ),
    );
    let result = qemu_tool(root, &["fingerprint"], &settings)?;
    let mut final_settings = result;
    if let Some(mut mocks) = parse_mocks_config(root, config)? {
        let mocks_obj = mocks.as_object_mut().unwrap();
        mocks_obj.insert("mode".into(), json!(mock_mode));
        if let Ok(exe) = env::current_exe() {
            mocks_obj.insert("bridge_bin".into(), json!(exe));
        }
        final_settings
            .as_object_mut()
            .unwrap()
            .insert("mocks".into(), mocks);
    }
    fs::create_dir_all(run)?;
    Ok(final_settings)
}

pub fn fnv1a_64(bytes: &[u8]) -> u64 {
    let mut hash = 0xcbf2_9ce4_8422_2325_u64;
    for &byte in bytes {
        hash ^= u64::from(byte);
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    hash
}

pub fn project_cache(root: &Path, cache: Option<&str>) -> PathBuf {
    let base = cache.map(|p| root.join(p)).unwrap_or_else(|| {
        if cfg!(target_os = "macos") {
            PathBuf::from(env::var_os("HOME").unwrap_or_default()).join("Library/Caches/pinball")
        } else {
            env::var_os("XDG_CACHE_HOME")
                .filter(|value| !value.is_empty())
                .map(PathBuf::from)
                .unwrap_or_else(|| {
                    PathBuf::from(env::var_os("HOME").unwrap_or_default()).join(".cache")
                })
                .join("pinball")
        }
    });
    let namespace = fnv1a_64(root.as_os_str().as_encoded_bytes());
    base.join(format!("{namespace:016x}"))
}

fn runtime_script(root: &Path, name: &str) -> Result<PathBuf> {
    let output = Command::new("node")
        .args([
            "--input-type=module",
            "-e",
            "import {fileURLToPath} from 'node:url'; console.log(fileURLToPath(new URL('./' + process.argv[1], import.meta.resolve('pinball-runtime'))))",
            "--",
            name,
        ])
        .current_dir(root)
        .output()?;
    if !output.status.success() {
        bail!(
            "could not find packaged runtime script {name}: {}",
            String::from_utf8_lossy(&output.stderr)
        );
    }
    let path = PathBuf::from(String::from_utf8(output.stdout)?.trim());
    if !path.is_file() {
        bail!("installed pinball-runtime does not include {name}; update pinball-runtime");
    }
    Ok(path)
}

pub fn qemu_tool(root: &Path, arguments: &[&str], settings: &Value) -> Result<Value> {
    let path = runtime_script(root, "qemu.py")?;
    let mut command = Command::new("python3");
    command.arg(path).args(arguments);
    run_qemu_command(command, settings)
}

pub fn build_managed_guest(
    root: &Path,
    payload: &Path,
    output: &Path,
    browser: Option<&str>,
    cache: Option<&Path>,
) -> Result<()> {
    if !qemu_host_supported() {
        bail!("managed Linux guests require macOS on Apple Silicon or Linux x86_64 with KVM");
    }
    let script = runtime_script(root, "managed_guest.py")?;
    let mut command = Command::new("python3");
    command
        .arg(script)
        .arg("--payload")
        .arg(payload)
        .arg("--output")
        .arg(output);
    if let Some(browser) = browser {
        command.arg("--browser").arg(browser);
    }
    if let Some(cache) = cache {
        command.arg("--cache").arg(cache);
    }
    let status = command.status()?;
    if !status.success() {
        bail!("managed guest build failed (exit status {status})");
    }
    Ok(())
}

pub fn manage_cache(operation: &str, name: &str, settings: &Value) -> Result<Value> {
    // Cache commands must use this CLI's implementation. Older packaged
    // workers could treat an unrecognized operation as a request to clear.
    let mut command = Command::new("python3");
    command.args([
        "-c",
        include_str!("../runtime/qemu.py"),
        "cache",
        operation,
        name,
    ]);
    run_qemu_command(command, settings)
}

fn run_qemu_command(mut command: Command, settings: &Value) -> Result<Value> {
    use std::io::Write;
    use std::process::Stdio;
    let mut child = command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    child
        .stdin
        .take()
        .unwrap()
        .write_all(format!("{settings}\n").as_bytes())?;
    let result = child.wait_with_output()?;
    if !result.status.success() {
        bail!(
            "QEMU provider command failed: {}",
            String::from_utf8_lossy(&result.stderr)
        );
    }
    Ok(serde_json::from_slice(&result.stdout)?)
}

#[test]
fn project_cache_uses_stable_namespace_hash() {
    let first = project_cache(Path::new("/tmp/pinball-example"), Some("/tmp/cache"));
    assert_eq!(first, Path::new("/tmp/cache/52ac78945c99135d"));
    let second = project_cache(Path::new("/tmp/pinball-other"), Some("/tmp/cache"));
    assert_ne!(first, second);
}

#[test]
fn parses_and_validates_project_matrix() {
    let valid: toml::Table = r#"
[matrix]
browser = ["Chromium", "Firefox"]
appearance = ["light"]
device = ["Desktop Chrome", "iPhone 15"]
"#
    .parse()
    .unwrap();
    let parsed = project_matrix(&valid).unwrap();
    assert_eq!(parsed["device"], vec!["Desktop Chrome", "iPhone 15"]);
    assert!(project_matrix(&toml::Table::new()).unwrap().is_empty());

    for invalid in [
        "[matrix]\nplatform = [\"ios\"]\n",
        "[matrix]\ndevice = []\n",
        "[matrix]\ndevice = [\"iPhone 15\", \"iPhone 15\"]\n",
        "[matrix]\ndevice = [\"iPhone 999\"]\n",
        "[matrix]\nbrowser = [\"Safari\"]\n",
        "[matrix]\nappearance = [\"sepia\"]\n",
    ] {
        let table: toml::Table = invalid.parse().unwrap();
        assert!(project_matrix(&table).is_err(), "{invalid}");
    }
}

#[test]
fn parses_and_validates_mocks_config() {
    assert!(
        parse_mocks_config(Path::new("/proj"), &toml::Table::new())
            .unwrap()
            .is_none()
    );
    let valid: toml::Table = r#"
[mocks]
dir = "fixtures/cassettes"
guest_port = 9400

[mocks.services.openai]
upstream = "https://api.openai.com"
upstream_headers = { "authorization" = "Bearer ${OPENAI_API_KEY}" }
redact_headers = ["x-custom-secret"]
"#
    .parse()
    .unwrap();
    let parsed = parse_mocks_config(Path::new("/proj"), &valid)
        .unwrap()
        .unwrap();
    assert_eq!(parsed["dir"], json!("/proj/fixtures/cassettes"));
    assert_eq!(parsed["guest_host"], json!("10.0.2.100"));
    assert_eq!(parsed["guest_port"], json!(9400));
    assert_eq!(
        parsed["services"]["openai"]["upstream"],
        json!("https://api.openai.com")
    );
    assert_eq!(
        parsed["services"]["openai"]["upstream_headers"]["authorization"],
        json!("Bearer ${OPENAI_API_KEY}")
    );

    let ir_ok = json!({
        "branches": {},
        "tests": [{ "groups": [{ "operations": [{ "primitive": { "op": "mock.stub", "service": "openai", "path": "/v1/responses" } }] }] }]
    });
    assert!(validate_mocks_in_ir(&valid, &ir_ok).is_ok());

    let ir_unknown = json!({
        "branches": {},
        "tests": [{ "groups": [{ "operations": [{ "primitive": { "op": "mock.count", "service": "stripe" } }] }] }]
    });
    assert!(validate_mocks_in_ir(&valid, &ir_unknown).is_err());
    assert!(validate_mocks_in_ir(&toml::Table::new(), &ir_ok).is_err());

    for invalid in [
        "[mocks]\nunknown = true\n",
        "[mocks]\ndir = \"../escape\"\n",
        "[mocks]\ndir = \"/abs\"\n",
        "[mocks]\nguest_port = 0\n",
        "[mocks]\nguest_port = 70000\n",
        "[mocks.services.\"Bad Name\"]\nupstream = \"https://example.com\"\n",
        "[mocks.services.openai]\nupstream = \"ftp://example.com\"\n",
        "[mocks.services.openai]\nextra = 1\n",
        "[mocks.services.openai]\nupstream_headers = { a = 123 }\n",
        "[mocks.services.openai]\nredact_headers = [123]\n",
    ] {
        let table: toml::Table = invalid.parse().unwrap();
        assert!(
            parse_mocks_config(Path::new("/proj"), &table).is_err(),
            "{invalid}"
        );
    }
}
