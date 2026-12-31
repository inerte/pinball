use crate::language::{Phrase, Source};
use anyhow::{Context, Result, bail};
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    path::Path,
    sync::LazyLock,
};

static SLOT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"\{([A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*)\}").unwrap()
});

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct File {
    operation: Vec<toml::Spanned<Definition>>,
    types: BTreeMap<String, Type>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Type {
    values: Option<BTreeMap<String, Value>>,
    prefix: Option<String>,
    scale: Option<u32>,
    pattern: Option<String>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Definition {
    id: String,
    kind: String,
    phrase: Option<String>,
    #[serde(default)]
    params: BTreeMap<String, String>,
    #[serde(default)]
    steps: Vec<Value>,
    #[serde(default)]
    checks: Vec<Value>,
    read: Option<Value>,
    reads: Option<BTreeMap<String, Value>>,
    compare: Option<Value>,
}
struct Entry {
    def: Definition,
    source: Source,
    pattern: Option<Regex>,
    slots: Vec<String>,
}
#[derive(Default)]
pub struct Vocabulary {
    entries: BTreeMap<String, Entry>,
    unused_parameters: BTreeMap<String, Vec<String>>,
    types: BTreeMap<String, Type>,
}

pub fn files(path: &Path, extension: &str) -> Result<Vec<std::path::PathBuf>> {
    if path.is_file() {
        if path.extension().is_some_and(|v| v == extension) {
            return Ok(vec![path.into()]);
        }
        bail!("{}: expected .{extension}", path.display());
    }
    let mut result = vec![];
    for entry in fs::read_dir(path).with_context(|| path.display().to_string())? {
        let entry = entry?;
        let kind = entry.file_type()?;
        if kind.is_dir() {
            result.extend(files(&entry.path(), extension)?);
        } else if kind.is_file() && entry.path().extension().is_some_and(|v| v == extension) {
            result.push(entry.path());
        }
    }
    result.sort();
    Ok(result)
}
fn pattern(phrase: &str) -> Result<(Regex, Vec<String>)> {
    let mut expression = "^".to_string();
    let mut slots = vec![];
    // A parameter occupies one unquoted token or one JSON string.
    for (index, token) in phrase.split_whitespace().enumerate() {
        if index > 0 {
            expression.push_str(r"[ \t]+");
        }
        if let Some(capture) = SLOT.captures(token).filter(|c| &c[0] == token) {
            slots.push(capture[1].into());
            expression.push_str(r#"("(?:[^"\\]|\\.)*"|[^"\s]+)"#);
        } else {
            if token.contains(['{', '}']) {
                bail!("parameter must occupy a whole token: {token}");
            }
            expression.push_str(&regex::escape(token));
        }
    }
    expression.push('$');
    Ok((Regex::new(&expression)?, slots))
}

fn observation_has_timeout(def: &Definition) -> bool {
    def.compare
        .as_ref()
        .and_then(|c| c.get("timeout"))
        .is_some_and(|t| match t {
            Value::Null | Value::Bool(false) => false,
            Value::Number(num) => num.as_f64().is_some_and(|v| v > 0.0),
            _ => true,
        })
}

fn allowed(kind: &str, primitive: &str) -> bool {
    match kind {
        "setup" => matches!(
            primitive,
            "browser.goto"
                | "browser.cookie"
                | "http.request"
                | "sqlite.exec"
                | "mock.stub"
                | "mock.reset"
        ),
        "action" => matches!(
            primitive,
            "browser.goto"
                | "browser.click"
                | "browser.fill"
                | "browser.select"
                | "browser.upload"
                | "helper.run"
                | "http.request"
                | "mock.stub"
                | "mock.reset"
        ),
        "observation" => matches!(
            primitive,
            "browser.text"
                | "browser.title"
                | "browser.url"
                | "browser.value"
                | "browser.attribute"
                | "browser.visible"
                | "browser.enabled"
                | "http.read"
                | "sqlite.read"
                | "fs.exists"
                | "fs.text"
                | "fs.size"
                | "fs.modified"
                | "mock.count"
                | "mock.request"
        ),
        _ => false,
    }
}

impl Vocabulary {
    pub fn check_operations(&self, used: &BTreeSet<String>) -> Result<()> {
        let mut entries: Vec<_> = self.entries.values().collect();
        entries.sort_by_key(|e| (&e.source.file, e.source.start));
        let mut originals = BTreeMap::new();
        let mut issues = vec![];
        for entry in entries {
            let def = &entry.def;
            let label = format!("{}: {}", entry.source, def.id);
            // Keep types, literals and execution order in the signature.
            let mut body = serde_json::to_value(def)?;
            let fields = body.as_object_mut().unwrap();
            fields.remove("id");
            fields.remove("phrase");
            let first = originals.entry(body.to_string()).or_insert(entry);
            if first.def.id != def.id {
                issues.push((
                    "DUPLICATE_IMPLEMENTATION",
                    format!(
                        "{label} duplicates {} at {}. Reuse {}",
                        first.def.id, first.source, first.def.id
                    ),
                ));
            }
            if let Some(names) = self.unused_parameters.get(&def.id) {
                for name in names {
                    issues.push((
                        "UNUSED_PARAMETER",
                        format!("{label} never uses parameter {name}"),
                    ));
                }
            }
            let calls = if def.steps.is_empty() {
                &def.checks
            } else {
                &def.steps
            };
            if let [call] = calls.as_slice()
                && let Some(id) = call["call"].as_str()
                && self.entries[id].def.kind == def.kind
                && self.entries[id].def.params.len() == def.params.len()
                && def.params.keys().all(|name| {
                    self.entries[id]
                        .def
                        .params
                        .keys()
                        .any(|key| call[key] == format!("{{{name}}}"))
                })
            {
                issues.push((
                    "REDUNDANT_WRAPPER",
                    format!(
                        "{label} only forwards to {id}. Use {id} directly or move the phrase there"
                    ),
                ));
            }
            if !used.contains(&def.id) {
                let code = if def.phrase.is_some() {
                    "UNUSED_OPERATION"
                } else {
                    "UNREACHABLE_OPERATION"
                };
                issues.push((
                    code,
                    format!("{label} is never reached from a test or branch"),
                ));
            }
        }
        if let Some((code, _)) = issues.first() {
            return Err(crate::diagnostic::error(
                code,
                issues
                    .iter()
                    .map(|(code, msg)| format!("{code}: {msg}"))
                    .collect::<Vec<_>>()
                    .join("\n"),
            ));
        }
        Ok(())
    }

    pub fn execution_signature(&self, groups: &Value) -> Value {
        fn node(value: &Value, ids: &mut BTreeSet<String>) -> Value {
            if let Some(id) = value["id"].as_str() {
                ids.insert(id.to_owned());
            }
            let mut data = value.as_object().expect("operation is an object").clone();
            for key in ["source", "origin", "phrase"] {
                data.remove(key);
            }
            if let Some(children) = data.get_mut("children").and_then(Value::as_array_mut) {
                for child in children {
                    *child = node(child, ids);
                }
            }
            Value::Object(data)
        }
        let mut ids = BTreeSet::new();
        let steps: Vec<_> = groups
            .as_array()
            .unwrap()
            .iter()
            .map(|group| {
                let operations: Vec<_> = group["operations"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|op| node(op, &mut ids))
                    .collect();
                json!({"kind":group["kind"],"operations":operations})
            })
            .collect();
        let dependencies: BTreeMap<_, _> = ids
            .iter()
            .map(|id| {
                let definition = &self.entries[id].def;
                let types: BTreeMap<_, _> = definition
                    .params
                    .values()
                    .map(|name| (name, self.types.get(name)))
                    .collect();
                // Lexical presentation and locations have no runtime meaning.
                let mut body = serde_json::to_value(definition).unwrap();
                body.as_object_mut().unwrap().remove("phrase");
                (id, json!({"definition":body,"types":types}))
            })
            .collect();
        json!({"groups":steps,"dependencies":dependencies})
    }

    pub fn has_operation(&self, id: &str) -> bool {
        self.entries.contains_key(id)
    }

    pub fn load(root: &Path) -> Result<Self> {
        let mut vocab = Self::default();
        for path in files(&root.join("semantics"), "toml")? {
            let input = fs::read_to_string(&path)?;
            let file: File = toml::from_str(&input).with_context(|| path.display().to_string())?;
            for (name, ty) in file.types {
                if let Some(p) = &ty.pattern {
                    Regex::new(&format!("^(?:{p})$"))?;
                }
                if ty.scale.is_some_and(|n| n > 9) || vocab.types.insert(name.clone(), ty).is_some()
                {
                    bail!("invalid or duplicate type {name}");
                }
            }
            for item in file.operation {
                let span = item.span();
                let source = Source {
                    file: path.strip_prefix(root)?.to_string_lossy().into(),
                    start: span.start,
                    end: span.end,
                    line: input[..span.start].bytes().filter(|b| *b == b'\n').count() + 1,
                    column: input[..span.start]
                        .rsplit('\n')
                        .next()
                        .unwrap()
                        .chars()
                        .count()
                        + 1,
                };
                let def = item.into_inner();
                let (pattern, slots) = if let Some(p) = &def.phrase {
                    let (pattern, slots) = pattern(p).with_context(|| source.to_string())?;
                    let names: BTreeSet<_> = slots.iter().collect();
                    if p.trim().is_empty()
                        || names.len() != slots.len()
                        || !names.into_iter().eq(def.params.keys())
                    {
                        bail!("{source}: phrase parameters must match declared parameters exactly");
                    }
                    (Some(pattern), slots)
                } else {
                    (None, vec![])
                };
                let id = def.id.clone();
                if vocab
                    .entries
                    .insert(
                        id.clone(),
                        Entry {
                            def,
                            source,
                            pattern,
                            slots,
                        },
                    )
                    .is_some()
                {
                    bail!("duplicate ID {id}");
                }
            }
        }
        vocab.unused_parameters = vocab.validate()?;
        Ok(vocab)
    }

    fn validate(&self) -> Result<BTreeMap<String, Vec<String>>> {
        let mut unused = BTreeMap::new();
        for (id, entry) in &self.entries {
            let def = &entry.def;
            for ty in def.params.values() {
                if !matches!(
                    ty.as_str(),
                    "string" | "quoted" | "integer" | "boolean" | "decimal" | "number"
                ) && !self.types.contains_key(ty)
                {
                    bail!("{}: unknown parameter type {ty}", entry.source);
                }
            }
            // Conservative structural overlap detection prevents order-dependent definitions.
            if let Some(phrase) = &def.phrase {
                for other in self.entries.range(..id.clone()).map(|(_, e)| e) {
                    if def.kind != other.def.kind {
                        continue;
                    }
                    if let Some(candidate) = &other.def.phrase {
                        let a: Vec<_> = phrase.split_whitespace().collect();
                        let b: Vec<_> = candidate.split_whitespace().collect();
                        if a.len() == b.len()
                            && a.iter()
                                .zip(b)
                                .all(|(x, y)| *x == y || SLOT.is_match(x) || SLOT.is_match(y))
                        {
                            bail!(
                                "{}: ambiguous phrase {id} overlaps {} ({})",
                                entry.source,
                                other.def.id,
                                other.source
                            );
                        }
                    }
                }
            }
            self.visit(id, &mut BTreeSet::new(), &mut unused)?;
        }
        Ok(unused)
    }

    fn visit(
        &self,
        id: &str,
        active: &mut BTreeSet<String>,
        unused: &mut BTreeMap<String, Vec<String>>,
    ) -> Result<()> {
        if unused.contains_key(id) {
            return Ok(());
        }
        let entry = self
            .entries
            .get(id)
            .with_context(|| format!("missing semantic definition {id}"))?;
        if !active.insert(id.into()) {
            return Err(crate::diagnostic::error(
                "SEMANTIC_CYCLE",
                format!("{}: circular dependency involving {id}", entry.source),
            ));
        }
        let def = &entry.def;
        let valid = match def.kind.as_str() {
            "action" | "setup" => {
                !def.steps.is_empty()
                    && def.checks.is_empty()
                    && def.compare.is_none()
                    && def.read.is_none()
                    && def.reads.is_none()
            }
            "state" => {
                !def.checks.is_empty()
                    && def.steps.is_empty()
                    && def.compare.is_none()
                    && def.read.is_none()
                    && def.reads.is_none()
            }
            "value" => {
                def.phrase.is_some()
                    && def.steps.is_empty()
                    && def.checks.is_empty()
                    && def.read.is_some()
                    && def.reads.is_none()
                    && def.compare.is_none()
            }
            "observation" => {
                def.checks.is_empty()
                    && def.steps.is_empty()
                    && (def.read.is_some() ^ def.reads.is_some())
                    && def.compare.is_some()
            }
            _ => false,
        };
        if !valid {
            bail!("{}: invalid implementation for {id}", entry.source);
        }
        let mut refs = BTreeSet::new();
        for step in def.steps.iter().chain(&def.checks) {
            if let Some(next) = step["call"].as_str() {
                let target = self
                    .entries
                    .get(next)
                    .with_context(|| format!("{}: missing definition {next}", entry.source))?;
                let compatible = target.def.kind == def.kind
                    || (matches!(def.kind.as_str(), "state" | "action")
                        && target.def.kind == "observation");
                if !compatible {
                    bail!("{}: capability violation calling {next}", entry.source);
                }
                if def.kind == "state"
                    && target.def.kind == "observation"
                    && observation_has_timeout(&target.def)
                {
                    return Err(crate::diagnostic::error(
                        "STATE_TIMEOUT",
                        format!(
                            "{}: state {id} cannot call polled observation {next} (compare.timeout is not allowed inside state; wait in an expect step before state)",
                            entry.source
                        ),
                    ));
                }
                let args = step.as_object().unwrap();
                if !args
                    .keys()
                    .filter(|key| key.as_str() != "call")
                    .eq(target.def.params.keys())
                {
                    bail!("{}: incorrect bindings for {next}", entry.source);
                }
                for (name, ty) in &target.def.params {
                    if let Some(s) = args[name]
                        .as_str()
                        .and_then(|v| v.strip_prefix('{'))
                        .and_then(|v| v.strip_suffix('}'))
                        .filter(|v| !v.contains('.'))
                        && def.params.get(s) != Some(ty)
                    {
                        bail!(
                            "{}: incompatible binding {s} to {next}.{name}",
                            entry.source
                        );
                    }
                }
                self.visit(next, active, unused)?;
            } else {
                validate_primitive(&def.kind, step).with_context(|| entry.source.to_string())?;
            }
            validate_refs(step, &def.params, &mut refs)
                .with_context(|| entry.source.to_string())?;
        }
        for read in def
            .read
            .iter()
            .chain(def.reads.iter().flat_map(|x| x.values()))
        {
            validate_primitive("observation", read).with_context(|| entry.source.to_string())?;
            validate_refs(read, &def.params, &mut refs)
                .with_context(|| entry.source.to_string())?;
        }
        if let Some(compare) = &def.compare {
            if let Some(reads) = &def.reads {
                let left = compare
                    .get("left")
                    .and_then(Value::as_str)
                    .unwrap_or("actual");
                if !reads.contains_key(left)
                    || compare.get("right").is_some_and(|right| {
                        !right.as_str().is_some_and(|name| reads.contains_key(name))
                    })
                {
                    bail!(
                        "{}: comparison references an unknown named read",
                        entry.source
                    );
                }
            } else if compare.get("right").is_some()
                || compare.get("left").is_some_and(|left| left != "actual")
            {
                bail!(
                    "{}: single reads expose only the actual value",
                    entry.source
                );
            }
            if compare
                .get("scale")
                .is_some_and(|scale| scale.as_u64().is_none_or(|n| n > 9))
            {
                bail!(
                    "{}: comparison scale must be between zero and nine",
                    entry.source
                );
            }
            validate_refs(compare, &def.params, &mut refs)?;
            if !compare.as_object().is_some_and(|c| {
                ["equals", "contains", "matches", "greater_than"]
                    .iter()
                    .filter(|k| c.contains_key(**k))
                    .count()
                    == 1
            }) {
                bail!("{}: comparison requires exactly one operator", entry.source);
            }
        }
        active.remove(id);
        // A completed entry also marks the definition visited, even with no unused slots.
        unused.insert(
            id.into(),
            def.params
                .keys()
                .filter(|name| !refs.contains(*name))
                .cloned()
                .collect(),
        );
        Ok(())
    }

    fn value(&self, ty: &str, token: &str) -> Result<Value> {
        let quoted = token.starts_with('"');
        let value = if quoted {
            serde_json::from_str::<String>(token)?
        } else {
            token.to_string()
        };
        match ty {
            "string" => Ok(json!(value)),
            "quoted" if quoted => Ok(json!(value)),
            "quoted" => bail!("expected a quoted string"),
            "number" => Ok(Value::Number(value.parse()?)),
            "integer" => decimal(&value, 0),
            "decimal" => decimal(&value, 2),
            "boolean" => Ok(json!(value.parse::<bool>()?)),
            _ => {
                let spec = &self.types[ty];
                if let Some(values) = &spec.values {
                    return values
                        .get(&value)
                        .cloned()
                        .context("unknown vocabulary value");
                }
                let value = if let Some(prefix) = &spec.prefix {
                    value
                        .strip_prefix(prefix)
                        .context("missing required prefix")?
                } else {
                    &value
                };
                if let Some(p) = &spec.pattern
                    && !Regex::new(&format!("^(?:{p})$"))?.is_match(value)
                {
                    bail!("value does not satisfy constraint");
                }
                if let Some(scale) = spec.scale {
                    decimal(value, scale)
                } else {
                    Ok(json!(value))
                }
            }
        }
    }

    pub fn resolve(&self, kind: &str, phrase: &Phrase, names: &BTreeSet<String>) -> Result<Value> {
        let tokens: BTreeSet<_> = phrase.text.split_whitespace().collect();
        let mut suggestions = vec![];
        let mut invalid = vec![];
        for entry in self.entries.values().filter(|e| e.def.kind == kind) {
            let Some(regex) = &entry.pattern else {
                continue;
            };
            if let Some(captures) = regex.captures(&phrase.text) {
                let args = entry
                    .slots
                    .iter()
                    .enumerate()
                    .map(|(i, name)| {
                        let token = &captures[i + 1];
                        let ty = &entry.def.params[name];
                        if let Some(alias) = token.strip_prefix('$')
                            && alias.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
                        {
                            if !crate::language::identifier(alias) || !names.contains(alias) {
                                bail!("unknown remembered value {token}");
                            }
                            if !matches!(
                                ty.as_str(),
                                "string" | "quoted" | "integer" | "number" | "boolean"
                            ) {
                                bail!("remembered values cannot bind to {ty}");
                            }
                            return Ok((name.clone(), json!({"$pinballRef":alias, "type":ty})));
                        }
                        self.value(ty, token)
                            .with_context(|| format!("{name} ({})", entry.def.params[name]))
                            .map(|v| (name.clone(), v))
                    })
                    .collect::<Result<Map<_, _>>>();
                match args {
                    Ok(args) => return self.expand(entry, &args, &phrase.source),
                    Err(error) => invalid.push(format!("{}: {error:#}", entry.def.id)),
                }
            }
            let pattern = entry.def.phrase.as_deref().unwrap();
            let score = pattern
                .split_whitespace()
                .filter(|word| tokens.contains(word))
                .count();
            if score > 0 {
                suggestions.push((score, &entry.def.id, pattern));
            }
        }
        if !invalid.is_empty() {
            return Err(crate::diagnostic::error(
                "INVALID_PARAMETER",
                format!(
                    "{}: invalid parameter: {}",
                    phrase.source,
                    invalid.join("; ")
                ),
            ));
        }
        suggestions.sort();
        let choices = suggestions
            .iter()
            .rev()
            .take(3)
            .map(|(_, id, pattern)| format!("{id} ({pattern})"))
            .collect::<Vec<_>>()
            .join(", ");
        Err(crate::diagnostic::error(
            "UNKNOWN_PHRASE",
            format!(
                "{}: unknown semantic phrase {:?}{}",
                phrase.source,
                phrase.text,
                if choices.is_empty() {
                    String::new()
                } else {
                    format!("\nPossible definitions: {choices}")
                }
            ),
        ))
    }

    fn expand(&self, entry: &Entry, args: &Map<String, Value>, origin: &Source) -> Result<Value> {
        let def = &entry.def;
        let mut children = vec![];
        for step in def.steps.iter().chain(&def.checks) {
            let step = substitute(step, args).with_context(|| entry.source.to_string())?;
            if let Some(id) = step["call"].as_str() {
                let mut bindings = step.as_object().unwrap().clone();
                bindings.remove("call");
                children.push(self.expand(&self.entries[id], &bindings, origin)?);
            } else {
                children.push(json!({"primitive":step,"source":entry.source,"origin":origin}));
            }
        }
        let read = def.read.as_ref().map(|v| substitute(v, args)).transpose()?;
        let reads = def
            .reads
            .as_ref()
            .map(|v| substitute(&json!(v), args))
            .transpose()?;
        let compare = def
            .compare
            .as_ref()
            .map(|v| substitute(v, args))
            .transpose()?;
        Ok(
            json!({"id":def.id,"kind":def.kind,"source":entry.source,"origin":origin,
            "arguments":args,"children":children,"read":read,"reads":reads,"compare":compare}),
        )
    }

    pub fn list(&self, query: &str) -> Vec<Value> {
        self.entries.values().filter(|e| format!("{} {}", e.def.id, e.def.phrase.as_deref().unwrap_or("")).to_lowercase().contains(&query.to_lowercase()))
            .map(|e| json!({"id":e.def.id,"kind":e.def.kind,"phrase":e.def.phrase,"params":e.def.params,"source":e.source,
                "calls":e.def.steps.iter().chain(&e.def.checks).filter_map(|v| v["call"].as_str()).collect::<Vec<_>>() })).collect()
    }
}

fn is_whole_slot(value: &Value) -> bool {
    value.as_str().is_some_and(|s| {
        SLOT.captures(s)
            .is_some_and(|c| c.get(0).unwrap().as_str() == s)
    })
}

fn validate_primitive(kind: &str, value: &Value) -> Result<()> {
    let op = value["op"].as_str().context("missing primitive op")?;
    if !allowed(kind, op) {
        bail!("capability violation: {kind} cannot use {op}");
    }
    if op == "http.request"
        && let Some(response) = value.get("response")
    {
        let fields = response
            .as_object()
            .context("http.request response must be a table")?;
        if !fields.contains_key("equals")
            || fields
                .keys()
                .any(|key| !matches!(key.as_str(), "field" | "equals"))
        {
            bail!("http.request response requires equals and accepts an optional field");
        }
        if let Some(field) = fields.get("field")
            && !is_whole_slot(field)
            && field
                .as_str()
                .is_none_or(|s| !s.is_empty() && !s.starts_with('/'))
        {
            bail!("http.request response field must be a JSON Pointer");
        }
    }
    if op == "http.read" && !matches!(value["method"].as_str().unwrap_or("GET"), "GET" | "HEAD") {
        bail!("http.read requires GET or HEAD");
    }
    if op == "browser.url"
        && !matches!(
            value["part"].as_str().unwrap_or("href"),
            "href" | "path" | "pathname"
        )
    {
        bail!("browser.url part must be href, path, or pathname");
    }
    if op == "mock.stub" {
        if value.get("body").is_some() && value.get("body_text").is_some() {
            bail!("mock.stub cannot specify both body and body_text");
        }
        if value.get("body_text").is_some_and(|v| !v.is_string()) {
            bail!("mock.stub body_text must be a string");
        }
        if value.get("method").is_some_and(|v| !v.is_string()) {
            bail!("mock.stub method must be a string");
        }
        if let Some(status) = value.get("status")
            && !is_whole_slot(status)
            && status.as_i64().is_none_or(|n| !(100..=599).contains(&n))
        {
            bail!("mock.stub status must be an integer between 100 and 599");
        }
        if let Some(delay) = value.get("delay_ms")
            && !is_whole_slot(delay)
            && delay.as_i64().is_none_or(|n| n < 0)
        {
            bail!("mock.stub delay_ms must be a non-negative integer");
        }
        if let Some(once) = value.get("once")
            && !is_whole_slot(once)
            && !once.is_boolean()
        {
            bail!("mock.stub once must be a boolean");
        }
        if let Some(headers) = value.get("headers")
            && !is_whole_slot(headers)
            && !headers
                .as_object()
                .is_some_and(|obj| obj.values().all(Value::is_string))
        {
            bail!("mock.stub headers must be an object of string values");
        }
    }
    if op == "mock.reset" && value.get("service").is_some_and(|v| !v.is_string()) {
        bail!("mock.reset service must be a string");
    }
    if matches!(op, "mock.count" | "mock.request") {
        if value.get("method").is_some_and(|v| !v.is_string()) {
            bail!("{op} method must be a string");
        }
        if value.get("path").is_some_and(|v| !v.is_string()) {
            bail!("{op} path must be a string");
        }
    }
    if op == "mock.request" {
        if let Some(index) = value.get("index")
            && !is_whole_slot(index)
            && index.as_i64().is_none()
        {
            bail!("mock.request index must be an integer");
        }
        if let Some(part) = value.get("part")
            && !is_whole_slot(part)
            && !matches!(part.as_str(), Some("body" | "status" | "headers" | "path"))
        {
            bail!("mock.request part must be body, status, headers, or path");
        }
        if value.get("field").is_some_and(|v| !v.is_string()) {
            bail!("mock.request field must be a string");
        }
    }
    if op == "browser.upload" {
        if value.get("path").is_some_and(|v| !v.is_string()) {
            bail!("browser.upload path must be a string");
        }
        if value.get("mime_type").is_some_and(|v| !v.is_string()) {
            bail!("browser.upload mime_type must be a string");
        }
    }
    if op == "helper.run" {
        let obj = value.as_object().context("helper.run must be an object")?;
        for key in obj.keys() {
            if !matches!(key.as_str(), "op" | "name" | "timeout") {
                bail!("helper.run does not accept unknown key {key:?}");
            }
        }
        let name = value
            .get("name")
            .and_then(Value::as_str)
            .context("helper.run requires a static string name")?;
        if !crate::environment::is_valid_helper_name(name) {
            bail!("helper.run requires a valid literal helper name");
        }
        if value.get("timeout").is_some_and(|timeout| {
            timeout
                .as_u64()
                .is_none_or(|ms| !(1..=120_000).contains(&ms))
        }) {
            bail!("helper.run timeout must be an integer between 1 and 120000");
        }
    }
    let required: &[&str] = match op {
        "browser.goto" | "http.read" | "http.request" | "fs.exists" | "fs.text" | "fs.size"
        | "fs.modified" => &["path"],
        "browser.title" | "browser.url" | "mock.reset" => &[],
        "browser.cookie" => &["name", "value"],
        "browser.fill" | "browser.select" => &["locator", "value"],
        "browser.upload" => &["locator", "path"],
        "browser.attribute" => &["locator", "name"],
        "sqlite.exec" | "sqlite.read" => &["sql"],
        "mock.stub" => &["service", "path"],
        "mock.count" | "mock.request" => &["service"],
        "helper.run" => &["name"],
        _ => &["locator"],
    };
    for key in required {
        let Some(field) = value.get(*key) else {
            bail!("{op} requires {key}");
        };
        if matches!(op, "mock.stub" | "mock.count" | "mock.request")
            && matches!(*key, "service" | "path")
            && !field.is_string()
        {
            bail!("{op} {key} must be a string");
        }
    }
    if op.starts_with("sqlite.") && SLOT.is_match(value["sql"].as_str().unwrap_or_default()) {
        bail!("use bound SQL parameters");
    }
    Ok(())
}

fn validate_refs(
    v: &Value,
    params: &BTreeMap<String, String>,
    refs: &mut BTreeSet<String>,
) -> Result<()> {
    match v {
        Value::String(s) => {
            for cap in SLOT.captures_iter(s) {
                let name = cap[1].split('.').next().unwrap();
                refs.insert(name.to_owned());
                if !params.contains_key(name) {
                    bail!("unknown binding {name}");
                }
            }
        }
        Value::Array(xs) => {
            for x in xs {
                validate_refs(x, params, refs)?;
            }
        }
        Value::Object(xs) => {
            if xs.contains_key("$pinballRef") || xs.contains_key("$pinballJoin") {
                bail!("reserved Pinball binding key");
            }
            for x in xs.values() {
                validate_refs(x, params, refs)?;
            }
        }
        _ => {}
    }
    Ok(())
}

fn decimal(text: &str, scale: u32) -> Result<Value> {
    let (negative, digits) = text.strip_prefix('-').map_or((false, text), |t| (true, t));
    let (whole, fraction) = digits.split_once('.').unwrap_or((digits, ""));
    if whole.is_empty()
        || fraction.len() > scale as usize
        || (digits.contains('.') && fraction.is_empty())
        || !whole
            .bytes()
            .chain(fraction.bytes())
            .all(|b| b.is_ascii_digit())
    {
        bail!("invalid fixed-point value");
    }
    let mut n = whole
        .parse::<i64>()?
        .checked_mul(10_i64.pow(scale))
        .context("number too large")?;
    if !fraction.is_empty() {
        n = n
            .checked_add(fraction.parse::<i64>()? * 10_i64.pow(scale - fraction.len() as u32))
            .context("number too large")?;
    }
    if n > 9_007_199_254_740_991 {
        bail!("number outside safe integer range");
    }
    Ok(json!(if negative { -n } else { n }))
}

fn substitute(value: &Value, bindings: &Map<String, Value>) -> Result<Value> {
    let get = |path: &str| -> Result<&Value> {
        let mut parts = path.split('.');
        let mut v = bindings
            .get(parts.next().unwrap())
            .with_context(|| format!("unknown binding {path}"))?;
        for part in parts {
            v = v
                .get(part)
                .with_context(|| format!("unknown binding field {path}"))?;
        }
        Ok(v)
    };
    Ok(match value {
        Value::String(s) => {
            let mut result = String::new();
            let mut parts = vec![];
            let mut end = 0;
            for capture in SLOT.captures_iter(s) {
                let m = capture.get(0).unwrap();
                let v = get(&capture[1])?;
                if m.as_str() == s {
                    return Ok(v.clone());
                }
                result.push_str(&s[end..m.start()]);
                if v.get("$pinballRef").is_some() || v.get("$pinballJoin").is_some() {
                    parts.push(Value::String(std::mem::take(&mut result)));
                    parts.push(v.clone());
                } else if let Some(string) = v.as_str() {
                    result.push_str(string);
                } else if v.is_number() || v.is_boolean() {
                    result.push_str(&v.to_string());
                } else {
                    bail!("cannot interpolate compound binding {}", &capture[1]);
                }
                end = m.end();
            }
            result.push_str(&s[end..]);
            if parts.is_empty() {
                json!(result)
            } else {
                parts.push(Value::String(result));
                json!({"$pinballJoin":parts})
            }
        }
        Value::Array(xs) => Value::Array(
            xs.iter()
                .map(|x| substitute(x, bindings))
                .collect::<Result<_>>()?,
        ),
        Value::Object(xs) => Value::Object(
            xs.iter()
                .map(|(k, v)| Ok((k.clone(), substitute(v, bindings)?)))
                .collect::<Result<_>>()?,
        ),
        _ => value.clone(),
    })
}

#[test]
fn money_is_a_generic_safe_scaled_integer() {
    assert_eq!(decimal("25", 2).unwrap(), json!(2500));
    assert_eq!(decimal("-0.01", 2).unwrap(), json!(-1));
    assert!(decimal("1.001", 2).is_err());
    assert!(decimal("9007199254740992", 0).is_err());
}

#[test]
fn phrase_tokens_accept_quoted_whitespace() {
    let (matcher, slots) = pattern("Find {name} here").unwrap();
    assert_eq!(slots, ["name"]);
    assert_eq!(
        &matcher.captures("Find \"two words\" here").unwrap()[1],
        "\"two words\""
    );
    assert!(matcher.captures("Find two words here").is_none());
    assert!(pattern("Find #{name}").is_err());
}

#[test]
fn observational_capabilities_reject_mutation_and_dynamic_sql() {
    assert!(validate_primitive("observation", &json!({"op":"browser.goto","path":"/"})).is_err());
    assert!(
        validate_primitive(
            "observation",
            &json!({"op":"http.read","method":"POST","path":"/"})
        )
        .is_err()
    );
    assert!(
        validate_primitive(
            "observation",
            &json!({"op":"sqlite.read","sql":"SELECT {a}"})
        )
        .is_err()
    );
    assert!(validate_primitive("observation", &json!({"op":"browser.title"})).is_ok());
    assert!(validate_primitive("observation", &json!({"op":"browser.url"})).is_ok());
    assert!(
        validate_primitive(
            "observation",
            &json!({"op":"browser.url","part":"pathname"})
        )
        .is_ok()
    );
    assert!(validate_primitive("observation", &json!({"op":"browser.url","part":"path"})).is_ok());
    assert!(
        validate_primitive(
            "observation",
            &json!({"op":"browser.value","locator":{"label":"Name"}})
        )
        .is_ok()
    );
    assert!(validate_primitive("observation", &json!({"op":"browser.url","part":"host"})).is_err());
    assert!(validate_primitive("observation", &json!({"op":"browser.value"})).is_err());
    for kind in ["action", "setup"] {
        for op in ["browser.title", "browser.url", "browser.value"] {
            assert!(validate_primitive(kind, &json!({"op": op})).is_err());
        }
    }
}

#[test]
fn mock_primitives_enforce_capabilities_and_schema() {
    for kind in ["setup", "action"] {
        assert!(
            validate_primitive(
                kind,
                &json!({"op":"mock.stub","service":"openai","path":"/v1/responses","status":429,"body":{"error":"rate_limit"},"once":true,"delay_ms":50,"headers":{"x-test":"1"}})
            )
            .is_ok()
        );
        assert!(validate_primitive(kind, &json!({"op":"mock.stub","service":"openai","path":"/v1/responses","body_text":"plain"})).is_ok());
        assert!(validate_primitive(kind, &json!({"op":"mock.stub","service":"openai","path":"/v1/responses","status":"{status}"})).is_ok());
        assert!(validate_primitive(kind, &json!({"op":"mock.reset"})).is_ok());
        assert!(validate_primitive(kind, &json!({"op":"mock.reset","service":"openai"})).is_ok());
        assert!(validate_primitive(kind, &json!({"op":"mock.count","service":"openai"})).is_err());
        assert!(
            validate_primitive(kind, &json!({"op":"mock.request","service":"openai"})).is_err()
        );
        assert!(
            validate_primitive(
                kind,
                &json!({"op":"mock.stub","service":"openai","path":"/a","body":{},"body_text":"x"})
            )
            .is_err()
        );
        assert!(
            validate_primitive(
                kind,
                &json!({"op":"mock.stub","service":"openai","path":"/a","status":99})
            )
            .is_err()
        );
        assert!(
            validate_primitive(
                kind,
                &json!({"op":"mock.stub","service":"openai","path":"/a","delay_ms":-1})
            )
            .is_err()
        );
        assert!(
            validate_primitive(
                kind,
                &json!({"op":"mock.stub","service":"openai","path":"/a","headers":{"x":123}})
            )
            .is_err()
        );
        assert!(validate_primitive(kind, &json!({"op":"mock.stub","service":"openai"})).is_err());
    }
    assert!(
        validate_primitive(
            "observation",
            &json!({"op":"mock.stub","service":"openai","path":"/a"})
        )
        .is_err()
    );
    assert!(validate_primitive("observation", &json!({"op":"mock.reset"})).is_err());
    assert!(
        validate_primitive(
            "observation",
            &json!({"op":"mock.count","service":"openai","method":"POST","path":"/v1/responses"})
        )
        .is_ok()
    );
    assert!(validate_primitive("observation", &json!({"op":"mock.request","service":"openai","index":-1,"part":"body","field":"/input"})).is_ok());
    assert!(
        validate_primitive(
            "observation",
            &json!({"op":"mock.request","service":"openai","part":"headers","field":"content-type"})
        )
        .is_ok()
    );
    assert!(
        validate_primitive(
            "observation",
            &json!({"op":"mock.request","service":"openai","part":"cookie"})
        )
        .is_err()
    );
    assert!(validate_primitive("observation", &json!({"op":"mock.count"})).is_err());
}

#[test]
fn browser_upload_enforces_capabilities_and_schema() {
    assert!(
        validate_primitive(
            "action",
            &json!({"op":"browser.upload","locator":{"css":"input[type=\"file\"]"},"path":"fixtures/sample.png"})
        )
        .is_ok()
    );
    assert!(
        validate_primitive(
            "action",
            &json!({"op":"browser.upload","locator":{"css":"input[type=\"file\"]"},"path":"{path}","mime_type":"image/png"})
        )
        .is_ok()
    );
    assert!(
        validate_primitive(
            "setup",
            &json!({"op":"browser.upload","locator":{"css":"input[type=\"file\"]"},"path":"fixtures/sample.png"})
        )
        .is_err()
    );
    assert!(
        validate_primitive(
            "observation",
            &json!({"op":"browser.upload","locator":{"css":"input[type=\"file\"]"},"path":"fixtures/sample.png"})
        )
        .is_err()
    );
    assert!(
        validate_primitive(
            "action",
            &json!({"op":"browser.upload","path":"fixtures/sample.png"})
        )
        .is_err()
    );
    assert!(
        validate_primitive(
            "action",
            &json!({"op":"browser.upload","locator":{"css":"input[type=\"file\"]"}})
        )
        .is_err()
    );
    assert!(
        validate_primitive(
            "action",
            &json!({"op":"browser.upload","locator":{"css":"input[type=\"file\"]"},"path":123})
        )
        .is_err()
    );
    assert!(
        validate_primitive(
            "action",
            &json!({"op":"browser.upload","locator":{"css":"input[type=\"file\"]"},"path":"fixtures/sample.png","mime_type":false})
        )
        .is_err()
    );
}

#[test]
fn http_response_assertions_require_an_expected_value_and_a_valid_field() {
    let check = |response: Value| {
        validate_primitive(
            "action",
            &json!({"op":"http.request","path":"/","response":response}),
        )
    };
    assert!(check(json!({"field":"/transcription","equals":"{text}"})).is_ok());
    assert!(check(json!({"equals":{"created":true}})).is_ok());
    for invalid in [
        json!("ok"),
        json!({"field":"/id"}),
        json!({"field":"id","equals":1}),
        json!({"field":42,"equals":1}),
        json!({"feild":"/id","equals":1}),
    ] {
        assert!(check(invalid).is_err());
    }
}

#[test]
fn state_rejects_polled_observations_directly_and_transitively() {
    let make_vocab = |toml_src: &str| -> Result<Vocabulary> {
        let mut vocab = Vocabulary::default();
        let file: File = toml::from_str(toml_src)?;
        for item in file.operation {
            let span = item.span();
            let def = item.into_inner();
            let id = def.id.clone();
            vocab.entries.insert(
                id,
                Entry {
                    def,
                    source: Source {
                        file: "semantics/test.toml".into(),
                        line: 1,
                        column: 1,
                        start: span.start,
                        end: span.end,
                    },
                    pattern: None,
                    slots: vec![],
                },
            );
        }
        vocab.validate()?;
        Ok(vocab)
    };

    // Direct state -> polled observation rejected with STATE_TIMEOUT.
    let err = make_vocab(
        r#"
[[operation]]
id = "polled"
kind = "observation"
read = { op = "browser.title" }
compare = { equals = "Hi", timeout = 5000 }

[[operation]]
id = "page"
kind = "state"
checks = [{ call = "polled" }]
"#,
    )
    .err()
    .unwrap();
    let diag = err.downcast_ref::<crate::diagnostic::Diagnostic>().unwrap();
    assert_eq!(diag.code, "STATE_TIMEOUT");
    assert!(diag.message.contains("polled"), "{}", diag.message);

    // Transitive nested state -> child state -> polled observation rejected.
    let err = make_vocab(
        r#"
[[operation]]
id = "polled"
kind = "observation"
read = { op = "browser.title" }
compare = { equals = "Hi", timeout = 1000 }

[[operation]]
id = "child"
kind = "state"
checks = [{ call = "polled" }]

[[operation]]
id = "parent"
kind = "state"
checks = [{ call = "child" }]
"#,
    )
    .err()
    .unwrap();
    let diag = err.downcast_ref::<crate::diagnostic::Diagnostic>().unwrap();
    assert_eq!(diag.code, "STATE_TIMEOUT");

    // Parameterized compare.timeout = "{ms}" rejected inside state.
    let err = make_vocab(
        r#"
[[operation]]
id = "polled-param"
kind = "observation"
params = { ms = "integer" }
read = { op = "browser.title" }
compare = { equals = "Hi", timeout = "{ms}" }

[[operation]]
id = "page"
kind = "state"
params = { ms = "integer" }
checks = [{ call = "polled-param", ms = "{ms}" }]
"#,
    )
    .err()
    .unwrap();
    let diag = err.downcast_ref::<crate::diagnostic::Diagnostic>().unwrap();
    assert_eq!(diag.code, "STATE_TIMEOUT");

    // Transport read.timeout WITHOUT compare.timeout is allowed inside state.
    assert!(
        make_vocab(
            r#"
[[operation]]
id = "auth"
kind = "observation"
read = { op = "http.read", path = "/api/me", result = "status", timeout = 10000 }
compare = { equals = 200 }

[[operation]]
id = "signed-in"
kind = "state"
checks = [{ call = "auth" }]
"#,
        )
        .is_ok()
    );

    // Polled observation inside action remains allowed.
    assert!(
        make_vocab(
            r#"
[[operation]]
id = "polled"
kind = "observation"
read = { op = "browser.title" }
compare = { equals = "Hi", timeout = 5000 }

[[operation]]
id = "go"
kind = "action"
steps = [{ op = "browser.goto", path = "/" }, { call = "polled" }]
"#,
        )
        .is_ok()
    );
}

#[test]
fn helper_run_enforces_capabilities_and_schema() {
    assert!(
        validate_primitive(
            "action",
            &json!({"op": "helper.run", "name": "issue-token"})
        )
        .is_ok()
    );
    assert!(
        validate_primitive(
            "action",
            &json!({"op": "helper.run", "name": "issue-token-2", "timeout": 15000})
        )
        .is_ok()
    );
    for kind in ["setup", "observation", "state", "value"] {
        assert!(
            validate_primitive(kind, &json!({"op": "helper.run", "name": "issue-token"})).is_err(),
            "helper.run must be rejected in {kind}"
        );
    }
    for invalid in [
        json!({"op": "helper.run"}),
        json!({"op": "helper.run", "name": ""}),
        json!({"op": "helper.run", "name": "../evil"}),
        json!({"op": "helper.run", "name": "Bad_Name"}),
        json!({"op": "helper.run", "name": "{name}"}),
        json!({"op": "helper.run", "name": "issue-token", "timeout": 0}),
        json!({"op": "helper.run", "name": "issue-token", "timeout": 120001}),
        json!({"op": "helper.run", "name": "issue-token", "args": "nope"}),
        json!({"op": "helper.run", "name": "issue-token", "args": [{"nested": true}]}),
        json!({"op": "helper.run", "name": "issue-token", "shell": "echo hi"}),
    ] {
        assert!(
            validate_primitive("action", &invalid).is_err(),
            "expected helper.run rejection for {invalid}"
        );
    }
}
