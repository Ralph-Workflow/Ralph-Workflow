# Contributing to Ralph Workflow (Python)

This directory contains the maintained Python package.

## First patch — the shortest path

If this is your first contribution, the shortest path is:

```bash
git clone https://github.com/Ralph-Workflow/Ralph-Workflow.git
cd Ralph-Workflow/ralph-workflow
make dev
make verify
ralph --generate-commit
```

`git clone` fetches the repository and `cd Ralph-Workflow/ralph-workflow`
enters the Python package. `make dev` creates or refreshes the
self-contained dev snapshot and its `rdev` launcher. Make your change
in the package, then `make verify` runs the `formula-check`, `verify-drift`,
and `docs` prerequisites and then the ordered verify-step registry
`ralph/verify_steps.py::_VERIFY_STEPS` — ruff, `ruff format --check`, mypy,
the combined tests, the aggregate smoke suite, the social-proof gate, and
every declared audit; the required real-git E2E runs inside `make test`
under the immutable 75-second budget. `ralph --generate-commit` produces the
commit message.

A few practical notes for a first patch:

- **Pick something small.** A typo, a clearer error message, a clearer
  example, a one-line bug fix — the verification loop is shorter.
- **Run `make verify` before you push.** A red `make verify` is the
  fastest way to get unstuck; the gate is the contract and the
  high-visibility failure banner cites `AGENTS.md` so you know exactly
  which contract was violated.
- **Dogfood `ralph --generate-commit`** rather than hand-rolling
  `git commit`. The generated message follows the repo's
  conventional-commit style and the canonical-submit / artifact
  contract.
- **Link the relevant docs page** in the commit message — the
  architecture orientation lives in
  [`docs/sphinx/developer-internals.md`](docs/sphinx/developer-internals.md),
  and the package-level architecture index is at
  [`docs/architecture/README.md`](docs/architecture/README.md). The
  contract-heavy sections below this one (dev/stable build,
  policy-driven pipeline, typing suppression policy, the guardrails
  and the agent hardening contract) are required reading once you
  start touching production code, but they are deliberately *not* the
  on-ramp.

When you're ready to ship the patch, commit directly to `main` and
push to `origin/main`; `ralph --generate-commit` produces the commit
message. The full verification contract, the guardrails, and the
contribution policy follow below.

## Contributor License Agreement

Contributions are covered by the repository-level
[`Contributor License Agreement`](../CLA.md).

## Development setup

```bash
git clone https://github.com/Ralph-Workflow/Ralph-Workflow.git
cd Ralph-Workflow/ralph-workflow
uv --version
make dev
```

`uv --version` must report uv 0.7.0 or newer.

### Dev build vs stable build

You can keep a self-contained **dev build** and a published **stable build** side by
side. They never collide because the dev build registers no global `ralph` command.

| | Command to run it | How to install / refresh | Tracks |
|---|---|---|---|
| **Manual build** | `rdev …` (anywhere) | `make install` | a self-contained snapshot (`-build`); rerun after edits |
| **Dev build** | `rdev …` (anywhere) or `uv run ralph …` (from the repo) | `make dev` | a self-contained snapshot (`-dev`); rerun after edits |
| **Stable build** | `ralph …` (anywhere) | `make stable` | a published release, isolated via `uv tool` |

- **Manual build** — `make install` copies this checkout into a new immutable
  generation below `~/.local/share/ralph-workflow-dev/generations/`, syncs it,
  and writes an
  `rdev` launcher to `~/.local/bin/rdev`. Its `--version` ends in `-build`.
  If all output is uncoloured (often white on black), run `rdev diagnose`:
  compare `Loaded package` and `Built from`, then rerun `make install` when the
  snapshot predates the checkout. A `PYTHONPATH` or `VIRTUAL_ENV` pointing at
  that snapshot makes it win over the editable install, even from inside the
  repository.
- **Dev build** — `make dev` (also spelled `make install-dev` or `make rdev`)
  creates a new self-contained immutable generation and publishes the `rdev`
  launcher to it, but its
  `--version` ends in `-dev`. From inside the repo you can still use
  `uv run ralph`. Neither source-checkout build writes a global `ralph`; the
  distinct `rdev` name keeps it from shadowing the stable one.
- **Checkout installer contract** — `make install` and `make dev` support
  Linux, macOS, and WSL. They require `uv` 0.7.0 or newer and fail before
  changing the shared install when it is missing, too old, or reports an
  unparseable version. Native Windows is not a checkout-installer target; use
  the packaged `pipx install ralph-workflow` or `pip install ralph-workflow`
  path instead.
- **Locked transaction** — one installer holds a non-waiting advisory lock for
  the full refresh. A second installer fails immediately and leaves the current
  snapshot and `rdev` unchanged. Inside that transaction, the installer copies
  a candidate, runs `uv lock --check`, runs `uv sync --locked --extra dev`,
  then confirms it with `uv sync --locked --check` and a locked `ralph
  --version` run before publishing it.
- **Publication and recovery** — the installer validates a candidate including
  its own `.venv`, atomically renames it into `generations/`, then writes
  `rdev` last so the launcher directly pins that exact generation. Existing
  processes keep their original generation and interpreter. A failed candidate
  is discarded before publication; a launcher-write failure discards its new
  generation and leaves the old launcher untouched. Abandoned staging
  directories are disposable, never rollback input. `current` remains a stable
  compatibility symlink to the latest generation; it is not the launch target.
  Generations are retained rather than guessing whether an older interpreter is
  still active. Remove old generation directories manually only after their
  processes have exited.
- **Actionable failures** — install `uv` 0.7.0 or newer when the preflight
  names `uv`; run `uv lock` and commit the resulting lockfile when `uv lock
  --check` reports drift; repair the dependency or interpreter problem named by
  the locked sync; and wait for the active install to finish before retrying a
  lock-contention failure. A failed candidate never becomes the live `rdev`
  target.
- **One `rdev` per machine** — the snapshot directory and the `rdev` launcher
  are machine-wide, so every checkout and every worktree installs over the
  same pair. Installing from a worktree takes `rdev` over from whatever
  installed before it, and the launcher script is byte-identical each time, so
  its timestamp never moves and the filesystem shows no sign of the handover.
  Each install therefore prints what it did and what it replaced:

  ```text
  Ralph Workflow dev build installed as 'rdev'.
    source:   /checkouts/main/ralph-workflow
    commit:   483cd5cc
    version:  0.9.20-dev
  snapshot: ~/.local/share/ralph-workflow-dev/generations/<generation>
    launcher: ~/.local/bin/rdev
    replaced: 0.9.19 from /checkouts/wt-063/ralph-workflow @ 205114bf  <- taken over from a different checkout
  ```

  `rdev --version` prints the same source checkout under the banner, so you can
  always tell which sources the command in front of you is running.
