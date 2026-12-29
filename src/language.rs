use anyhow::{Result, bail};
use serde::Serialize;

#[derive(Clone, Debug, Serialize)]
pub struct Source {
    pub file: String,
    pub line: usize,
    pub column: usize,
    pub start: usize,
    pub end: usize,
}
impl std::fmt::Display for Source {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}:{}:{}", self.file, self.line, self.column)
    }
}

#[derive(Debug, Serialize)]
pub struct Phrase {
    pub text: String,
    pub source: Source,
}
#[derive(Debug)]
pub struct Step {
    pub kind: String,
    pub phrases: Vec<Phrase>,
}
#[derive(Debug)]
pub struct Scenario {
    pub branch: bool,
    pub parent: Option<(String, Source)>,
    pub name: String,
    pub source: Source,
    pub steps: Vec<Step>,
    pub matrix: Vec<(String, Vec<String>)>,
}

impl Phrase {
    pub fn capture(&self) -> Result<(Self, String)> {
        let invalid = || anyhow::anyhow!("{}: expected remember <phrase> as \"name\"", self.source);
        let (text, alias) = self.text.rsplit_once(" as ").ok_or_else(invalid)?;
        let name: String = serde_json::from_str(alias.trim()).map_err(|_| invalid())?;
        if text.trim().is_empty() || !identifier(&name) {
            return Err(invalid());
        }
        Ok((
            Self {
                text: text.trim_end().to_owned(),
                source: self.source.clone(),
            },
            name,
        ))
    }
}

