---
name: pinball-testing
description: Write, compile, and investigate Pinball tests and application semantic definitions.
---

Read the project's Pinball quickstart and guide. Inspect the app interfaces
and existing behavioral files before drafting scenarios.

1. Initialize the host when it has no Pinball configuration. Use the
   packaged runtime and the installed CLI as described in the quickstart.
2. Search with `pinball vocabulary <query>` before introducing a phrase.
   Reuse semantic IDs in compositions and review callers with
   `pinball vocabulary --used-by <id>` before changing a definition.
   Add definitions with their first use and remove helpers with their last.
   Use every parameter. Avoid identical implementations and single forwarding
   calls. If two claims need different evidence, check that difference directly.
3. Express the user's observable outcome in `.pinball` files. Put
   selectors, requests, and queries in application-owned TOML. Compose
   existing actions and give repeated groups of checks a state. Prefer rich
   reusable states and multi-assertion `expect` blocks: verification blocks
   run **concurrently by default** with deterministic source-order failure
   reporting. Keep `state` definitions free of `compare.timeout` (rejected at
   compile time with `STATE_TIMEOUT`) so every `state` verifies flat at `t = 0`.
   After an action that triggers async navigation or rendering, wait with an
   `expect` step immediately before `state` (and inside `expect`, leading
   instant checks plus consecutive waits run together at `t = 0`, while instant
   checks after a wait run in parallel once those waits settle). Note that
   independently satisfied eventual checks do not prove simultaneity at a
   single instant, and identical reads are never deduplicated automatically.
   For file
   inputs, use `browser.upload` in an `action` with a project-root-relative
   `path` (and optional `mime_type`); Pinball transfers the file bytes over
   CDP into the guest browser and invalidates dependent branch snapshots when
   the fixture changes.
4. Use setup to prepare prerequisites. Exercise the intended product
   interface in `do`. Verify the result with specific evidence. For an
   attempted mutation, verify both the user-facing result and the persisted
   outcome where appropriate. To track the same item across steps, use
   `remember the item ID as "original"` with a read-only `kind = "value"`
   definition, then pass `$original` as a whole parameter. Capture scalar
   values inside tests after branch restoration. Names are immutable.
5. Run `pinball check`, use `pinball explain` to confirm bindings and
   composition, and execute the targeted file or test with `pinball run`
   (use `--test/-t FILTER` and `--device NAME` for single-test runs, and
   `--shard INDEX/TOTAL` for branch-aware CI sharding).
6. Isolate external HTTP dependencies behind `[mocks.services.*]` in
   `pinball.toml` and point the guest app at `PINBALL_MOCK_URL/<service>`
   (default `http://10.0.2.100:9300/<service>`). Never place real API keys
   inside the guest image or VM snapshots; declare host-only
   `upstream_headers = { "authorization" = "Bearer ${API_KEY}" }` instead.
   Record per-test cassettes with `pinball run <file> --test "<Name>" --device "<Device>" --record`,
   verify live without overwriting via `--live`, and test synthetic failures
   or call counts with `mock.stub`, `mock.reset`, `mock.count`, and
   `mock.request` primitives in `semantics/*.toml`.
7. On failure, inspect the expected and actual evidence and both source
   locations. If `PINBALL_MOCK_MISS` is reported, re-run that targeted test
   with `--record` (or add a `mock.stub` for synthetic error paths). Check
   guest environment assumptions and reproduce the product behavior through
   the declared interface. Keep assertion strength and semantic coverage when
   fixing the underlying issue.
8. Never modify production application code to make tests pass or run
   faster. Do not add test-only modes, environment flags, shortened
   timers/delays, or special-case bypasses to production code; test the
   real product behavior as shipped. Isolate external dependencies only
   at the network boundary via `[mocks.services.*]`, and improve test
   speed through Pinball configuration, branch snapshots, and
   concurrency.

Use synthetic data. Query the framework guide for adapter arguments,
matrix rules, packaging, and optional diagnostics.


Search for reusable prerequisites with `pinball branch list` and inspect
their ancestry with `pinball branch graph`. Put expensive prerequisites in
named branches using `from` across files. Keep tests of how a prerequisite
is created separate from tests that consume the resulting environment.

Keep scenarios independent and eligible to run concurrently. Treat shared
database writes and cross-test browser state as environment isolation issues.
Preserve assertion strength while diagnosing the underlying failure. Use the
branching guide to configure guest dependencies, readiness checks, and
fingerprint inputs. Every browser scenario must resolve to a `device` matrix
value; configure shared `device` (and optional `browser` / `appearance`)
defaults under `[matrix]` in `pinball.toml` (or on a root branch) and override
or narrow them on descendant tests where needed. Each device reuses only its own
branch snapshots. Check `pinball doctor` and
`pinball cache inspect` before invalidating a branch. `pinball explain` shows
the branch and test operations.


Use `helper.run` in a managed guest action when declarative primitives cannot
express the application-specific operation. Register an executable under
`pinball/helpers/` and rebuild the guest after edits. Keep the business action
visible as a `do` phrase and verify its outcome with independent declarative
expectations. Never use helpers to bypass application behavior, manufacture
passing evidence, weaken assertions, or conceal test coverage.
