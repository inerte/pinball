use anyhow::Result;
use serde_json::Value;
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
};

fn js(value: &Value) -> String {
    value.to_string()
}
fn bound(value: &Value) -> String {
    fn has_reference(value: &Value) -> bool {
        match value {
            Value::Object(fields) => {
                fields.contains_key("$pinballRef") || fields.values().any(has_reference)
            }
            Value::Array(values) => values.iter().any(has_reference),
            _ => false,
        }
    }
    if has_reference(value) {
        format!("values.bind({})", js(value))
    } else {
        js(value)
    }
}
fn node(out: &mut String, n: &Value, indent: usize, mappings: &mut Vec<Value>) {
    mappings.push(serde_json::json!({
        "generated_line": out.bytes().filter(|b| *b == b'\n').count() + 1,
        "behavior": n["origin"],
        "definition": n["source"],
        "semantic_id": n["id"],
    }));
    let pad = " ".repeat(indent);
    if let Some(p) = n.get("primitive") {
        out.push_str(&format!(
            "{pad}await mutate(ctx, {}, {});\n",
            bound(p),
            js(n)
        ));
    } else if n["kind"] == "value" {
        out.push_str(&format!("{pad}await values.remember(ctx, {});\n", js(n)));
    } else if n["kind"] == "observation" {
        out.push_str(&format!("{pad}await observe(ctx, {});\n", bound(n)));
    } else {
        let op = if n["kind"] == "state" {
            "verify"
        } else {
            "sequence"
        };
        let label = n.get("phrase").unwrap_or(&n["id"]);
        out.push_str(&format!("{pad}await {op}({}, [\n", js(label)));
        for child in n["children"].as_array().unwrap() {
            out.push_str(&format!("{pad}  async () => {{\n"));
            node(out, child, indent + 4, mappings);
            out.push_str(&format!("{pad}  }},\n"));
        }
        out.push_str(&format!("{pad}]);\n"));
    }
}

fn groups(output: &mut String, groups: &Value, indent: usize, mappings: &mut Vec<Value>) {
    let pad = " ".repeat(indent);
    for group in groups.as_array().unwrap() {
        let op = if group["kind"] == "expect" {
            "verify"
        } else {
            "sequence"
        };
        output.push_str(&format!("{pad}await {op}({}, [\n", js(&group["kind"])));
        for operation in group["operations"].as_array().unwrap() {
            output.push_str(&format!("{pad}  async () => {{\n"));
            node(output, operation, indent + 4, mappings);
            output.push_str(&format!("{pad}  }},\n"));
        }
        output.push_str(&format!("{pad}]);\n"));
    }
}

fn project_name(env: &Value) -> String {
    let device = env["device"].as_str().map(str::to_owned);
    let base = format!(
        "{}-{}",
        env["browser"].as_str().unwrap_or("backend"),
        env["appearance"].as_str().unwrap()
    );
    match device {
        Some(name) => format!("{base}-{}", crate::devices::device_slug(&name)),
        None => base,
    }
}

fn project_use_expr(browser: &Value, appearance: &Value, device: Option<&str>) -> String {
    if let Some(device) = device {
        let mut parts = vec![format!(
            "...deviceUse({}, {})",
            js(&serde_json::json!(device)),
            js(browser)
        )];
        if !browser.is_null() {
            parts.push(format!("browserName: {}", js(browser)));
        }
        parts.push(format!("colorScheme: {}", js(appearance)));
        format!("{{ {} }}", parts.join(", "))
    } else {
        let mut use_options = serde_json::json!({ "colorScheme": appearance });
        if !browser.is_null() {
            use_options["browserName"] = browser.clone();
        }
        js(&use_options)
    }
}

pub fn schedule_key(project: &str, source_file: &str, title: &str) -> String {
    let payload = format!("{project}\0{source_file}\0{title}");
    format!("{:016x}", crate::environment::fnv1a_64(payload.as_bytes()))
}

fn test_remembers(test: &Value) -> bool {
    test["groups"]
        .as_array()
        .is_some_and(|list| list.iter().any(|g| g["kind"] == "remember"))
}

