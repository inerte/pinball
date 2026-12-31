# Pinball language and integration guide

## Author a scenario

Tests begin with a JSON-quoted name. Names must be unique within a file.
Use two spaces for block entries and four for matrix values. A blank line
or a comment beginning with `#` can appear between entries. Within a quoted
string, a hash is ordinary text.

```text
test "Export completed work"

do Create task paperwork
do Complete task paperwork
expect Task paperwork is complete
do Export the task list
expect
  The task export exists
  The export contains paperwork
```

Each phrase resolves in its own context. Setup establishes prerequisites.
Actions exercise the application interface. States run every named check.
Each `expect` phrase binds one observation. Use `state` to invoke a state
definition. Verification blocks run **concurrently by default**—no special
syntax or switch is needed:
- **`state` (strictly flat `t = 0` parallel):** Every check inside a `state`
  definition, nested reusable `state`, or multi-line `state` block starts
  concurrently at `t = 0`. Observations with a polling `compare.timeout` are
  rejected inside `state` at compile time (`STATE_TIMEOUT`). When an action
  triggers an async transition, wait with an `expect` step immediately before
  invoking `state`.
- **`expect` (`[A, B, C(wait), D]` parallel waves):** Within an `expect`
  block, leading instant checks (no `compare.timeout`) and consecutive
  waiting checks (`compare.timeout > 0`) start together in parallel at `t = 0`.
  Any instant check written *after* a waiting check starts the next parallel
  wave once the preceding wait(s) settle, so checks like absence of an alert
  banner inspect the settled state rather than a pre-transition page.
- Every assertion failure is collected and reported in deterministic source
  order regardless of completion order.
- An observation failure prevents subsequent steps (`do`, `remember`, or later
  `expect`/`state` blocks) from running.
- `setup`, `do`, and `remember` remain strictly sequential.
- **Temporal note:** Independently satisfied eventual assertions do not prove
  that all conditions were simultaneously true at a single instant. Stronger
  temporal or explicit wait semantics may be added later.
- **Read independence:** Identical reads within the same verification block are
  executed independently (never deduplicated automatically), so changing HTTP,
  SQLite, filesystem, mock, or DOM values are faithfully observed.

A matrix goes before the first executable step. The supported dimensions are
`browser` (`Chromium` and `Firefox`), `appearance` (`light` and `dark`), and
`device` (quoted Playwright device names such as `"Desktop Chrome"`,
`"iPhone 15"`, or `"Pixel 7"`). Each row of the Cartesian product runs once.
Every browser scenario must resolve to at least one `device`—from the scenario,
an ancestor branch, or a `[matrix]` section in `pinball.toml`:

```toml
[matrix]
device = ["Desktop Chrome", "iPhone 15"]
```

