mod backend;
mod devices;
mod diagnostic;
mod environment;
mod trace;
use environment::{
    build_managed_guest, fnv1a_64, manage_cache, parse_helpers_config, parse_mocks_config,
    project_cache, project_config, project_matrix, qemu_config, qemu_settings,
    validate_environment_config, validate_helpers_in_ir, validate_mocks_in_ir,
};
mod language;
mod semantics;

use anyhow::{Context, Result, bail};
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    env, fs,
    path::{Path, PathBuf},
    process::{Command, ExitCode},
    time::{Duration, Instant, SystemTime},
};

const KEEP_COMPILED_RUNS: usize = 5;
const AUTO_PRUNE_MIN_AGE: Duration = Duration::from_secs(3600);
const TRANSIENT_MIN_AGE: Duration = Duration::from_secs(3600);

fn is_hex16(s: &str) -> bool {
    s.len() == 16 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn is_compiled_run_dir(name: &str) -> bool {
    name.strip_prefix("run-").is_some_and(is_hex16)
        || name.strip_prefix("branch-build-").is_some_and(is_hex16)
}

fn is_digits(s: &str) -> bool {
    !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit())
}

fn is_transient_leftover(name: &str, is_dir: bool) -> bool {
    (is_dir && name.strip_prefix("build-").is_some_and(is_digits))
        || (is_dir
            && name
                .strip_prefix("qemu-run-")
                .and_then(|rest| rest.split_once('-'))
                .is_some_and(|(a, b)| is_digits(a) && is_digits(b)))
        || (!is_dir && name.strip_prefix("status-").is_some_and(is_digits))
}

fn touch_compiled_dir(dir: &Path) {
    if let Ok(file) = fs::OpenOptions::new()
        .write(true)
        .open(dir.join("manifest.json"))
    {
        let _ = file.set_modified(SystemTime::now());
    }
}

fn compiled_last_used(path: &Path) -> SystemTime {
    path.join("manifest.json")
        .metadata()
        .and_then(|meta| meta.modified())
        .or_else(|_| path.metadata().and_then(|meta| meta.modified()))
        .unwrap_or(SystemTime::UNIX_EPOCH)
}

fn prune_compiled_cache(
    base: &Path,
    keep_current: Option<&Path>,
    keep_count: usize,
    min_age: Duration,
    clear: bool,
) -> Vec<String> {
    if !base.is_dir() {
        return Vec::new();
    }
    let Ok(entries) = fs::read_dir(base) else {
        return Vec::new();
    };
    let now = SystemTime::now();
    let keep_name = keep_current.and_then(|p| p.file_name().and_then(|n| n.to_str()));
    let keep_others = if clear {
        0
    } else if keep_name.is_some_and(is_compiled_run_dir) {
        keep_count.saturating_sub(1)
    } else {
        keep_count
    };

    let mut compiled = Vec::new();
    let mut removed = Vec::new();
    for entry in entries.flatten() {
        let Ok(file_type) = entry.file_type() else {
            continue;
        };
        if file_type.is_symlink() {
            continue;
        }
        let path = entry.path();
        if keep_current == Some(path.as_path()) {
            continue;
        }
        let name = entry.file_name().to_string_lossy().into_owned();
        if file_type.is_dir() && is_compiled_run_dir(&name) {
            compiled.push((compiled_last_used(&path), name, path));
        } else if clear && file_type.is_dir() && name == "compiled" {
            if fs::remove_dir_all(&path).is_ok() {
                removed.push(name);
            }
        } else if is_transient_leftover(&name, file_type.is_dir()) {
            let mtime = entry
                .metadata()
                .and_then(|meta| meta.modified())
                .unwrap_or(now);
            if now.duration_since(mtime).unwrap_or(Duration::ZERO) >= TRANSIENT_MIN_AGE {
                let deleted = if file_type.is_dir() {
                    fs::remove_dir_all(&path)
                } else {
                    fs::remove_file(&path)
                };
                if deleted.is_ok() {
                    removed.push(name);
                }
            }
        }
    }

    compiled.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| b.1.cmp(&a.1)));
    for (mtime, name, path) in compiled.into_iter().skip(keep_others) {
        if now.duration_since(mtime).unwrap_or(Duration::ZERO) >= min_age
            && fs::remove_dir_all(&path).is_ok()
        {
            removed.push(name);
        }
    }
    removed.sort();
    removed
}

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
fn branch_ancestors<'a>(
    scenario: &'a language::Scenario,
    branches: &std::collections::BTreeMap<&str, &'a language::Scenario>,
) -> Result<Vec<&'a language::Scenario>> {
    let mut path = Vec::new();
    let mut seen = std::collections::BTreeSet::new();
    if scenario.branch {
        seen.insert(scenario.name.as_str());
    }
    let mut current = scenario;
    while let Some((name, source)) = &current.parent {
        current = branches
            .get(name.as_str())
            .copied()
            .with_context(|| format!("{source}: unknown parent branch {name:?}"))?;
        if !seen.insert(name.as_str()) {
            let chain = std::iter::once(scenario.name.as_str())
                .chain(
                    path.iter()
                        .map(|ancestor: &&language::Scenario| ancestor.name.as_str()),
                )
                .chain(std::iter::once(name.as_str()))
                .collect::<Vec<_>>()
                .join(" -> ");
            bail!("{source}: cyclic branch dependency {chain}");
        }
        path.push(current);
    }
    path.reverse();
    Ok(path)
}

fn effective_matrix<'a>(
    declarations: impl IntoIterator<Item = &'a language::Scenario>,
) -> Result<std::collections::BTreeMap<&'a str, &'a [String]>> {
    let mut matrix = std::collections::BTreeMap::<&str, &[String]>::new();
    for declaration in declarations {
        for (dimension, values) in &declaration.matrix {
            if let Some(allowed) = matrix.insert(dimension, values)
                && values.iter().any(|value| !allowed.contains(value))
            {
                bail!(
                    "{}: incompatible {dimension} matrix in {:?}",
                    declaration.source,
                    declaration.name
                );
            }
        }
    }
    Ok(matrix)
}

fn resolve_groups(scenario: &language::Scenario, vocab: &semantics::Vocabulary) -> Result<Value> {
    let mut groups = vec![];
    let mut names = std::collections::BTreeSet::new();
    for group in &scenario.steps {
        let kind = match group.kind.as_str() {
            "setup" => "setup",
            "do" => "action",
            "remember" => "value",
            "state" => "state",
            _ => "observation",
        };
        let operations = group
            .phrases
            .iter()
            .map(|phrase| {
                let mut op = if kind == "value" {
                    let (read, name) = phrase.capture()?;
                    let mut op = vocab.resolve(kind, &read, &names)?;
                    if !names.insert(name.clone()) {
                        bail!("{}: duplicate remembered name {name}", phrase.source);
                    }
                    op["as"] = json!(name);
                    op
                } else {
                    vocab.resolve(kind, phrase, &names)?
                };
                op["phrase"] = json!(phrase.text);
                Ok(op)
            })
            .collect::<Result<Vec<_>>>()?;
        groups.push(json!({"kind":group.kind,"operations":operations}));
    }
    Ok(json!(groups))
}

fn cassette_slug(name: &str) -> String {
    let mut slug = String::new();
    let mut last_dash = false;
    for ch in name.chars() {
        if ch.is_ascii_alphanumeric() {
            slug.push(ch.to_ascii_lowercase());
            last_dash = false;
        } else if !last_dash && !slug.is_empty() {
            slug.push('-');
            last_dash = true;
        }
    }
    let trimmed = slug.trim_matches('-');
    let capped = if trimmed.len() > 80 {
        trimmed[..80].trim_end_matches('-')
    } else {
        trimmed
    };
    if capped.is_empty() {
        "scenario".to_owned()
    } else {
        capped.to_owned()
    }
}

fn cassette_paths(
    scenarios: &[language::Scenario],
) -> std::collections::BTreeMap<(bool, String, String), String> {
    let mut counts = std::collections::BTreeMap::<(String, String), usize>::new();
    for s in scenarios {
        let stem = s
            .source
            .file
            .strip_suffix(".pinball")
            .unwrap_or(&s.source.file)
            .to_owned();
        let slug = cassette_slug(&s.name);
        *counts.entry((stem, slug)).or_insert(0) += 1;
    }
    let mut result = std::collections::BTreeMap::new();
    for s in scenarios {
        let stem = s
            .source
            .file
            .strip_suffix(".pinball")
            .unwrap_or(&s.source.file)
            .to_owned();
        let slug = cassette_slug(&s.name);
        let file = if counts[&(stem.clone(), slug.clone())] > 1 {
            let suffix = (fnv1a_64(s.name.as_bytes()) >> 32) as u32;
            format!("{stem}/{slug}-{suffix:08x}.json")
        } else {
            format!("{stem}/{slug}.json")
        };
        result.insert((s.branch, s.source.file.clone(), s.name.clone()), file);
    }
    result
}

fn format_source(source: &Value) -> String {
    match (
        source["file"].as_str(),
        source["line"].as_u64(),
        source["column"].as_u64(),
    ) {
        (Some(file), Some(line), Some(column)) => format!("{file}:{line}:{column}"),
        _ => "?".to_owned(),
    }
}