- **Stable build** — `make stable` runs `uv tool install --force --upgrade
  ralph-workflow`, putting an isolated `ralph` on your `PATH`
  (`~/.local/bin/ralph`), independent of the working tree. Re-running `make
  stable` **upgrades to the latest published release** if you are behind
  (`--upgrade` implies `--refresh`, so it re-checks PyPI; `--force` is what lets
  it reinstall over an existing install instead of no-op'ing). To pin a specific
  version instead of the latest release:

  ```bash
  python -m ralph.install --version 0.8.18
  ```

  `uv tool install ralph-workflow==0.8.18` pins the same version.

- **Existing global installs** — Ralph Workflow resolves any global `ralph` executable to its owning package before installing. `make install` and `make dev` install `rdev`, never `ralph`, so a detected `ralph` is only reported: it stays exactly as it is and `rdev` is used instead. The `rdev` launcher belongs to the dev build, and every refresh repoints it at the snapshot it just wrote. `make stable` does own the global `ralph`, so it still prompts — continue, remove a pipx/uv-tool install with its package-manager uninstall command, or abort; non-interactive and source-owned conflicts abort without changing the install.

- **Switching** — type `rdev` for the dev build and `ralph` for the stable
  build; nothing to toggle. Verify which is which with:

  ```bash
  rdev --version
  ralph --version
  ```

  `rdev --version` reports the manual (`-build`) or dev (`-dev`)
  snapshot; `ralph --version` reports the stable release version.

  Bump the stable install later with `uv tool upgrade ralph-workflow`, or remove it
  entirely with `uv tool uninstall ralph-workflow`. Remove the source-snapshot
  launcher with `rm ~/.local/bin/rdev`. To install a locally built wheel as a
  global manual build, run `python -m ralph.install --from
  dist/ralph_workflow-<version>-py3-none-any.whl`; its `ralph --version` ends
  in `-build`.

> `uv` 0.7.0 or newer is required for the dev and stable builds, and
> `~/.local/bin` must be on your `PATH`. Do not install the dev build as a
> global `ralph` (via pipx or
> `uv tool`) — it would shadow the stable one, which is exactly the collision the
> separate `rdev` name avoids.

When adding or renaming fields on `UnifiedConfig` / `GeneralConfig` in `ralph/config/models.py`, also update the bundled user-global template at `ralph/policy/defaults/ralph-workflow.toml` so new users see the documented default.

## Policy-driven pipeline

Ralph Workflow's pipeline behavior is declared in TOML policy files, not in runtime code.
The runtime is a generic policy interpreter that validates and enforces these declarations.

**Adding a new phase:**

1. Add the phase to `ralph/policy/defaults/pipeline.toml` with the correct `role` field.
2. Set all fields required for that role (`loop_policy` for `analysis`, `commit_policy` for `commit`, etc.).
3. Add a matching drain binding in `ralph/policy/defaults/agents.toml` and `ralph/policy/defaults/ralph-workflow.toml`.
4. Add an artifact contract in `ralph/policy/defaults/artifacts.toml` if the phase emits artifacts.
5. Run `ralph/policy/validation.py:validate_policy_completeness` logic is exercised by `make verify` — fix any validation errors before merging.

**Adding a new phase role:**

1. Add the role literal to `PhaseRole` in `ralph/policy/models.py`.
2. Add role-specific required-field validation to `validate_policy_completeness` in `ralph/policy/validation.py`.
3. Add tests in `tests/test_policy_validation.py` covering the new validation rule.

**Adding a new budget or loop counter:**

Adding a new budget counter or loop iteration counter is a `pipeline.toml`-only change. No runtime code changes are required.

- For a budget counter (e.g., iteration caps): add a `[budget_counters.<name>]` entry with `default_max` and `description`.
- For a loop counter (e.g., per-analysis iteration bounds): add a `[loop_counters.<name>]` entry with `default_max` and `description`, then reference the counter name in the phase's `loop_policy.iteration_state_field` field.
- Override counter caps at run time with `--counter NAME=VALUE`; the counter name must be declared in `pipeline.toml` or Ralph Workflow will reject the run with a validation error.
- The runtime automatically tracks and enforces every counter declared in policy.

**Changing workflow behavior** (routing, retries, analysis bounds, commit semantics):
Update the relevant `pipeline.toml` fields instead of adding code branches. If behavior is not expressible as policy, first extend the policy schema — do not add hardcoded phase-name logic to the reducer.

### Project-policy schema v6

Projects managed by the readiness preflight have one bounded portfolio at
`docs/ralph-workflow-policy/policy-portfolio.toml`. Compose it in this fixed
order: invariant kernel, matching versioned profiles, local tightening, then
exact unexpired exceptions. Repository size and fixed test counts are not
selection inputs. Each control must name its protected outcome, distinct fault
sensitivity, cheapest sufficient layer, owner, trigger, lane, marginal cost,
inspectable evidence, lifecycle condition,
`REMOVE`/`MERGE`/`REPLACE`/`KEEP` disposition, and its `enforcement`.

Before adding a policy, test, or gate, search for nearest existing coverage and
record the disposition of the affected control family. Keep the default lane
within its unchanged aggregate ceiling through subtraction or consolidation;
do not launder cost into an unowned lane. Use owned triggered, human,
operational, or one-off lanes when the proof cannot run deterministically in
the default gate. The full schema and evidence contract live in
[`docs/ralph-workflow-policy/verification-policy.md`](../docs/ralph-workflow-policy/verification-policy.md#bounded-policy-portfolio).

Existing installations change only through Ralph Workflow's single
upgrade-or-freeze choice. Upgrade seeds the manifest and v6 policies
together; freeze leaves the existing files unchanged.

## Required verification

The canonical verification command is `make verify`; its full
description, the layered gate it runs, the immutable 75-second
combined test budget, and the non-circumvention rules all live on the
root [`../CONTRIBUTING.md`](../CONTRIBUTING.md) under **Required
verification**. This page does not duplicate the description; it
points to the canonical source.

## Guardrails

The verification gate runs every mandatory audit declared in
`ralph.verify._VERIFY_STEPS` in addition to ruff, mypy, and pytest. The
catalog evolves with repository policy; do not copy a numeric audit count
into documentation. Representative contracts include:

- **Fabrication guard** (`scripts/fabrication_guard.py`, level 1
  pre-commit hook, level 2/3 opt-in) — catches fabricated external
  references in public-facing markdown (USERS.md, SHOWCASE.md,
  README, Sphinx pages). Bare star / download / install counts must
  be paired with (source, date). Why: a 2026-06-21 incident
  fabricated an entire GitHub repo + npm package in USERS.md and
  the project must not repeat that class of error. See
  [`../docs/agents/fabrication-guard.md`](../docs/agents/fabrication-guard.md).

- **Artifact-submission canonical path**
  (`ralph.testing.audit_artifact_submission_canonical_path`) — every
  artifact must be submitted through the canonical MCP path; direct
  writes to canonical `.agent/artifacts/<type>.md` files, run-scoped
  receipts, or completion sentinels are detected. Why: the canonical
  path is the only path the audit and downstream readers trust. See
  [`docs/agents/artifact-submission-contract.md`](docs/agents/artifact-submission-contract.md).

- **Resource-lifecycle contract**
  (`ralph.testing.audit_resource_lifecycle`) — every long-lived
  mutable collection (list / dict / set / deque at module level or
  `self.X` in `__init__`) must carry a FIFO / size cap, or its call
  site must be registered in `EXEMPT_CALL_SITES` in the audit; the
  audit honors no inline marker. Unbounded accumulators retain
  heavyweight objects across a long unattended run (the leak class
  that produced `BudgetState.failures` and
  `RalphAuditSinkAdapter._records`). See
  [`docs/agents/memory-lifecycle.md`](docs/agents/memory-lifecycle.md).

- **Bounded-subprocess (MCP timeout) contract**
  (`ralph.testing.audit_mcp_timeout`) — every blocking call under
  `ralph/mcp/`, `ralph/git/`, `ralph/process/`, `ralph/executor/`,
  `ralph/agents/`, and `ralph/pro_support/` must use a bounded
  `timeout=` (subprocess.run, httpx, requests, urlopen, socket).
  Unbounded blocking calls hang the MCP server thread and starve
  the agent of output. The only bypass is a call site registered in
  `STRUCTURAL_EXEMPTIONS` in the audit, for a genuinely
  unbounded-by-design call.

Verification detail (per-step timeout, the audit order, the failure
banner) is documented in [`docs/agents/verification.md`](../docs/agents/verification.md);
do not triplicate it here.

## Documentation expectations

- Update user-facing Markdown when workflows or commands change.
- New public subpackages added under `ralph/` must have an `.. automodule::` entry in `docs/sphinx/modules.rst`. The test `tests/test_sphinx_modules_coverage.py` enforces this — update `_EXCLUDED` in that test if the subpackage is intentionally private.
- When changing pipeline hardening around artifacts or agent success criteria, document both the behavior change and the failure mode it prevents.

## Typing suppression policy

- Inline type-checker suppressions are forbidden in tracked Python: the
  absolute comment gate `ralph.testing.audit_comments` fails on every
  comment token.
- A suppression lives in tool configuration (`mypy.ini`) or is replaced
  with a typed helper, guard, adapter, local stub, or precise `cast(...)`.
- The full policy lives at `../docs/agents/type-ignore-policy.md`.

## Agent hardening contract

When working on `ralph/pipeline/runner.py`, `ralph/phases/`, or Claude/CCS agent invocation, preserve these invariants unless you are deliberately replacing them with something stronger:

1. A clean subprocess exit is not enough evidence of useful work for `review`; `development` and `fix` must still produce real workspace side effects, not empty no-op runs.
2. `review` depends on a fresh per-phase artifact created during the current invocation; `development` must submit a free-form `development_result` with a closed-vocabulary `status` (`completed` | `partial` | `failed`). Coverage of the plan and of any prior development-analysis feedback is judged by development analysis, not checked mechanically against a proof section.
3. The runner clears stale per-phase artifacts before invoking the agent so interrupted runs cannot satisfy later checks accidentally or leak old summaries into later phases.
4. Claude/CCS MCP invocations must avoid half-configured tool restriction flags. If the live MCP allowlist cannot be discovered, prefer the safer strict-MCP path over emitting brittle `--tools ""` combinations.

## Agent timeout contract

All wall-clock timeout decisions in the agent invocation system are consolidated behind two
watchdog controllers, both using Clock-injected time for deterministic FakeClock-driven testing:

- **IdleWatchdog** (`ralph/agents/idle_watchdog/idle_watchdog.py`) — owns in-stream timeouts:
  - `SESSION_CEILING_EXCEEDED` — absolute wall-clock ceiling; activity cannot reset it.
  - `NO_OUTPUT_DEADLINE` — idle deadline since last output (+ drain window).
  - `CHILDREN_PERSIST_TOO_LONG` — cumulative WAITING_ON_CHILD ceiling.
- **PostExitWatchdog** (`ralph/agents/idle_watchdog/_post_exit_watchdog.py`) — owns post-exit timeouts:
  - `PROCESS_EXIT_HANG` — subprocess closed stdout but did not exit within budget.
  - `DESCENDANT_HANG` — descendant_wait deadline elapsed with WAITING_ON_CHILD persistent (post-exit only).
  - Parent-exit grace window (`wait_parent_exit_grace`).
  - Descendant-quiesce window (`wait_descendant_quiesce`).

**Forbidden:** No ad-hoc `clock.monotonic()` / `clock.sleep()` loops are allowed in
`invoke.py`. Every wall-clock choice must route through one of the two watchdogs to
remain testable. The `FakeClock` / `Clock` seam is the only mechanism for deterministic
timeout testing; real `time.sleep()` in production tests is a test-smell that indicates
a missing watchdog seam.
- The read loop must call `watchdog.evaluate()` on every iteration, including the
  post-yield path, so `SESSION_CEILING_EXCEEDED` cannot be defeated by continuous output.
- The read loop must defensively wrap `classify_quiet` so a transient liveness probe
  exception cannot silence the watchdog (default to `WAITING_ON_CHILD` on exception so
  the cumulative child-wait ceiling remains in force).

**Canonical child-evidence model:** All stale-vs-fresh child-liveness decisions flow
through one function: `classify_child_snapshot()` in `ralph/process/child_liveness.py`.
Both the in-stream idle-timeout path (`classify_quiet` in `ralph/agents/execution_state/opencode_execution_strategy.py`) and the
post-exit path (`classify_exit` / `_evidence_precedence`) must call this function rather
than reimplementing the precedence rules independently.

**Per-channel activity evidence model (idle watchdog):** The idle watchdog treats
real work happening on any of four channels as evidence the session is NOT idle:

| Channel | Source | Recorder |
|---|---|---|
| `stdout` | The agent's stdout output (the baseline) | `record_activity()` / `record_lifecycle_activity()` |
| `mcp_tool` | An MCP `tools/call` invocation/completion (Ralph Workflow MCP server) | `record_mcp_tool_call()` via `ralph/mcp/server/_activity_sink.py` |
| `subagent` | A subagent progress / heartbeat / tool_call signal routed through `OpenCodeExecutionStrategy.observe_line`, or a native OpenCode `task` child's session-store update observed by `ralph.agents.invoke.opencode_subagent_sessions` (the stream is silent while a native task runs) | `record_subagent_work()` via the parallel subagent contextvar; the store probe also calls `record_activity()` and `OpenCodeExecutionStrategy.record_native_child_progress()` |
| `workspace` | A workspace file change captured by `WorkspaceMonitor.record_event` | `record_workspace_event()` |

While ANY non-stdout channel age is below
`agent_idle_activity_evidence_ttl_seconds` (default 30.0s under `[general]` in
`ralph-workflow.toml`; set to `0.0` to disable), the watchdog defers
a `NO_OUTPUT_DEADLINE` fire and returns `WatchdogVerdict.CONTINUE` with a debug
log. The absolute `SESSION_CEILING_EXCEEDED` and `CHILDREN_PERSIST_TOO_LONG`
ceilings are checked BEFORE the deferral, so they remain absolute (activity
cannot reset either ceiling). The diagnostic embedded in every watchdog fire
carries the per-channel `evidence_summary` (channel name, last_at, age_seconds,
counter) so an on-call operator or post-mortem can see exactly which channels
were fresh and which were stale at the moment the watchdog fired.

Workspace evidence collection runs whenever a run has a `workspace_path`,
regardless of whether the progress UI (`show_progress`) is enabled, so quiet
unattended runs that do real file work are not falsely killed. Activity is
**demonstrated work**, not mere existence: an OpenCode subagent process that
is alive but has produced no output, no tool calls, and no file changes for
the configured idle window is **not** evidence of progress. Once scoped Ralph Workflow
child evidence goes stale, the run falls back to the normal idle timeout
instead of lingering under the larger cumulative waiting-on-child ceiling.
Raw OS descendants alone defer the verdict only when Ralph Workflow never had scoped
visibility into the child in the first place.

The three recorders are additive on top of `record_activity()`: they update
per-channel `_last_at` timestamps and counters WITHOUT touching `_last_activity`
(the stdout baseline). The existing 'stdout only resets idle baseline'
invariant is preserved; the activity-aware verdict is layered on top without
perturbing the existing semantics. See `tests/agents/test_idle_watchdog_3.py`,
`tests/mcp/test_mcp_activity_sink.py`, and
`tests/agents/test_subagent_activity_wiring.py` for the black-box regression
suite covering this contract.

**Upstream MCP coverage.** The `mcp_tool` channel covers both in-process
Ralph Workflow tool calls and upstream (third-party) MCP tool calls proxied through
`UpstreamProxyHandler` (`ralph/mcp/tools/bridge/_upstream_proxy_handler.py`).
The single emission point for any `tools/call` is `McpServer._handle_tools_call`,
which records the call on the `mcp_tool` channel before dispatch; the proxy is a
pure pass-through and does not emit again, so a delegated upstream tool call
refreshes the `mcp_tool` channel exactly once, just like a native Ralph Workflow
tool call. Set `agent_idle_activity_evidence_ttl_seconds = 0.0` only when you
want to opt out of the activity-aware verdict entirely and restore the legacy
stdout-only behavior.

See `ralph/agents/idle_watchdog/_post_exit_watchdog.py` for the full post-exit transition matrix and
verdict semantics.

### Watchdog two-state invariant

The recovery controller has exactly two recovery paths. There is no third
state; a future change that needs to introduce a new recovery state MUST update
the import-time invariants below in the same commit. The two MAIN RULES
(quoted verbatim from the user's prompt) are:

> There are two types of retries: exponential backoff to the next agent, OR
> retry with the same agent. There is never a state where we skip an agent
> permanently. All agents are recoverable. We never exit the pipeline because
> of agent unavailability.

The two MAIN RULES are wired as:

- **Exponential backoff to the next agent** -- driven by
  `RecoveryController._mark_agent_unavailable` in
  `ralph/recovery/controller.py`, which calls
  `AgentUnavailabilityTracker.mark_unavailable` (per-reason
  `ReasonBackoffPolicy` exponential backoff capped at `max_backoff_ms`).
  After each failure, the chain selects the highest-priority agent that is
  available and still has retry allowance; a recovered earlier agent is
  therefore preferred over a lower-priority fallback.
- **Same-agent retry** -- driven by
  `RecoveryController._apply_chain_retry`, which calls
  `AgentChain.with_retry_increment` and re-invokes the same agent in
  place (chain retries is incremented; chain index does not advance).

The invariant is locked at import time in two places:

- `ralph/recovery/controller.py` -- `_assert_two_state_invariant` walks
  the `RecoveryController` class source via `ast` and asserts the two
  required methods are present (`_mark_agent_unavailable` and
  `_apply_chain_retry`). The check uses `if/raise RuntimeError` (NOT
  `assert`) so it survives `python -O` per AGENTS.md.
- `ralph/recovery/agent_unavailability_tracker.py` --
  `_assert_no_permanent_skip_invariant` walks the
  `AgentUnavailabilityTracker` class source and asserts the only two
  public mutators on the unavailable set are `mark_unavailable` and
  `reset_backoff`. Every other public method (`is_available`,
  `earliest_unavailable_wait_ms`, `snapshot`, `scope`) is read-only.
  The constructor (`__init__`) is allowed to seed `_entries` from
  `initial_timeouts` because that is operator-provided config, not a
  runtime mutation.

The never-exit invariant (the pipeline never exits because of agent
unavailability) is implemented by the all-agents-unavailable wait
branch in `RecoveryController._handle_retry_progression`. When every
agent in a chain is on cooldown, the controller returns the canonical
3-tuple `(new_state, effects, failure_event)` with
`is_waiting_state=True`, `last_retry_delay_ms=<earliest_cooldown>`,
and `effects=[]`. The run loop sleeps on `last_retry_delay_ms` and
re-enters the same phase; the pipeline never reaches
`failed_terminal` via this path.

The dumb-kill floor (NO_PROGRESS_QUIET_MINIMUM_INVOCATION_SECONDS,
default 120.0s) prevents the watchdog from killing a recently-launched
agent that is doing real thinking work (planning, exploration,
dispatching subagents) but has not yet produced first-party activity
evidence. The field is `float or None` with `gt=0.0` when set; 0.0 is
rejected by pydantic and `TimeoutPolicy.__post_init__`. The
`SESSION_CEILING_EXCEEDED` reason is unaffected by the floor
(operator-set hard cap). See `ralph/timeout_defaults.py` for the
constant and `ralph/agents/idle_watchdog/timeout_policy.py` for the
validator.

**How to evolve.** A future change that needs to introduce a new recovery
state MUST update the import-time invariant in
`ralph/recovery/controller.py` and the test in
`tests/recovery/test_two_state_invariant.py` in the same commit. The
pipeline never assumes an agent is permanently broken; any new state
must be reversible via cooldown expiry or explicit reset, and the new
state must be added to the canonical 3-tuple return shape of
`RecoveryController.handle` (per `controller.py:144`).

## OpenCode session continuation and completion contract

OpenCode is a session-based agent that may spawn child agents or delegate background work. Ralph Workflow
models its lifecycle explicitly through `OpenCodeExecutionStrategy` in `ralph/agents/execution_state/opencode_execution_strategy.py`:

**Completion contract:** Every completion-enforced OpenCode run requires the
durable run-scoped sentinel written by `declare_complete`. A phase with a
required artifact additionally requires the canonical run-scoped artifact
receipt; neither the receipt nor the sentinel is sufficient alone. Optional-
artifact and artifact-free phases relax only the receipt requirement.
Transcript text is diagnostic and cannot replace either durable record.

A clean process exit (exit code 0) alone is **not** sufficient for success.
When the durable evidence is incomplete, Ralph Workflow raises
`OpenCodeResumableExitError` and the runner retries the same OpenCode session
(preserving `session_id`) rather than restarting from scratch.

**Session continuation:** `OpenCodeResumableExitError.resumable_session_id` carries the session ID
extracted from the NDJSON output. The runner threads this ID into the next invocation via
`InvokeOptions.session_id`, and the OpenCode `session_flag` (`--session {}`) ensures the same
session resumes instead of a new one being created. Budget tracking (`max_same_agent_retries`) caps
resumable retries the same as ordinary failures.

**Stale session detection:** If OpenCode reports a stale or invalid session (messages containing
`'Session not found'`, `'Unknown session'`, `'session does not exist'`, or
`'No conversation found with session ID:'`), `FailureClassifier` maps the failure to
`FailureCategory.AGENT` with `reset_session=True` so the next attempt starts a fresh session.

## MCP multimodal compatibility contract

When modifying the MCP tool surface, maintain these invariants:

### Existing text-only tools unchanged

All existing MCP tools (`read_file`, `write_file`, `list_directory`, etc.) must continue returning text content blocks with the same JSON shape. Any change that alters the wire format of existing text tools is a breaking change.

### Multimodal support is default-on with explicit opt-out

The `read_media` tool (primary) and `read_image` tool (compatibility alias) and the associated `MediaRead` capability:

- Default to enabled (`media.enabled = true`)
- Can be disabled via `[media]` section in `mcp.toml` with `enabled = false`
- Are gated at registration time (tools only registered when `media.enabled = true`)
- Support broad modality classes: images, PDFs, documents, audio, video, and resource/file-reference-based flows
- Automatically detect what the active provider/model supports and select inline vs resource-reference delivery accordingly

### Session capability visibility

`read_media` and `read_image` appear in `tools/list` whenever `[media] enabled = true` and the active session has `media.read`. MCP `initialize` does not define image, media, or multimodal negotiation keys, so a default `capabilities: {}` handshake must not hide these tools. Set `[media] enabled = false` to remove the capability and both tool registrations.

### Upstream multimodal boundary

When an upstream MCP server returns a non-text content block, Ralph Workflow normalizes it rather than rejecting it:

- **URI-backed content**: the external URI is preserved as-is in a `resource_link` block
- **Embedded-data content**: the bytes are stored in the session `MediaManifest` and a `resource_link` block with a `ralph://media/...` URI is returned. A text block after each link names the file, its type and its handle and says how to open it, and an embedded image that the client can show is also returned as an `image` block.

### Dead code policy

Any MCP code that is proven unused during feature work must be either:

1. Wired into the maintained runtime with tests proving real use, or
2. Deleted along with its imports and stale tests/docs

Do not leave "reserved for later" MCP scaffolding behind. If in doubt, remove it — it can be restored from git if needed later.

## MCP server lifecycle contract

When working on `ralph/mcp/server/` or `ralph/pipeline/runner.py`, preserve these invariants:

1. **`RestartAwareMcpBridge` is the only restart mechanism.** MCP servers must not be restarted by calling `start_mcp_server()` again from arbitrary callsites. All restart logic lives inside `RestartAwareMcpBridge._restart_fn()`, which is closed at bridge creation time.
2. **Preflight runs on every spawn.** `_spawn_mcp_process()` calls `deps.preflight()` before returning the new `StandaloneMcpProcess`, whether on initial startup or after a crash restart. Any preflight failure aborts the restart and propagates the error.
3. **Unhealthy means exited OR probe-failed.** `check_health_and_restart_if_needed()` treats the server as unhealthy when either the subprocess has exited **or** the subprocess is alive but the responsiveness probe (`probe_mcp_http_endpoint`) fails. Both cases trigger the same terminate-respawn-preflight path. The probe uses a fresh isolated session and never touches the agent's active session.
4. **Budget exhaustion raises `McpServerError`.** When `RestartAwareMcpBridge._restart_count` reaches `McpRestartPolicy.max_restarts`, `check_health_and_restart_if_needed()` raises `McpServerError(restart_count=n)` instead of attempting another spawn.
5. **`check_mcp_bridge_health` is called per retry attempt.** In `runner.py`, the health check must execute at the top of every retry loop iteration so crashed or hung servers are detected before the agent is invoked, not after.
6. **`ProcessManager` owns all process spawning.** Every subprocess — MCP server or AI agent — must be registered with `ProcessManager`. Do not call `subprocess.Popen` or similar outside `ProcessManager`.

## Recovery architecture contract

Recovery, failure classification, retry counting, and chain fallover each have a single conceptual owner in `ralph/recovery/`. Extend the owner, do not add handlers at call sites. Agent unproductivity, retry bounds, and starting an `unproductive_limit` cooldown are owned exclusively by `AgentFailureLedger` (`ralph/recovery/agent_failure_ledger.py`); no secondary tracker, counter, or ad-hoc retry cap elsewhere may make an overlapping cooldown choice. New failure modes are added by extending the `FailureClassifier` in `ralph/recovery/classifier.py`, not by sprinkling classification logic at invoke sites.

### Technical retry contract (mandatory)

All direct technical retries must stay on one shared contract. This includes stale-session recovery, timeouts, transient connectivity failures, ambiguous recoverable faults, and artifact-submission / artifact-validation retries that re-run the same task.

Required invariants:

1. **Single cap family and failure ledger:** `general.max_same_agent_retries` is an invocation-local TRANSPORT budget — it bounds how many physical transport attempts one invocation may make (`ralph/agents/invoke/_direct_mcp_recovery.py`). It never judges an agent's health, never puts an agent in cooldown, never excludes an agent, and never selects the next agent. Agent health has exactly one owner, `AgentFailureLedger`, reached through `agent_max_consecutive_unproductive` and `agent_max_total_unproductive`; no other cap, counter, or call site may decide that an agent retries, cools down, or runs next. When no owner is reachable, the reducer fails the phase closed instead of granting another attempt.
2. **Single error format:** retry reprompts and retry hints must use the shared formatter in `ralph/recovery/retry_prompt.py`, with the failure/error block first and prompt/context references secondary.
3. **Loopbacks are separate:** analysis/validation loopbacks are not technical retries and must not silently reuse the technical retry counter path.
4. **Tests are required at both seams:** changes to technical retry behavior must update (a) runner-level tests for direct retry prompt generation and (b) recovery/controller-level tests for cap enforcement and chain progression.
5. **No new retry writers at call sites:** if a new recoverable technical failure is introduced, route it through the shared technical retry owner instead of adding a new retry loop or prompt builder in place.

## Integration lifecycle authority and typed state contract

The integration lifecycle, Git conflict recovery, and landing pipeline are governed
by the typed single-source-of-truth owner and required invariants below.

Required invariants:

1. **Typed progression authority:** the integration owner seam
   (`ralph.pipeline.integration_owner`: `decide_integration` /
   `decide_integration_verdict`, with durable ledger writes through
   `charge_integration_attempt`, reached from the pipeline boundaries through
   `ralph.pipeline._integration_owner_seam.decide_seam_action`) is the sole
   authority for integration progression decisions, returning one of 8 typed
   `IntegrationAction` enum values (`RESOLVE_ACTIVE_OPERATION`, `CONTINUE_GIT_OPERATION`,
   `REINTEGRATE_AGAINST_TARGET`, `LAND_TARGET`, `PUBLISH_AFTER_LANDING`, `WAIT_FOR_BOUNDED_RETRY`,
   `REQUIRE_INTERVENTION`, `COMPLETE_WITH_PROOF`).
   `ralph.pipeline._integration_action.next_integration_action` is NOT that
   authority: it is the typed projection helper that maps durable state onto the
   same closed vocabulary and fails closed to `REQUIRE_INTERVENTION` when the
   durable facts cannot prove a next step. Do not introduce prose comparisons
   (`phase == "integrating"`, `phase == "integrated"`, etc.) at call sites.
2. **Single-writer outcome classification:** `RebaseState.last_outcome: RebaseOutcomeKind | None`
   is the single authoritative field across 19 closed outcome verbs (`REBASED`, `MERGED`,
   `CONFLICT`, `REMOTE_FAILED`, etc.). `last_action` is a read-only backward-compatible
   `@property` projection. Legacy checkpoints are migrated in one direction via
   `RebaseState.from_legacy_payload(payload)`; do not add ad-hoc migrators or modify
   `IntegrationRecord.with_transition` for external model migrations.
3. **Fail-closed operation-completion pre-pass:** The diagnostic recovery boundary
   (`handoff_integration_diagnostic`) executes an operation-scoped pre-pass before invoking
   any diagnostic agent. Unreachable marker objects (`_KIND_MERGE_OBJECT_RESOLVABLE` /
   `_KIND_REBASE_OBJECT_RESOLVABLE` is `False`) halt forward execution and transition the record
   to `RAISE_DIAGNOSTIC_INTERVENTION` without consuming an attempt. Positive completion proof
   satisfying all four conditions (commit ancestry, operation ownership, clean index/tree,
   durable atomic transition) releases evidence and skips agent invocation entirely.
4. **Typed conflict-resolution routing:** Round selection and fault classification in
   `ralph/pipeline/conflict_resolution/` must route through `select_resolution_action`
   (`ResolutionAction`) and `classify_attempt_fault` (`AttemptFault`); do not introduce
   prose `if evidence` checks.

## Skill maintenance

Ralph Workflow installs two kinds of skills, and they have different owners.

- **Artifact skills** describe how to produce one of the pipeline's artifact
  types. They ship with Ralph Workflow, are installed into the project
  scope, and are derived from the pipeline's artifact types: the set follows
  the artifact contract automatically, so there is no separate hand-maintained
  skill list to keep in parity. Adding an artifact type adds its skill, and
  each artifact type carries at most one skill, so adding a skill means
  adding an artifact type.
- **Universal skills** are four skills — `test-driven-development`,
  `systematic-debugging`, and `verification-before-completion` from
  `obra/superpowers`, and `antislop` from `miqdadbadjuber/anti-slop` — and are
  **not vendored in this repository**. They are fetched at runtime from those
  two pinned upstreams at release versions (never a moving branch) and
  installed user-global, so upstream changes never dirty a user's git tree.
  Do not add copies of them to the tree, and do not add arbitrary fetch paths:
  the updater validates pinned allowed origins, fetches release tags only,
  tracks source-keyed state, applies archive size/count limits, and enforces
  both an extension allowlist (`ALLOWED_FILE_SUFFIXES`) and an allowlist of
  extensionless companion files (`ALLOWED_EXTENSIONLESS_COMPANIONS`, such as
  `VERSION`). In-tree references to companion documents are resolved and
  preserved upon installation, duplicate sibling entries across user roots
  are suppressed, and the updater never writes outside the skill directory.

Policy states the rules, skills hold the technique, and policy wins on
conflict — a skill change never overrides the shipped policy pack. Stated
centrally in `_shipped_skills.j2` and project policy (`execution-kernel.md`).

The default skill set is therefore the four universal skills named above
plus the artifact skills derived from the pipeline's artifact types.

### Prompt-cue point-of-use contract

Universal skills are cued at their point of use in phase prompt templates
(and shared fragments) rather than in disconnected catalogs. Point-of-use
placement is Ralph Workflow's design choice. Anthropic's guidance supports
description-based discovery and trigger-rich descriptions, not a specific
point-of-use placement rule: <https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices>
(accessed 2026-11-13).

- **Point of use**: Prompts cue skills within the specific operational
  instruction where the model acts (e.g. `test-driven-development` when
  writing code, `systematic-debugging` upon test or gate failures,
  `verification-before-completion` prior to submitting results, and
  `antislop` when generating or building user interfaces). The core
  `antislop` skill covers UI and interface work; its code-comment and copy
  techniques live in the separate `antislop-code` and `antislop-copywriting`
  skills, which Ralph Workflow does not ship.
- **Plain reason**: Every cue states why the skill is invoked in plain
  words, keeping procedural technique inside the skill itself, consistent with
  Anthropic's guidance that context and reason generalize better than
  unexplained emphatic directives and that emphatic forms such as
  `CRITICAL: You MUST …` can over-trigger and should be softened:
  <https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices>
  (accessed 2026-11-13).
- **Conditional gating**: Skill cues are conditionally gated on installation
  via dynamically resolved `SKILL_INSTALLED_<NAME>` boolean variables. When a
  skill is not installed for the active agent, the prompt degrades cleanly to
  standard imperative instruction without naming missing skills.
- **Unattended execution**: Interactive prompt patterns in skills are
  neutralized for unattended pipeline runs. For example, `shared/_unattended_mode.jinja`
  defines the explicit session mode cue `Use antislop during this session, with its mode pre-resolved for unattended work so it does not pause for input.`
  for rendering when `antislop` is installed. That line resolves the initial
  mode question only; the skill's later ask branches follow its documented
  placeholder or draft alternatives, and fail closed when none applies.

### Universal-skill audit verdicts

Every shipped universal skill has a recorded release and unattended-use
verdict. The core `antislop` skill is UI-oriented and is the deliberately named
second upstream; Ralph Workflow pre-resolves its session-mode question, and its UI scope
applies to UI-facing work in this project.

| Skill | Upstream and release tag | Companion files | Unattended verdict |
|---|---|---|---|
| `test-driven-development` | [`obra/superpowers` v7.0.2](https://github.com/obra/superpowers/tree/v7.0.2/skills/test-driven-development), accessed 2026-11-13 | `writing-good-tests.md` | Its normal RED/GREEN path is unattended. Its exception and "cannot test" branches need the human partner's permission, and it ends with "No exceptions without your human partner's permission." In a Ralph Workflow unattended run such a branch stops or fails closed instead of being silently bypassed. |
| `systematic-debugging` | [`obra/superpowers` v7.0.2](https://github.com/obra/superpowers/tree/v7.0.2/skills/systematic-debugging), accessed 2026-11-13 | `root-cause-tracing.md`, `defense-in-depth.md`, `condition-based-waiting.md`, `find-polluter.sh`, `condition-based-waiting-example.ts` | Its normal path is unattended. Its escalation branches say "Ask for help" when the cause is not understood and "Discuss with your human partner before attempting more fixes" after three failed fixes; in a Ralph Workflow unattended run the three-fix escalation stops the unit instead of continuing. |
| `verification-before-completion` | [`obra/superpowers` v7.0.2](https://github.com/obra/superpowers/tree/v7.0.2/skills/verification-before-completion), accessed 2026-11-13 | none | Runs unattended and requires command evidence before completion claims; it has no interactive step. |
| `antislop` | `miqdadbadjuber/anti-slop` v3.2.30, from the [latest-release API](https://api.github.com/repos/miqdadbadjuber/anti-slop/releases/latest), accessed 2026-11-13 | `VERSION` | The core skill applies when generating or building UI and asks a mode question. `shared/_unattended_mode.jinja::render_antislop_unattended_mode` supplies `Use antislop during this session, with its mode pre-resolved for unattended work so it does not pause for input.` where the macro is rendered; that line resolves the initial mode question, while the skill's later ask branches follow its documented placeholder or draft alternatives and fail closed when none applies. |

The v3.2.30 release also contains a separate `skills/antislop-code/`
per-concern skill that holds the code-comment technique. Ralph Workflow does not ship
it: `ralph/skills/upstream.py:95-109` selects only the core `antislop` skill
from that upstream.

### Upstream check-first evidence

The check-first step confirmed the exact repository, its release tags, its
license, its file layout and its maintenance before either upstream was wired
in. Both are read through their release API, and the only archive URLs
Ralph Workflow builds are tag-scoped, so the moving default branch is never
fetched (`ralph/skills/upstream.py:68-80`).

| Field | `obra/superpowers` | `miqdadbadjuber/anti-slop` |
|---|---|---|
| Confirmed repository | `obra/superpowers` | `miqdadbadjuber/anti-slop` |
| Release source | `https://api.github.com/repos/obra/superpowers/releases/latest` | `https://api.github.com/repos/miqdadbadjuber/anti-slop/releases/latest` |
| Tag-scoped archive | `https://codeload.github.com/obra/superpowers/tar.gz/refs/tags/<tag>` | `https://codeload.github.com/miqdadbadjuber/anti-slop/tar.gz/refs/tags/<tag>` |
| Release stream | ten tagged releases from `v6.0.3` (2026-06-18) to `v7.0.2` (2026-11-03) on the upstream tag list | ten consecutive tagged releases `v3.2.21` … `v3.2.30` on the upstream tag list, the latest published 2026-11-13 |
| Maintenance | actively maintained: ten releases published between 2026-06-18 and 2026-11-03 | actively maintained: ten releases published through 2026-11-13 |
| License | MIT | MIT |
| File layout | flat `skills/<skill-name>/` directories, each holding `SKILL.md` and its companion files | `skills/<skill-name>/SKILL.md` plus companion files inside the skill directory; the release publishes six skills |
| What Ralph Workflow ships | three named skills | the core `antislop` skill only |
| Redistribution | MIT permits redistribution | MIT permits redistribution |

Release streams, the `v3.2.30` publication date and the maintenance verdicts
were read from the two upstream tag and release pages on 2026-11-14; the MIT
license of both upstreams is stated in `docs/sphinx/configuration.md:398-411`.
The updater resolves the newest release at run time through the same release
API, so the release stream is what keeps the installed copy current.

### Per-agent discovery mode

Every supported agent both discovers skills from their description and accepts
an explicit invocation by name, so a Ralph Workflow prompt cue that names the
skill behaves the same on all four agents and never depends on the agent
matching the skill's description (`docs/sphinx/configuration.md:310-318,
325-333`).

| Agent | Root ids | Discovery mode | Source |
|---|---|---|---|
| Claude Code | `claude` (canonical) | description-based autonomous discovery and explicit invocation | <https://code.claude.com/docs/en/skills> |
| OpenAI Codex | `codex-agents`; `codex` is the legacy installer root only, where current Codex does not discover skills | description-based autonomous discovery and explicit invocation | <https://learn.chatgpt.com/docs/build-skills> |
| OpenCode | `opencode`; the `claude` and `codex-agents` compatibility roots are read as well | description-based autonomous discovery and explicit invocation | <https://opencode.ai/docs/skills/> |
| Antigravity | `agy-config`; `agy` is the CLI root | description-based autonomous discovery and explicit invocation | <https://antigravity.google/docs/skills/> |

Discovery mode is a property of the agent, not of the skill, so the record
above applies unchanged to all four universal skills: each is installed
user-global, is discoverable from its description, and is named by the prompt
cue at the step it supports. Pi has no user-global skill location and receives
skills per invocation instead, so it is outside this record
(`docs/sphinx/configuration.md:335-340`).

### Template and phase skill mapping

The following table records the prompt-template audit: for every phase
template, the universal skills that template names, and the evidence for the
verdict. The unattended-mode partial is stored on disk as
`shared/_unattended_mode.jinja` and referenced in Jinja templates by the include
name `shared/_unattended_mode.j2` (via the template loader's extension
normalization). Top-level phase templates include the fragment across 15 direct
template includes + 1 via `_developer_iteration_guidance.j2`. That fragment
defines `render_antislop_unattended_mode()`; the mode-resolution line renders
only where `shared/_developer_iteration_guidance.j2:47` invokes the macro. The
line pre-resolves the skill's mode; it is not a cue to apply the skill to every
phase's work.

| Template or fragment | Phase | Skills named | Evidence |
|---|---|---|---|
| `developer_iteration.jinja` via `shared/_developer_iteration_guidance.j2` | Development | `test-driven-development` (implementing a behavior change), `systematic-debugging` (a failing test or gate), `antislop` (user interfaces) | `_developer_iteration_guidance.j2:34,39,48` gate each cue on `SKILL_INSTALLED_<NAME>`; `tests/test_prompts_skills_cues.py::test_each_phase_skill_cue_uses_its_own_installed_flag` |
| `developer_iteration.jinja` via `shared/_verification_commitments.j2` | Development | `verification-before-completion` (before claiming completion or submitting results) | `_verification_commitments.j2:8-9`; same test |
| `developer_iteration_continuation.jinja` | Development | the same four, through the same shared fragments | includes `_development_skills.j2`, `_verification_commitments.j2`, `_developer_iteration_guidance.j2` |
| `developer_iteration_fallback.jinja` | Development | the same four, through the same shared fragments | same includes, so a fallback run behaves like the primary one |
| `development_analysis.jinja` | Development analysis | `verification-before-completion` (judging the developer's evidence), `systematic-debugging` (judging a failing check) | `shared/_skill_cues.j2::render_development_analysis_evidence_cue`, `shared/_skill_cues.j2::render_development_analysis_failures_cue`; `tests/test_prompts_skills_cues.py::test_skill_cue_macro_follows_only_its_own_installed_flag` |
| `planning.jinja` via `shared/_planning_thinking.jinja` | Planning | `test-driven-development`, `systematic-debugging`, `verification-before-completion` — named as the executor skills for the plan's own steps | `shared/_planning_thinking.jinja:23-28,40-42`, included by `planning.jinja:7`; `planning.jinja:22` also pulls `shared/_verification_commitments.j2:8-9`, which names `verification-before-completion` a second time in the same phase prompt; `tests/test_prompts_skills_cues.py::test_phase_prompt_names_only_its_installed_universal_skills` |
| `planning_edit.jinja` via `shared/_planning_thinking.jinja` | Planning edit | the same three executor skills | `shared/_planning_thinking.jinja:23-28,40-42`, included by `planning_edit.jinja:10`; same test |
| `planning_fallback.jinja` via `shared/_planning_thinking.jinja` | Planning fallback | the same three executor skills | `shared/_planning_thinking.jinja:23-28,40-42`, included by `planning_fallback.jinja:5` |
| `planning_edit_fallback.jinja` via `shared/_planning_thinking.jinja` | Planning edit fallback | the same three executor skills | `shared/_planning_thinking.jinja:23-28,40-42`, included by `planning_edit_fallback.jinja:5` |
| `planning_analysis.jinja` | Planning analysis | `verification-before-completion` (checking plan claims against fresh evidence) | `shared/_skill_cues.j2::render_planning_analysis_claims_cue`; `tests/test_prompts_skills_cues.py::test_skill_cue_macro_follows_only_its_own_installed_flag` |
| `policy_remediation.jinja` | Policy remediation | `verification-before-completion` (probing declared markers and gates), `systematic-debugging` (diagnosing a failing check) | `shared/_skill_cues.j2::render_policy_remediation_gates_cue`, `shared/_skill_cues.j2::render_policy_remediation_failures_cue`; `tests/test_prompts_skills_cues.py::test_skill_cue_macro_follows_only_its_own_installed_flag` |
| `policy_remediation_analysis.jinja` | Policy remediation analysis | `verification-before-completion` (collecting execution evidence), `systematic-debugging` (investigating a failing gate) | `shared/_skill_cues.j2::render_policy_remediation_analysis_gates_cue`, `shared/_skill_cues.j2::render_policy_remediation_analysis_failures_cue`; `tests/test_prompts_skills_cues.py::test_skill_cue_macro_follows_only_its_own_installed_flag` |
| `conflict_resolution.jinja` | Conflict resolution | `systematic-debugging` (diagnosing the conflicting changes), `verification-before-completion` (before declaring the resolution) | `shared/_skill_cues.j2::render_conflict_resolution_diagnosis_cue`, `shared/_skill_cues.j2::render_conflict_resolution_completion_cue`; `tests/test_prompts_skills_cues.py::test_skill_cue_macro_follows_only_its_own_installed_flag` |
| `commit_message.jinja` | Commit | none, because the phase only authors the commit-message artifact from the recorded diff and verification facts; no shipped skill teaches that | the template carries no `SKILL_INSTALLED_*` gate |
| `commit_simplified.jinja` | Commit | none, because the phase only authors the compact commit-message artifact | the template carries no `SKILL_INSTALLED_*` gate |
| `commit_review.jinja` | Commit review | none, because the phase classifies the pending diff against the safety tripwires and performs its own housekeeping edits; the `commit_review` artifact pointer already carries that format | the template carries no `SKILL_INSTALLED_*` gate |

The shared fragments are inventoried the same way, so every template and every
fragment that reaches a phase is classified. A fragment that carries no skill
reference names none.

| Shared fragment | Skills named | Reason |
|---|---|---|
| `shared/_skill_cues.j2` | `systematic-debugging`, `verification-before-completion` | the consolidated home of the per-phase cue macros; each macro gates its cue on one `SKILL_INSTALLED_<NAME>` flag and keeps a generic fallback for the absent case (`shared/_skill_cues.j2:1-71`) |
| `shared/_developer_iteration_guidance.j2` | `test-driven-development` (behavior change), `systematic-debugging` (failing test or gate), `antislop` (user interfaces) | the development phase's three step cues, each gated on its own flag (`shared/_developer_iteration_guidance.j2:34,39,48`) |
| `shared/_verification_commitments.j2` | `verification-before-completion` (before claiming completion) | the development phase's completion cue (`shared/_verification_commitments.j2:8-9`) |
| `shared/_planning_thinking.jinja` | `test-driven-development`, `systematic-debugging`, `verification-before-completion` (the executor skills the planner names) | the planning phase's step-4 and step-7 cues (`shared/_planning_thinking.jinja:23-28,40-42`) |
| `shared/_unattended_mode.jinja` | `antislop` session-mode resolution | resolves the skill's mode question so an unattended run does not stall; it is a mode line, not a step cue (`shared/_unattended_mode.jinja:1-5`) |
| `shared/_shipped_skills.j2` | none by name | states the policy-wins precedence line and the generic "use only task-relevant skills" instruction; it never names a universal skill (`shared/_shipped_skills.j2:1-20`) |
| `shared/_development_skills.j2` | none by name | sets `shipped_skills_mode` so the shipped-skills fragment adds the plan-named-skill instruction (`shared/_development_skills.j2:1-2`) |
| `shared/_optional_artifact_skill_pointer.jinja` | artifact skills only, as an optional aid | points at an artifact skill by name without an installation gate, because artifact skills ship with Ralph Workflow (`shared/_optional_artifact_skill_pointer.jinja:1-4`) |
| `shared/_analysis_context.jinja` | none | carries analysis-phase context; no shipped skill teaches that context |
| `shared/_artifact_history.jinja` | none | carries artifact history |
| `shared/_artifact_submission.j2` | none | carries the artifact-submission contract, which is Ralph Workflow-specific and unchanged by the skill set |
| `shared/_commit_review_rejection.j2` | none | carries commit-review rejection handling |
| `shared/_criterion_verification_procedure.j2` | none | carries the criterion-verification procedure, a Ralph Workflow-specific floor that must hold with no skill installed |
| `shared/_development_execution_envelope.j2` | none | carries the developer execution envelope |
| `shared/_development_result_proof.jinja` | none | carries the `development_result` artifact contract, which is Ralph Workflow-specific and unchanged by the skill set |
| `shared/_docs_lookup.jinja` | none | carries the library-documentation lookup rule, a policy floor |
| `shared/_mcp_tools.jinja` | none | carries the MCP tool inventory |
| `shared/_no_exemption_for_failures.j2` | none | carries the no-exemption rule, a policy floor |
| `shared/_no_git_commit.jinja` | none | carries the no-commit rule, a policy floor |
| `shared/_parallel_execution.jinja` | none | carries the parallel-execution dispatch rules |
| `shared/_payload_section.jinja` | none | carries the artifact payload section |
| `shared/_planning_submission_mechanics.j2` | none | carries plan-submission mechanics |
| `shared/_run_budget.j2` | none | carries the run-budget contract |
| `shared/_session_capabilities.jinja` | none | carries the session-capability list |
| `shared/_subagents.j2` | none | carries the delegation guidance |
| `shared/_validation_failure.j2` | none | carries the last retry error into the phase prompt |

The development phase names four universal skills, one more than the
two-or-three ceiling the audit's prompt-engineering rules set. That ceiling
guards against over-cueing, and the development phase is the one phase whose
own audit mapping enumerates four: `test-driven-development` for a behavior
change, `systematic-debugging` for a failing test or gate,
`verification-before-completion` before the completion claim, and `antislop`
for user-interface work, which is the domain of the core skill Ralph Workflow
ships. Each cue attaches to a different workflow step and no step names a
skill that does not apply to it, so the phase carries the largest set its
mapping allows. `antislop` appears twice in the development prompt because
the session-mode line and the user-interface step cue are different
statements, and the planning phase names `verification-before-completion`
twice for the same reason: once as an executor skill the planner names for
the plan's final verification step, and once through
`shared/_verification_commitments.j2`.
The `antislop` line in `shared/_unattended_mode.jinja` is a session-mode
resolution, not a step cue, and renders only inside the visual-review lane.

### Criterion-8 policy-trim verdicts

| Criterion | `docs/ralph-workflow-policy/execution-kernel.md` | `ralph/project_policy/starters/execution-kernel.md` | Evidence |
|---|---|---|---|
| Trim generic test-first, evidence, and red-green technique while retaining Ralph Workflow-specific obligations | Satisfied | Satisfied | Neither copy contains generic `test-first` or `red-green` wording; each retains its phase, artifact, runtime, and commit contracts in `## Kernel rules`, `## Agent rules`, and the rule-to-phase and rule-to-enforcer tables. |
| Remove the premise-check rule | Consciously excepted under the trim-less clause | Consciously excepted under the trim-less clause | Both copies retain the runtime-owned repeated-failure premise-check rule and a `Premise-check retry line` guard-inventory row. Removing them would change the v6 policy enforcement inventory and the retry contract in `ralph/recovery/retry_prompt.py`; commit `48bd5e8ca` records the deliberate restoration for repeated identical failure fingerprints. |
| Keep checked rules and Ralph Workflow phase, artifact, runtime, and commit rules | Satisfied | Satisfied | The current rule, role-slice, enforcement, and guard-inventory tables retain those contracts. |
| Keep one “shipped skills are technique, policy wins” line | Satisfied: one line | Satisfied: one line | Each copy contains one `Shipped skills hold technique` precedence statement. |
| Keep at most one library-documentation sentence | Satisfied: one sentence | Satisfied: one sentence | Each copy states once that the third-party library's own documentation is the spec. |
| Apply the trim to both policy copies | Satisfied | Satisfied | Both current copies carry the same criterion-8 bounds and exception. |
| Avoid forcing a policy schema upgrade; trim less if required | Satisfied through the premise-check exception | Satisfied through the premise-check exception | Both files remain schema v6, matching `ralph/project_policy/markers.py::SCHEMA_VERSION`; the premise-check guard remains part of the v6 enforcement inventory and retry contract. |
| Adjudicate developer-prompt overlap with universal skills | Not applicable: the overlap sits in the prompt fragments, not the policy copies | Not applicable: the overlap sits in the prompt fragments, not the policy copies | Satisfied in the prompt fragments: `shared/_verification_commitments.j2` keeps Ralph Workflow's gate and partial-result obligations and states proof as the result carrying fresh evidence, leaving the evidence-before-claim technique to `verification-before-completion`. `shared/_developer_iteration_guidance.j2` keeps the check-named-before-implementation and gate obligations, and leaves red-green, hypothesis selection, and root-cause technique to `test-driven-development` and `systematic-debugging`. Each cue keeps its generic action for the branch where the skill is absent. |

### Choosing a universal skill

A universal skill must be **language- and framework-agnostic**, must **work
unattended** (or be cleanly neutralizable for unattended pipelines), must **not
conflict with Ralph Workflow's own phases**, must be **actively maintained**,
and must be **redistributable** (permissive open-source license, release-tagged).
Everything else is out of the default set. Keep the set minimal unless a new
skill clearly passes the rule.

- Update `docs/sphinx/modules.rst` whenever you add a new public module
  under `ralph/skills/`; `tests/test_sphinx_modules_coverage.py` enforces
  that rule.
- The user-facing contract for both kinds — update cadence, the
  `universal_updates_enabled` and `RALPH_DISABLE_SKILL_UPDATES` kill
  switches, the trust statement, and the post-upgrade migration — lives in
  [Configuration Reference → Skills](docs/sphinx/configuration.md#skills).
  Change that page in the same change that moves the behavior.

## Release and versioning

For the complete release process — version bumping, building, validating, and publishing
to PyPI — see [docs/sphinx/versioning.md](docs/sphinx/versioning.md).

For local validation only:

```bash
cd ralph-workflow
rm -rf dist
uv run hatch build
uv run python -m twine check dist/*
```

### Publishing a Homebrew bottle

`Formula/ralph-workflow.rb` is a contributor scaffold for the standalone
binary. It is not in a Homebrew tap, no release asset exists, and the formula
carries neither `url` nor `sha256`, so it is not installable as-is. It installs
the standalone binary as `ralph`, so the target machine needs no Python
runtime.

To publish a bottle for the standalone binary:

1. Build the binary: `make dist-binary` — the target runs
   `pyinstaller ralph-workflow.spec`, and that spec file is not tracked in this
   repository.
2. Rename it for Homebrew:
   `mv dist/ralph-workflow dist/ralph-darwin-universal2`
3. Create the tarball:
   `tar -czvf ralph-darwin-universal2.tar.gz -C dist ralph-darwin-universal2`
4. Compute the checksum:
   `shasum -a 256 ralph-darwin-universal2.tar.gz`
5. Read the release version from `__version__` in `ralph/__init__.py`, the
   canonical version source.
6. Add `url` and `sha256` lines to `Formula/ralph-workflow.rb` holding the
   release URL and the checksum, upload the tarball as a release asset, and
   submit the formula change to the tap.
7. Validate the formula: `make formula-check` — the target runs `ruby -c` on
   `Formula/ralph-workflow.rb`.

The formula's `homepage` and `license` values match `pyproject.toml`; keep
them in sync when either changes.

## How to add a new agent

The fastest path is the 5-minute [quickstart](docs/agents/quickstart-add-a-new-agent.md) — it shows the opinionated 5-line `register_my_agent` recipe for both headless and interactive agents and is the recommended entry point.

For the 14-kwarg advanced form, CCS aliases, parser authoring, and the full lifecycle, see the canonical reference: [adding-a-new-agent.md](docs/agents/adding-a-new-agent.md).

That reference covers three primary workflows, all reachable from a single first-click:
- **Add**: Registering a new headless or interactive agent using `register_agent_support` (advanced) or `register_my_agent` (the 90% case).
- **Update**: Modifying catalog entries (requiring a prior `remove`) or updating the caller's `AgentRegistry`.
- **Remove**: Deleting catalog entries via `default_catalog().remove(name)` or registry entries via `del registry.agents[name]`.
