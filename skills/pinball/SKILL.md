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
3. Express the user's observable outcome in `.pinball` files. Put
   selectors, requests, and queries in application-owned TOML. Compose
   existing actions and give repeated groups of checks a state.
4. Use setup to prepare prerequisites. Exercise the intended product
   interface in `do`. Verify the result with specific evidence. For an
   attempted mutation, verify both the user-facing result and the persisted
   outcome where appropriate.
5. Run `pinball check`, use `pinball explain` to confirm bindings and
   composition, and execute the targeted file with `pinball run`.
6. On failure, inspect the expected and actual evidence and both source
   locations. Check guest environment assumptions and reproduce the product
   behavior through the declared interface. Keep assertion strength and semantic
   coverage when fixing the underlying issue.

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
or narrow them on descendant tests where needed. Check `pinball doctor` and
`pinball cache inspect` before invalidating a branch. `pinball explain` shows
the branch and test operations.