A scenario or branch `matrix` overrides the corresponding dimension from
`pinball.toml` (and descendant branches/tests can narrow an ancestor's matrix).
When omitted, `browser` defaults to `Chromium` and `appearance` defaults to
`light`. Browserless tests omit the `browser` and `device` dimensions. On
Firefox, Playwright's `isMobile` flag is omitted automatically while viewport,
scale, touch, and user-agent settings still apply.

## Define what a phrase means

Add `[[operation]]` entries under `semantics/`. A definition without a phrase
can be called by its ID. Give each ID a stable meaning so editing phrasing
leaves composition and dependency queries intact.

```toml
[[operation]]
id = "receipt-exists"
kind = "observation"
phrase = "The order receipt exists"
read = { op = "fs.exists", path = "receipt.json" }
compare = { equals = true }
```

To reuse a group of observations, define a state that calls them by ID.

```toml
[[operation]]
id = "export-ready"
kind = "state"
phrase = "The export is ready"
checks = [{ call = "receipt-exists" }]
```

Reference it with `state The export is ready`. Every observation in the
state (including nested reusable states) starts concurrently at `t = 0`.
Observations with `compare.timeout` are forbidden inside `state`
(`STATE_TIMEOUT`); transport-level `read.timeout` remains allowed.

Use `params = { name = "quoted" }` to type a `{name}` placeholder. Each
placeholder occupies one whitespace-delimited token or one JSON string.
Built-ins are `string`, `quoted`, `integer`, `number`, `boolean`, and `decimal`
(two fractional digits). Named types use `[types.Name]` with optional
`pattern`, `prefix`, and `scale`, or `[types.Name.values]` for a map.
Numerical values with a scale become integers in the smallest unit.
A mapped value can expose fields such as `{user.id}`. A standalone
placeholder keeps its type. References inside a string interpolate scalar
values. Use constrained tokens for unescaped URL path segments and SQL
parameters for values in queries.

Definitions with potentially overlapping token shapes in the same kind
are compiler errors. The check is conservative and also rejects overlaps
whose parameter types might disambiguate them. Choose distinctive wording
with stable literal tokens.

An action or setup uses `steps`. A state uses `checks`. A call is an inline
table with `call = "operation-id"` and one binding per target parameter.
States call observations or other states. Setup composes setup operations. Actions can call other actions and
observations in sequence. A failed observation stops subsequent actions.

An observation uses either `read` or a map of named `reads`. Use `left` and
`right` to select two named reads. The comparison operators are `equals`,
`contains`, `matches`, and `greater_than`. Equality preserves value types.
Set `scale` and optional `prefix` to normalize displayed decimal text to an
integer. Set `timeout` in milliseconds to allow deadline-bounded polling for
eventually consistent evidence (using an `AbortController` so timed-out reads
are canceled and never leak into later steps). Omit `timeout` for a single
immediate read. Polling `compare.timeout` is allowed in `expect` and `action`
observations, and forbidden inside `state` (`STATE_TIMEOUT`). Within an
`expect` block, leading instant checks and consecutive waits run together at
`t = 0`, and instant checks written after a wait run in parallel once the
preceding wait(s) settle.

## Remember a value within a test

Use `remember` to compare a later result with something the application
showed earlier. Capture after restoring a branch, before changing the data.

```text
test "Cancelling deletion preserves the original memory"
from "Memory created"

remember the current memory text as "original"
do I request deletion
do I cancel deletion
do I reopen the memory
expect The saved memory is $original
```

Define the phrase with one read-only primitive. A value has no comparison,
steps, or checks. Use a state or expectation first if the UI is still loading.

```toml
[[operation]]
id = "current-memory"
kind = "value"
phrase = "the current memory text"
read = { op = "browser.text", locator = { testid = "memory" } }
```

- Each capture requires `as "name"`. Start names with an ASCII letter or
  underscore and use letters, digits, or underscores thereafter. A block
  under `remember` captures its entries in order.
- Use `$name` as a whole phrase parameter. Quoted `"$name"` is literal text.
  A name can be assigned once and must be defined before use. Branches
  cannot capture values. Every test execution starts with an empty scope.
- A single read must return a string, finite number, or boolean. Null,
  missing fields, objects, and arrays fail the step. Empty strings, zero,
  and false are valid.
- Parameters check the captured type without conversion. Use `quoted` or
  `string` for text, `number` for raw numbers, `integer` for safe integers,
  and `boolean` for booleans. Scaled decimals and custom parameter types
  require literals. There are no expressions or property lookups.

## Adapters

| Adapter | Operations and arguments |
| --- | --- |
| Browser | `browser.goto` takes `path`. `browser.title` and `browser.url` take no locator (`browser.url` accepts optional `part = "pathname"` or `"path"`, defaulting to `"href"`). `browser.click`, `browser.fill`, `browser.select`, `browser.upload`, `browser.text`, `browser.value`, `browser.attribute`, `browser.visible`, and `browser.enabled` take `locator`. Fill and select also take `value`, and attribute takes `name`. `browser.upload` takes a project-root-relative `path` (and optional `mime_type`), transfers the file over CDP as an in-memory buffer to the guest browser, and hashes the file content into branch signatures so editing a fixture invalidates dependent cached snapshots. Setup can use `browser.cookie` with `name` and `value`. |
| HTTP | `http.request` takes `path`, optional `method`, `headers`, JSON `body`, and expected `status` (default 200). `http.read` allows GET or HEAD with optional `result = "status"` or `"text"`, or JSON `field` as a JSON Pointer. Browser scenarios share cookies with the page. |
| SQLite | `sqlite.exec` is a setup primitive. `sqlite.read` returns one scalar by default, or rows with `result = "rows"`. Both take `sql`, optional positional `args`, and optional `path` relative to the guest adapter workspace. The default is `app.sqlite`. |
| Filesystem | `fs.exists`, `fs.text`, `fs.size`, and `fs.modified` take a guest-adapter-workspace-relative `path`. Modification time is in milliseconds. |
| Mocks | `mock.stub` and `mock.reset` configure the per-VM host mock server in `setup`/`action`. `mock.count` and `mock.request` inspect recorded requests in `observation`. See [mock servers and cassette recording](mocks.md). |

A browser locator uses one of `role` with optional accessible `name`,
`label`, `text`, `testid`, or `css`. Any can be nested under a `scope`
locator. Accessible roles and labels are usually easiest to maintain.

### Check a mutation response

Use `response` on an `http.request` step to verify the JSON returned by the
original request. Pinball checks the status first, then compares the value at
the JSON Pointer `field` with `equals`. Omit `field` to compare the entire JSON
body. Omit `response` to check only the status. A mismatch fails the step
without polling or sending the mutation again.

```toml
steps = [
  { op = "http.request", method = "POST", path = "/orders", body = { item = "tea" }, status = 201, response = { field = "/item", equals = "tea" } },
]
```

### Run an application helper

Prefer declarative primitives when they express the action. Use a helper for
application-specific behavior that would otherwise require a framework
extension. Register an executable file under `pinball/helpers/` in a managed
guest project:

```toml
[helpers]
create-pickup = "create-pickup.py"
```

Use the registered name in an action definition:

```toml
[[operation]]
id = "create-pickup"
kind = "action"
phrase = "I create a pickup"
steps = [{ op = "helper.run", name = "create-pickup", timeout = 15000 }]
```

Use `do I create a pickup` in a test or branch. The literal timeout is in
milliseconds and defaults to 15,000, with a range of 1–120,000. Each invocation
runs once. A zero exit status succeeds. A nonzero status or timeout fails the
action. Choose an interpreter with the file's shebang and install it during
guest provisioning if needed. A helper can call the app on its guest-local
port. The helper starts in a private, writable directory that it can use across
actions. Keep business behavior visible in scenarios and verify outcomes with
independent declarative expectations. Never use helpers to bypass application
behavior, manufacture passing evidence, weaken assertions, or conceal coverage.

See the [pickup example](../examples/helpers/) and
[managed guest setup](branches.md#managed-guest-helpers).

## Start the system under test

Configure `[environment.qemu]` in `pinball.toml` pointing to a prepared
managed guest image (`managed_image = ".pinball/guest"`) or custom
`kernel`/`initrd`/`disk`. Pinball runs every scenario in an isolated QEMU
snapshot environment on macOS Apple Silicon (HVF) or Linux x86_64 (KVM).
Each device builds and reuses its own branch snapshots, including branches
that inherit the project matrix. This exercises setup on every device and
requires cache space for each device's snapshots.
For browserless services, build the guest with `pinball guest build --browser none`
and omit browser/device matrices. For SQLite and filesystem observations, start
`/pinball/guest-adapter.py` inside the guest and set
`environment.qemu.guest_adapter_port = 9230`.

Observations use read capabilities. SQLite also enforces a read-only
connection and authorizer. HTTP observation endpoints must honor GET/HEAD
semantics on the server. Guest images are trusted application code.

## Keep the vocabulary small

Compilation checks all tests and branches, even when you select one file,
test, device or shard. Calls count transitively, including state checks and
values captured with `remember`. A broken phrase in another file can therefore
block a focused run. Use `pinball vocabulary` to look up definitions while
fixing these errors.

| Error | What to change |
| --- | --- |
| `UNUSED_OPERATION` | Use the public operation in a test, branch or reachable composition, or remove it. |
| `UNREACHABLE_OPERATION` | Remove a private helper that no test or branch reaches, even through other helpers. |
| `UNUSED_PARAMETER` | Use the parameter in the implementation or remove it from the declaration and phrase. |
| `DUPLICATE_IMPLEMENTATION` | Reuse the existing operation or give distinct claims distinct evidence. Pinball compares parsed definitions excluding only ID and phrase. Parameter names and types, literals and step order matter. |
| `REDUNDANT_WRAPPER` | Remove a single same-kind call forwarding every parameter unchanged, even under new names. A call that binds a constant, performs another step or changes kind can stay. |

## Diagnose a failure

Use `pinball vocabulary <query>` and `pinball vocabulary --used-by <id>`
to find reuse and review the impact of a definition change. Use
`pinball check` to find compiler errors and `pinball explain <file>` to
inspect resolved operation IDs and evidence sources. Filter scenarios with
`--test/-t FILTER`, narrow devices with `--device NAME`, partition work by
branch subtree with `--shard INDEX/TOTAL`, or validate affected
tests with `pinball run tests/ --affected <id>`. Use `--record` (or
`--record-all`) to capture per-test mock cassettes and `--live` to verify
against configured upstreams without modifying cassettes.

At runtime the reporter includes the behavioral and TOML locations and the
observed values. `--json` emits JSON lines for test events. Playwright
arguments can follow `--` on `pinball run`, for example `-- --workers=2`.
Exit codes are 0 success, 1 behavioral failure, 2 compiler or usage error,
and 3 infrastructure failure.

Use synthetic data in source files. Source phrases and literal data are
stored in generated IR and TypeScript. Pass `--redact-file PATH` with one literal value per line
to scrub those values from reported messages. Raw Playwright screenshots
and traces are opt-in via `--unsafe-artifacts`. Enable this only with synthetic data because
the artifacts can retain full browser and network contents.


## Share prerequisites across tests

Use [branch definitions and QEMU snapshot environments](branches.md) to prepare
an independent starting environment for each test. A failed branch
assertion stops its descendants. Pinball persists successful prerequisites
across invocations.
