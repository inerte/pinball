# Pinball

**Behavioral testing for AI-generated software.** Review what the application
should do in a short scenario. Pinball compiles each phrase into a deterministic
Playwright test using definitions maintained alongside your application.

```text
test "Transfer $25"

setup
  Alice has a balance of $100
  Bob has a balance of $0
  Alice is signed in

do Alice opens the application
state Alice is on Account Summary
do Alice opens Transfer
do Alice sends $25 to Bob

expect
  Alice sees "Transfer complete"
  Alice sees a balance of $75
  Bob has a balance of $25
  Recorded transactions total 1
  Alice was charged no additional fees
```

The [banking vocabulary](examples/banking/semantics/banking.toml) defines what
“sends” means. Pinball checks the signed-in user, fills the amount, selects the
recipient, and clicks Send. The expectations then check the UI, HTTP API, and
SQLite database. Every visit to the Account Summary state runs the same seven
checks, including a comparison between the displayed and server balances.

Pinball is an **experimental proof of concept**. Execution runs locally without
an LLM or API key. A Rust compiler resolves phrases by exact patterns and
generates inspectable TypeScript. Playwright handles parallelism, browser
projects, retries, and traces.

## Run your first scenario

Use stable Rust, Node.js 24 or later, and pnpm 12. Start with the browserless
[task export example](examples/tasks/tests/export.pinball).

```sh
git clone https://github.com/inerte/pinball.git
cd pinball
cargo build --locked
pnpm install --frozen-lockfile
target/debug/pinball run --root examples/tasks
```

To run the [banking suite](examples/banking/tests/transfer.pinball) across
Chromium and Firefox in light and dark modes, install the browser binaries.

```sh
pnpm exec playwright install --only-shell chromium firefox
target/debug/pinball run --root examples/banking
```

Try the built-in defect to see how Pinball reports a regression. The following
command should exit with code 1. A transfer incurs an unexpected $1 fee, and
both the displayed balance and the fee check fail.

```sh
BANKING_DEFECT=1 target/debug/pinball run --root examples/banking
```

## Branch from a reusable environment

Place reusable prerequisites in `branches/` and keep each outcome in its own
test. Descendants can edit or delete the same seeded item independently.

```text
test "Delete a memory"
from "Memory created"

do I delete the memory
do I reopen the memory
expect The saved memory is ""
```

The [branching example](examples/branching) can run in isolated replay mode.
On Apple Silicon (HVF) and Linux x86_64 (KVM), the QEMU provider also supports
persistent Linux snapshots with a running Chromium instance. See the
[environment setup and cache guide](docs/branches.md).

## Review what a test exercises

The application owns the vocabulary. Search for existing phrases, inspect
the resolved checks, and find the scenarios that depend on a shared operation.

```sh
target/debug/pinball vocabulary --root examples/banking
target/debug/pinball explain tests/transfer.pinball --root examples/banking
target/debug/pinball vocabulary --used-by confirm-transfer --root examples/banking
```

## Adopt in another repository

Install the CLI from this checkout and pack the runtime.

```sh
cargo install --path . --locked
pnpm --dir runtime pack --pack-destination /tmp
```

Initialize the host repository and install its dependencies.

```sh
pinball init --runtime /tmp/pinball-runtime-0.1.0.tgz
pnpm install
```

For a shared repository, place the tarball at a team-accessible location and
use that location as the dependency in `package.json`. The `/tmp` path above
is for a local trial.

Follow the [language and integration guide](docs/guide.md).
For coding agents, install [the Pinball skill](skills/pinball/SKILL.md)
in the host's Codex or Claude Code skill directory. See
[benchmark instructions and measurements](docs/performance.md).

Licensed under [Apache-2.0](LICENSE).

## Validate a contribution

After installing the example dependencies above, run the Rust tests and the
end-to-end suite with Python 3.10 or later.

```sh
cargo test --locked
python3 validation/verify.py
```

The suite checks both examples, intentional failures, and installation into a
fresh repository. See [architecture and limitations](docs/architecture.md)
for the trust boundaries around fixtures, observations, and artifacts.

## Migrate an existing Behavior project

Rename `behavior.toml` to `pinball.toml` and scenario files from
`.behavior` to `.pinball`. Install the Pinball CLI and replace the
`behavior-runtime` dependency with the packaged `pinball-runtime`.
Update scripts to invoke `pinball` and pass execution options as CLI flags. Add `.pinball/` to your Git ignore rules. Pinball builds
a fresh cache on its first run.
