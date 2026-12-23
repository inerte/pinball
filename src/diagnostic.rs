use std::{error::Error, fmt};

#[derive(Debug)]
pub struct Diagnostic {
    pub code: &'static str,
    pub message: String,
}

impl fmt::Display for Diagnostic {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(&self.message)
    }
}

impl Error for Diagnostic {}

pub fn error(code: &'static str, message: String) -> anyhow::Error {
    Diagnostic { code, message }.into()
}
