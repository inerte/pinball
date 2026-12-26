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

## Persistent environments

Branch declarations compile into a provider-independent dependency graph and
IR v2. Replay executes the required chain inside an isolated fixture. On
Apple Silicon (HVF) and Linux x86_64 (KVM), QEMU restores the deepest usable
ancestor using an external snapshot: a thin QCOW2 overlay backed by the
snapshot's `disk.qcow2` plus an immutable `vmstate.bin` migration stream
loaded via QMP `migrate-incoming`, then connects Playwright to the Chromium
page already in the guest. Child snapshots rebase their overlay onto the base
disk before publication so every snapshot remains independent of its parent.

QEMU 11.2 with HVF passed a Linux ARM64 experiment covering concurrent
restores, conflicting RAM and disk writes, a child snapshot, and Chromium
heap continuity after terminating the original VM. Linux x86_64 uses the same
managed guest, external snapshot, and CDP reconnection flow under KVM (`q35`,
`virtio-*-pci`, `console=ttyS0`). Native Apple Virtualization and Tart impose
a saved machine identifier that Apple documents as unsafe to reuse across
running VMs. Firecracker needs Linux KVM, and Docker's CRIU integration
checkpoints Linux containers with additional constraints around processes and
network state. QCOW2 backing-file overlays provide instant writable disk
copies without requiring filesystem reflinks, and QEMU `migrate` captures
memory and device state into a separate immutable file.
QEMU is a separately installed GPL-licensed executable.

See [QEMU snapshots](https://www.qemu.org/docs/master/system/images.html),
[QEMU management protocol](https://www.qemu.org/docs/master/interop/qemu-qmp-ref.html),
[Apple machine identifiers](https://developer.apple.com/documentation/virtualization/vzgenericplatformconfiguration/machineidentifier),
[Tart Linux restore](https://github.com/openai/tart/pull/1297),
[Firecracker host requirements](https://github.com/firecracker-microvm/firecracker/blob/main/docs/getting-started.md),
and [Docker checkpointing](https://docs.docker.com/reference/cli/docker/checkpoint).

QEMU workers use project-local locks for cache construction and guest slots.
The key hashes the parent key, canonical branch and semantic dependencies,
application inputs, guest image bytes, and provider compatibility. A separate
SHA-256 digest verifies the physical snapshot before loading. The worker
flushes staging artifacts and publishes them by atomic rename.

The automated regression uses a synthetic relationship app with incompatible
onboarding states and independent memory and seeded-chat scenarios. The
Emilia worktree uses a shared local D1 fixture and reserves development
server startup for a human. Its code and data are excluded from the example.

For an independent packaging exercise, an agent installed Pinball into
a separate pottery kiln application. Two scenarios replayed the same
two-level ancestry in parallel and wrote different values to independently
provisioned records. Both matched their own HTTP and filesystem evidence.
