# Branches and isolated environments

A branch prepares an application environment. It can include setup, actions,
states, and expectations. Use `from` immediately after a branch or test
header to name its parent. Place widely reused definitions in `branches/`
beneath the Pinball root. A branch must have a unique, quoted name.

```text
branch "Memory created"
from "Onboarding pending"
do I save "Original memory"
expect The saved memory is "Original memory"
```

A test always executes in a disposable environment. Its changes never
become prerequisites. A branch without a matrix inherits the requested
configuration. Every browser scenario must resolve to at least one `device`
(commonly set once via `[matrix]` in `pinball.toml` or on a root browser
branch). Explicit branch and test matrices override `pinball.toml` defaults
and can narrow their ancestors' browser, appearance, and device choices. Under
the QEMU provider, each device configuration receives its own isolated snapshot
key (and device metrics are re-applied via CDP on every reconnect without
reloading the page), so factor multiple devices into `max_cache_gib`.

```sh
target/debug/pinball branch graph --root examples/branching
target/debug/pinball run --root examples/branching -- --workers=2
```

Every scenario executes in a persistent, isolated QEMU snapshot environment
(macOS Apple Silicon with HVF or Linux x86_64 with KVM). `fixture` and
`provider = "replay"` are no longer supported.

## Managed Linux guest

On Apple Silicon (HVF) and Linux x86_64 (KVM), Pinball can prepare a Debian
test disk matching the host architecture (`arm64` or `x86_64`) from an
application bundle. The bundle is a tar archive with two shell scripts at
its root:

- `provision` installs the application's Linux packages, Chromium, and app
  dependencies. Pinball runs it in `/app` during a network-enabled build.
- `start` starts the app and keeps it running in the foreground. It can
  migrate and seed local data before listening on the configured port.
  Pinball runs it in `/app` each time it boots the prepared disk from scratch.

Prepare the disk using the installed `pinball-runtime`:

```sh
pinball guest build --payload /path/to/app.tar --root /path/to/project
```

`--output` defaults to `environment.qemu.managed_image` from `pinball.toml`.
Set `--browser` if the recipe installs Chromium outside `/usr/bin/chromium`,
or pass `--browser none` for a browserless guest (Pinball skips launching
Chromium and the CDP relay). Pinball installs `guest-adapter.py` at
`/pinball/guest-adapter.py` in every managed guest for SQLite and filesystem
operations. Shared Alpine boot files and the pinned Debian root filesystem are cached in
`~/Library/Caches/pinball/managed-linux` on macOS or
`$XDG_CACHE_HOME/pinball/managed-linux` (`~/.cache/pinball/managed-linux`) on
Linux; pass `--cache` to override that directory. On Linux, install
`qemu-system-x86`, `qemu-utils`, `cpio`, and `libarchive-tools`, and ensure
`/dev/kvm` is readable and writable by the current user. Pinball owns the
kernel, boot files, networking, browser profile, and CDP relay. It records the
installed browser version and architecture in the prepared manifest and reuses
the disk when its build inputs match. Test boots run offline.

```toml
[environment]
provider = "qemu"

[environment.qemu]
managed_image = ".pinball/guest"
app_port = 8080
ready_path = "/health"
fingerprint_inputs = ["provision", "start", "src", "package.json", "pnpm-lock.yaml"]
```

The phase scripts are trusted application code. Use synthetic test inputs
and keep production credentials out of the bundle. The existing custom
image configuration below supports projects that need to supply their own
boot files. Run `python3 validation/physical/managed.py` to exercise the
managed builder with the branching example.

### Managed guest helpers

`pinball guest build` packages the executable files registered under
`[helpers]` separately from the application tar. Use a single filename per
registration and make each file executable. Rebuild after changing registrations
or helper code. The runtime checks the prepared guest against the project
before execution, and the prepared disk and helper hashes participate in cache
identity. Include supporting application files in the bundle and normal
fingerprint inputs.

On helper-enabled images, the application start script and Chromium run
as UID/GID 65534 and helpers run as UID/GID 65533. The application starts
in `/app` with a writable home at `/var/lib/pinball/app`. If it needs writable
working directories under `/app`, create and assign those directories in
`provision`, which runs as root. Keep executable application files readable
and avoid transferring ownership of the whole bundle. For example:

```sh
mkdir -p data
chown 65534:65534 data
chmod 0700 data
```

If the process needs its current directory to be writable, change into the
owned directory in `start` before launching the application. For instance,
`cd /app/data` followed by `exec python3 /app/app.py` leaves the application
code in place and starts it with a writable current directory.

Use an application port of 1024 or higher. Pinball manages Chromium's profile
permissions. The helper runner reserves guest TCP port 931 and uses Linux
cgroup v2 to terminate and drain descendants.

