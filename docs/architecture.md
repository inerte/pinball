# Architecture and POC trade-offs

The Rust CLI package separates parsing, semantic resolution, and TypeScript
generation into modules. The code generator consumes versioned Pinball IR
and emits one Playwright spec per source scenario. The compiler resolves and
expands semantic calls before generation. Generated specs call runtime
primitives and Playwright groups directly. The runtime never reads English
phrases to choose an operation.

Compile output includes `pinball-ir.json`, `source-map.json`, generated
specs, and Playwright configuration. Source mappings point from generated
operations back to the behavioral phrase and the TOML definition. The
execution cache includes file contents, paths, compiler sources, dependency
versions, the host configuration, and any affected-test filter.

Playwright owns concurrency, retry attempts, workers, and browser fixtures.
A whole-test retry provisions a fresh fixture. The generated code requests
the page fixture only for scenarios with browser operations.

The POC keeps a single Rust package. Its ambiguity check deliberately
rejects intersecting token shapes even when parameter constraints could
disambiguate them. Vocabulary suggestions use shared literal tokens and
reverse dependency queries use semantic IDs. There is no automatic rewrite
of ambiguous or unknown phrases.

The application fixture module is trusted. Browser observation primitives
only inspect the page and SQLite reads also use a read-only authorized
connection. An HTTP read depends on the application implementing read-only
GET and HEAD endpoints. Raw Playwright browser artifacts remain off by
default. Treat opt-in artifacts as sensitive files. Keep literal secrets
out of behavioral and semantic source.

The runtime is distributed as a local tarball for this POC. It contains
JavaScript for execution and TypeScript source for inspection.

## Independent adoption exercise

An independent agent installed the packaged runtime in a fresh Git repository
and authored a library pickup reservation scenario from the skill and guide.
The scenario composed a reusable state that checked the reservation owner in
both the API and the persisted file. When the application intentionally
overwrote the owner before rejecting a competing reservation, both
observations failed with the expected and actual owners and both source
locations. The affected test passed after the application fix. The exercise
required no framework changes.