pub fn identifier(name: &str) -> bool {
    let mut chars = name.chars();
    chars
        .next()
        .is_some_and(|c| c.is_ascii_alphabetic() || c == '_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

pub fn uncomment(line: &str) -> &str {
    let (mut quoted, mut escaped) = (false, false);
    for (i, c) in line.char_indices() {
        if escaped {
            escaped = false;
            continue;
        }
        match c {
            '\\' if quoted => escaped = true,
            '"' => quoted = !quoted,
            '#' if !quoted => return &line[..i],
            _ => {}
        }
    }
    line
}

pub fn parse(file: &str, input: &str) -> Result<Vec<Scenario>> {
    let mut tests: Vec<Scenario> = vec![];
    let mut section = "";
    let mut offset = 0;
    for (i, raw) in input.split_inclusive('\n').enumerate() {
        let code = uncomment(raw).trim_end();
        let phrase = code.trim_start();
        let indent = code.len() - phrase.len();
        let mut source = Source {
            file: file.into(),
            line: i + 1,
            column: indent + 1,
            start: offset + indent,
            end: offset + code.len(),
        };
        offset += raw.len();
        if phrase.is_empty() {
            continue;
        }
        if !code[..indent].bytes().all(|b| b == b' ') {
            bail!("{source}: use spaces for indentation");
        }
        if indent == 0 {
            if section == "matrix" && tests.last().is_some_and(|t| t.matrix.is_empty()) {
                bail!("{source}: empty matrix");
            }
            if let Some((branch, name)) = phrase
                .strip_prefix("test ")
                .map(|name| (false, name))
                .or_else(|| phrase.strip_prefix("branch ").map(|name| (true, name)))
            {
                let name: String = serde_json::from_str(name)
                    .map_err(|_| anyhow::anyhow!("{source}: expected a quoted declaration name"))?;
                if name.is_empty() || tests.iter().any(|t| t.name == name && t.branch == branch) {
                    let kind = if branch { "branch" } else { "test" };
                    bail!("{source}: empty or duplicate {kind} name");
                }
                tests.push(Scenario {
                    branch,
                    parent: None,
                    name,
                    source,
                    steps: vec![],
                    matrix: vec![],
                });
                section = "";
                continue;
            }
            let Some(test) = tests.last_mut() else {
                bail!("{source}: expected test or branch header");
            };
            let (head, rest) = phrase.split_once(' ').unwrap_or((phrase, ""));
            if head == "from" {
                if test.parent.is_some() || !section.is_empty() || !test.steps.is_empty() {
                    bail!(
                        "{source}: from must appear once, immediately after the declaration header"
                    );
                }
                let parent: String = serde_json::from_str(rest).map_err(|_| {
                    anyhow::anyhow!("{source}: expected a quoted parent branch name")
                })?;
                if parent.is_empty() {
                    bail!("{source}: empty parent branch name");
                }
                test.parent = Some((parent, source));
                continue;
            }
            section = match head {
                "matrix"
                    if rest.is_empty()
                        && test.steps.is_empty()
                        && section != "matrix"
                        && test.matrix.is_empty() =>
                {
                    "matrix"
                }
                "remember" if test.branch => bail!("{source}: remember is only allowed in tests"),
                "remember" => "remember",
                "setup" => "setup",
                "do" => "do",
                "state" => "state",
                "expect" => "expect",
                _ => bail!("{source}: invalid section {head}"),
            };
            if section != "matrix" {
                let mut phrases = vec![];
                if !rest.trim().is_empty() {
                    let advance = phrase.len() - rest.trim_start().len();
                    source.column += advance;
                    source.start += advance;
                    phrases.push(Phrase {
                        text: rest.trim().into(),
                        source,
                    });
                }
                test.steps.push(Step {
                    kind: section.into(),
                    phrases,
                });
            }
        } else if section == "matrix" {
            let matrix = &mut tests.last_mut().unwrap().matrix;
            match indent {
                2 if matches!(phrase, "browser" | "appearance" | "device")
                    && !matrix.iter().any(|x| x.0 == phrase) =>
                {
                    matrix.push((phrase.into(), vec![]))
                }
                4 => {
                    let Some((key, values)) = matrix.last_mut() else {
                        bail!("{source}: expected matrix dimension");
                    };
                    let value = match key.as_str() {
                        "browser" => {
                            if !matches!(phrase, "Chromium" | "Firefox") {
                                bail!("{source}: invalid or duplicate matrix value");
                            }
                            phrase.to_string()
                        }
                        "device" => {
                            let name: String = serde_json::from_str(phrase).map_err(|_| {
                                anyhow::anyhow!(
                                    "{source}: expected a quoted Playwright device name"
                                )
                            })?;
                            if !crate::devices::is_known_device(&name) {
                                bail!("{source}: unknown Playwright device {name:?}");
                            }
                            name
                        }
                        _ => {
                            if !matches!(phrase, "light" | "dark") {
                                bail!("{source}: invalid or duplicate matrix value");
                            }
                            phrase.to_string()
                        }
                    };
                    if values.iter().any(|v| v == &value) {
                        bail!("{source}: invalid or duplicate matrix value");
                    }
                    values.push(value);
                }
                _ => bail!("{source}: invalid matrix dimension or indentation"),
            }
        } else if indent == 2 && !section.is_empty() {
            tests
                .last_mut()
                .unwrap()
                .steps
                .last_mut()
                .unwrap()
                .phrases
                .push(Phrase {
                    text: phrase.into(),
                    source,
                });
        } else {
            bail!("{source}: unexpected indentation");
        }
    }
    if section == "matrix" && tests.last().is_some_and(|t| t.matrix.is_empty()) {
        bail!("{file}: empty matrix");
    }
    if tests.is_empty() {
        bail!("{file}: no tests");
    }
    for test in &tests {
        if test.steps.is_empty()
            || test.steps.iter().any(|s| s.phrases.is_empty())
            || test.matrix.iter().any(|x| x.1.is_empty())
        {
            bail!("{}: empty test, step, or matrix dimension", test.source);
        }
    }
    Ok(tests)
}

#[test]
fn comments_and_spans() {
    let tests = parse(
        "test.pinball",
        "# note\ntest \"a\"\nexpect\n  sees \"#\" # comment\n",
    )
    .unwrap();
    assert_eq!(tests[0].steps[0].phrases[0].text, "sees \"#\"");
    assert_eq!(tests[0].steps[0].phrases[0].source.column, 3);
}

#[test]
fn rejects_empty_sections_duplicate_matrix_values_and_bad_indentation() {
    for source in [
        "test \"empty matrix\"\nmatrix\nexpect Ready\n",
        "test \"empty expect\"\nexpect\n",
        "test \"duplicates\"\nmatrix\n  browser\n    Firefox\n    Firefox\nexpect Ready\n",
        "test \"misaligned\"\nexpect\n   Ready\n",
    ] {
        assert!(parse("test.pinball", source).is_err(), "{source}");
    }
}

#[test]
fn parses_branch_dependencies_and_quoted_comments() {
    let input = "branch \"Root #1\" # note\nsetup Account exists\n\
                 test \"Read it\"\nfrom \"Root #1\" # keep\nexpect Account works\n";
    let declarations = parse("branches.pinball", input).unwrap();
    assert!(declarations[0].branch);
    assert!(!declarations[1].branch);
    let (parent, location) = declarations[1].parent.as_ref().unwrap();
    assert_eq!(parent, "Root #1");
    assert_eq!(location.line, 4);
}

#[test]
fn rejects_duplicate_and_misplaced_parent_declarations() {
    for text in [
        "test \"Example\"\nfrom \"First\"\nfrom \"Second\"\nexpect Works",
        "test \"Example\"\nexpect Works\nfrom \"First\"",
        "branch \"Example\"\nfrom \"\"\nexpect Works",
    ] {
        assert!(parse("branches.pinball", text).is_err(), "{text}");
    }
}

#[test]
fn parses_and_validates_device_matrix() {
    let input = "test \"Responsive\"\nmatrix\n  browser\n    Chromium\n    Firefox\n  appearance\n    light\n  device\n    \"Desktop Chrome\"\n    \"iPhone 15\"\nexpect Ready\n";
    let parsed = parse("device.pinball", input).unwrap();
    assert_eq!(parsed[0].matrix.len(), 3);
    assert_eq!(
        parsed[0].matrix[2],
        (
            "device".into(),
            vec!["Desktop Chrome".into(), "iPhone 15".into()]
        )
    );
    for invalid in [
        "test \"Unquoted\"\nmatrix\n  device\n    iPhone 15\nexpect Ready\n",
        "test \"Unknown\"\nmatrix\n  device\n    \"iPhone 999\"\nexpect Ready\n",
        "test \"Duplicate\"\nmatrix\n  device\n    \"iPhone 15\"\n    \"iPhone 15\"\nexpect Ready\n",
    ] {
        assert!(parse("device.pinball", invalid).is_err(), "{invalid}");
    }
}
