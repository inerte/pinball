use anyhow::Result;
use serde_json::Value;
use std::{collections::BTreeMap, fs, path::Path};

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
fn check_mode_expr(n: &Value) -> String {
    match n.get("compare").and_then(|c| c.get("timeout")) {
        None | Some(Value::Null) | Some(Value::Bool(false)) => "\"unpolled\"".into(),
        Some(Value::Number(num)) => {
            if num.as_f64().is_some_and(|v| v > 0.0) {
                "\"polled\"".into()
            } else {
                "\"unpolled\"".into()
            }
        }
        Some(timeout) => format!(
            "(t => typeof t === 'number' && t > 0 ? \"polled\" : \"unpolled\")({})",
            bound(timeout)
        ),
    }
}

fn push_mapping(out: &str, n: &Value, mappings: &mut Vec<Value>) {
    mappings.push(serde_json::json!({
        "generated_line": out.bytes().filter(|b| *b == b'\n').count() + 1,
        "behavior": n["origin"],
        "definition": n["source"],
        "semantic_id": n["id"],
    }));
}

fn emit_verify_entries(
    out: &mut String,
    items: &[Value],
    indent: usize,
    mappings: &mut Vec<Value>,
) {
    let pad = " ".repeat(indent);
    for item in items {
        if item["kind"] == "state" {
            let label = item.get("phrase").unwrap_or(&item["id"]);
            push_mapping(out, item, mappings);
            out.push_str(&format!(
                "{pad}  {{ state: {}, /* {} */ entries: [\n",
                js(label),
                item["id"].as_str().unwrap_or("")
            ));
            let children = item["children"].as_array().unwrap();
            emit_verify_entries(out, children, indent + 2, mappings);
            out.push_str(&format!("{pad}  ] }},\n"));
        } else if item["kind"] == "observation" {
            let mode = check_mode_expr(item);
            out.push_str(&format!("{pad}  {{ mode: {mode}, run: async () => {{\n"));
            node(out, item, indent + 4, mappings);
            out.push_str(&format!("{pad}  }} }},\n"));
        } else {
            out.push_str(&format!("{pad}  async () => {{\n"));
            node(out, item, indent + 4, mappings);
            out.push_str(&format!("{pad}  }},\n"));
        }
    }
}

fn node(out: &mut String, n: &Value, indent: usize, mappings: &mut Vec<Value>) {
    push_mapping(out, n, mappings);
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
        let is_state = n["kind"] == "state";
        let op = if is_state { "verify" } else { "sequence" };
        let label = n.get("phrase").unwrap_or(&n["id"]);
        out.push_str(&format!("{pad}await {op}({}, [\n", js(label)));
        let children = n["children"].as_array().unwrap();
        if is_state {
            emit_verify_entries(out, children, indent, mappings);
        } else {
            for child in children {
                out.push_str(&format!("{pad}  async () => {{\n"));
                node(out, child, indent + 4, mappings);
                out.push_str(&format!("{pad}  }},\n"));
            }
        }
        out.push_str(&format!("{pad}]);\n"));
    }
}

fn groups(output: &mut String, groups: &Value, indent: usize, mappings: &mut Vec<Value>) {
    let pad = " ".repeat(indent);
    for group in groups.as_array().unwrap() {
        let kind = group["kind"].as_str().unwrap();
        let ops = group["operations"].as_array().unwrap();
        if kind == "state" && ops.len() == 1 && ops[0]["kind"] == "state" {
            let state = &ops[0];
            let label = state.get("phrase").unwrap_or(&state["id"]);
            push_mapping(output, state, mappings);
            output.push_str(&format!(
                "{pad}await verify({}, /* {} */ [\n",
                js(label),
                state["id"].as_str().unwrap_or("")
            ));
            let children = state["children"].as_array().unwrap();
            emit_verify_entries(output, children, indent, mappings);
            output.push_str(&format!("{pad}]);\n"));
        } else if matches!(kind, "expect" | "state") {
            output.push_str(&format!("{pad}await verify({}, [\n", js(&group["kind"])));
            emit_verify_entries(output, ops, indent, mappings);
            output.push_str(&format!("{pad}]);\n"));
        } else {
            output.push_str(&format!("{pad}await sequence({}, [\n", js(&group["kind"])));
            for operation in ops {
                output.push_str(&format!("{pad}  async () => {{\n"));
                node(output, operation, indent + 4, mappings);
                output.push_str(&format!("{pad}  }},\n"));
            }
            output.push_str(&format!("{pad}]);\n"));
        }
    }
}