fn write_test_body(
    out: &mut String,
    ir: &Value,
    test: &Value,
    project_expr: Option<&str>,
    annotations: &[(&str, &str)],
    indent: usize,
    mappings: &mut Vec<Value>,
) {
    let pad = " ".repeat(indent);
    let browser = test["browser"].as_bool().unwrap();
    if annotations.is_empty() {
        out.push_str(&format!(
            "{pad}test({}, async () => {{\n",
            js(&test["name"])
        ));
    } else {
        let list = annotations
            .iter()
            .map(|(k, v)| {
                format!(
                    "{{ type: {}, description: {} }}",
                    js(&serde_json::json!(k)),
                    js(&serde_json::json!(v))
                )
            })
            .collect::<Vec<_>>()
            .join(", ");
        out.push_str(&format!(
            "{pad}test({}, {{ annotation: [{list}] }}, async () => {{\n",
            js(&test["name"])
        ));
    }
    out.push_str(&format!("{pad}  await physicalBranches([\n"));
    for ancestor in test["ancestors"].as_array().into_iter().flatten() {
        let branch = &ir["branches"][ancestor.as_str().unwrap()];
        out.push_str(&format!(
            "{pad}    {{ name: {}, source: {}, cassette: {}, signature: {}, run: async (ctx) => {{\n",
            js(ancestor),
            js(&branch["source"]),
            js(&branch["cassette"]),
            js(&branch["signature"]),
        ));
        groups(out, &branch["groups"], indent + 6, mappings);
        out.push_str(&format!("{pad}    }} }},\n"));
    }
    out.push_str(&format!("{pad}  ], async (ctx) => {{\n"));
    if test_remembers(test) {
        out.push_str(&format!("{pad}    const values = new ScenarioValues();\n"));
    }
    groups(out, &test["groups"], indent + 4, mappings);
    let project_opt = project_expr
        .map(|expr| format!(", project: {expr}"))
        .unwrap_or_default();
    out.push_str(&format!(
        "{pad}  }}, {{ browser: {browser}, name: {}, source: {}, cassette: {}{project_opt} }});\n",
        js(&test["name"]),
        js(&test["source"]),
        js(&test["cassette"]),
    ));
    out.push_str(&format!("{pad}}});\n"));
}

#[derive(Clone)]
struct ScheduledEntry<'a> {
    test_idx: usize,
    test: &'a Value,
    project: String,
    browser: Value,
    appearance: Value,
    device: Option<String>,
    key: String,
    est_ms: u64,
    depth: usize,
    source_file: String,
    title: String,
}

fn p75_or_zero(values: &[u64]) -> u64 {
    if values.is_empty() {
        return 0;
    }
    let mut sorted = values.to_vec();
    sorted.sort_unstable();
    let idx = ((sorted.len() - 1) * 3) / 4;
    sorted[idx]
}