fn collect_upload_paths(
    root: &Path,
    node: &Value,
    uploads: &mut std::collections::BTreeMap<String, String>,
) -> Result<()> {
    if node["primitive"]["op"].as_str() == Some("browser.upload") {
        let source = format_source(&node["origin"]);
        let path = node["primitive"]["path"]
            .as_str()
            .filter(|s| !s.is_empty())
            .with_context(|| format!("{source}: browser.upload path must be a nonempty string"))?;
        if Path::new(path).is_absolute() {
            bail!("{source}: browser.upload path must be relative to project root: {path}");
        }
        let resolved = fs::canonicalize(root.join(path))
            .with_context(|| format!("{source}: browser.upload file not found: {path}"))?;
        if !resolved.starts_with(root) {
            bail!("{source}: browser.upload path escapes project root: {path}");
        }
        if !resolved.is_file() {
            bail!("{source}: browser.upload path must be a regular file: {path}");
        }
        let bytes = fs::read(&resolved)
            .with_context(|| format!("{source}: failed to read browser.upload file: {path}"))?;
        uploads.insert(
            path.to_owned(),
            format!("{}:{:016x}", bytes.len(), fnv1a_64(&bytes)),
        );
    }
    for child in nested(node) {
        collect_upload_paths(root, child, uploads)?;
    }
    Ok(())
}

fn validate_upload_paths(
    root: &Path,
    groups: &Value,
) -> Result<std::collections::BTreeMap<String, String>> {
    let mut uploads = std::collections::BTreeMap::new();
    collect_upload_paths(root, groups, &mut uploads)?;
    Ok(uploads)
}

fn branch_definition(
    root: &Path,
    declaration: &language::Scenario,
    vocab: &semantics::Vocabulary,
    cassette: &str,
) -> Result<Value> {
    let groups = resolve_groups(declaration, vocab)?;
    let uploads = validate_upload_paths(root, &groups)?;
    let mut sig = vocab.execution_signature(&groups);
    if !uploads.is_empty() {
        sig.as_object_mut()
            .expect("execution signature is an object")
            .insert("uploads".into(), json!(uploads));
    }
    let signature = sig.to_string();
    Ok(json!({
        "signature": signature,
        "name": declaration.name, "source": declaration.source,
        "parent": declaration.parent.as_ref().map(|p| &p.0),
        "cassette": cassette,
        "groups": groups, "matrix": declaration.matrix,
    }))
}

fn parse_shard(spec: &str) -> Result<(usize, usize)> {
    let (index_raw, total_raw) = spec
        .split_once('/')
        .filter(|(_, rest)| !rest.contains('/'))
        .with_context(|| {
            format!("invalid --shard value {spec:?}; expected INDEX/TOTAL with 1 <= INDEX <= TOTAL")
        })?;
    let index = index_raw.parse::<usize>().with_context(|| {
        format!("invalid --shard value {spec:?}; expected INDEX/TOTAL with 1 <= INDEX <= TOTAL")
    })?;
    let total = total_raw.parse::<usize>().with_context(|| {
        format!("invalid --shard value {spec:?}; expected INDEX/TOTAL with 1 <= INDEX <= TOTAL")
    })?;
    if total == 0 || index == 0 || index > total {
        bail!("invalid --shard value {spec:?}; expected INDEX/TOTAL with 1 <= INDEX <= TOTAL");
    }
    Ok((index, total))
}

fn parse_shard_weights(path: &Path) -> Result<std::collections::BTreeMap<String, u64>> {
    let raw = fs::read_to_string(path)
        .with_context(|| format!("could not read --shard-weights {}", path.display()))?;
    let parsed: Value = serde_json::from_str(&raw)
        .with_context(|| format!("invalid JSON in --shard-weights {}", path.display()))?;
    let map = parsed.as_object().context(
        "--shard-weights must be a JSON object mapping scenario names to positive durations (ms)",
    )?;
    let mut weights = std::collections::BTreeMap::new();
    for (name, value) in map {
        let ms = value.as_f64().with_context(|| {
            format!("--shard-weights entry {name:?} must be a positive number (ms)")
        })?;
        if !ms.is_finite() || ms <= 0.0 {
            bail!("--shard-weights entry {name:?} must be a finite positive number (ms)");
        }
        let rounded = ms.round().clamp(1.0, (u64::MAX / 2) as f64) as u64;
        weights.insert(name.clone(), rounded);
    }
    Ok(weights)
}

#[cfg(test)]
fn select_shard(tests: Vec<Value>, index: usize, total: usize) -> Vec<Value> {
    select_shard_with_weights(tests, index, total, None)
}

