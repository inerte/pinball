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
    pub name: String,
    pub source: Source,
    pub steps: Vec<Step>,
    pub matrix: Vec<(String, Vec<String>)>,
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
            if let Some(name) = phrase.strip_prefix("test ") {
                let name: String = serde_json::from_str(name)
                    .map_err(|_| anyhow::anyhow!("{source}: expected a quoted test name"))?;
                if name.is_empty() || tests.iter().any(|t| t.name == name) {
                    bail!("{source}: empty or duplicate test name");
                }
                tests.push(Scenario {
                    name,
                    source,
                    steps: vec![],
                    matrix: vec![],
                });
                section = "";
                continue;
            }
            let Some(test) = tests.last_mut() else {
                bail!("{source}: expected test header");
            };
            let (head, rest) = phrase.split_once(' ').unwrap_or((phrase, ""));
            section = match head {
                "matrix"
                    if rest.is_empty()
                        && test.steps.is_empty()
                        && section != "matrix"
                        && test.matrix.is_empty() =>
                {
                    "matrix"
                }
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
                2 if matches!(phrase, "browser" | "appearance")
                    && !matrix.iter().any(|x| x.0 == phrase) =>
                {
                    matrix.push((phrase.into(), vec![]))
                }
                4 => {
                    let Some((key, values)) = matrix.last_mut() else {
                        bail!("{source}: expected matrix dimension");
                    };
                    let valid = match key.as_str() {
                        "browser" => matches!(phrase, "Chromium" | "Firefox"),
                        _ => matches!(phrase, "light" | "dark"),
                    };
                    if !valid || values.iter().any(|v| v == phrase) {
                        bail!("{source}: invalid or duplicate matrix value");
                    }
                    values.push(phrase.into());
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