pub fn generate_schedule(
    dir: &Path,
    ir: &Value,
    reporter_path: &Path,
    mode: &str,
    history: &BTreeMap<String, u64>,
) -> Result<Option<PathBuf>> {
    if mode == "legacy" {
        return Ok(None);
    }
    let Some(tests) = ir["tests"].as_array() else {
        return Ok(None);
    };
    if tests.is_empty() {
        return Ok(None);
    }
    let mut entries = Vec::new();
    let mut known_durs = Vec::new();
    for (test_idx, test) in tests.iter().enumerate() {
        let title = test["name"].as_str().unwrap_or("").to_owned();
        let source_file = test["source"]["file"].as_str().unwrap_or("").to_owned();
        let depth = test["ancestors"].as_array().map_or(0, Vec::len);
        for env in test["environments"].as_array().into_iter().flatten() {
            let project = project_name(env);
            let key = schedule_key(&project, &source_file, &title);
            let est_ms = if let Some(&ms) = history.get(&key) {
                known_durs.push(ms);
                ms
            } else {
                0
            };
            entries.push(ScheduledEntry {
                test_idx,
                test,
                project,
                browser: env["browser"].clone(),
                appearance: env["appearance"].clone(),
                device: env["device"].as_str().map(str::to_owned),
                key,
                est_ms,
                depth,
                source_file: source_file.clone(),
                title: title.clone(),
            });
        }
    }
    if entries.is_empty() {
        return Ok(None);
    }
    // Give unseen tests in a partially warm suite the p75 duration so slow new tests don't sink to the tail.
    let fallback_ms = p75_or_zero(&known_durs);
    if fallback_ms > 0 {
        for entry in &mut entries {
            if !history.contains_key(&entry.key) {
                entry.est_ms = fallback_ms;
            }
        }
    }
    fs::create_dir_all(dir)?;
    let reporter_literal = js(&serde_json::json!(reporter_path.to_string_lossy()));
    let config_path = dir.join("playwright.schedule.config.ts");

    if mode == "global-lpt" {
        entries.sort_by(|a, b| {
            b.est_ms
                .cmp(&a.est_ms)
                .then_with(|| a.depth.cmp(&b.depth))
                .then_with(|| a.test_idx.cmp(&b.test_idx))
                .then_with(|| a.project.cmp(&b.project))
                .then_with(|| a.source_file.cmp(&b.source_file))
                .then_with(|| a.title.cmp(&b.title))
        });
        let width = entries.len().saturating_sub(1).to_string().len().max(1);
        for (rank, entry) in entries.iter().enumerate() {
            let mut spec =
                String::from("import { test, mutate, observe, verify, sequence, physicalBranches");
            if test_remembers(entry.test) {
                spec.push_str(", ScenarioValues");
            }
            if entry.device.is_some() {
                spec.push_str(", deviceUse");
            }
            spec.push_str(" } from 'pinball-runtime';\n");
            let use_expr =
                project_use_expr(&entry.browser, &entry.appearance, entry.device.as_deref());
            let project_expr = format!(
                "{{ name: {}, use: {use_expr} }}",
                js(&serde_json::json!(entry.project))
            );
            let annotations = [
                ("pinball-environment", entry.project.as_str()),
                ("pinball-schedule-key", entry.key.as_str()),
            ];
            let mut mappings = Vec::new();
            write_test_body(
                &mut spec,
                ir,
                entry.test,
                Some(&project_expr),
                &annotations,
                0,
                &mut mappings,
            );
            // Emit one tiny file per execution (matching legacy layout) to avoid
            // multi-MB single-file transform/source-map stalls in Playwright workers.
            fs::write(dir.join(format!("s-{rank:0width$}.spec.ts")), spec)?;
        }
        let config = format!(
            "import {{ defineConfig }} from '@playwright/test';\nexport default defineConfig({{testDir:'.', outputDir:process.env.PINBALL_ARTIFACT_DIR, fullyParallel:true, reporter:[[{reporter_literal}]], projects:[{{ name: 'pinball-scheduled', testMatch: ['s-*.spec.ts'] }}], use:{{actionTimeout:15000, navigationTimeout:15000, trace:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'retain-on-failure':'off', screenshot:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'only-on-failure':'off'}}}});\n"
        );
        fs::write(&config_path, config)?;
        return Ok(Some(config_path));
    }

    // proj-lpt: keep separate Playwright projects, sort tests within each project by LPT.
    let any_device = entries.iter().any(|e| e.device.is_some());
    let mut by_project: BTreeMap<String, (Value, Value, Option<String>, Vec<ScheduledEntry<'_>>)> =
        BTreeMap::new();
    for entry in entries {
        by_project
            .entry(entry.project.clone())
            .or_insert_with(|| {
                (
                    entry.browser.clone(),
                    entry.appearance.clone(),
                    entry.device.clone(),
                    Vec::new(),
                )
            })
            .3
            .push(entry);
    }
    let mut project_defs = Vec::new();
    for (pidx, (name, (browser, appearance, device, mut list))) in
        by_project.into_iter().enumerate()
    {
        list.sort_by(|a, b| {
            b.est_ms
                .cmp(&a.est_ms)
                .then_with(|| a.depth.cmp(&b.depth))
                .then_with(|| a.test_idx.cmp(&b.test_idx))
                .then_with(|| a.source_file.cmp(&b.source_file))
                .then_with(|| a.title.cmp(&b.title))
        });
        let width = list.len().saturating_sub(1).to_string().len().max(1);
        for (rank, entry) in list.iter().enumerate() {
            let mut spec =
                String::from("import { test, mutate, observe, verify, sequence, physicalBranches");
            if test_remembers(entry.test) {
                spec.push_str(", ScenarioValues");
            }
            spec.push_str(" } from 'pinball-runtime';\n");
            let annotations = [
                ("pinball-environment", entry.project.as_str()),
                ("pinball-schedule-key", entry.key.as_str()),
            ];
            let mut mappings = Vec::new();
            write_test_body(
                &mut spec,
                ir,
                entry.test,
                None,
                &annotations,
                0,
                &mut mappings,
            );
            fs::write(dir.join(format!("p{pidx}-s-{rank:0width$}.spec.ts")), spec)?;
        }
        let pattern = format!("p{pidx}-s-*.spec.ts");
        let use_expr = project_use_expr(&browser, &appearance, device.as_deref());
        project_defs.push(format!(
            "  {{ name: {}, testMatch: [{}], use: {use_expr} }}",
            js(&serde_json::json!(name)),
            js(&serde_json::json!(pattern))
        ));
    }
    let device_import = if any_device {
        "import { deviceUse } from 'pinball-runtime';\n"
    } else {
        ""
    };
    let config = format!(
        "import {{ defineConfig }} from '@playwright/test';\n{device_import}export default defineConfig({{testDir:'.', outputDir:process.env.PINBALL_ARTIFACT_DIR, fullyParallel:true, reporter:[[{reporter_literal}]], projects:[\n{}\n], use:{{actionTimeout:15000, navigationTimeout:15000, trace:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'retain-on-failure':'off', screenshot:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'only-on-failure':'off'}}}});\n",
        project_defs.join(",\n")
    );
    fs::write(&config_path, config)?;
    Ok(Some(config_path))
}

pub fn generate(dir: &Path, ir: &Value) -> Result<()> {
    fs::write(
        dir.join("pinball-ir.json"),
        serde_json::to_string_pretty(ir)?,
    )?;
    let mut projects: BTreeMap<String, (Value, Value, Option<String>, Vec<String>)> =
        BTreeMap::new();
    let mut source_maps = BTreeMap::new();
    let tests = ir["tests"].as_array().unwrap();
    let width = tests.len().saturating_sub(1).to_string().len().max(1);
    for (i, test) in tests.iter().enumerate() {
        let name = format!("case-{i:0width$}.spec.ts");
        let mut output = String::from(
            "import { test, mutate, observe, verify, sequence, physicalBranches } from 'pinball-runtime';\n",
        );
        if test_remembers(test) {
            output.push_str("import { ScenarioValues } from 'pinball-runtime';\n");
        }
        let mut mappings = vec![];
        write_test_body(&mut output, ir, test, None, &[], 0, &mut mappings);
        fs::write(dir.join(&name), output)?;
        source_maps.insert(name.clone(), mappings);
        for env in test["environments"].as_array().unwrap() {
            let device = env["device"].as_str().map(str::to_owned);
            let project = project_name(env);
            projects
                .entry(project)
                .or_insert_with(|| {
                    (
                        env["browser"].clone(),
                        env["appearance"].clone(),
                        device,
                        vec![],
                    )
                })
                .3
                .push(format!("**/{name}"));
        }
    }
    fs::write(
        dir.join("source-map.json"),
        serde_json::to_string_pretty(&source_maps)?,
    )?;
    let has_device = projects.values().any(|entry| entry.2.is_some());
    let config = if has_device {
        let entries: Vec<String> = projects
            .into_iter()
            .map(|(name, (browser, appearance, device, files))| {
                let use_expr = project_use_expr(&browser, &appearance, device.as_deref());
                format!(
                    "  {{ name: {}, testMatch: {}, use: {} }}",
                    js(&serde_json::json!(name)),
                    js(&serde_json::json!(files)),
                    use_expr
                )
            })
            .collect();
        format!(
            "import {{ defineConfig }} from '@playwright/test';\nimport {{ deviceUse }} from 'pinball-runtime';\nexport default defineConfig({{testDir:'.', outputDir:process.env.PINBALL_ARTIFACT_DIR, fullyParallel:true, reporter:[['./reporter.ts']], projects:[\n{}\n], use:{{actionTimeout:15000, navigationTimeout:15000, trace:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'retain-on-failure':'off', screenshot:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'only-on-failure':'off'}}}});\n",
            entries.join(",\n")
        )
    } else {
        let projects: Vec<_> = projects
            .into_iter()
            .map(|(name, (browser, appearance, _device, files))| {
                let mut use_options = serde_json::json!({"colorScheme":appearance});
                if !browser.is_null() {
                    use_options["browserName"] = browser;
                }
                serde_json::json!({"name":name,"testMatch":files,"use":use_options})
            })
            .collect();
        format!(
            "import {{ defineConfig }} from '@playwright/test';\nexport default defineConfig({{testDir:'.', outputDir:process.env.PINBALL_ARTIFACT_DIR, fullyParallel:true, reporter:[['./reporter.ts']], projects:{}, use:{{actionTimeout:15000, navigationTimeout:15000, trace:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'retain-on-failure':'off', screenshot:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'only-on-failure':'off'}}}});\n",
            serde_json::to_string_pretty(&projects)?
        )
    };
    fs::write(dir.join("playwright.config.ts"), config)?;
    fs::write(
        dir.join("reporter.ts"),
        "export { Reporter as default } from 'pinball-runtime';\n",
    )?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn sample_ir(test_count: usize, two_devices: bool) -> Value {
        let envs = if two_devices {
            json!([
                { "browser": "chromium", "appearance": "light", "device": "Desktop Chrome" },
                { "browser": "chromium", "appearance": "light", "device": "iPhone 15" }
            ])
        } else {
            json!([
                { "browser": Value::Null, "appearance": "light" }
            ])
        };
        let tests: Vec<Value> = (0..test_count)
            .map(|i| {
                json!({
                    "name": format!("Scenario {i}"),
                    "source": { "file": format!("tests/case-{i}.pinball"), "line": 1 },
                    "cassette": format!("tests/case-{i}.json"),
                    "browser": two_devices,
                    "environments": envs,
                    "ancestors": [],
                    "groups": []
                })
            })
            .collect();
        json!({ "version": 2, "branches": {}, "tests": tests, "provider": "qemu" })
    }

    #[test]
    fn zero_pads_filenames_above_ten_tests() {
        let base = std::env::temp_dir().join(format!("pinball-backend-pad-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        let small = base.join("small");
        fs::create_dir_all(&small).unwrap();
        generate(&small, &sample_ir(2, false)).unwrap();
        assert!(small.join("case-0.spec.ts").is_file());
        assert!(small.join("case-1.spec.ts").is_file());

        let larger = base.join("larger");
        fs::create_dir_all(&larger).unwrap();
        generate(&larger, &sample_ir(12, false)).unwrap();
        assert!(larger.join("case-00.spec.ts").is_file());
        assert!(larger.join("case-09.spec.ts").is_file());
        assert!(larger.join("case-11.spec.ts").is_file());
        assert!(!larger.join("case-0.spec.ts").exists());
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn schedule_key_is_hex16_and_scoped() {
        let a = schedule_key("chromium-light-desktop-chrome", "tests/a.pinball", "Login");
        let b = schedule_key("chromium-light-iphone-15", "tests/a.pinball", "Login");
        let c = schedule_key("chromium-light-desktop-chrome", "tests/b.pinball", "Login");
        assert_eq!(a.len(), 16);
        assert!(a.bytes().all(|ch| matches!(ch, b'0'..=b'9' | b'a'..=b'f')));
        assert_ne!(a, b);
        assert_ne!(a, c);
        assert_eq!(
            a,
            schedule_key("chromium-light-desktop-chrome", "tests/a.pinball", "Login")
        );
    }

    #[test]
    fn global_lpt_orders_across_projects_and_handles_unseen_at_p75() {
        let base = std::env::temp_dir().join(format!("pinball-sched-glob-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        let ir = sample_ir(3, true);
        let mut history = BTreeMap::new();
        history.insert(
            schedule_key(
                "chromium-light-desktop-chrome",
                "tests/case-0.pinball",
                "Scenario 0",
            ),
            100,
        );
        history.insert(
            schedule_key(
                "chromium-light-desktop-chrome",
                "tests/case-1.pinball",
                "Scenario 1",
            ),
            400,
        );
        history.insert(
            schedule_key(
                "chromium-light-desktop-chrome",
                "tests/case-2.pinball",
                "Scenario 2",
            ),
            900,
        );
        history.insert(
            schedule_key(
                "chromium-light-iphone-15",
                "tests/case-0.pinball",
                "Scenario 0",
            ),
            200,
        );
        history.insert(
            schedule_key(
                "chromium-light-iphone-15",
                "tests/case-1.pinball",
                "Scenario 1",
            ),
            1200,
        );
        // Scenario 2 on iPhone 15 is intentionally unseen -> gets p75 of [100,200,400,900,1200] = 900.

        assert!(
            generate_schedule(&base, &ir, &base.join("reporter.ts"), "legacy", &history)
                .unwrap()
                .is_none()
        );

        let cfg = generate_schedule(
            &base,
            &ir,
            &base.join("reporter.ts"),
            "global-lpt",
            &history,
        )
        .unwrap()
        .expect("expected schedule config");
        assert!(cfg.is_file());
        let cfg_text = fs::read_to_string(&cfg).unwrap();
        assert!(cfg_text.contains("pinball-scheduled"));
        assert!(cfg_text.contains("s-*.spec.ts"));
        assert!(cfg_text.contains("fullyParallel:true"));

        let expected = [
            (
                "s-0.spec.ts",
                "Scenario 1",
                "chromium-light-iphone-15",
                "iPhone 15",
            ),
            (
                "s-1.spec.ts",
                "Scenario 2",
                "chromium-light-desktop-chrome",
                "Desktop Chrome",
            ),
            (
                "s-2.spec.ts",
                "Scenario 2",
                "chromium-light-iphone-15",
                "iPhone 15",
            ),
            (
                "s-3.spec.ts",
                "Scenario 1",
                "chromium-light-desktop-chrome",
                "Desktop Chrome",
            ),
            (
                "s-4.spec.ts",
                "Scenario 0",
                "chromium-light-iphone-15",
                "iPhone 15",
            ),
            (
                "s-5.spec.ts",
                "Scenario 0",
                "chromium-light-desktop-chrome",
                "Desktop Chrome",
            ),
        ];
        for (file, title, env, device) in expected {
            let text = fs::read_to_string(base.join(file)).unwrap();
            assert_eq!(
                text.matches("\ntest(").count(),
                1,
                "expected 1 test in {file}"
            );
            assert!(
                !text.contains("test.describe("),
                "unexpected test.describe in {file}"
            );
            assert!(
                text.contains(&format!("test(\"{title}\"")),
                "{file} missing title {title}"
            );
            assert!(
                text.contains(&format!(
                    "{{ type: \"pinball-environment\", description: \"{env}\" }}"
                )),
                "{file} missing env {env}"
            );
            assert!(
                text.contains(&format!("deviceUse(\"{device}\", \"chromium\")")),
                "{file} missing deviceUse {device}"
            );
        }
        assert!(!base.join("schedule.spec.ts").exists());

        // Above 10 executions: zero-pad filenames so Playwright sorts s-00..s-11 in exact order.
        let base_pad =
            std::env::temp_dir().join(format!("pinball-sched-pad-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base_pad);
        generate_schedule(
            &base_pad,
            &sample_ir(6, true),
            &base_pad.join("reporter.ts"),
            "global-lpt",
            &BTreeMap::new(),
        )
        .unwrap();
        assert!(base_pad.join("s-00.spec.ts").is_file());
        assert!(base_pad.join("s-09.spec.ts").is_file());
        assert!(base_pad.join("s-11.spec.ts").is_file());
        assert!(!base_pad.join("s-0.spec.ts").exists());
        let _ = fs::remove_dir_all(&base_pad);
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn proj_lpt_preserves_projects_and_sorts_within_each() {
        let base = std::env::temp_dir().join(format!("pinball-sched-proj-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        let ir = sample_ir(2, true);
        let mut history = BTreeMap::new();
        history.insert(
            schedule_key(
                "chromium-light-desktop-chrome",
                "tests/case-0.pinball",
                "Scenario 0",
            ),
            100,
        );
        history.insert(
            schedule_key(
                "chromium-light-desktop-chrome",
                "tests/case-1.pinball",
                "Scenario 1",
            ),
            900,
        );
        history.insert(
            schedule_key(
                "chromium-light-iphone-15",
                "tests/case-0.pinball",
                "Scenario 0",
            ),
            800,
        );
        history.insert(
            schedule_key(
                "chromium-light-iphone-15",
                "tests/case-1.pinball",
                "Scenario 1",
            ),
            50,
        );

        let cfg = generate_schedule(&base, &ir, &base.join("reporter.ts"), "proj-lpt", &history)
            .unwrap()
            .expect("expected proj-lpt config");
        let cfg_text = fs::read_to_string(&cfg).unwrap();
        assert!(cfg_text.contains("chromium-light-desktop-chrome"));
        assert!(cfg_text.contains("chromium-light-iphone-15"));
        assert!(cfg_text.contains("p0-s-*.spec.ts"));
        assert!(cfg_text.contains("p1-s-*.spec.ts"));

        assert!(
            fs::read_to_string(base.join("p0-s-0.spec.ts"))
                .unwrap()
                .contains("\"Scenario 1\"")
        );
        assert!(
            fs::read_to_string(base.join("p0-s-1.spec.ts"))
                .unwrap()
                .contains("\"Scenario 0\"")
        );
        assert!(
            fs::read_to_string(base.join("p1-s-0.spec.ts"))
                .unwrap()
                .contains("\"Scenario 0\"")
        );
        assert!(
            fs::read_to_string(base.join("p1-s-1.spec.ts"))
                .unwrap()
                .contains("\"Scenario 1\"")
        );
        assert!(!base.join("schedule-0.spec.ts").exists());
        let _ = fs::remove_dir_all(&base);
    }
}
