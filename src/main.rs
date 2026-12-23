mod backend;
mod diagnostic;
mod language;
mod semantics;

use anyhow::{Context, Result, bail};
use serde_json::{Value, json};
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::{Command, ExitCode},
    time::Instant,
};

fn contains(v: &Value, id: &str) -> bool {
    v["id"].as_str() == Some(id) || nested(v).any(|node| contains(node, id))
}

fn nested(value: &Value) -> impl Iterator<Item = &Value> {
    value
        .as_array()
        .into_iter()
        .flatten()
        .chain(value["operations"].as_array().into_iter().flatten())
        .chain(value["children"].as_array().into_iter().flatten())
}

fn browser(v: &Value) -> bool {
    let uses_browser = |primitive: &Value| {
        primitive["op"]
            .as_str()
            .is_some_and(|name| name.starts_with("browser."))
    };
    uses_browser(&v["primitive"])
        || uses_browser(&v["read"])
        || v["reads"]
            .as_object()
            .is_some_and(|reads| reads.values().any(uses_browser))
        || nested(v).any(browser)
}
fn compile(
    root: &Path,
    paths: Vec<PathBuf>,
    vocab: &semantics::Vocabulary,
    affected: Option<&str>,
) -> Result<Value> {
    let start = Instant::now();
    let mut parsed = vec![];
    for path in paths {
        let relative = path.strip_prefix(root).unwrap_or(&path).to_string_lossy();
        parsed.extend(language::parse(&relative, &fs::read_to_string(&path)?)?);
    }
    let parsing = start.elapsed();
    let resolution = Instant::now();
    let mut tests = vec![];
    for scenario in parsed {
        let mut groups = vec![];
        for group in scenario.steps {
            let kind = match group.kind.as_str() {
                "setup" => "setup",
                "do" => "action",
                "state" => "state",
                _ => "observation",
            };
            let operations = group
                .phrases
                .iter()
                .map(|phrase| {
                    let mut op = vocab.resolve(kind, phrase)?;
                    op["phrase"] = json!(phrase.text);
                    Ok(op)
                })
                .collect::<Result<Vec<_>>>()?;
            groups.push(json!({"kind":group.kind,"operations":operations}));
        }
        let groups = json!(groups);
        if affected.is_some_and(|id| !contains(&groups, id)) {
            continue;
        }
        let uses_browser = browser(&groups);
        let mut browsers = vec![if uses_browser {
            json!("chromium")
        } else {
            Value::Null
        }];
        let mut appearances = vec!["light".to_string()];
        for (dimension, values) in scenario.matrix {
            if dimension == "browser" {
                if !uses_browser {
                    bail!(
                        "{}: browser matrix requires browser operations",
                        scenario.source
                    );
                }
                browsers = values
                    .into_iter()
                    .map(|v| json!(v.to_lowercase()))
                    .collect();
            } else {
                appearances = values;
            }
        }
        let environments: Vec<_> = browsers
            .into_iter()
            .flat_map(|b| {
                appearances
                    .iter()
                    .map(move |a| json!({"browser":b,"appearance":a}))
            })
            .collect();
        tests.push(json!({"name":scenario.name,"source":scenario.source,"groups":groups,"browser":uses_browser,"environments":environments}));
    }
    if env::var_os("PINBALL_TIMINGS").is_some() {
        eprintln!(
            "parse_us={} resolve_us={}",
            parsing.as_micros(),
            resolution.elapsed().as_micros()
        );
    }
    Ok(json!({"version":1,"tests":tests}))
}
fn save_if_missing(path: &Path, body: &str) -> Result<()> {
    if !path.exists() {
        fs::write(path, body)?;
    }
    Ok(())
}
fn init(root: &Path, runtime: Option<&str>) -> Result<()> {
    fs::create_dir_all(root.join("semantics"))?;
    fs::create_dir_all(root.join("tests"))?;
    save_if_missing(
        &root.join("semantics/vocabulary.toml"),
        "# Define application operations here.\n",
    )?;
    save_if_missing(&root.join("tests/.gitkeep"), "")?;
    save_if_missing(
        &root.join("pinball.toml"),
        "# Optional fixture module exporting async start({ workDir }).\n# fixture = \"./app.mjs\"\n",
    )?;
    save_if_missing(&root.join(".gitignore"), ".pinball/\nnode_modules/\n")?;
    if let Some(runtime) = runtime {
        let path = root.join("package.json");
        let mut package: Value = if path.exists() {
            serde_json::from_str(&fs::read_to_string(&path)?)?
        } else {
            json!({"private":true,"type":"module"})
        };
        if package.get("devDependencies").is_none() {
            package["devDependencies"] = json!({});
        }
        let deps = package["devDependencies"]
            .as_object_mut()
            .context("devDependencies must be an object")?;
        deps.entry("pinball-runtime").or_insert(json!(runtime));
        deps.entry("@playwright/test").or_insert(json!("1.65.1"));
        fs::write(
            path,
            format!("{}\n", serde_json::to_string_pretty(&package)?),
        )?;
    }
    Ok(())
}
fn run_cache_key(root: &Path, paths: &[PathBuf], affected: Option<&str>) -> Result<String> {
    use std::hash::{DefaultHasher, Hash, Hasher};
    let mut hash = DefaultHasher::new();
    affected.hash(&mut hash);
    for compiler_source in [
        include_str!("main.rs"),
        include_str!("language.rs"),
        include_str!("semantics.rs"),
        include_str!("backend.rs"),
        include_str!("diagnostic.rs"),
        include_str!("../Cargo.lock"),
    ] {
        compiler_source.hash(&mut hash);
    }
    for path in paths
        .iter()
        .cloned()
        .chain(semantics::files(&root.join("semantics"), "toml")?)
        .chain(Some(root.join("pinball.toml")).filter(|p| p.exists()))
    {
        path.strip_prefix(root).unwrap_or(&path).hash(&mut hash);
        fs::read(path)?.hash(&mut hash);
    }
    Ok(format!("run-{:016x}", hash.finish()))
}