fn spec_index_width(count: usize) -> usize {
    if count <= 10 {
        1
    } else {
        (count - 1).to_string().len()
    }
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
    let width = spec_index_width(tests.len());
    for (i, test) in tests.iter().enumerate() {
        let name = format!("case-{i:0width$}.spec.ts");
        let browser = test["browser"].as_bool().unwrap();
        let mut output = String::from(
            "import { test, mutate, observe, verify, sequence, physicalBranches } from 'pinball-runtime';\n",
        );
        let remembers = test["groups"]
            .as_array()
            .unwrap()
            .iter()
            .any(|g| g["kind"] == "remember");
        if remembers {
            output.push_str("import { ScenarioValues } from 'pinball-runtime';\n");
        }
        let mut mappings = vec![];
        output.push_str(&format!(
            "test({}, async () => {{\n  await physicalBranches([\n",
            js(&test["name"])
        ));
        for ancestor in test["ancestors"].as_array().into_iter().flatten() {
            let branch = &ir["branches"][ancestor.as_str().unwrap()];
            output.push_str(&format!(
                "    {{ name: {}, source: {}, cassette: {}, signature: {}, run: async (ctx) => {{\n",
                js(ancestor),
                js(&branch["source"]),
                js(&branch["cassette"]),
                js(&branch["signature"]),
            ));
            groups(&mut output, &branch["groups"], 6, &mut mappings);
            output.push_str("    } },\n");
        }
        output.push_str("  ], async (ctx) => {\n");
        if remembers {
            output.push_str("    const values = new ScenarioValues();\n");
        }
        groups(&mut output, &test["groups"], 4, &mut mappings);
        output.push_str(&format!(
            "  }}, {{ browser: {browser}, name: {}, source: {}, cassette: {} }});\n",
            js(&test["name"]),
            js(&test["source"]),
            js(&test["cassette"]),
        ));
        output.push_str("});\n");
        fs::write(dir.join(&name), output)?;
        source_maps.insert(name.clone(), mappings);
        for env in test["environments"].as_array().unwrap() {
            let device = env["device"].as_str().map(str::to_owned);
            let base = format!(
                "{}-{}",
                env["browser"].as_str().unwrap_or("backend"),
                env["appearance"].as_str().unwrap()
            );
            let project = match &device {
                Some(name) => format!("{base}-{}", crate::devices::device_slug(name)),
                None => base,
            };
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
                let use_expr = if let Some(device) = device {
                    let mut parts = vec![format!(
                        "...deviceUse({}, {})",
                        js(&serde_json::json!(device)),
                        js(&browser)
                    )];
                    if !browser.is_null() {
                        parts.push(format!("browserName: {}", js(&browser)));
                    }
                    parts.push(format!("colorScheme: {}", js(&appearance)));
                    format!("{{ {} }}", parts.join(", "))
                } else {
                    let mut use_options = serde_json::json!({"colorScheme":appearance});
                    if !browser.is_null() {
                        use_options["browserName"] = browser;
                    }
                    js(&use_options)
                };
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

    #[test]
    fn zero_pads_filenames_above_ten_tests() {
        assert_eq!(spec_index_width(0), 1);
        assert_eq!(spec_index_width(1), 1);
        assert_eq!(spec_index_width(10), 1);
        assert_eq!(spec_index_width(11), 2);
        assert_eq!(spec_index_width(56), 2);
        assert_eq!(spec_index_width(100), 2);
        assert_eq!(spec_index_width(101), 3);

        let dir = std::env::temp_dir().join(format!("pinball-pad-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let tests: Vec<Value> = (0..12)
            .map(|i| {
                serde_json::json!({
                    "name": format!("Test {i}"),
                    "source": format!("tests/case-{i}.pin"),
                    "cassette": format!("case-{i}.json"),
                    "browser": false,
                    "ancestors": [],
                    "groups": [],
                    "environments": [{"browser": null, "appearance": "light", "device": null}],
                })
            })
            .collect();
        let ir = serde_json::json!({ "branches": {}, "tests": tests });
        generate(&dir, &ir).unwrap();
        assert!(dir.join("case-00.spec.ts").is_file());
        assert!(dir.join("case-11.spec.ts").is_file());
        assert!(!dir.join("case-0.spec.ts").is_file());
        let _ = fs::remove_dir_all(&dir);
    }

    fn obs(id: &str, read: Value, timeout: Option<Value>) -> Value {
        let mut compare = serde_json::json!({"equals": true});
        if let Some(t) = timeout {
            compare["timeout"] = t;
        }
        serde_json::json!({
            "id": id,
            "kind": "observation",
            "origin": {"file": "test.pinball", "line": 1, "column": 1},
            "source": {"file": "sem.toml", "line": 1, "column": 1},
            "read": read,
            "compare": compare,
        })
    }

    fn state_node(id: &str, phrase: Option<&str>, children: Vec<Value>) -> Value {
        let mut obj = serde_json::json!({
            "id": id,
            "kind": "state",
            "origin": {"file": "test.pinball", "line": 1, "column": 1},
            "source": {"file": "sem.toml", "line": 1, "column": 1},
            "children": children,
        });
        if let Some(p) = phrase {
            obj["phrase"] = serde_json::json!(p);
        }
        obj
    }

    #[test]
    fn classifies_polled_unpolled_and_dynamic_timeout_modes() {
        let polled = obs(
            "p",
            serde_json::json!({"op": "browser.title"}),
            Some(serde_json::json!(5000)),
        );
        let unpolled = obs(
            "u",
            serde_json::json!({"op": "browser.visible", "locator": {"testid": "a"}}),
            None,
        );
        let zero = obs(
            "z",
            serde_json::json!({"op": "browser.title"}),
            Some(serde_json::json!(0)),
        );
        let null_t = obs(
            "n",
            serde_json::json!({"op": "browser.title"}),
            Some(Value::Null),
        );
        let false_t = obs(
            "f",
            serde_json::json!({"op": "browser.title"}),
            Some(serde_json::json!(false)),
        );
        let dyn_t = obs(
            "d",
            serde_json::json!({"op": "browser.title"}),
            Some(serde_json::json!({"$pinballRef": "t", "type": "integer"})),
        );
        assert_eq!(check_mode_expr(&polled), "\"polled\"");
        assert_eq!(check_mode_expr(&unpolled), "\"unpolled\"");
        assert_eq!(check_mode_expr(&zero), "\"unpolled\"");
        assert_eq!(check_mode_expr(&null_t), "\"unpolled\"");
        assert_eq!(check_mode_expr(&false_t), "\"unpolled\"");
        let dyn_expr = check_mode_expr(&dyn_t);
        assert!(
            dyn_expr.contains("values.bind(")
                && dyn_expr.contains("typeof t === 'number' && t > 0")
        );
    }

    #[test]
    fn emits_nested_verify_trees_without_barriers_or_dedupe_and_preserves_source_maps() {
        let shell = state_node(
            "signed-in-shell",
            None,
            vec![
                obs(
                    "authenticated-session",
                    serde_json::json!({"op": "http.read", "path": "/api/messages", "result": "status", "timeout": 10000}),
                    None,
                ),
                obs(
                    "bottom-nav-chat-visible",
                    serde_json::json!({"op": "browser.visible", "locator": {"role": "link", "name": "Chat"}}),
                    None,
                ),
                obs(
                    "no-alert-banner",
                    serde_json::json!({"op": "browser.visible", "locator": {"css": "[role=\"alert\"]"}}),
                    None,
                ),
            ],
        );
        let chat = state_node(
            "chat-page",
            Some("I am on Chat"),
            vec![
                obs(
                    "page-title",
                    serde_json::json!({"op": "browser.title"}),
                    None,
                ),
                shell,
                obs(
                    "chat-not-sending",
                    serde_json::json!({"op": "browser.visible", "locator": {"role": "button", "name": "Sending"}}),
                    None,
                ),
            ],
        );
        let ir_groups = serde_json::json!([
            {"kind": "expect", "operations": [
                obs("lead-instant", serde_json::json!({"op": "browser.visible", "locator": {"testid": "flash"}}), None),
                obs("wait-ready", serde_json::json!({"op": "browser.title"}), Some(serde_json::json!(15000))),
                obs("after-wait", serde_json::json!({"op": "browser.visible", "locator": {"css": "[role=\"alert\"]"}}), None),
            ]},
            {"kind": "state", "operations": [chat]},
            {"kind": "do", "operations": [
                {
                    "id": "click-then-check",
                    "kind": "action",
                    "origin": {"file": "test.pinball", "line": 2, "column": 1},
                    "source": {"file": "sem.toml", "line": 2, "column": 1},
                    "children": [
                        {
                            "id": "click-it",
                            "kind": "action",
                            "origin": {"file": "test.pinball", "line": 2, "column": 1},
                            "source": {"file": "sem.toml", "line": 3, "column": 1},
                            "primitive": {"op": "browser.click", "locator": {"testid": "go"}},
                        },
                        obs("after-click", serde_json::json!({"op": "browser.visible", "locator": {"testid": "done"}}), None),
                    ],
                },
            ]},
        ]);
        let mut out = String::new();
        let mut mappings = vec![];
        groups(&mut out, &ir_groups, 2, &mut mappings);
        assert!(out.contains("await verify(\"I am on Chat\", /* chat-page */ ["));
        assert!(out.contains("{ state: \"signed-in-shell\", /* signed-in-shell */ entries: ["));
        assert!(out.contains("await verify(\"expect\", ["));
        assert!(out.contains("await sequence(\"do\", ["));
        assert!(out.contains("await sequence(\"click-then-check\", ["));
        assert!(!out.contains("dedupe"));
        assert!(!out.contains("barrier"));
        assert!(!out.contains("readScope"));
        let lines: Vec<&str> = out.lines().collect();
        for m in &mappings {
            let line_no = m["generated_line"].as_u64().unwrap() as usize;
            let id = m["semantic_id"].as_str().unwrap();
            assert!(
                lines[line_no - 1].contains(id),
                "source map line {line_no} does not contain {id}: {:?}",
                lines[line_no - 1]
            );
        }
    }

    #[test]
    fn emits_verify_for_multi_state_group_and_sequence_for_remember_and_setup() {
        let s1 = state_node(
            "s-one",
            Some("First state"),
            vec![obs("o1", serde_json::json!({"op": "browser.title"}), None)],
        );
        let s2 = state_node(
            "s-two",
            Some("Second state"),
            vec![obs("o2", serde_json::json!({"op": "browser.url"}), None)],
        );
        let ir_groups = serde_json::json!([
            {"kind": "setup", "operations": [{
                "id": "seed",
                "kind": "setup",
                "origin": {"file": "t.pinball", "line": 1, "column": 1},
                "source": {"file": "s.toml", "line": 1, "column": 1},
                "primitive": {"op": "http.request", "path": "/seed"},
            }]},
            {"kind": "remember", "operations": [{
                "id": "cap",
                "kind": "value",
                "as": "orig",
                "origin": {"file": "t.pinball", "line": 2, "column": 1},
                "source": {"file": "s.toml", "line": 2, "column": 1},
                "read": {"op": "browser.title"},
            }]},
            {"kind": "state", "operations": [s1, s2]},
        ]);
        let mut out = String::new();
        let mut mappings = vec![];
        groups(&mut out, &ir_groups, 2, &mut mappings);
        assert!(out.contains("await sequence(\"setup\", ["));
        assert!(out.contains("await sequence(\"remember\", ["));
        assert!(out.contains("await verify(\"state\", ["));
        assert!(out.contains("{ state: \"First state\", /* s-one */ entries: ["));
        assert!(out.contains("{ state: \"Second state\", /* s-two */ entries: ["));
    }
}