Include `pinball.toml` and the registered files under `helpers/` in any
external CI key that caches managed images. Include the normal bundle,
provisioning, and platform inputs too. Restore the whole managed image
directory with its permissions, including the private credential sidecar,
and restrict cache access to trusted jobs. Run `pinball guest build` after
restoring the cache so it can verify the build inputs and rebuild as needed.

Helpers share a private home at `/var/lib/pinball/helpers` inside one guest.
For synthetic session state, write an owner-only file relative to that home,
use stable names across helpers, and remove expired state when it is no longer
needed. Helpers start with a restrictive umask. A branch snapshot can include
the file, so each descendant starts with the captured value and writes to its
own copy. Use synthetic credentials with lifetimes appropriate for the test,
and rebuild or invalidate snapshots when they expire. Treat snapshots, guest
images, and shared caches as sensitive because they can include complete
sessions and private files.

## Persistent QEMU environments

Install QEMU 11.2 with Homebrew on an Apple Silicon Mac. Use Python 3.9 or
later and the same Node and pnpm versions as the Pinball quickstart. Validate
the host with `pinball doctor`. The opt-in test below builds a synthetic
Alpine ARM64 image and runs the branching example through the actual CLI.

```sh
brew install qemu
cargo build --locked
pnpm install --frozen-lockfile
python3 validation/physical/framework.py
```

The probe downloads the pinned Alpine 3.23.8 boot inputs and checks their
published SHA-256 files. The image preparation VM installs Chromium, Python,
Node, and supporting packages from Alpine, then shuts down. The Chromium
build is checked at attachment. Pass `--chromium-version VERSION` to the physical validation script to
match the packaged browser if Alpine has since updated it. The experiment
keeps its prepared base image in the ignored `.pinball/feasibility/`
directory. Test VMs boot with outbound networking disabled (`restrict=on`). When
`[mocks]` is configured in `pinball.toml`, Pinball bridges
`http://10.0.2.100:<guest_port>` (`PINBALL_MOCK_URL`) to a per-worker host mock
server via QEMU `guestfwd` so external APIs stay offline in replay mode without
putting real credentials inside the guest or its snapshots. See
[mock servers and cassette recording](mocks.md).
The smaller `validation/physical/probe.py` exercises VM RAM and disk cloning.
The `validation/physical/browser-probe.py` probe also verifies browser
memory, cookies, storage, and database persistence.

For a host application, first build an immutable QCOW2 base image and its
Linux kernel and initramfs. Your guest startup scripts provision local
services and seed only the root environment. Put branch-specific setup in
Pinball. Configure a single Chromium context and tab with a dedicated
profile. Run the app on the same guest port used in the configuration and
expose CDP through the guest's private NIC. The probe scripts show a working
virtual NIC configuration and CDP relay. Root and snapshot disk images must
be standalone QCOW2 files. Keep all writable state on the guest's single
writable disk or in guest RAM.

```toml
[environment]
provider = "qemu"

[environment.qemu]
kernel = "environment/vmlinuz"
initrd = "environment/initramfs"
disk = "environment/root.qcow2"
kernel_args = "console=ttyAMA0 rdinit=/init"
browser_version = "149.0.7827.53"
app_port = 8080
cdp_port = 9223
ready_path = "/health"
fingerprint_inputs = ["src", "migrations", "package.json", "pnpm-lock.yaml", "environment/build.sh"]
memory_mib = 2048
cpus = 2
max_concurrent = 2
timeout_seconds = 120
max_cache_gib = 8
minimum_free_gib = 6
```

List all build and configuration inputs, including generated dependencies
when relevant. Rebuild the guest whenever those inputs change. Pinball
hashes the image and inputs independently. It cannot infer which inputs
were used to produce an image. Never put production credentials or external
mutable dependencies in the guest. QEMU executes local trusted images,
and its CDP port is reachable by processes on the same host while the
guest runs. Use a trusted single-user test host. An optional
`quiesce_path` receives a POST before capture. Use it to finish background
work and flush application state. On cold boots, browserless restores, and
cached browser restores without `restore_path`, Pinball checks `ready_path`
concurrently with guest adapter `/health` and the browser reconnection chain
(`cdp.version_check` → `cdp.connect` → `cdp.emulate_device`) once the VM boots
or restores, so a restored Chromium page cannot pass against a dead backend. An
optional `restore_path` is checked with the restored browser session after
`cdp.connect` (so restored browser cookies are sent) concurrently with
`cdp.emulate_device` to reject expired or otherwise unsuitable application
state, and replaces `ready_path` on cached browser restores. Each component
polls independently until the deadline; fatal browser mismatches abort sibling
checks immediately and close all sockets before returning.

