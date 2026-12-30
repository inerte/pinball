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
}
