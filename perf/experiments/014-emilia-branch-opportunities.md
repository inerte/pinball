# Experiment 014: Emilia Branch Structure Opportunities (Read-Only Audit)

- **Status:** Complete (read-only audit — **no Emilia files modified**)
- **Target audited:** Emilia worktree `0fa43fad` (`56` scenarios, `95` device executions: `56` Desktop Chrome + `39` iPhone 15, `9` logical branches / `18` device-isolated snapshots)
- **Data sources:** PR #12 baseline trace (`perf/artifacts/2026-12-29-macos-m4-24gb-emilia/trace-warm.json`, `w=3` pre-Batch-1), `perf/runs/2026-12-29-macos-m4-24gb-emilia/batch2_after.json`, and direct read-only inspection of `branches/*.pinball` and `tests/*.pinball`.
- **Policy:** All candidates below are explicit, human-reviewable declarative Pinball branches. None depend on test execution order, hidden snapshots, or Emilia production changes.

## Current Branch Tree (9 Branches / 18 Snapshots)

| Branch | Parent | File | Steps | Direct Tests | Device Runs | Avg Dur (`w=8`) |
|---|---|---|---:|---:|---:|---:|
| `Signed out` | *(root)* | `branches/session.pinball` | 2 | 7 | 11 | 2,851 ms |
| `Signed in with onboarding skipped` | `Signed out` | `branches/session.pinball` | 5 | 25 | 40 | 2,632 ms |
| `Memory created` | `Signed out` | `branches/memory.pinball` | 8 | 9 | 17 | 2,611 ms |
| `Family memories ready` | `Signed out` | `branches/relationship.pinball` | 5 | 0 | 0 | — |
| `Connections extracted` | `Family memories ready` | `branches/relationship.pinball` | 5 | 2 | 4 | 4,727 ms |
| `Events extracted` | `Connections extracted` | `branches/relationship.pinball` | 6 | 3 | 5 | 2,473 ms |
| `Insights generated` | `Family memories ready` | `branches/relationship.pinball` | 6 | 3 | 5 | 2,889 ms |
| `Improvement suggestions generated` | `Family memories ready` | `branches/relationship.pinball` | 6 | 2 | 4 | 4,014 ms |
| `Photo shared in chat` | `Signed in with onboarding skipped` | `branches/photos.pinball` | 3 | 5 | 9 | 2,744 ms |

## Snapshot Cost Model (Measured PR #12 Baseline)

- **Cold cost per new logical branch (2 devices):** `2 × ~1.53s` `snapshot.save` (`trace-cold-summary.json` median `1,532.5ms`) + ~`2 × 2.0 GiB` conservative APFS quota (`disk.qcow2` ~18–55 MiB + `vmstate.bin` ~475 KiB + shared `ram.bin` 2.0 GiB; real APFS delta ~`200–400 MB` per snapshot).
- **Warm cost per extra branch:** `~0ms` (leaf scenarios restore directly to the deepest parent snapshot instead of an ancestor; warm `qemu.lookup` median is `0.81ms`).
- **Limitation:** Step durations below are measured from `trace-warm.json` (`w=3`, pre-Batch-1). Under `w=8` contention, navigation/verification steps scale slightly higher (`~1.5–2.2×`), so warm savings on `w=8` are estimates rather than direct measurements.

## Candidate Explicit Branches (Ranked by Evidence)

### 1. **New finding (missed by `audit_emilia.py`):** `"Signed in on Onboarding"`
- **Parent:** `Signed out`
- **Steps (2):**
  ```text
  do I sign in with the development account
  state I am on Onboarding
  ```
- **Reused by (5 children — cross-branch + direct tests):**
  - **2 direct tests (4 warm runs):**
    - `Add a memory during onboarding` (`tests/memory.pinball`, top-10 slowest: `5.2–5.5s` @ `w=8`)
    - `Pending onboarding guards private routes and saves full multi-step details` (`tests/onboarding.pinball`, top-5 slowest: `5.1–6.2s` @ `w=8`)
  - **3 child branches (6 cold builds):**
    - `Memory created` (`branches/memory.pinball`)
    - `Family memories ready` (`branches/relationship.pinball`)
    - `Signed in with onboarding skipped` (`branches/session.pinball`)
