use anyhow::Result;
use serde_json::Value;
use std::{collections::BTreeMap, fs, path::Path};

fn js(value: &Value) -> String {
    value.to_string()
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
        out.push_str(&format!("{pad}await mutate(ctx, {}, {});\n", js(p), js(n)));
    } else if n["kind"] == "observation" {
        out.push_str(&format!("{pad}await observe(ctx, {});\n", js(n)));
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

pub fn generate(dir: &Path, ir: &Value) -> Result<()> {
    fs::write(
        dir.join("pinball-ir.json"),
        serde_json::to_string_pretty(ir)?,
    )?;
    let mut projects: BTreeMap<String, (Value, Value, Option<String>, Vec<String>)> =
        BTreeMap::new();
    let mut source_maps = BTreeMap::new();
    for (i, test) in ir["tests"].as_array().unwrap().iter().enumerate() {
        let name = format!("case-{i}.spec.ts");
        let browser = test["browser"].as_bool().unwrap();
        let mut output = String::from(
            "import { test, mutate, observe, verify, sequence } from 'pinball-runtime';\n",
        );
        let mut mappings = vec![];
        if test["parent"].is_string() && ir["provider"] == "qemu" {
            output.push_str("import { physicalBranches } from 'pinball-runtime';\n");
            output.push_str(&format!(
                "test({}, async () => {{\n  await physicalBranches([\n",
                js(&test["name"])
            ));
            for ancestor in test["ancestors"].as_array().into_iter().flatten() {
                let branch = &ir["branches"][ancestor.as_str().unwrap()];
                output.push_str(&format!(
                    "    {{ name: {}, signature: {}, run: async (ctx) => {{\n",
                    js(ancestor),
                    js(&branch["signature"]),
                ));
                groups(&mut output, &branch["groups"], 6, &mut mappings);
                output.push_str("    } },\n");
            }
            output.push_str("  ], async (ctx) => {\n");
            groups(&mut output, &test["groups"], 4, &mut mappings);
            output.push_str("  });\n");
        } else {
            if test["parent"].is_string() {
                output.push_str("import { replayBranch } from 'pinball-runtime';\n");
            }
            let page = if browser { ", page" } else { "" };
            output.push_str(&format!(
                "test({}, async ({{ pinball{page} }}) => {{\n  const ctx = {{ ...pinball{} }};\n",
                js(&test["name"]),
                if browser { ", page" } else { "" }
            ));
            for ancestor in test["ancestors"].as_array().into_iter().flatten() {
                output.push_str(&format!(
                    "  await replayBranch(ctx, {}, async () => {{\n",
                    js(ancestor)
                ));
                groups(
                    &mut output,
                    &ir["branches"][ancestor.as_str().unwrap()]["groups"],
                    4,
                    &mut mappings,
                );
                output.push_str("  });\n");
            }
            groups(&mut output, &test["groups"], 2, &mut mappings);
        }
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
            "import {{ defineConfig }} from '@playwright/test';\nimport {{ deviceUse }} from 'pinball-runtime';\nexport default defineConfig({{testDir:'.', outputDir:process.env.PINBALL_ARTIFACT_DIR, fullyParallel:true, reporter:[['./reporter.ts']], projects:[\n{}\n], use:{{actionTimeout:5000, navigationTimeout:5000, trace:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'retain-on-failure':'off', screenshot:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'only-on-failure':'off'}}}});\n",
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
            "import {{ defineConfig }} from '@playwright/test';\nexport default defineConfig({{testDir:'.', outputDir:process.env.PINBALL_ARTIFACT_DIR, fullyParallel:true, reporter:[['./reporter.ts']], projects:{}, use:{{actionTimeout:5000, navigationTimeout:5000, trace:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'retain-on-failure':'off', screenshot:JSON.parse(process.env.PINBALL_RUN_OPTIONS ?? '{{}}').unsafeArtifacts?'only-on-failure':'off'}}}});\n",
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