fn select_shard_with_weights(
    tests: Vec<Value>,
    index: usize,
    total: usize,
    weights: Option<&std::collections::BTreeMap<String, u64>>,
) -> Vec<Value> {
    use std::collections::{BTreeMap, BTreeSet};

    if tests.is_empty() {
        return Vec::new();
    }
    if total == 1 {
        return tests;
    }

    let env_count = |test: &Value| -> u64 {
        test["environments"]
            .as_array()
            .map_or(1, |envs| envs.len().max(1) as u64)
    };

    let fallback_per_env: u64 = if let Some(map) = weights {
        let mut samples: Vec<u64> = tests
            .iter()
            .filter_map(|t| {
                let name = t["name"].as_str()?;
                let w = *map.get(name)?;
                Some((w / env_count(t)).max(1))
            })
            .collect();
        if samples.is_empty() {
            samples = map.values().copied().collect();
        }
        if samples.is_empty() {
            1
        } else {
            samples.sort_unstable();
            samples[samples.len() / 2].max(1)
        }
    } else {
        1
    };

    let weight_of = |test: &Value| -> u64 {
        let envs = env_count(test);
        match weights {
            Some(map) => test["name"]
                .as_str()
                .and_then(|name| map.get(name).copied())
                .unwrap_or_else(|| fallback_per_env.saturating_mul(envs)),
            None => envs,
        }
    };

    let split_individually = weights.is_some();
    let total_weight: u128 = tests.iter().map(|t| u128::from(weight_of(t))).sum();
    let w_cap = total_weight.div_ceil(total as u128);
    let mut direct_tests: BTreeMap<Option<String>, Vec<Value>> = BTreeMap::new();
    let mut children: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut roots: BTreeSet<String> = BTreeSet::new();

    for test in tests {
        let parent = test["parent"].as_str().map(str::to_owned);
        if let Some(ancestors) = test["ancestors"].as_array() {
            let names: Vec<&str> = ancestors.iter().filter_map(Value::as_str).collect();
            if let Some(first) = names.first() {
                roots.insert((*first).to_owned());
            }
            for pair in names.windows(2) {
                children
                    .entry(pair[0].to_owned())
                    .or_default()
                    .insert(pair[1].to_owned());
            }
        }
        direct_tests.entry(parent).or_default().push(test);
    }

    struct Cluster {
        key: String,
        ancestors: BTreeSet<String>,
        weight: u128,
        tests: Vec<Value>,
    }

    fn collect_subtree(
        branch: &str,
        direct_tests: &mut BTreeMap<Option<String>, Vec<Value>>,
        children: &BTreeMap<String, BTreeSet<String>>,
    ) -> Vec<Value> {
        let mut all = direct_tests
            .remove(&Some(branch.to_owned()))
            .unwrap_or_default();
        if let Some(child_names) = children.get(branch) {
            for child in child_names {
                all.extend(collect_subtree(child, direct_tests, children));
            }
        }
        all
    }

    fn weight_subtree(
        branch: &str,
        direct_tests: &BTreeMap<Option<String>, Vec<Value>>,
        children: &BTreeMap<String, BTreeSet<String>>,
        weight_of: &dyn Fn(&Value) -> u64,
    ) -> u128 {
        let own: u128 = direct_tests
            .get(&Some(branch.to_owned()))
            .map_or(0, |list| {
                list.iter().map(|t| u128::from(weight_of(t))).sum()
            });
        let child_sum: u128 = children.get(branch).map_or(0, |child_names| {
            child_names
                .iter()
                .map(|c| weight_subtree(c, direct_tests, children, weight_of))
                .sum()
        });
        own + child_sum
    }

    fn make_cluster(key: String, tests: Vec<Value>, weight_of: &dyn Fn(&Value) -> u64) -> Cluster {
        let ancestors: BTreeSet<String> = tests
            .iter()
            .filter_map(|t| t["ancestors"].as_array())
            .flatten()
            .filter_map(Value::as_str)
            .map(str::to_owned)
            .collect();
        let weight: u128 = tests.iter().map(|t| u128::from(weight_of(t))).sum();
        Cluster {
            key,
            ancestors,
            weight,
            tests,
        }
    }

    fn push_oversized(
        prefix: &str,
        own: Vec<Value>,
        w_cap: u128,
        split_individually: bool,
        weight_of: &dyn Fn(&Value) -> u64,
        clusters: &mut Vec<Cluster>,
    ) {
        if split_individually {
            for (idx, test) in own.into_iter().enumerate() {
                let name = test["name"].as_str().unwrap_or("");
                clusters.push(make_cluster(
                    format!("{prefix}:{name}#{idx}"),
                    vec![test],
                    weight_of,
                ));
            }
            return;
        }
        let mut chunk = Vec::new();
        let mut chunk_weight = 0u128;
        let mut chunk_idx = 0usize;
        for test in own {
            let tw = u128::from(weight_of(&test));
            if !chunk.is_empty() && chunk_weight + tw > w_cap {
                clusters.push(make_cluster(
                    format!("{prefix}#{chunk_idx}"),
                    chunk,
                    weight_of,
                ));
                chunk = Vec::new();
                chunk_weight = 0;
                chunk_idx += 1;
            }
            chunk_weight += tw;
            chunk.push(test);
        }
        if !chunk.is_empty() {
            clusters.push(make_cluster(
                format!("{prefix}#{chunk_idx}"),
                chunk,
                weight_of,
            ));
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn partition_branch(
        branch: &str,
        direct_tests: &mut BTreeMap<Option<String>, Vec<Value>>,
        children: &BTreeMap<String, BTreeSet<String>>,
        w_cap: u128,
        split_individually: bool,
        weight_of: &dyn Fn(&Value) -> u64,
        clusters: &mut Vec<Cluster>,
    ) {
        let total_in_subtree = weight_subtree(branch, direct_tests, children, weight_of);
        if total_in_subtree == 0 {
            return;
        }
        if total_in_subtree <= w_cap {
            let group = collect_subtree(branch, direct_tests, children);
            clusters.push(make_cluster(format!("branch:{branch}"), group, weight_of));
            return;
        }
        let own = direct_tests
            .remove(&Some(branch.to_owned()))
            .unwrap_or_default();
        if !own.is_empty() {
            push_oversized(
                &format!("branch:{branch}"),
                own,
                w_cap,
                split_individually,
                weight_of,
                clusters,
            );
        }
        if let Some(child_names) = children.get(branch) {
            for child in child_names {
                partition_branch(
                    child,
                    direct_tests,
                    children,
                    w_cap,
                    split_individually,
                    weight_of,
                    clusters,
                );
            }
        }
    }

    let mut clusters = Vec::new();
    if let Some(unbranched) = direct_tests.remove(&None) {
        push_oversized(
            "root",
            unbranched,
            w_cap,
            split_individually,
            &weight_of,
            &mut clusters,
        );
    }
    for root in &roots {
        partition_branch(
            root,
            &mut direct_tests,
            &children,
            w_cap,
            split_individually,
            &weight_of,
            &mut clusters,
        );
    }

    clusters.sort_by(|a, b| {
        b.weight
            .cmp(&a.weight)
            .then_with(|| b.ancestors.len().cmp(&a.ancestors.len()))
            .then_with(|| a.key.cmp(&b.key))
    });

    let mut shards: Vec<(u128, BTreeSet<String>, Vec<Value>)> = (0..total)
        .map(|_| (0, BTreeSet::new(), Vec::new()))
        .collect();
    for cluster in clusters {
        let target = shards
            .iter()
            .enumerate()
            .min_by_key(|(i, (load, branches, _))| {
                let new_ancestors = cluster.ancestors.difference(branches).count();
                (*load, new_ancestors, branches.len(), *i)
            })
            .map(|(i, _)| i)
            .expect("total >= 1");
        let slot = &mut shards[target];
        slot.0 = slot.0.saturating_add(cluster.weight);
        slot.1.extend(cluster.ancestors);
        slot.2.extend(cluster.tests);
    }

    shards
        .into_iter()
        .nth(index - 1)
        .map(|(_, _, list)| list)
        .unwrap_or_default()
}

struct CompileInput {
    paths: Vec<PathBuf>,
    check_operations: bool,
}

#[allow(clippy::too_many_arguments)]
fn compile(
    root: &Path,
    input: CompileInput,
    vocab: &semantics::Vocabulary,
    affected: Option<&str>,
    build: Option<&str>,
    test_filter: Option<&str>,
    device_filter: Option<&str>,
    shard: Option<(usize, usize)>,
    shard_weights: Option<&std::collections::BTreeMap<String, u64>>,
    timings: bool,
) -> Result<Value> {
    if let Some(device) = device_filter
        && !crate::devices::is_known_device(device)
    {
        bail!("unknown Playwright device {device:?} for --device");
    }
    let start = Instant::now();
    let mut parsed = vec![];
    let mut skipped = vec![];
    let mut used = BTreeSet::new();
    for path in &input.paths {
        let relative = path.strip_prefix(root).unwrap_or(path).to_string_lossy();
        parsed.extend(language::parse(&relative, &fs::read_to_string(path)?)?);
    }
    let cassettes = cassette_paths(&parsed);
    if let Some(name) = build {
        let source = parsed
            .iter()
            .find(|scenario| scenario.branch && scenario.name == name)
            .with_context(|| format!("unknown branch {name:?}"))?
            .source
            .clone();
        skipped.extend(parsed.extract_if(.., |scenario| !scenario.branch));
        parsed.push(language::Scenario {
            branch: false,
            parent: Some((name.to_owned(), source.clone())),
            name: format!("Build branch {name}"),
            source,
            steps: vec![],
            matrix: vec![],
        });
    }
    let mut branches = std::collections::BTreeMap::new();
    for scenario in parsed.iter().filter(|scenario| scenario.branch) {
        if let Some(previous) = branches.insert(scenario.name.as_str(), scenario) {
            bail!(
                "{}: duplicate branch {:?}, first defined at {}",
                scenario.source,
                scenario.name,
                previous.source
            );
        }
    }
    for scenario in branches.values() {
        let ancestors = branch_ancestors(scenario, &branches)?;
        effective_matrix(ancestors.into_iter().chain(std::iter::once(*scenario)))?;
    }
    let mut branch_ir = std::collections::BTreeMap::new();
    if parsed.iter().all(|scenario| scenario.branch) {
        for declaration in branches.values() {
            let cassette = cassettes
                .get(&(
                    true,
                    declaration.source.file.clone(),
                    declaration.name.clone(),
                ))
                .map(String::as_str)
                .unwrap_or("");
            branch_ir.insert(
                declaration.name.clone(),
                branch_definition(root, declaration, vocab, cassette)?,
            );
        }
    }
    let config = project_config(root)?;
    validate_environment_config(&config)?;
    let default_matrix = project_matrix(&config)?;
    let parsing = start.elapsed();
    let resolution = Instant::now();
    let test_candidates: Vec<&language::Scenario> =
        parsed.iter().filter(|scenario| !scenario.branch).collect();
    let selected_tests = if let Some(filter) = test_filter {
        let exact = test_candidates.iter().any(|s| s.name == filter);
        let needle = filter.to_lowercase();
        let (matched, excluded): (Vec<_>, Vec<_>) = test_candidates.into_iter().partition(|s| {
            if exact {
                s.name == filter
            } else {
                s.name.to_lowercase().contains(&needle)
            }
        });
        if matched.is_empty() {
            bail!("no scenarios matched --test {filter:?}");
        }
        if input.check_operations {
            for scenario in excluded {
                collect_usage(&resolve_groups(scenario, vocab)?, &mut used);
            }
        }
        matched
    } else {
        test_candidates
    };
    let mut tests = vec![];
    for scenario in selected_tests {
        let ancestors = branch_ancestors(scenario, &branches)?;
        let groups = resolve_groups(scenario, vocab)?;
        collect_usage(&groups, &mut used);
        validate_upload_paths(root, &groups)?;
        let mut uses_browser = browser(&groups);
        let mut is_affected = affected.is_none_or(|id| contains(&groups, id));
        let matrix = effective_matrix(ancestors.iter().copied().chain(std::iter::once(scenario)))?;
        for declaration in &ancestors {
            if !branch_ir.contains_key(&declaration.name) {
                let cassette = cassettes
                    .get(&(
                        true,
                        declaration.source.file.clone(),
                        declaration.name.clone(),
                    ))
                    .map(String::as_str)
                    .unwrap_or("");
                branch_ir.insert(
                    declaration.name.clone(),
                    branch_definition(root, declaration, vocab, cassette)?,
                );
            }
            let resolved = &branch_ir[&declaration.name]["groups"];
            uses_browser |= browser(resolved);
            is_affected |= affected.is_some_and(|id| contains(resolved, id));
        }
        if !is_affected {
            continue;
        }
        let mut browsers = vec![if uses_browser {
            json!("chromium")
        } else {
            Value::Null
        }];
        let mut appearances = vec!["light".to_string()];
        let mut devices: Vec<Option<String>> = vec![None];
        let mut has_browser = false;
        let mut has_appearance = false;
        let mut has_device = false;
        for (dimension, values) in matrix {
            if dimension == "browser" {
                if !uses_browser {
                    bail!(
                        "{}: browser matrix requires browser operations",
                        scenario.source
                    );
                }
                has_browser = true;
                browsers = values.iter().map(|v| json!(v.to_lowercase())).collect();
            } else if dimension == "device" {
                if !uses_browser {
                    bail!(
                        "{}: device matrix requires browser operations",
                        scenario.source
                    );
                }
                has_device = true;
                devices = values.iter().map(|v| Some(v.clone())).collect();
            } else {
                has_appearance = true;
                appearances = values.to_vec();
            }
        }
        if uses_browser
            && !has_browser
            && let Some(values) = default_matrix.get("browser")
        {
            browsers = values.iter().map(|v| json!(v.to_lowercase())).collect();
        }
        if !has_appearance && let Some(values) = default_matrix.get("appearance") {
            appearances = values.to_vec();
        }
        if uses_browser
            && !has_device
            && let Some(values) = default_matrix.get("device")
        {
            has_device = true;
            devices = values.iter().map(|v| Some(v.clone())).collect();
        }
        if uses_browser && !has_device {
            bail!(
                "{}: browser scenario requires a device matrix (in the scenario, an ancestor branch, or [matrix] in pinball.toml)",
                scenario.source
            );
        }
        let mut environments: Vec<_> = browsers
            .into_iter()
            .flat_map(|b| {
                let appearances = &appearances;
                let devices = &devices;
                appearances.iter().flat_map(move |a| {
                    let b = b.clone();
                    devices.iter().map(move |d| {
                        let mut env = json!({"browser": b, "appearance": a});
                        if let Some(device) = d {
                            env["device"] = json!(device);
                        }
                        env
                    })
                })
            })
            .collect();
        if let Some(device) = device_filter {
            environments.retain(|env| env.get("device").and_then(Value::as_str) == Some(device));
            if environments.is_empty() {
                continue;
            }
        }
        let cassette = cassettes
            .get(&(false, scenario.source.file.clone(), scenario.name.clone()))
            .cloned()
            .unwrap_or_default();
        tests.push(json!({"name":scenario.name,"source":scenario.source,"cassette":cassette,"groups":groups,"browser":uses_browser,"environments":environments,"parent":scenario.parent.as_ref().map(|p| &p.0),"ancestors":ancestors.iter().map(|a| &a.name).collect::<Vec<_>>()}));
    }
    if device_filter.is_some() && tests.is_empty() && affected.is_none() {
        bail!("no scenarios matched --device {:?}", device_filter.unwrap());
    }
    // Count selected scenarios before device, affected and shard filtering.
    // Resolve only the remaining declarations for project-wide usage.
    if input.check_operations {
        for (name, branch) in &branches {
            if let Some(ir) = branch_ir.get(*name) {
                collect_usage(&ir["groups"], &mut used);
            } else {
                collect_usage(&resolve_groups(branch, vocab)?, &mut used);
            }
        }
        for path in other_tests(root, &input.paths)? {
            let relative = path.strip_prefix(root).unwrap_or(&path).to_string_lossy();
            skipped.extend(language::parse(&relative, &fs::read_to_string(&path)?)?);
        }
        for scenario in &skipped {
            collect_usage(&resolve_groups(scenario, vocab)?, &mut used);
        }
        vocab.check_operations(&used)?;
    }
    if let Some((index, total)) = shard {
        tests = select_shard_with_weights(tests, index, total, shard_weights);
    }
    if timings {
        eprintln!(
            "parse_us={} resolve_us={}",
            parsing.as_micros(),
            resolution.elapsed().as_micros()
        );
    }
    if shard.is_some() || !tests.is_empty() {
        let required: std::collections::BTreeSet<_> = tests
            .iter()
            .flat_map(|test| test["ancestors"].as_array().unwrap())
            .filter_map(Value::as_str)
            .collect();
        branch_ir.retain(|name, _| required.contains(name.as_str()));
    }
    let ir = json!({"version":2,"branches":branch_ir,"tests":tests,"provider":"qemu"});
    validate_mocks_in_ir(&config, &ir)?;
    validate_helpers_in_ir(root, &config, &ir)?;
    Ok(ir)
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
        "# Configure [environment.qemu] and optional [matrix] defaults here.\n",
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
// Selected paths include branches. Focused runs must also account for
// operations used only by other tests.
fn other_tests(root: &Path, paths: &[PathBuf]) -> Result<Vec<PathBuf>> {
    let tests = root.join("tests");
    if !tests.is_dir() {
        return Ok(vec![]);
    }
    let selected: BTreeSet<_> = paths.iter().collect();
    Ok(semantics::files(&tests, "pinball")?
        .into_iter()
        .filter(|path| !selected.contains(path))
        .collect())
}

fn collect_usage(value: &Value, used: &mut BTreeSet<String>) {
    if let Some(id) = value["id"].as_str() {
        used.insert(id.to_owned());
    }
    for child in nested(value) {
        collect_usage(child, used);
    }
}

fn run_cache_key(
    root: &Path,
    paths: &[PathBuf],
    affected: Option<&str>,
    test_filter: Option<&str>,
    device_filter: Option<&str>,
    shard: Option<(usize, usize)>,
    shard_weights_raw: Option<&[u8]>,
) -> Result<String> {
    use std::hash::{DefaultHasher, Hash, Hasher};
    let mut hash = DefaultHasher::new();
    affected.hash(&mut hash);
    test_filter.hash(&mut hash);
    device_filter.hash(&mut hash);
    shard.hash(&mut hash);
    shard_weights_raw.hash(&mut hash);
    for compiler_source in [
        include_str!("main.rs"),
        include_str!("language.rs"),
        include_str!("semantics.rs"),
        include_str!("backend.rs"),
        include_str!("devices.rs"),
        include_str!("diagnostic.rs"),
        include_str!("environment.rs"),
        include_str!("../Cargo.lock"),
    ] {
        compiler_source.hash(&mut hash);
    }
    paths.hash(&mut hash);
    for path in paths
        .iter()
        .cloned()
        .chain(other_tests(root, paths)?)
        .chain(semantics::files(&root.join("semantics"), "toml")?)
        .chain(Some(root.join("pinball.toml")).filter(|p| p.exists()))
    {
        path.strip_prefix(root).unwrap_or(&path).hash(&mut hash);
        fs::read(path)?.hash(&mut hash);
    }
    Ok(format!("run-{:016x}", hash.finish()))
}

fn pinball_version() -> &'static str {
    option_env!("PINBALL_VERSION")
        .filter(|v| !v.is_empty())
        .unwrap_or(env!("CARGO_PKG_VERSION"))
}

fn run(args: &[String], json_output: bool) -> Result<u8> {
    let command = args.first().map(String::as_str).unwrap_or("help");
    let mut positional = None;
    let mut cache_name = None;
    let mut options = std::collections::BTreeMap::new();
    let mut flags = std::collections::BTreeSet::new();
    let execution = matches!(command, "run" | "branch");
    let mut tokens = args.iter().skip(1).map(String::as_str);
    while let Some(token) = tokens.next() {
        match token {
            "--" if command == "run" => break,
            "--json" => continue,
            "--no-cache" if command == "run" => continue,
            "--record" | "--record-all" | "--live" if command == "run" => {
                flags.insert(token);
                continue;
            }
            "--timings" if matches!(command, "run" | "compile" | "check" | "explain") => {
                flags.insert(token);
                continue;
            }
            "--unsafe-artifacts" | "--qemu-diagnostics" if execution => {
                flags.insert(token);
                continue;
            }
            "--redact-file" if execution => {}
            "--root" => {}
            "--payload" | "--output" | "--browser" | "--cache" if command == "guest" => {}
            "--runtime" if command == "init" => {}
            "--used-by" if command == "vocabulary" => {}
            "--affected" | "--test" | "-t" | "--device" | "--shard" | "--shard-weights"
                if matches!(command, "run" | "check" | "compile" | "explain") => {}
            other if other.starts_with('-') => bail!("unexpected option {other} for {command}"),
            path => {
                if matches!(command, "cache" | "branch")
                    && positional.is_some()
                    && cache_name.is_none()
                {
                    cache_name = Some(path);
                    continue;
                }
                if command == "init" || positional.replace(path).is_some() {
                    bail!("unexpected argument {path}");
                }
                continue;
            }
        }
        let key = if token == "-t" { "--test" } else { token };
        let value = tokens
            .next()
            .filter(|v| !v.starts_with('-') && !v.is_empty())
            .with_context(|| format!("missing value for {token}"))?;
        if options.insert(key, value).is_some() {
            bail!("duplicate option {key}");
        }
    }
    let option = |name: &str| options.get(name).copied();
    let test_filter = option("--test");
    let device_filter = option("--device");
    let shard = option("--shard").map(parse_shard).transpose()?;
    let shard_weights_path = option("--shard-weights").map(PathBuf::from);
    if shard_weights_path.is_some() && shard.is_none() {
        bail!("--shard-weights requires --shard INDEX/TOTAL");
    }
    let (shard_weights, shard_weights_raw) = if let Some(path) = &shard_weights_path {
        let resolved = fs::canonicalize(path)
            .with_context(|| format!("could not open --shard-weights {}", path.display()))?;
        let raw = fs::read(&resolved)
            .with_context(|| format!("could not read --shard-weights {}", path.display()))?;
        let parsed = parse_shard_weights(&resolved)?;
        (Some(parsed), Some(raw))
    } else {
        (None, None)
    };
    let record = flags.contains("--record");
    let record_all = flags.contains("--record-all");
    let live = flags.contains("--live");
    if record && live {
        bail!("--record and --live cannot be used together");
    }
    if record_all && !record {
        bail!("--record-all requires --record");
    }
    let mock_mode = if record {
        "record"
    } else if live {
        "live"
    } else {
        "replay"
    };
    let root = fs::canonicalize(option("--root").unwrap_or("."))?;
    let unsafe_artifacts = flags.contains("--unsafe-artifacts");
    let qemu_diagnostics = flags.contains("--qemu-diagnostics");
    if qemu_diagnostics && !unsafe_artifacts {
        bail!("--qemu-diagnostics requires --unsafe-artifacts");
    }
    let redact_file = option("--redact-file")
        .map(fs::canonicalize)
        .transpose()
        .context("could not open --redact-file")?;
    if let Some(path) = &redact_file {
        let contents = fs::read_to_string(path).context("could not read --redact-file as UTF-8")?;
        trace::configure_redactions(&contents);
    }
    let run_options = json!({
        "unsafeArtifacts": unsafe_artifacts,
        "qemuDiagnostics": qemu_diagnostics,
        "redactFile": redact_file,
    });
    if command == "help" || command == "--help" {
        println!(
            "pinball <init|check|compile|run|vocabulary|explain|fmt|branch|cache|guest|doctor|version> [path or query] [--root DIR] [--json]"
        );
        println!(
            "Selection options: --test/-t FILTER, --device NAME, --affected ID, --shard INDEX/TOTAL [--shard-weights PATH]"
        );
        println!("Mock options (run): --record [--record-all], --live");
        println!(
            "Execution options: --no-cache, --unsafe-artifacts, --qemu-diagnostics, --redact-file PATH"
        );
        println!("Compiler timings: --timings");
        return Ok(0);
    }
    if matches!(command, "version" | "--version" | "-V") {
        let version = pinball_version();
        if json_output {
            println!("{}", json!({"version": version}));
        } else {
            println!("pinball {version}");
        }
        return Ok(0);
    }
    if command == "doctor" {
        let config = project_config(&root)?;
        let qemu_bin = if cfg!(target_arch = "aarch64") {
            "qemu-system-aarch64"
        } else {
            "qemu-system-x86_64"
        };
        let qemu = Command::new(qemu_bin)
            .arg("--version")
            .output()
            .ok()
            .filter(|result| result.status.success())
            .map(|result| {
                String::from_utf8_lossy(&result.stdout)
                    .lines()
                    .next()
                    .unwrap_or("")
                    .to_owned()
            });
        let hvf = if cfg!(target_os = "macos") {
            Command::new("sysctl")
                .args(["-n", "kern.hv_support"])
                .output()
                .ok()
                .is_some_and(|result| result.status.success() && result.stdout == b"1\n")
        } else {
            fs::OpenOptions::new()
                .read(true)
                .write(true)
                .open("/dev/kvm")
                .is_ok()
        };
        let memory_bytes = if cfg!(target_os = "macos") {
            Command::new("sysctl")
                .args(["-n", "hw.memsize"])
                .output()
                .ok()
                .filter(|output| output.status.success())
                .and_then(|output| {
                    String::from_utf8_lossy(&output.stdout)
                        .trim()
                        .parse::<u64>()
                        .ok()
                })
        } else {
            fs::read_to_string("/proc/meminfo").ok().and_then(|text| {
                text.lines()
                    .find_map(|line| line.strip_prefix("MemTotal:"))
                    .and_then(|rest| rest.split_whitespace().next())
                    .and_then(|value| value.parse::<u64>().ok())
                    .and_then(|kib| kib.checked_mul(1024))
            })
        };
        let available_disk_bytes = Command::new("df")
            .arg("-k")
            .arg(&root)
            .output()
            .ok()
            .filter(|output| output.status.success())
            .and_then(|output| {
                String::from_utf8_lossy(&output.stdout)
                    .lines()
                    .last()
                    .and_then(|line| line.split_whitespace().nth(3))
                    .and_then(|value| value.parse::<u64>().ok())
                    .and_then(|value| value.checked_mul(1024))
            });
        let installed: std::collections::BTreeMap<_, _> = ["qemu-img", "node", "python3"]
            .into_iter()
            .map(|command| {
                (
                    command,
                    Command::new(command)
                        .arg("--version")
                        .output()
                        .is_ok_and(|output| output.status.success()),
                )
            })
            .collect();
        let guest = config
            .get("environment")
            .and_then(|c| c.get("qemu"))
            .and_then(|c| qemu_settings(&root, c).ok());
        let images: std::collections::BTreeMap<_, _> = ["kernel", "initrd", "disk"]
            .into_iter()
            .map(|key| {
                (
                    key,
                    guest
                        .as_ref()
                        .and_then(|c| c.get(key))
                        .and_then(Value::as_str)
                        .is_some_and(|path| root.join(path).is_file()),
                )
            })
            .collect();
        println!(
            "{}",
            serde_json::to_string_pretty(&json!({
                "host":env::consts::OS, "architecture":env::consts::ARCH,
                "hardware_virtualization":hvf,"qemu":qemu,"guest_inputs_available":images,
            "host_memory_bytes":memory_bytes,"available_project_disk_bytes":available_disk_bytes,
            "dependencies_installed":installed,
                "snapshot_provider":"qemu requires macOS ARM64 (HVF) or Linux x86_64 (KVM) and a configured guest",
            }))?
        );
        return Ok(0);
    }
    if command == "cache" {
        let op = positional.unwrap_or("list");
        if !matches!(
            op,
            "list" | "stats" | "inspect" | "invalidate" | "prune" | "clear"
        ) || (matches!(op, "inspect" | "invalidate") != cache_name.is_some())
        {
            bail!("pinball cache <list|stats|inspect NAME|invalidate NAME|prune|clear>");
        }
        let config = project_config(&root)?;
        let qemu_settings = config
            .get("environment")
            .and_then(|value| value.get("qemu"));
        if matches!(op, "prune" | "clear") {
            let clear = op == "clear";
            let compiled_removed = prune_compiled_cache(
                &root.join(".pinball"),
                None,
                if clear { 0 } else { KEEP_COMPILED_RUNS },
                Duration::ZERO,
                clear,
            );
            let mut result = if let Some(settings) = qemu_settings {
                let data = json!({"cache":project_cache(&root, settings.get("cache").and_then(toml::Value::as_str)),
                    "max_cache_gib":settings.get("max_cache_gib").and_then(toml::Value::as_integer).unwrap_or(8)});
                manage_cache(op, "", &data)?
            } else {
                json!({"removed": [], "active": [], "abandoned_removed": []})
            };
            if let Some(obj) = result.as_object_mut() {
                obj.insert("compiled_removed".into(), json!(compiled_removed));
            }
            println!("{}", serde_json::to_string_pretty(&result)?);
            return Ok(0);
        }
        let settings = qemu_settings.context("cache commands require [environment.qemu]")?;
        let data = json!({"cache":project_cache(&root, settings.get("cache").and_then(toml::Value::as_str)),
            "max_cache_gib":settings.get("max_cache_gib").and_then(toml::Value::as_integer).unwrap_or(8)});
        let result = manage_cache(op, cache_name.unwrap_or(""), &data)?;
        println!("{}", serde_json::to_string_pretty(&result)?);
        return Ok(0);
    }
    if command == "init" {
        init(&root, option("--runtime"))?;
        return Ok(0);
    }
    if command == "guest" {
        if positional != Some("build") || cache_name.is_some() {
            bail!(
                "pinball guest build --payload PATH [--output DIR] [--browser PATH] [--cache DIR]"
            );
        }
        let payload = option("--payload")
            .context("pinball guest build requires --payload PATH")
            .and_then(|path| {
                fs::canonicalize(path).with_context(|| format!("could not open --payload {path}"))
            })?;
        if !payload.is_file() {
            bail!("--payload must point to a tar archive file");
        }
        let output = if let Some(path) = option("--output") {
            root.join(path)
        } else {
            let config = project_config(&root)?;
            let managed_image = config
                .get("environment")
                .and_then(|value| value.get("qemu"))
                .and_then(|value| value.get("managed_image"))
                .and_then(toml::Value::as_str)
                .filter(|path| !path.is_empty())
                .context(
                    "pinball guest build requires --output or environment.qemu.managed_image in pinball.toml",
                )?;
            root.join(managed_image)
        };
        let cache = option("--cache").map(|path| root.join(path));
        let config = project_config(&root)?;
        let helpers = parse_helpers_config(&root, &config)?;
        let result = build_managed_guest(
            &root,
            &payload,
            &output,
            option("--browser"),
            cache.as_deref(),
            helpers.as_ref(),
        );
        return match result {
            Ok(()) => Ok(0),
            Err(error) => {
                eprintln!("{error:#}");
                Ok(3)
            }
        };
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
        "check" | "compile" | "run" | "explain" | "vocabulary" | "branch"
    ) {
        bail!("unknown command {command}");
    }
    let build = if command == "branch" && positional == Some("build") {
        Some(cache_name.context("pinball branch build requires a branch name")?)
    } else {
        None
    };
    if command == "branch" && build.is_none() {
        if cache_name.is_some() {
            bail!("pinball branch <list|graph|build NAME>");
        }
        let folder = root.join("branches");
        let mut paths = vec![];
        for path in [&folder, &root.join("tests")] {
            if path.is_dir() {
                paths.extend(semantics::files(path, "pinball")?);
            }
        }
        let mode = positional.unwrap_or("list");
        if !matches!(mode, "list" | "graph") {
            bail!("pinball branch <list|graph|build NAME>");
        }
        let mut entries = std::collections::BTreeMap::new();
        let mut leaves = vec![];
        for path in paths {
            let relative = path.strip_prefix(&root)?.to_string_lossy();
            for declaration in language::parse(&relative, &fs::read_to_string(&path)?)? {
                if declaration.branch {
                    let name = declaration.name.clone();
                    if let Some(previous) = entries.insert(name.clone(), declaration) {
                        bail!(
                            "duplicate branch {name:?}, first defined at {}",
                            previous.source
                        );
                    }
                } else if declaration.parent.is_some() {
                    leaves.push(declaration);
                }
            }
        }
        let by_name = entries
            .iter()
            .map(|(name, entry)| (name.as_str(), entry))
            .collect();
        let mut rows = Vec::new();
        let leaf_ancestry = leaves
            .iter()
            .map(|leaf| Ok((leaf, branch_ancestors(leaf, &by_name)?)))
            .collect::<Result<Vec<_>>>()?;
        for declaration in entries.values() {
            let ancestors = branch_ancestors(declaration, &by_name)?;
            let parent = declaration.parent.as_ref().map(|p| &p.0);
            rows.push(
                json!({"name":declaration.name,"parent":parent,"source":declaration.source,
                "ancestors":ancestors.iter().map(|a| &a.name).collect::<Vec<_>>(),
                    "tests":leaf_ancestry.iter().filter(|(_, parents)| parents.iter().any(|parent| parent.name == declaration.name))
                        .map(|(test, _)| json!({"name":test.name,"source":test.source})).collect::<Vec<_>>() }),
            );
            if !json_output {
                if mode == "graph"
                    && let Some(parent) = parent
                {
                    println!("{parent:?} -> {:?}", declaration.name);
                } else {
                    println!("{}", declaration.name);
                }
            }
        }
        if json_output {
            println!("{}", serde_json::to_string_pretty(&rows)?);
        } else if mode == "graph" {
            for leaf in leaves {
                println!("{:?} -> test {:?}", leaf.parent.unwrap().0, leaf.name);
            }
        }
        return Ok(0);
    }
    let input = root.join(if build.is_some() {
        "tests"
    } else {
        positional.unwrap_or("tests")
    });
    let mut paths = if build.is_some() && !input.exists() {
        vec![]
    } else {
        semantics::files(&input, "pinball")?
    };
    if paths.is_empty() && build.is_none() {
        bail!("{}: no .pinball files", input.display());
    }
    if command == "run" && (record || live) {
        let cfg = project_config(&root)?;
        let mocks = parse_mocks_config(&root, &cfg)?;
        let has_services = mocks
            .as_ref()
            .and_then(|v| v.get("services"))
            .and_then(Value::as_object)
            .is_some_and(|s| !s.is_empty());
        if !has_services {
            bail!(
                "--{mock_mode} requires at least one service under [mocks.services] in pinball.toml"
            );
        }
        if record && !record_all && test_filter.is_none() && !input.is_file() {
            bail!(
                "--record requires targeting a specific .pinball file or --test FILTER (or pass --record-all)"
            );
        }
    }
    let branch_directory = root.join("branches");
    if branch_directory.is_dir() {
        for branch_path in semantics::files(&branch_directory, "pinball")? {
            if !paths.contains(&branch_path) {
                paths.push(branch_path);
            }
        }
    }
    let base = root.join(".pinball");
    let cached = if command == "run" {
        let key = run_cache_key(
            &root,
            &paths,
            option("--affected"),
            test_filter,
            device_filter,
            shard,
            shard_weights_raw.as_deref(),
        )?;
        let output = base.join(&key);
        if !flags.contains("--timings")
            && output.join("manifest.json").is_file()
            && output.join("playwright.config.ts").is_file()
        {
            return execute(
                &root,
                &base,
                &output,
                args,
                json_output,
                &run_options,
                mock_mode,
            );
        }
        Some(output)
    } else {
        None
    };
    let _vocab_span = trace::Span::start("cli", "cli.load_vocabulary", json!({}));
    let vocab = semantics::Vocabulary::load(&root)?;
    drop(_vocab_span);
    if let Some(id) = option("--affected")
        && !vocab.has_operation(id)
    {
        bail!("unknown semantic ID {id}");
    }
    let _compile_span = trace::Span::start(
        "cli",
        "cli.parse_and_resolve",
        json!({ "paths": paths.len() }),
    );
    let ir = compile(
        &root,
        CompileInput {
            paths,
            check_operations: command != "vocabulary",
        },
        &vocab,
        option("--affected").or(option("--used-by")),
        build,
        test_filter,
        device_filter,
        shard,
        shard_weights.as_ref(),
        flags.contains("--timings"),
    )?;
    drop(_compile_span);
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
        if let Some((index, total)) = shard {
            println!("No scenarios in shard {index}/{total}");
        } else {
            println!("No affected scenarios");
        }
        return Ok(0);
    }
    fs::create_dir_all(&base)?;
    let key = serde_json::to_string(&ir)?;
    let output = cached.unwrap_or_else(|| {
        if build.is_some() {
            use std::hash::{Hash, Hasher};
            let mut fingerprint = std::collections::hash_map::DefaultHasher::new();
            key.hash(&mut fingerprint);
            include_str!("backend.rs").hash(&mut fingerprint);
            base.join(format!("branch-build-{:016x}", fingerprint.finish()))
        } else {
            base.join("compiled")
        }
    });
    if fs::read_to_string(output.join("manifest.json"))
        .ok()
        .as_deref()
        != Some(&key)
    {
        let temporary = base.join(format!("build-{}", std::process::id()));
        fs::create_dir_all(&temporary)?;
        let _gen_span = trace::Span::start(
            "cli",
            "cli.generate_ts",
            json!({ "tests": ir["tests"].as_array().map(Vec::len).unwrap_or(0) }),
        );
        backend::generate(&temporary, &ir)?;
        drop(_gen_span);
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
    execute(
        &root,
        &base,
        &output,
        args,
        json_output,
        &run_options,
        mock_mode,
    )
}

fn execute(
    root: &Path,
    base: &Path,
    output: &Path,
    args: &[String],
    json_output: bool,
    run_options: &Value,
    mock_mode: &str,
) -> Result<u8> {
    let config = project_config(root)?;
    let ir: Value = serde_json::from_slice(&fs::read(output.join("pinball-ir.json"))?)?;
    if mock_mode == "record" {
        for test in ir["tests"].as_array().into_iter().flatten() {
            if test["environments"]
                .as_array()
                .is_none_or(|envs| envs.len() != 1)
            {
                let name = test["name"].as_str().unwrap_or("scenario");
                bail!(
                    "--record requires a single matrix environment per test (scenario {name:?} has multiple); pass --device \"<Device Name>\""
                );
            }
        }
    }
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)?
        .as_nanos();
    let run_dir = base.join(format!("qemu-run-{}-{nonce}", std::process::id()));
    let _fp_span = trace::Span::start("cli", "cli.qemu_config_and_fingerprint", json!({}));
    let redact_file = run_options["redactFile"].as_str();
    let vm_config = match qemu_config(root, &config, &ir, &run_dir, args, mock_mode, redact_file) {
        Ok(settings) => {
            drop(_fp_span);
            settings
        }
        Err(error) => {
            drop(_fp_span);
            eprintln!("{error:#}");
            return Ok(3);
        }
    };
    let status_path = base.join(format!("status-{}", std::process::id()));
    let _ = fs::remove_file(&status_path);
    touch_compiled_dir(output);
    let mut command = Command::new("pnpm");
    command
        .args(["exec", "playwright", "test", "--config"])
        .arg(output.join("playwright.config.ts"))
        .current_dir(root)
        .env("PINBALL_ROOT", root)
        .env("PINBALL_RUN_OPTIONS", run_options.to_string())
        .env("PINBALL_QEMU_CONFIG", vm_config.to_string())
        .env("PINBALL_STATUS", &status_path);
    if let Some(path) = redact_file {
        command.env("PINBALL_REDACT_FILE", path);
    }
    command
        .env(
            "PINBALL_ARTIFACT_DIR",
            base.join(format!("artifacts-{}", std::process::id())),
        )
        .env("PINBALL_JSON", if json_output { "1" } else { "0" })
        .arg(format!("--workers={}", vm_config["max_concurrent"]))
        .arg(format!(
            "--timeout={}",
            vm_config["timeout_seconds"].as_u64().unwrap() * 1000 * 3
        ))
        .args(
            args.iter()
                .position(|a| a == "--")
                .map(|i| &args[i + 1..])
                .unwrap_or(&[]),
        );
    let mut pw_span = trace::Span::start(
        "cli",
        "cli.playwright_exec",
        json!({ "max_concurrent": vm_config["max_concurrent"] }),
    );
    let result = command.status();
    if let Some(ref mut span) = pw_span {
        span.set_arg(
            "exit_code",
            json!(result.as_ref().ok().and_then(|s| s.code())),
        );
    }
    drop(pw_span);
    let _ = fs::remove_dir_all(run_dir);
    let assertion = fs::read_to_string(&status_path).is_ok_and(|s| s == "assertion");
    let _ = fs::remove_file(status_path);
    if run_options["unsafeArtifacts"] != true {
        let _ = fs::remove_dir_all(base.join(format!("artifacts-{}", std::process::id())));
    }
    let _prune_span = trace::Span::start("cli", "cli.prune_compiled", json!({}));
    let _ = prune_compiled_cache(
        base,
        Some(output),
        KEEP_COMPILED_RUNS,
        AUTO_PRUNE_MIN_AGE,
        false,
    );
    drop(_prune_span);
    Ok(match result {
        Ok(status) if status.success() => 0,
        Ok(_) if assertion => 1,
        _ => 3,
    })
}
fn tcp_bridge(addr: Option<&str>) -> ExitCode {
    use std::io;
    use std::net::{Shutdown, TcpStream};
    let Some(addr) = addr else {
        eprintln!("_tcp-bridge requires HOST:PORT");
        return ExitCode::from(2);
    };
    let stream = match TcpStream::connect(addr) {
        Ok(stream) => stream,
        Err(error) => {
            eprintln!("_tcp-bridge connect {addr}: {error}");
            return ExitCode::from(1);
        }
    };
    let _ = stream.set_nodelay(true);
    let mut writer = match stream.try_clone() {
        Ok(s) => s,
        Err(error) => {
            eprintln!("_tcp-bridge clone: {error}");
            return ExitCode::from(1);
        }
    };
    let upstream = std::thread::spawn(move || {
        let mut stdin = io::stdin().lock();
        let _ = io::copy(&mut stdin, &mut writer);
        let _ = writer.shutdown(Shutdown::Write);
    });
    let mut reader = stream;
    let mut stdout = io::stdout().lock();
    let _ = io::copy(&mut reader, &mut stdout);
    let _ = io::Write::flush(&mut stdout);
    let _ = upstream.join();
    ExitCode::SUCCESS
}

fn main() -> ExitCode {
    let args: Vec<_> = env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("_tcp-bridge") {
        return tcp_bridge(args.get(1).map(String::as_str));
    }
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

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(label: &str) -> PathBuf {
        let nonce = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = env::temp_dir().join(format!(
            "pinball-prune-{label}-{}-{nonce}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn create_compiled(base: &Path, name: &str, age: Duration) -> PathBuf {
        let dir = base.join(name);
        fs::create_dir_all(&dir).unwrap();
        let manifest = dir.join("manifest.json");
        fs::write(&manifest, "{}").unwrap();
        let ts = SystemTime::now() - age;
        fs::OpenOptions::new()
            .write(true)
            .open(&manifest)
            .unwrap()
            .set_modified(ts)
            .unwrap();
        dir
    }

    #[test]
    fn auto_prune_keeps_recent_and_unrelated_entries() {
        let base = temp_dir("auto");
        let old1 = "run-0000000000000001";
        let old2 = "run-0000000000000002";
        let old3 = "run-0000000000000003";
        let old4 = "run-0000000000000004";
        let fresh1 = "run-0000000000000005";
        let fresh2 = "run-0000000000000006";
        let current_name = "run-0000000000000007";
        create_compiled(&base, old1, Duration::from_secs(7200 + 40));
        create_compiled(&base, old2, Duration::from_secs(7200 + 30));
        create_compiled(&base, old3, Duration::from_secs(7200 + 20));
        create_compiled(&base, old4, Duration::from_secs(7200 + 10));
        create_compiled(&base, fresh1, Duration::from_secs(300));
        create_compiled(&base, fresh2, Duration::from_secs(60));
        let current = create_compiled(&base, current_name, Duration::from_secs(9000));

        for unrelated in ["managed-environment", "snapshots", "artifacts-42"] {
            fs::create_dir_all(base.join(unrelated)).unwrap();
        }

        // keep_count = 5: keep current (1) + 4 others (fresh2, fresh1, old4, old3);
        // remove old1 and old2 (>1h old).
        let removed = prune_compiled_cache(&base, Some(&current), 5, AUTO_PRUNE_MIN_AGE, false);
        assert_eq!(removed, vec![old1.to_string(), old2.to_string()]);
        assert!(current.is_dir());
        assert!(base.join(fresh1).is_dir());
        assert!(base.join(fresh2).is_dir());
        assert!(base.join(old3).is_dir());
        assert!(base.join(old4).is_dir());
        assert!(!base.join(old1).exists());
        assert!(!base.join(old2).exists());
        for unrelated in ["managed-environment", "snapshots", "artifacts-42"] {
            assert!(base.join(unrelated).is_dir());
        }

        // Fresh excess entries below min_age are retained.
        let extra_fresh = "run-0000000000000008";
        create_compiled(&base, extra_fresh, Duration::from_secs(120));
        let removed = prune_compiled_cache(&base, Some(&current), 5, AUTO_PRUNE_MIN_AGE, false);
        assert_eq!(removed, vec![old3.to_string()]);
        assert!(base.join(extra_fresh).is_dir());
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn explicit_prune_and_clear_manage_compiled_and_stale_transient_entries() {
        let base = temp_dir("explicit");
        for i in 1..=5 {
            create_compiled(
                &base,
                &format!("run-000000000000000{i}"),
                Duration::from_secs(600 - i * 10),
            );
        }
        create_compiled(
            &base,
            "branch-build-00000000000000aa",
            Duration::from_secs(30),
        );
        create_compiled(
            &base,
            "branch-build-00000000000000bb",
            Duration::from_secs(20),
        );
        fs::create_dir_all(base.join("compiled")).unwrap();
        fs::create_dir_all(base.join("managed-environment")).unwrap();

        let old_ts = SystemTime::now() - Duration::from_secs(7200);
        for dir in ["build-123", "qemu-run-1-2"] {
            let p = base.join(dir);
            fs::create_dir_all(&p).unwrap();
            fs::File::open(&p).unwrap().set_modified(old_ts).unwrap();
        }
        let old_status = base.join("status-123");
        fs::write(&old_status, "").unwrap();
        fs::OpenOptions::new()
            .write(true)
            .open(&old_status)
            .unwrap()
            .set_modified(old_ts)
            .unwrap();
        let fresh_status = base.join("status-456");
        fs::write(&fresh_status, "").unwrap();

        let removed = prune_compiled_cache(&base, None, 5, Duration::ZERO, false);
        assert_eq!(
            removed,
            vec![
                "build-123",
                "qemu-run-1-2",
                "run-0000000000000001",
                "run-0000000000000002",
                "status-123",
            ]
        );
        assert!(fresh_status.is_file());
        assert!(base.join("compiled").is_dir());
        assert!(base.join("managed-environment").is_dir());

        let cleared = prune_compiled_cache(&base, None, 0, Duration::ZERO, true);
        assert_eq!(
            cleared,
            vec![
                "branch-build-00000000000000aa",
                "branch-build-00000000000000bb",
                "compiled",
                "run-0000000000000003",
                "run-0000000000000004",
                "run-0000000000000005",
            ]
        );
        assert!(base.join("managed-environment").is_dir());
        assert!(fresh_status.is_file());
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn cassette_paths_are_deterministic_and_handle_collisions() {
        let src = |file: &str| language::Source {
            file: file.to_owned(),
            start: 0,
            end: 0,
            line: 1,
            column: 1,
        };
        let scenarios = vec![
            language::Scenario {
                branch: false,
                parent: None,
                name: "User can send a message & receive a reply!".into(),
                source: src("tests/chat-ai.pinball"),
                steps: vec![],
                matrix: vec![],
            },
            language::Scenario {
                branch: false,
                parent: None,
                name: "foo / bar".into(),
                source: src("tests/collide.pinball"),
                steps: vec![],
                matrix: vec![],
            },
            language::Scenario {
                branch: false,
                parent: None,
                name: "foo : bar".into(),
                source: src("tests/collide.pinball"),
                steps: vec![],
                matrix: vec![],
            },
            language::Scenario {
                branch: true,
                parent: None,
                name: "Onboarding completed".into(),
                source: src("branches/account.pinball"),
                steps: vec![],
                matrix: vec![],
            },
        ];
        let map = cassette_paths(&scenarios);
        assert_eq!(
            map[&(
                false,
                "tests/chat-ai.pinball".into(),
                "User can send a message & receive a reply!".into()
            )],
            "tests/chat-ai/user-can-send-a-message-receive-a-reply.json"
        );
        assert_eq!(
            map[&(
                true,
                "branches/account.pinball".into(),
                "Onboarding completed".into()
            )],
            "branches/account/onboarding-completed.json"
        );
        let a = &map[&(false, "tests/collide.pinball".into(), "foo / bar".into())];
        let b = &map[&(false, "tests/collide.pinball".into(), "foo : bar".into())];
        assert_ne!(a, b);
        assert!(a.starts_with("tests/collide/foo-bar-") && a.ends_with(".json"));
        assert!(b.starts_with("tests/collide/foo-bar-") && b.ends_with(".json"));
        assert_eq!(cassette_slug("!!!"), "scenario");
        assert!(cassette_slug(&"a".repeat(120)).len() == 80);
    }

    #[test]
    fn shard_parsing_and_branch_aware_distribution() {
        assert_eq!(parse_shard("1/1").unwrap(), (1, 1));
        assert_eq!(parse_shard("2/4").unwrap(), (2, 4));
        assert_eq!(parse_shard("4/4").unwrap(), (4, 4));
        for bad in ["0/4", "5/4", "1/0", "abc", "1/2/3", "/2", "1/"] {
            assert!(parse_shard(bad).is_err(), "expected error for {bad}");
        }

        let mk = |name: &str, parent: Option<&str>, ancestors: &[&str]| {
            json!({
                "name": name,
                "parent": parent,
                "ancestors": ancestors,
            })
        };

        let tests = vec![
            mk("conn-1", Some("Connections"), &["Family", "Connections"]),
            mk("conn-2", Some("Connections"), &["Family", "Connections"]),
            mk(
                "events-1",
                Some("Events"),
                &["Family", "Connections", "Events"],
            ),
            mk(
                "events-2",
                Some("Events"),
                &["Family", "Connections", "Events"],
            ),
            mk("insights-1", Some("Insights"), &["Family", "Insights"]),
            mk("insights-2", Some("Insights"), &["Family", "Insights"]),
            mk("sugg-1", Some("Suggestions"), &["Family", "Suggestions"]),
            mk("sugg-2", Some("Suggestions"), &["Family", "Suggestions"]),
        ];

        // Subtree affinity: Connections + Events stay together on one shard with total=2.
        let s1: Vec<String> = select_shard(tests.clone(), 1, 2)
            .into_iter()
            .map(|t| t["name"].as_str().unwrap().to_owned())
            .collect();
        let s2: Vec<String> = select_shard(tests.clone(), 2, 2)
            .into_iter()
            .map(|t| t["name"].as_str().unwrap().to_owned())
            .collect();
        assert_eq!(s1.len(), 4);
        assert_eq!(s2.len(), 4);
        let mut combined = [s1.clone(), s2.clone()].concat();
        combined.sort();
        let mut expected: Vec<String> = tests
            .iter()
            .map(|t| t["name"].as_str().unwrap().to_owned())
            .collect();
        expected.sort();
        assert_eq!(combined, expected);
        let conn_in_s1 = s1.iter().any(|n| n.starts_with("conn-"));
        let events_in_s1 = s1.iter().any(|n| n.starts_with("events-"));
        assert_eq!(conn_in_s1, events_in_s1, "s1={s1:?}, s2={s2:?}");

        // Oversized single branch splits across shards.
        let big: Vec<Value> = (0..6)
            .map(|i| mk(&format!("big-{i}"), Some("Shared"), &["Shared"]))
            .collect();
        let mut seen = Vec::new();
        for idx in 1..=3 {
            let part = select_shard(big.clone(), idx, 3);
            assert_eq!(part.len(), 2, "shard {idx} = {part:?}");
            seen.extend(
                part.into_iter()
                    .map(|t| t["name"].as_str().unwrap().to_owned()),
            );
        }
        seen.sort();
        assert_eq!(
            seen,
            vec!["big-0", "big-1", "big-2", "big-3", "big-4", "big-5"]
        );

        // Trailing empty shard when total > tests.len().
        let small = vec![mk("only-1", None, &[]), mk("only-2", None, &[])];
        assert_eq!(select_shard(small.clone(), 1, 4).len(), 1);
        assert_eq!(select_shard(small.clone(), 2, 4).len(), 1);
        assert!(select_shard(small.clone(), 3, 4).is_empty());
        assert!(select_shard(small, 4, 4).is_empty());
    }

    #[test]
    fn version_command_and_flags_succeed() {
        assert!(!pinball_version().is_empty());
        assert_eq!(run(&["--version".into()], false).unwrap(), 0);
        assert_eq!(run(&["-V".into()], false).unwrap(), 0);
        assert_eq!(run(&["version".into()], true).unwrap(), 0);
    }

    #[test]
    fn shard_weights_parsing_and_weighted_distribution() {
        let dir = temp_dir("shard-weights");
        let valid = dir.join("weights.json");
        fs::write(&valid, r#"{"heavy": 9000.4, "medium": 3000, "light": 500}"#).unwrap();
        let parsed = parse_shard_weights(&valid).unwrap();
        assert_eq!(parsed["heavy"], 9000);
        assert_eq!(parsed["medium"], 3000);
        assert_eq!(parsed["light"], 500);

        for (label, body) in [
            ("array", "[1, 2, 3]"),
            ("zero", r#"{"a": 0}"#),
            ("neg", r#"{"a": -10}"#),
            ("string", r#"{"a": "100"}"#),
            ("bool", r#"{"a": true}"#),
        ] {
            let bad = dir.join(format!("bad-{label}.json"));
            fs::write(&bad, body).unwrap();
            assert!(
                parse_shard_weights(&bad).is_err(),
                "expected error for {label}"
            );
        }

        let mk_env = |name: &str, parent: &str, envs: usize| {
            let env_list: Vec<Value> = (0..envs)
                .map(|i| json!({"device": format!("dev-{i}")}))
                .collect();
            json!({
                "name": name,
                "parent": parent,
                "ancestors": ["Root", parent],
                "environments": env_list,
            })
        };

        // Execution-count weighting balances dual-device vs single-device scenarios.
        let mixed = vec![
            mk_env("b1-a", "B1", 2),
            mk_env("b1-b", "B1", 2),
            mk_env("b1-c", "B1", 2),
            mk_env("b2-a", "B2", 1),
            mk_env("b2-b", "B2", 1),
            mk_env("b2-c", "B2", 1),
        ];
        let exec_count = |list: &[Value]| -> usize {
            list.iter()
                .map(|t| t["environments"].as_array().unwrap().len())
                .sum()
        };
        let e1 = select_shard_with_weights(mixed.clone(), 1, 2, None);
        let e2 = select_shard_with_weights(mixed, 2, 2, None);
        let diff = exec_count(&e1).abs_diff(exec_count(&e2));
        assert!(
            diff <= 2,
            "expected balanced execs, got {} vs {}",
            exec_count(&e1),
            exec_count(&e2)
        );

        // Duration-weighted sharding splits an oversized branch so heavy scenarios spread evenly.
        let skewed = vec![
            mk_env("slow-1", "Shared", 1),
            mk_env("slow-2", "Shared", 1),
            mk_env("slow-3", "Shared", 1),
            mk_env("fast-1", "Shared", 1),
            mk_env("fast-2", "Shared", 1),
            mk_env("fast-3", "Shared", 1),
            mk_env("missing-1", "Shared", 2),
        ];
        let mut weights = std::collections::BTreeMap::new();
        weights.insert("slow-1".into(), 10_000);
        weights.insert("slow-2".into(), 10_000);
        weights.insert("slow-3".into(), 10_000);
        weights.insert("fast-1".into(), 1_000);
        weights.insert("fast-2".into(), 1_000);
        weights.insert("fast-3".into(), 1_000);
        // Median per-env is 10_000, so missing-1 (2 envs) gets 20_000 fallback.
        let mut seen = Vec::new();
        let mut totals = Vec::new();
        for idx in 1..=3 {
            let part = select_shard_with_weights(skewed.clone(), idx, 3, Some(&weights));
            let load: u64 = part
                .iter()
                .map(|t| {
                    let n = t["name"].as_str().unwrap();
                    weights.get(n).copied().unwrap_or(20_000)
                })
                .sum();
            totals.push(load);
            seen.extend(
                part.into_iter()
                    .map(|t| t["name"].as_str().unwrap().to_owned()),
            );
        }
        seen.sort();
        assert_eq!(
            seen,
            vec![
                "fast-1",
                "fast-2",
                "fast-3",
                "missing-1",
                "slow-1",
                "slow-2",
                "slow-3"
            ]
        );
        let max_load = *totals.iter().max().unwrap();
        let min_load = *totals.iter().min().unwrap();
        assert!(
            max_load <= 20_000 && min_load >= 11_000,
            "expected balanced weighted totals, got {totals:?}"
        );

        // Subtree affinity tie-break: when loads match, prefer shard that already holds ancestor.
        let affinity_tests = vec![
            json!({"name": "a1", "parent": "A", "ancestors": ["SharedRoot", "A"], "environments": [{"device": "d"}]}),
            json!({"name": "a2", "parent": "A", "ancestors": ["SharedRoot", "A"], "environments": [{"device": "d"}]}),
            json!({"name": "b1", "parent": "B", "ancestors": ["OtherRoot", "B"], "environments": [{"device": "d"}]}),
            json!({"name": "b2", "parent": "B", "ancestors": ["OtherRoot", "B"], "environments": [{"device": "d"}]}),
            json!({"name": "c1", "parent": "C", "ancestors": ["SharedRoot", "C"], "environments": [{"device": "d"}]}),
        ];
        let s1: Vec<String> = select_shard_with_weights(affinity_tests.clone(), 1, 2, None)
            .into_iter()
            .map(|t| t["name"].as_str().unwrap().to_owned())
            .collect();
        let s2: Vec<String> = select_shard_with_weights(affinity_tests, 2, 2, None)
            .into_iter()
            .map(|t| t["name"].as_str().unwrap().to_owned())
            .collect();
        assert_eq!(
            s1.contains(&"a1".into()),
            s1.contains(&"c1".into()),
            "s1={s1:?} s2={s2:?}"
        );

        // Cache key changes when --shard-weights bytes change.
        let proj = dir.join("proj");
        fs::create_dir_all(proj.join("tests")).unwrap();
        fs::create_dir_all(proj.join("semantics")).unwrap();
        let tfile = proj.join("tests/sample.pinball");
        fs::write(&tfile, "").unwrap();
        let k_none = run_cache_key(
            &proj,
            std::slice::from_ref(&tfile),
            None,
            None,
            None,
            Some((1, 2)),
            None,
        )
        .unwrap();
        let k_a = run_cache_key(
            &proj,
            std::slice::from_ref(&tfile),
            None,
            None,
            None,
            Some((1, 2)),
            Some(br#"{"x":10}"#),
        )
        .unwrap();
        let k_b = run_cache_key(
            &proj,
            std::slice::from_ref(&tfile),
            None,
            None,
            None,
            Some((1, 2)),
            Some(br#"{"x":20}"#),
        )
        .unwrap();
        assert_ne!(k_none, k_a);
        assert_ne!(k_a, k_b);

        let _ = fs::remove_dir_all(&dir);
    }
}
