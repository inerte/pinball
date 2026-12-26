# Mock servers and per-test cassette recording

Pinball includes a built-in, zero-dependency host-side mock server bridged into
each QEMU guest at `http://10.0.2.100:9300` (exported as `PINBALL_MOCK_URL` by
Pinball's managed Linux init) while keeping guest outbound networking disabled
(`restrict=on`).

Running the mock server on the host gives three guarantees:

1. **Secrets never enter the VM or snapshots.** Host-only `upstream_headers`
   (such as `${OPENAI_API_KEY}`) are expanded lazily on the host only during
   `--record` or `--live`. They are never passed into guest memory, QCOW2
   overlays, or saved cassettes.
2. **Parallel clone isolation.** Every QEMU worker owns its own mock server
   instance and separate control/data loopback ports. Concurrent tests cloning
   the same parent branch can stub different responses without interfering.
3. **Zero guest rebuilds.** Cassettes live in your repository and are read or
   written directly on the host.

## Configure `[mocks]` in `pinball.toml`

```toml
[mocks]
dir = "mocks/cassettes" # optional, default "mocks/cassettes"
guest_port = 9300       # optional, default 9300

[mocks.services.openai]
upstream = "https://gateway.ai.cloudflare.com/v1/<account>/<gateway>/openai"
upstream_headers = { "authorization" = "Bearer ${OPENAI_API_KEY}", "cf-aig-authorization" = "Bearer ${CLOUDFLARE_EMILIA_AI_GATEWAY_TOKEN}" }
redact_headers = ["x-custom-secret"] # optional extras
```

Configure your guest application to read `PINBALL_MOCK_URL` (for example,
`http://10.0.2.100:9300/openai` for the `openai` service) instead of calling
the external endpoint directly.

- Service names use lowercase ASCII letters, digits, `-`, or `_`.
- `${ENV_VAR}` expansion only runs when forwarding upstream (`--record` or
  `--live`). Offline replay never requires API keys to be set.
- `upstream`, `upstream_headers`, and leaf-test cassettes are excluded from
  branch snapshot keys, so adding or re-recording a leaf test never invalidates
  cached parent branch snapshots. A branch's own cassette file hash is included
  in that branch's snapshot key.

## Select tests and record / replay / live modes

Use `--test` (or `-t`) and `--device` to target individual scenarios and matrix
environments:

```sh
# Record one test on one device (reuses cached parent branch snapshots)
pinball run tests/chat-ai.pinball --test "User can send a message and receive a reply" --device "Desktop Chrome" --record

# Replay offline across all configured devices (default mode, $0 in CI)
pinball run tests/chat-ai.pinball

# Verify a test against the live upstream without modifying its cassette
pinball run tests/chat-ai.pinball --test "User can send a message and receive a reply" --device "Desktop Chrome" --live
```

Recording guardrails:

- `--record` and `--live` cannot be combined and require at least one service
  under `[mocks.services]`.
- `--record` refuses to run on an unfiltered directory unless `--record-all`
  is explicitly passed (target a `.pinball` file or `--test FILTER`).
- `--record` requires each selected test to resolve to a single matrix
  environment (pass `--device "<Device Name>"` when multiple devices apply) to
  avoid concurrent writes to the same cassette.

## Cassette format and hygiene

Cassettes are device-independent JSON files stored per scenario beneath
`[mocks].dir`, derived from the scenario file and name:

- `tests/chat-ai.pinball` (`"User can send a message and receive a reply"`) →
  `mocks/cassettes/tests/chat-ai/user-can-send-a-message-receive-a-reply.json`
- `branches/account.pinball` (`"Onboarding completed"`) →
  `mocks/cassettes/branches/account/onboarding-completed.json`

When two scenarios in the same file produce the same slug, Pinball appends a
deterministic 8-character hash suffix to both.

During `--record`:

- Sensitive headers (`authorization`, `proxy-authorization`,
  `cf-aig-authorization`, `x-api-key`, `api-key`, `cookie`, `set-cookie`, plus
  `redact_headers`) are replaced with `[REDACTED]`.
- Any expanded `${ENV_VAR}` secret value (length ≥ 4) is also scrubbed from
  recorded headers and text/JSON bodies.
- Cassettes are written atomically only when at least one interaction was
  recorded and no upstream transport errors occurred.

During replay, interactions are matched sequentially per `(service, method, path)`.
A missing interaction returns HTTP `599` and appends a `PINBALL_MOCK_MISS`
diagnostic instructing you to re-run with `--record`.

## Declarative `mock.*` semantic primitives

Use `mock.*` primitives in `semantics/*.toml` to inject synthetic errors,
simulate slow upstreams, or inspect recorded calls:

| Primitive | Kinds | Arguments |
| --- | --- | --- |
| `mock.stub` | `setup`, `action` | Required: `service`, `path`. Optional: `method`, `status` (default `200`), `headers`, `body` (JSON) or `body_text` (string, mutually exclusive), `once` (default `true`), `delay_ms`. |
| `mock.reset` | `setup`, `action` | Optional: `service`. Clears programmatic stubs. |
| `mock.count` | `observation` | Required: `service`. Optional: `method`, `path`. Returns the matching request count in the current scope. |
| `mock.request` | `observation` | Required: `service`. Optional: `method`, `path`, `index` (default `-1` for latest), `part` (`"body"` \| `"status"` \| `"headers"` \| `"path"`, default `"body"`), `field` (JSON Pointer for body or case-insensitive header name). |

Programmatic stubs always take precedence over cassette entries and upstream
forwarding, and are cleared automatically at the start of every branch and test
scope.

```toml
[[operation]]
id = "ai-rate-limited"
kind = "setup"
phrase = "The AI provider will return a rate limit error"
steps = [{ op = "mock.stub", service = "openai", path = "/v1/responses", status = 429, body = { error = "rate_limited" }, once = true }]

[[operation]]
id = "ai-called-once"
kind = "observation"
phrase = "The AI provider was called once"
read = { op = "mock.count", service = "openai", method = "POST", path = "/v1/responses" }
compare = { equals = 1 }
```