fn run(args: &[String], json_output: bool) -> Result<u8> {
    let command = args.first().map(String::as_str).unwrap_or("help");
    let mut positional = None;
    let mut options = std::collections::BTreeMap::new();
    let mut tokens = args.iter().skip(1).map(String::as_str);
    while let Some(token) = tokens.next() {
        match token {
            "--" if command == "run" => break,
            "--json" => continue,
            "--root" => {}
            "--runtime" if command == "init" => {}
            "--used-by" if command == "vocabulary" => {}
            "--affected" if matches!(command, "run" | "check" | "compile" | "explain") => {}
            other if other.starts_with('-') => bail!("unexpected option {other} for {command}"),
            path => {
                if command == "init" || positional.replace(path).is_some() {
                    bail!("unexpected argument {path}");
                }
                continue;
            }
        }
        let value = tokens
            .next()
            .filter(|v| !v.starts_with('-') && !v.is_empty())
            .with_context(|| format!("missing value for {token}"))?;
        if options.insert(token, value).is_some() {
            bail!("duplicate option {token}");
        }
    }
    let option = |name: &str| options.get(name).copied();
    let root = fs::canonicalize(option("--root").unwrap_or("."))?;
    if command == "help" || command == "--help" {
        println!(
            "pinball <init|check|compile|run|vocabulary|explain|fmt> [path or query] [--root DIR] [--json]"
        );
        return Ok(0);
    }
    if command == "init" {
        init(&root, option("--runtime"))?;
        return Ok(0);
    }
    if command == "fmt" {
        let mut paths = semantics::files(&root.join(positional.unwrap_or("tests")), "pinball")?;
        paths.extend(semantics::files(&root.join("semantics"), "toml")?);
        for path in paths {
            let text = fs::read_to_string(&path)?;
            let formatted = text
                .lines()
                .map(str::trim_end)
                .collect::<Vec<_>>()
                .join("\n")
                + "\n";
            if text != formatted {
                if path.extension().is_some_and(|ext| ext == "toml") {
                    let before = text.parse::<toml::Table>()?;
                    if formatted.parse::<toml::Table>()? != before {
                        continue;
                    }
                }
                fs::write(&path, formatted)?;
            }
        }
        return Ok(0);
    }
    if command == "vocabulary" && option("--used-by").is_none() {
        let vocab = semantics::Vocabulary::load(&root)?;
        let entries = vocab.list(positional.unwrap_or(""));
        if json_output {
            println!("{}", serde_json::to_string_pretty(&entries)?);
        } else {
            if entries.is_empty() {
                println!("No matching semantic definitions");
            }
            for e in entries {
                println!(
                    "{} [{}] {}",
                    e["id"].as_str().unwrap(),
                    e["kind"].as_str().unwrap(),
                    e["phrase"].as_str().unwrap_or("(internal)")
                );
            }
        }
        return Ok(0);
    }
    if !matches!(
        command,
        "check" | "compile" | "run" | "explain" | "vocabulary"
    ) {
        bail!("unknown command {command}");
    }
    let input = root.join(positional.unwrap_or("tests"));
    let paths = semantics::files(&input, "pinball")?;
    if paths.is_empty() {
        bail!("{}: no .pinball files", input.display());
    }
    let base = root.join(".pinball");
    let cached = if command == "run" {
        let key = run_cache_key(&root, &paths, option("--affected"))?;
        let output = base.join(&key);
        if output.join("manifest.json").is_file() && output.join("playwright.config.ts").is_file() {
            return execute(&root, &base, &output, args, json_output);
        }
        Some(output)
    } else {
        None
    };
    let vocab = semantics::Vocabulary::load(&root)?;
    if let Some(id) = option("--affected")
        && !vocab.has_operation(id)
    {
        bail!("unknown semantic ID {id}");
    }
    let ir = compile(
        &root,
        paths,
        &vocab,
        option("--affected").or(option("--used-by")),
    )?;
    if command == "vocabulary" {
        let id = option("--used-by").unwrap();
        let entries = vocab.list("");
        if !entries.iter().any(|entry| entry["id"] == id) {
            bail!("unknown semantic ID {id}");
        }
        let mut affected = std::collections::BTreeSet::from([id]);
        loop {
            let count = affected.len();
            for entry in &entries {
                if entry["calls"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .any(|call| affected.contains(call.as_str().unwrap()))
                {
                    affected.insert(entry["id"].as_str().unwrap());
                }
            }
            if count == affected.len() {
                break;
            }
        }
        affected.remove(id);
        let tests: Vec<_> = ir["tests"]
            .as_array()
            .unwrap()
            .iter()
            .map(|test| json!({"name":test["name"],"source":test["source"]}))
            .collect();
        println!(
            "{}",
            serde_json::to_string_pretty(&json!({"id":id,"definitions":affected,"tests":tests}))?
        );
        return Ok(0);
    }
    if command == "explain" {
        println!("{}", serde_json::to_string_pretty(&ir)?);
        return Ok(0);
    }
    if command == "check" {
        if json_output {
            println!(
                "{}",
                json!({"status":"ok","tests":ir["tests"].as_array().unwrap().len()})
            );
        } else {
            println!(
                "Validated {} scenarios",
                ir["tests"].as_array().unwrap().len()
            );
        }
        return Ok(0);
    }
    if ir["tests"].as_array().unwrap().is_empty() {
        println!("No affected scenarios");
        return Ok(0);
    }
    fs::create_dir_all(&base)?;
    let key = serde_json::to_string(&ir)?;
    let output = cached.unwrap_or_else(|| base.join("compiled"));
    if fs::read_to_string(output.join("manifest.json"))
        .ok()
        .as_deref()
        != Some(&key)
    {
        let temporary = base.join(format!("build-{}", std::process::id()));
        fs::create_dir_all(&temporary)?;
        backend::generate(&temporary, &ir)?;
        fs::write(temporary.join("manifest.json"), key)?;
        if command == "compile" && output.exists() {
            fs::remove_dir_all(&output)?;
        }
        if let Err(error) = fs::rename(&temporary, &output) {
            fs::remove_dir_all(&temporary)?;
            if !output.join("manifest.json").exists() {
                return Err(error.into());
            }
        }
    }
    if command == "compile" {
        println!("{}", output.display());
        return Ok(0);
    }
    execute(&root, &base, &output, args, json_output)
}

fn execute(
    root: &Path,
    base: &Path,
    output: &Path,
    args: &[String],
    json_output: bool,
) -> Result<u8> {
    let config: toml::Table = if root.join("pinball.toml").exists() {
        fs::read_to_string(root.join("pinball.toml"))?.parse()?
    } else {
        toml::Table::new()
    };
    let status_path = base.join(format!("status-{}", std::process::id()));
    let _ = fs::remove_file(&status_path);
    let result = Command::new("pnpm")
        .args(["exec", "playwright", "test", "--config"])
        .arg(output.join("playwright.config.ts"))
        .current_dir(root)
        .env("PINBALL_ROOT", root)
        .env(
            "PINBALL_FIXTURE",
            config.get("fixture").and_then(|v| v.as_str()).unwrap_or(""),
        )
        .env("PINBALL_STATUS", &status_path)
        .env(
            "PINBALL_ARTIFACT_DIR",
            base.join(format!("artifacts-{}", std::process::id())),
        )
        .env("PINBALL_JSON", if json_output { "1" } else { "0" })
        .args(
            args.iter()
                .position(|a| a == "--")
                .map(|i| &args[i + 1..])
                .unwrap_or(&[]),
        )
        .status();
    let assertion = fs::read_to_string(&status_path).is_ok_and(|s| s == "assertion");
    let _ = fs::remove_file(status_path);
    if env::var("PINBALL_UNSAFE_ARTIFACTS").as_deref() != Ok("1") {
        let _ = fs::remove_dir_all(base.join(format!("artifacts-{}", std::process::id())));
    }
    Ok(match result {
        Ok(status) if status.success() => 0,
        Ok(_) if assertion => 1,
        _ => 3,
    })
}
fn main() -> ExitCode {
    let args: Vec<_> = env::args().skip(1).collect();
    let json_output = args
        .iter()
        .take_while(|s| *s != "--")
        .any(|v| v == "--json");
    match run(&args, json_output) {
        Ok(code) => ExitCode::from(code),
        Err(error) => {
            if json_output {
                eprintln!(
                    "{}",
                    json!({"code":error.downcast_ref::<diagnostic::Diagnostic>().map_or("PINBALL_CHECK", |d| d.code),"message":format!("{error:#}")})
                );
            } else {
                eprintln!("{error:#}");
            }
            ExitCode::from(2)
        }
    }
}