The runtime reconnects to the existing tab through CDP without navigating
or creating a browser context (or skips CDP for browserless scenarios). HTTP
operations use the guest's forwarded application port. QEMU physical browser
snapshots currently support Chromium. For filesystem and SQLite operations,
every managed guest includes `/pinball/guest-adapter.py`; start it in your
`start` script with a dedicated writable directory and set
`environment.qemu.guest_adapter_port = 9230`.

```sh
python3 guest-adapter.py --workspace /data --port 9230
```

The guest adapter resolves paths beneath the workspace and uses read-only
connections for SQLite observations. Treat it as part of the trusted guest.
Set the SQLite path relative to the configured workspace and keep that
workspace inside the captured disk.


## Inspect and manage snapshots

```sh
pinball branch list
pinball branch build "Memory created"
pinball cache list
pinball cache stats
pinball cache inspect "Memory created"
pinball cache invalidate "Memory created"
pinball cache prune
pinball cache clear
pinball run --no-cache
```

Cache commands accept `--root` and emit JSON. Inspect lists recorded branch,
environment, matrix, and parent fingerprints. Compare entries to identify
which component changed. A source-only leaf edit changes none of those
components. Expired, corrupt, and incompatible artifacts are rebuilt from
a usable ancestor. A failed branch assertion records a failure for the
current invocation and blocks its descendants. Other branches can continue.

Cache list and inspect entries include counted snapshot bytes
(accounted_bytes) across the thin QCOW2 overlay (`disk.qcow2`) and the
immutable VM memory migration file (`vmstate.bin`), plus `vm_state_bytes`.
Each child snapshot is rebased back onto the immutable base disk before
publication, so deleting a parent never invalidates its descendants. Because
disposable clones use QCOW2 backing-file overlays rather than copying the base
disk or memory file, cloning stays fast even on filesystems without reflinks
(such as ext4). Use cache stats for total accounted usage, quota, remaining
quota, and actual free space on the cache filesystem. A null VM state size
means it could not be obtained.

Before building a missing branch, Pinball can estimate its size from a
previous snapshot of that branch or a compatible parent. An estimate is
advisory. Publication checks the actual candidate size under the quota lock,
and rejection reports the candidate size, occupied quota, limit, and
shortfall.

By default snapshots live in a project namespace under
`~/Library/Caches/pinball` on macOS or `$XDG_CACHE_HOME/pinball`
(`~/.cache/pinball`) on Linux. Set `environment.qemu.cache` to move that
namespace to a different volume. Snapshot directories require
owner-only permissions. They can contain the complete application and
browser session. Keep them outside version control. The quota conservatively
counts the allocated bytes reported for each image, including shared
APFS extents where the filesystem reports them for each file. Prune
removes cold entries until usage is at or below half the configured quota.
Active locks protect artifacts during cloning and branch construction.
Prune also checks old staging and guest directories. It only removes
directories it can lock and whose files have no open handles. A still-running
orphan VM keeps its files until it exits.

`pinball run` and `pinball branch build` automatically prune stale compiled
run caches in `.pinball/` beyond the latest 5 (older than one hour).
`pinball cache prune` and `pinball cache clear` also prune compiled run
directories (and work on projects without `[environment.qemu]`) without
touching guest images or artifacts.

`--no-cache` uses temporary snapshots shared within the invocation.
Those images are removed when the invocation finishes. Every test
attempt receives its own clone even when prerequisites are reused.

The physical suite's `--extended` option also runs with persistent caching
disabled, starts two independent Pinball invocations against a cold branch
chain, and checks dependency failure handling. Use the default run for
persistence, leaf edits, manual invalidation, and corruption recovery.

Changing the cache quota, free-space reserve, concurrency limit, or timeouts
preserves snapshot identity. Moving the cache changes where Pinball searches
for the same keys. Older Pinball versions used a different key format, so
the first run after upgrading builds new snapshots. Use the cache commands
to reclaim space from previous keys.

Startup errors identify the failed stage, including QEMU boot, Chromium
connection, and application readiness. For a bounded guest serial tail on
startup failure, pass both flags when you run tests or build a branch.

```sh
pinball run --qemu-diagnostics --unsafe-artifacts
```
 Use `--redact-file PATH` to redact declared values, since
guest output can contain other sensitive data. Opt-in `PINBALL_TRACE_DIR`
JSONL traces respect `--redact-file` / `PINBALL_REDACT_FILE` across the Rust
CLI, TypeScript runtime, and Python QEMU worker (redacting secrets, stripping
URL credentials/queries/fragments, and writing `0600` files). Set
`PINBALL_STRICT_INTEGRITY=1` to bypass cached fingerprint digests,
`.verified/{key}.json` markers, and `overlay-template.qcow2` and recompute
full SHA-256 digests on every invocation. Browser navigation errors
include a bounded Playwright message with URL credentials, queries, and
fragments stripped.