- **Purity check:** Zero mocks, zero `remember` bindings in prefix. Clean, human-reviewable lifecycle state.
- **Measured step cost (`trace-warm.json`, `w=3`):** `I sign in with the development account` (`301.8ms` med) + `I am on Onboarding` (`99.6ms` med) = **`401.4ms` med / `554.2ms` mean**.
- **Estimated trade-off:**
  - **Warm savings:** `4 × ~0.40–0.55s` = `~1.6–2.2s` cumulative (`~0.2–0.3s` wall at `w=8`), **and** trims the two slowest non-chat scenarios by ~`0.4–0.9s` each.
  - **Cold cost vs savings:** `6 × ~0.40–0.55s` (`~2.4–3.3s` saved across child branch builds) + `4 × ~0.40–0.55s` (`~1.6–2.2s` saved on direct tests) ≈ `~4.0–5.5s` saved vs `2 × ~1.53s` (`~3.1s`) extra snapshot saves → **roughly net-positive even on cold runs**, at the cost of `~4.0 GiB` conservative APFS quota (2 snapshots).
- **Verdict:** **Best candidate in Emilia** — the only one that helps both cold branch construction and top-10 slowest warm scenarios.

### 2. `"Memory created on Chat"`
- **Parent:** `Memory created`
- **Steps (2):** `do I open the chat` (`78.5ms` med) → `state I am on Chat` (`120.1ms` med) = **`198.6ms` med**.
- **Reused by:** 3 direct tests (6 warm runs): `Replies to a chat question using a saved memory`, `Updates a saved memory through chat`, `Removes a saved memory through chat`.
- **Estimated trade-off:** `6 × ~0.20s` = `~1.2s` cumulative warm (`~0.15s` wall @ `w=8`) vs `~3.1s` cold saves and `~4.0 GiB` conservative quota.
- **Verdict:** **Marginal / optional** — helpful only if more chat-with-memory scenarios are added.

### 3. `"Signed in on Profile"`
- **Parent:** `Signed in with onboarding skipped`
- **Steps (2):** `do I open Profile` (`87.4ms` med) → `state I am on Profile` (`112.7ms` med) = **`200.1ms` med**.
- **Reused by:** 2 direct tests (4 warm runs) in `tests/profile.pinball`.
- **Estimated trade-off:** `4 × ~0.20s` = `~0.8s` cumulative warm (`~0.1s` wall @ `w=8`) vs `~3.1s` cold saves.
- **Verdict:** **Not worth it** today (only 2 scenarios).

### 4. `"Photo shared on Photos"` *(partial only)*
- **Parent:** `Photo shared in chat`
- **Steps (2):** `do I open Photos` (`79.7ms` med) → `state I am on Photos` (`108.5ms` med) = **`188.2ms` med**.
- **Note:** `remember the shared photo src as "photoSrc"` appears in both tests but **cannot** move into a branch snapshot because `ScenarioValues` are per-test in-memory bindings.
- **Estimated trade-off:** `4 × ~0.19s` = `~0.75s` cumulative warm vs `~3.1s` cold saves.
- **Verdict:** **Not worth it** today.

### 5. `"Family memories ready on Admin User 1"` *(cross-branch only — NOT recommended)*
- **Parent:** `Family memories ready`
- **Steps (2):** `do I open Admin User 1` (`101.0ms` med) → `state I am on Admin User 1` (`95.6ms` med) = **`196.6ms` med**.
- **Reused by:** 3 child branches (`Connections extracted`, `Insights generated`, `Improvement suggestions generated`), **0 direct tests**.
- **Estimated trade-off:** `0ms` warm savings; `6 × ~0.20s` (`~1.2s`) cold savings vs `~3.1s` cold save (**net negative**).
- **Verdict:** **Reject.**

### 6. Other 2-test prefixes (all **not worth it**)
- `Signed in with onboarding skipped` → `do I open Admin User 1` + `state I am on Admin User 1` (2 Desktop-only tests = 2 runs, `~0.4s` cumulative).
- `Improvement suggestions generated` → `state I am on Complete the picture` + `expect I see at least one improvement suggestion` (redundant: parent branch already asserts this!).
- Single-step prefixes (`state I am on Chat`, `state I am on Memories`, `state I am on Insights`): `<130ms` per run, `<0.6s` cumulative.

## Summary & Recommendation

Emilia's existing 9-branch DAG is already well-factored. **Branch refactoring is NOT a major lever for cutting Emilia's warm runtime** (unlike critical-path scheduling, `chatPoller` latency, or assertion/CDP overhead). The single worthwhile explicit branch to propose to Emilia maintainers is **`"Signed in on Onboarding"`** (~`1.6–2.2s` cumulative warm, net-positive even on cold runs, trims two top-10 slowest tests, and requires zero hidden branches or production changes).
