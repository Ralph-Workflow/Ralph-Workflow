# Configuration Reference

> **New to Ralph Workflow?** Start with [Getting Started](getting-started.md) before diving into config details.

Use this page when your question is about files, precedence, validation commands, or configuration edits.

If your immediate question is **"Where do I edit `ralph-workflow.toml`?"**, the short answer is:

- **Global defaults for all projects** → `~/.config/ralph-workflow.toml`
- **Project-specific override for just this repo** → `.agent/ralph-workflow.toml`

Project-local configuration is an advanced, optional override. If the local
set does not exist yet, create it explicitly with:

```bash
ralph --init-local-config
```

After editing config, validate it with:

```bash
ralph --check-config
ralph --check-policy
```

`ralph --check-config` validates every configuration, policy, and MCP layer in an aggregated pass, reporting every unreadable or malformed file in a single run rather than stopping at the first failure.

Ralph Workflow uses layered configuration. Settings are resolved in this order, highest priority first:

1. **CLI flags**
2. **Worktree-local config** — `<linked-worktree>/.agent/ralph-workflow.toml`
3. **Project config** — `<main-checkout>/.agent/ralph-workflow.toml`
4. **User-global config** — `~/.config/ralph-workflow.toml`
5. **Bundled defaults** — shipped in `ralph/policy/defaults/`

A worktree-local or project `[agent_chains]` table that is an unedited copy of the bundled template's table does not override chains set in a lower layer; Ralph Workflow logs a warning naming that file and ignores that file's template `[agent_chains]` and `[agent_drains]` tables.

## The files most operators care about

Ralph Workflow manages a standard config set across two scopes.

### User-global files

| File | Purpose |
|------|---------|
| `~/.config/ralph-workflow.toml` | Global defaults: agent chains and drains, iteration counts, verbosity |
| `~/.config/ralph-workflow-agents.toml` | Agent CLI definitions: binary, flags, and output parser per coding-agent CLI |
| `~/.config/ralph-workflow-mcp.toml` | MCP server definitions shared across projects |
| `~/.config/ralph-workflow-pipeline.toml` | Global pipeline defaults when a workspace has no local pipeline override |
| `~/.config/ralph-workflow-artifacts.toml` | Global artifact defaults when a workspace has no local artifact override |

User-global agent definitions in `~/.config/ralph-workflow-agents.toml` change **only** through the explicit operator commands `ralph --init` and `ralph --regenerate-config`. Reads across all paths — plain configuration loading, explicit `--config <path>`, `ralph --diagnose`, or pipeline execution — never mutate files on disk, migrating retired `agent_can_commit` keys in memory only without writing or auto-committing; a read that performs that migration emits one deduplicated warning naming the file and stating that it was migrated in memory only and left unmodified on disk. When the file is missing, the normal path silently falls back to built-in agent defaults without warning (run `ralph --init` to create it from the bundled template). See [Agent configuration immutability and recovery](#agent-configuration-immutability-and-recovery).

### Project and worktree-local files

| Location | Purpose |
|------|---------|
| `<main-checkout>/.agent/mcp.toml` | Project-specific MCP server definitions |
| `<main-checkout>/.agent/pipeline.toml` | Workflow phases, routing, and parallel settings |
| `<main-checkout>/.agent/artifacts.toml` | Artifact type schemas and contracts |
| `<main-checkout>/.agent/ralph-workflow.toml` | Optional project overrides for agents, chains, drains, and main settings |
| `<linked-worktree>/.agent/ralph-workflow.toml` | Optional worktree-specific override that wins over the project config |

Use a worktree-local set when a branch needs settings that should not affect the main checkout or other linked worktrees. `ralph --init` creates `PROMPT.md`, installs the artifact skills into the project scope, and prepares `.gitignore`; it does not create local config files. `ralph --init-local-config` (alias: `ralph --generate-local-config`) automatically targets a linked worktree, or accepts `--scope project` to target the main checkout.

## Advanced config map

If you already know you want the deeper docs, use this map instead of scanning the whole manual:

| I want to change... | Open this page |
|---|---|
| agent selection, retry behavior, verbosity, or drain bindings | this page: [Configuration Reference](configuration.md) |
| workflow phases, loopbacks, commit routes, fan-out, counters, or recovery | [Advanced Pipeline Configuration](advanced-pipeline-configuration.md) |
| artifact contracts, choice vocabularies, summary files, or commit-message artifacts | [Advanced Artifact Configuration](advanced-artifact-configuration.md) |
| MCP servers, web search, crawl, or media/web-visit integrations | [Advanced MCP Configuration](advanced-mcp-configuration.md) |
| what the active policy means after all config layers resolve | [Policy Explanation](configuration.md#inspecting-the-active-policy) |
| legacy worker-orchestration settings (`max_parallel_workers`, `work_unit`, `worker_namespace`, `dispatch_mode`) | [Deprecated: Ralph-orchestrated workers](concepts.md#deprecated-ralph-orchestrated-workers) |

## Which file should I edit?

Use this rule of thumb:

- **I want this behavior in every repo I run** → edit `~/.config/ralph-workflow.toml`
- **I only want this behavior in one repo** → edit `.agent/ralph-workflow.toml` **unless the change is about workflow shape, phases, or loopbacks**
- **I want to change workflow phases, loopbacks, counters, or phase-owned policy** → edit `.agent/pipeline.toml`, then read [Advanced Pipeline Configuration](advanced-pipeline-configuration.md)
- **I want to change MCP servers or web/search access** → edit `~/.config/ralph-workflow-mcp.toml` or `.agent/mcp.toml`
- **I want to change artifact contracts/history** → edit `.agent/artifacts.toml`

The common mistake is editing `ralph-workflow.toml` when the real change belongs in `pipeline.toml`. The main `ralph-workflow.toml` file is mostly for:

- agent selection and fallback chains
- drain-to-chain bindings
- retry / timeout / verbosity settings
- Claude Code Switch / agent definitions

The workflow structure itself lives in `pipeline.toml`.

## The fastest safe workflow for editing config

1. Decide whether the change is **global** or **repo-local**.
2. Edit the right TOML file.
3. Run `ralph --check-config` (aggregates and reports all broken config, policy, or MCP files in one pass).
4. If you changed workflow behavior, also run `ralph --check-policy`.
5. Run `ralph --diagnose` before the next real unattended run.

If you want the active workflow explained in plain English after the config change, run:

```bash
ralph --explain-policy
```

## Bundled defaults

The bundled defaults live in `ralph/policy/defaults/` and ship with the package. When in doubt, the files themselves are the most exact reference:

- `ralph-workflow.toml` — main config
- `ralph-workflow-local.toml` — local (`--init-local-config`) config
- `ralph-workflow-agents.toml` — agent CLI definitions
- `agents.toml` — agent chains and drain bindings
- `mcp.toml` — MCP server config
- `pipeline.toml` — workflow phases and routing
- `artifacts.toml` — artifact contracts

## Configuration resilience: fallback versus fail-loud

Ralph Workflow distinguishes between optional configuration layers that safely degrade to built-in defaults and authoritative files that fail loudly on syntax or validation errors. Fallback applies exclusively to optional configuration files (`ralph-workflow-agents.toml`, `.agent/agents.toml`, etc.); by contrast, the main configuration file `ralph-workflow.toml` (and all tables defined inside it) is strictly required and fails loudly without fallback.

### Resilient fallback files

When an optional configuration file contains syntax errors, invalid UTF-8 bytes, schema validation issues, or cannot be read due to filesystem permissions, Ralph Workflow emits a deduplicated warning naming the file, error details (including line and column numbers when available), and remediation advice (`ralph --check-config`), then safely falls back to built-in defaults:

- **Agent configuration and policy files**: optional user-global `~/.config/ralph-workflow-agents.toml` (the agent CLI definitions) and the project-local `.agent/agents.toml` (the agent-chains / drain-bindings policy file).
- **Policy TOML files**: pipeline configurations (`.agent/pipeline.toml`, `~/.config/ralph-workflow-pipeline.toml`), artifact schemas (`.agent/artifacts.toml`, `~/.config/ralph-workflow-artifacts.toml`), phase policy files, and other user policy TOMLs.
- **MCP configurations**: global `~/.config/ralph-workflow-mcp.toml` and project-local `.agent/mcp.toml` (including the `[web_visit]` section). Consistent with all optional configuration files, a partially valid MCP configuration file is entirely replaced by built-in defaults rather than piecemeal merged.
- **User portfolio TOML**: `docs/ralph-workflow-policy/policy-portfolio.toml` and user project-policy portfolio settings.

Fallback warnings are deduplicated per file content fingerprint (SHA-256) so running workflows do not flood logs while still alerting when an edited file introduces a new error.

### Agent configuration immutability and recovery

Agent CLI definitions — the binary, the flags, and the output parser for each coding-agent CLI — live in `~/.config/ralph-workflow-agents.toml`, and an `[agents.*]` block left in the legacy `ralph-workflow.toml` still takes precedence over that file. The optional project-local `.agent/agents.toml` is a different document: it is the agent-chains / drain-bindings policy file (`[agent_chains]`, `[agent_drains]`, `forbid_sibling_drain_inference`), and a `[agents.*]` block placed there is rejected. To guarantee deterministic execution and avoid unexpected drift:

- **Immutability during normal operations**: `ralph-workflow-agents.toml` changes **only** via the explicit operator commands `ralph --init` and `ralph --regenerate-config`. Configuration reads across all routes — plain configuration loading, explicit `--config <path>`, `ralph --diagnose`, or pipeline execution — never mutate the agents configuration file on disk, migrating retired `agent_can_commit` keys in memory only without writing or auto-committing. A read that performs that migration emits one deduplicated warning per file, naming the file and stating that the key was migrated in memory only and that the file on disk was not modified. When the file is missing, the normal path silently falls back to built-in agent defaults without warning. `ralph --init` creates the file from the bundled template when it is missing; `ralph --regenerate-config` rewrites it. Legacy global configuration migration (`_migrate_legacy_global_config`) recognises its target as an agents configuration file by **file identity**, not by filename alone, and refuses to rewrite it: the target's own name or resolved basename is `ralph-workflow-agents.toml`, or the target is the very same file as the active agents configuration — the `ralph-workflow-agents.toml` co-located with the main configuration, or the XDG-configured agents path (`$XDG_CONFIG_HOME/ralph-workflow-agents.toml`, falling back to `~/.config/ralph-workflow-agents.toml`). The identity is the file itself (device and inode), so a hard link counts as the same file a symlink points at. That covers the alias layout in which the main configuration and the agents file are two different names — symlinks or hard links — for one shared backing file; the shared file is left exactly as the operator wrote it. Such a target is skipped with a warning naming the path and the reason, no `.bak` backup is created, and no bytes are written. Furthermore, candidate migrated text is validated with `tomllib` before creating a `.bak` backup or replacing the file, rejecting malformed generated TOML safely without disk mutation.
- **Safe atomic writes and backup logging**: When written or refreshed by explicit operator commands (`ralph --init` or `ralph --regenerate-config`), Ralph Workflow employs an atomic write sequence. All mutations to an agents configuration file — including `ralph --init` detected agent activation and chain autowiring targeting an agents file — route through `write_agents_toml`. The classification follows the **resolved** target, so a path that is an alias (a symlink, or any other name) of an agents configuration file is recognised as one and is written through the same safe writer: for a path whose configured name is an agents filename (even when it is itself a symlink), the write lands on the resolved target through `write_agents_toml` while the `.bak` backup sits next to the requested path (the path configured by the operator); for a custom-named alias resolved by chain autowiring, the write lands on and places the `.bak` backup next to the resolved target that is replaced. This writer validates the TOML payload with `tomllib` before replacement, compares bytes (identical content is a no-op: no rewrite, no `.bak`, no log line), serializes concurrent writers targeting the same file, uses a unique temporary file (`tempfile.mkstemp`) in the target directory, publishes a `.bak` backup before replacing the target, and logs one line naming the target path, the trigger, and the `.bak` path — `Wrote <path> (trigger: <trigger>, backup: <path>.bak)` — to the operator-visible log. To protect operator edits against concurrent clobbering, publication is conflict-aware: if the on-disk file changes between initial snapshot and target replacement, the write aborts non-destructively without overwriting the target or publishing a stale backup, cleans up temporary files, logs an operator-visible warning with recovery guidance (`ralph --regenerate-config`), and raises `AgentsFileConflictError`. The replacement preserves the file's permission bits, and a newly created file gets mode `0644`. `ralph --regenerate-config` also prints a summary with the number of config files it regenerated and the number of `.bak` backups it saved. `ralph --init` additionally enables detected agent CLIs by promoting their `[inactive_agents.<name>]` block to `[agents.<name>]` in the agents configuration file; an agent whose promotion would make the candidate document invalid TOML is skipped with a warning naming the agent, while the remaining valid promotions are applied.
- **Corrupt TOML resilience and recovery**: If `ralph-workflow-agents.toml` contains syntax errors, invalid UTF-8 bytes, or schema validation issues, the failure is treated non-fatally at runtime. Ralph Workflow logs a deduplicated `WARNING` naming the file, the parsing or validation failure (with line and column numbers when available), and the recovery command `ralph --regenerate-config`; it leaves the corrupted file on disk untouched and safely falls back to built-in agent defaults so pipeline runs and rebase resolutions continue without interruption. To restore a known-good configuration baseline, run the recovery command:

```bash
ralph --regenerate-config
```

This backs up the invalid file to `ralph-workflow-agents.toml.bak` and restores the bundled agents configuration.

### Strict fail-loud files

Authoritative files never fall back to defaults and fail immediately upon syntax or schema errors:

- **`ralph-workflow.toml`**: The main configuration file across all scopes (global `~/.config/ralph-workflow.toml`, project-local `.agent/ralph-workflow.toml`, and worktree-propagated copies) remains strictly required with no built-in default fallback. TOML syntax errors, invalid UTF-8 byte decoding issues, and filesystem I/O errors raise `ConfigTomlError` with structured What/Why/Fix diagnostics, whereas schema validation errors encountered during merged configuration loading exit with `SystemExit` (via CLI error exit) after logging the formatted validation failure.
- **Shipped bundled package data**: Default configuration templates shipped inside the package (`ralph/policy/defaults/ralph-workflow.toml`, `ralph/policy/defaults/ralph-workflow-local.toml`, `ralph/policy/defaults/ralph-workflow-agents.toml`, `ralph/policy/defaults/agents.toml`, `ralph/policy/defaults/mcp.toml`, `ralph/policy/defaults/pipeline.toml`, and `ralph/policy/defaults/artifacts.toml`) are internal code and distribution assets, not user configuration. Corruption in shipped package data indicates a packaging defect and fails loudly. The test suite's real-config guard snapshot covers the bundled agents template across all runs (including those specifying explicit guarded directories) to prevent accidental test mutation.
- **Third-party tool configurations**: External configuration files such as `~/.codex/config.toml` belong to third-party tools rather than Ralph Workflow. Ralph Workflow does not silently replace corrupted third-party configurations with defaults; it fails loudly (`CodexConfigError`) to avoid executing with unintended providers or credentials.

### Aggregated validation with `ralph --check-config`

Validating configuration with `ralph --check-config` (and `ralph --diagnose`) operates in strict aggregation mode:

```bash
ralph --check-config
```

Instead of halting at the first broken file (fail-fast), `ralph --check-config` evaluates every configuration file across all layers—`ralph-workflow.toml`, agent definitions, policy TOMLs, artifact contracts, and global/local MCP definitions. It reports an aggregated summary of every broken file—including unreadable, parse-invalid, and schema-invalid optional files—before exiting non-zero. This allows operators to identify and resolve all configuration errors at once.

## Environment variables

Ralph Workflow honours a small set of environment variables. These are inputs to the engine, not extensions of the 75-second combined test budget.

### Pro integration contract

The Pro↔Ralph Workflow contract uses exactly three engine-facing variables (see `ralph/pro_support/env.py`):

| Variable | Purpose |
|----------|---------|
| `PROMPT_PATH` | Absolute or relative path to the operator-authored run spec. When set, Ralph Workflow prefers this over `<workspace>/PROMPT.md`. This is the canonical way to point the engine at a non-default prompt file. |
| `RALPH_WORKFLOW_PRO` | Non-empty truthy marker that the engine is running as a Ralph Workflow Pro subprocess. |
| `RALPH_WORKSPACE` | Absolute or relative path to the workspace root. When set, Ralph Workflow prefers this over the current working directory when resolving the workspace scope. |

### Operator/runtime variables

| Variable | Purpose |
|----------|---------|
| `RALPH_AGY_BINARY` | Path to a custom `agy` executable, or to the deterministic mock at `tests/_support/mock_agy.sh` for CI. See [CLI Reference](cli.md) and [Agent Compatibility](agent-compatibility.md). |
| `RALPH_CURSOR_BINARY` | Path to a custom `agent` executable (Cursor Agent CLI). The override points at a real wrapper, alternate live binary, or an operator-wired test stub. There is no bundled mock for Cursor (unlike AGY). See [CLI Reference](cli.md) and [Agent Compatibility](agent-compatibility.md). |
| `RALPH_INLINE_SKILLS_DIR` | Directory whose skill files are inlined into prompts through `SKILLS_INLINE_CONTENT` instead of relying on the installed artifact skills. See [Getting Started](getting-started.md). |
| `RALPH_DISABLE_SKILL_UPDATES` | Turns off every skill-update network request. Set it to `1`, `true`, `yes`, or `on` to disable the once-daily universal-skill release check; see [Skills](#skills). |
| `XDG_CONFIG_HOME` | When set, Ralph Workflow places the user-global config at `$XDG_CONFIG_HOME/ralph-workflow.toml` instead of `~/.config/ralph-workflow.toml`. |

### Test-only timeout variables

| Variable | Purpose |
|----------|---------|
| `RALPH_PYTEST_TEST_TIMEOUT_SECONDS` | Per-test timeout passed by the `ralph.verify_timeout` wrapper. |
| `RALPH_PYTEST_SUITE_TIMEOUT_SECONDS` | Per-suite invocation timeout passed by the `ralph.verify_timeout` wrapper. |

These timeout variables are set by the test harness; they do **not** extend the 75-second combined budget enforced by `make verify`. See [Verification Model](concepts.md#verification-model) for the non-circumvention rule.

## Common settings in `ralph-workflow.toml`

The main config file is `~/.config/ralph-workflow.toml`, with optional project-level overrides in `.agent/ralph-workflow.toml`.

Telemetry identity is stored separately at `~/.config/ralph-workflow-user.ini`.
That path is intentionally independent of `XDG_CONFIG_HOME`, so terminal
applications that use different XDG environments still share one persistent
random identifier. If an older `$XDG_CONFIG_HOME/ralph-workflow-user.ini`
exists, Ralph Workflow migrates its valid identifier to the canonical path on
first use. The file contains no name, email, host, repository, or prompt data.

### `[general]`

Core workflow settings: verbosity, git identity, retry behavior, and liveness limits. See `ralph/policy/defaults/ralph-workflow.toml` for the canonical defaults.

| Key | Default | Description |
|-----|---------|-------------|
| `verbosity` | `2` | Output verbosity: 0=quiet, 1=normal, 2=verbose, 3=full, 4=debug |
| `telemetry_enabled` | `true` | Anonymous metadata-only telemetry is enabled by default. Set to `false` to opt out from user-global or project-local `ralph-workflow.toml`. |
| `git_user_name` | (from git config) | Git author name for commits |
| `git_user_email` | (from git config) | Git author email for commits |
| `auto_integrate_enabled` | `true` | Local integration is on by default. Set to `false` to prevent new integrations. An existing owned transaction still recovers and finishes its landing before ordinary work resumes. |
| `auto_integrate_target` | `"main"` | Local mainline branch used verbatim. It must be non-empty; if the branch is absent, the step records a skip. |
| `auto_integrate_remote_enabled` | `true` when the remote exists | Enables remote freshness checks and publication when the configured remote exists. Automated pushes skip the local `pre-push` hook. Server-side checks still apply. Set `false` for local-only operation. |
| `auto_integrate_remote` | `"origin"` | Configured remote used when remote synchronization is enabled. It must be non-empty; an unavailable remote records a local-only outcome while integration continues. |
| `auto_integrate_remote_interval_seconds` | `0.0` | Non-negative seconds between freshness probes. `0.0` fetches at every seam; a positive interval records suppressed probes as unverified. The periodic catch-up ticker fetches at most once per this interval (`0.0` keeps its 300 s default), and still applies an already-fetched remote tip on every tick; see the remote sync contract in [Remote Sync](../agents/remote-sync.md). |
| `auto_integrate_reclaim_target_worktree` | `true` | Snapshot and reset only the worktree owning the target branch when its dirty state blocks an advance. Set `false` to retain refuse-and-retry behavior. |
| `auto_integrate_last_resort_wait_seconds` | `600.0` | Seconds the cleanup ladder waits before the last-resort restart is allowed. The wait starts when every agent in both pools is on cooldown, is measured from durable timestamps so a process restart neither resets nor skips it, and ends as soon as an agent becomes eligible. It is a floor, not a target. Accepted range `0.0`–`86400.0`; `0.0` removes the floor. |
| `max_retries` | `3` | Max retries per agent attempt when synthesized from the main config |
| `retry_delay_ms` | `1000` | Base delay between retries |
| `backoff_multiplier` | `2.0` | Exponential backoff multiplier |
| `max_backoff_ms` | `60000` | Maximum retry backoff delay |
| `max_cycles` | `3` | Maximum full fallback cycles through a drain |
| `agent_idle_timeout_seconds` | `300.0` | Max idle seconds before a stalled agent is terminated |
| `agent_idle_activity_evidence_ttl_seconds` | `30.0` | Per-channel activity TTL: while any non-stdout channel is fresher than this, the `NO_OUTPUT_DEADLINE` fire is deferred and the watchdog returns `CONTINUE`. Set to `0.0` to opt out and count stdout-only activity. |
| `agent_workspace_change_weights` | `{ source = 1.0 }` | Per-kind workspace file-change weights used by the activity-aware watchdog. Operators who want log-file activity counted can opt in with `agent_workspace_change_weights = { source = 1.0, log = 1.0 }`. See [Watchdogs and Timeouts](concepts.md#watchdogs). |
| `agent_max_consecutive_unproductive` | `3` | Maximum consecutive unproductive attempts (attempts that end without an accepted artifact) by the same agent in a phase before the agent enters cooldown and the chain falls over to the next candidate; minimum 1. A workspace change resets this counter. |
| `agent_max_total_unproductive` | `9` | Maximum total unproductive attempts by an agent in a phase, counted with or without a workspace change, before the agent enters an `unproductive_limit` cooldown and is retried once it expires; minimum 1. The limit still applies to an agent that keeps changing files without ever producing the artifact. |

These two keys are the complete agent-failure surface. The agent failure ledger is their single owner: reaching either limit starts an `unproductive_limit` cooldown, and no other counter or cap decides that an agent retries or cools down. An agent is either on cooldown or available. An attempt that ends with a valid artifact clears the agent's history. The cooldown that follows either limit is fixed and is not configurable in `ralph-workflow.toml`; see [Recovery](recovery.md#unproductive-agent-bounds-agentfailureledger) for the bounds and the cooldown behaviour.

### Rejected agent-failure settings

Three settings are rejected instead of being ignored:

- `agent_max_same_shape_resumes`
- `agent_max_broken_agent_same_shape_resumes`
- `in_session_retry_escalation_limit`

A `[general]` table that still carries one of them fails validation with the setting name and the migration hint:

```
general: Value error, Configuration setting(s) ['agent_max_same_shape_resumes'] have been removed. Use 'agent_max_consecutive_unproductive' and 'agent_max_total_unproductive' instead.
```

There is no alias for these keys. To fix the configuration, delete the rejected key and express the intent with `agent_max_consecutive_unproductive` and `agent_max_total_unproductive` in `[general]`, then validate the file:

```bash
ralph --check-config
```

### `[conflict_resolution]`

Use this section to tune **routing limits** for merge and rebase conflict resolution. Idle and waiting status intervals come from `[general]` (`agent_idle_timeout_seconds`, `agent_waiting_status_interval_seconds`), the same keys every other phase uses.

| Key | Default | Valid values | Effect |
|-----|---------|--------------|--------|
| `max_rounds_per_stop` | `3` | integer `>= 1` | Resolution ROUNDS allowed for one merge or paused rebase stop. A round spends the bound chain -- each live candidate gets one turn, plus the chain's `max_retries` on a transient failure -- and a later round starts at the candidate after the last one tried, wrapping to the head of the chain once every candidate has had a turn. The worst-case invocations for one stop are therefore `max_rounds_per_stop x live candidates x max_retries`, not `max_rounds_per_stop`. |
| `max_rebase_conflict_stops` | `10` | integer `>= 1` | Paused rebase stops that Ralph Workflow may route through resolution. |
| `max_fallback_agents` | `2` | integer `>= 1` | Retained for compatibility. It does **not** truncate the bound chain. How many agents run, and in what order, is the `rebase_conflict_resolution` chain in `agents.toml`. A one-agent chain is warned at load because this phase then has no fallback. |
| `gitlink_policy.pointer_preference` | `"vendor-immutable"` | `"ours"`, `"theirs"` or `"vendor-immutable"` | Which side of a submodule (gitlink) conflict wins. `vendor-immutable` prefers the side unchanged from the merge base, then `ours`, then `theirs`. The selected pointer, the base/ours/theirs SHAs and the alternatives considered are recorded, and the conflict is completed in place without invoking a resolver agent. |

The `max_consecutive_resolver_attempts`, `inactivity_timeout_seconds`, and `status_interval_seconds` settings are rejected; use `agent_max_consecutive_unproductive` and `agent_max_total_unproductive` for eligibility, and `agent_idle_timeout_seconds` / `agent_waiting_status_interval_seconds` in `[general]` for timing. Eligibility limits are enforced by the agent failure ledger, which is the single owner of resolver eligibility: the recorded conflict count is repository bookkeeping and never suppresses an agent.

No elapsed-time cap can stop active conflict work: an active resolver is supervised by the shared watchdog's inactivity window from `[general]`, and the agent-failure ledger owns when a resolver may run again.

The `rebase_conflict_resolution` drain binds the `rebase_conflict_resolution` chain in `agents.toml`. Its bundled default is `claude`, with `max_retries = 2` and `retry_delay_ms = 1000`. The chain alone owns ordered candidates, retries, backoff, and fallover; add fallback agents to that chain when needed. `max_fallback_agents` is compatibility-only and cannot narrow the chain. A one-agent chain is valid but produces a configuration-load warning because no fallback remains.

If your configuration declares its own agent chains but no `rebase_conflict_resolution` chain, the resolver follows your `development` chain rather than the bundled default; declare `[agent_chains.rebase_conflict_resolution]` to choose resolvers explicitly. Every path that invokes a resolver (conflict resolution, retained-integration diagnosis, pending-commit repair) shares one cooldown ledger for the run. The resolver is an ordinary pipeline invocation: it is launched through the registered conflict-resolution runner and uses the pipeline's own recovery controller, so it carries no cooldown rule of its own. A resolver that exits without a verified result gets an exponentially growing cooldown, longer when the failure is a recognised quota or auth error, and is not called again until the cooldown elapses. While every resolver is cooling down, Ralph Workflow waits and spends no repair attempt.

Rebase, endpoint merge, and remote reconciliation share one conflict identity and repeat contract, keyed by feature tip, target tip, conflicted paths, stage OIDs, and a `scope` of `feature` or `remote`. An exhausted feature budget does not suppress a distinct remote conflict. After an unchanged failed identity, Ralph Workflow suppresses repeated resolution instead of starting another rebase or silently re-invoking the same resolver; the terminal record names the suppression and the `complete_in_place` resume point.

## Skills

Ralph Workflow installs two kinds of skills.

**Artifact skills** describe how to produce one of the pipeline's artifact
types. They ship with Ralph Workflow, are installed into the **project
scope**, and follow the pipeline's artifact types automatically: adding an
artifact type adds its skill, and each artifact type carries at most one
skill.

**Universal skills** are four — `test-driven-development`,
`systematic-debugging`, and `verification-before-completion` (from
`obra/superpowers`), and `antislop` (from `miqdadbadjuber/anti-slop`) — fetched
from their respective upstreams at **release versions** (never a moving branch)
and installed **user-global**. They are never committed into your project, so
upstream changes never dirty your git tree. The two upstreams and why
Ralph Workflow trusts them are stated in [Trust](#trust).

### User-global skill roots

Ralph Workflow installs the universal skills into each supported agent's
documented user-global skill directory. The canonical Ralph-managed install is
`~/.claude/skills`; other roots hold a link to the canonical copy, or a copy of
it on filesystems without symlinks.

| Agent | Root id | User-global skill root | How the agent reads it | Source |
|---|---|---|---|---|
| Claude Code | `claude` (canonical) | `~/.claude/skills` | reads it directly; this is where Ralph Workflow installs | <https://code.claude.com/docs/en/skills> |
| OpenAI Codex | `codex-agents` | `$HOME/.agents/skills` | current Codex discovery root; reads it directly | <https://learn.chatgpt.com/docs/build-skills> |
| OpenAI Codex | `codex` | `~/.codex/skills` | legacy installer root; current Codex does not discover skills there, so Ralph Workflow registers it only for the official built-in installer | <https://github.com/openai/codex/blob/main/codex-rs/skills/src/assets/samples/skill-installer/SKILL.md> |
| OpenCode | `opencode` | `~/.config/opencode/skills` | reads it directly | <https://opencode.ai/docs/skills/> |
| OpenCode | `claude` / `codex-agents` compatibility roots | `~/.claude/skills`, `~/.agents/skills` | reads both compatibility roots | <https://opencode.ai/docs/skills/> |
| Antigravity | `agy-config` | `~/.gemini/config/skills/<folder>/SKILL.md` | shared root; the App, the CLI, and the IDE read it | <https://antigravity.google/docs/skills/>, <https://antigravity.google/docs/customization-discovery/> |
| Antigravity | `agy` | `~/.gemini/antigravity-cli/skills` | Antigravity CLI root; the App and the IDE read `~/.gemini/config/skills` instead | <https://antigravity.google/docs/skills/> |

Antigravity's optional CLI-only root `~/.gemini/skills` and its legacy IDE root
`~/.gemini/antigravity/skills` are not registered: the shared root
`~/.gemini/config/skills` and the CLI root `~/.gemini/antigravity-cli/skills`
already cover where the App, the IDE, and the CLI look for skills.

The source column names the page each path was taken from; the paths were last
verified on 2026-11-13. A root id names a skill directory, not an agent. All
four agents support description-based autonomous discovery and explicit skill
invocation. An `agy` invocation runs with a private `HOME`, and Ralph Workflow
projects `.gemini/config/skills` relative to the home directory into that
private home. The installed universal skills and their companion files
therefore stay on the invocation's skill path while the operator's own
configuration stays isolated — see
[Agent Compatibility](agent-compatibility.md#agy).

Pi is the one supported agent with no user-global skill location: pi.dev
documents no skill-discovery directory per
<https://pi.dev/docs/latest/usage>, so Ralph Workflow creates no user-global
install target for it and writes no `.pi/skills/` directory. Pi sessions
receive skills through the per-invocation `--skill <path>` flag, and the
project scope still gets the shared `.agents/skills` root.

### `[skills]`

In the user-global `~/.config/ralph-workflow.toml`:

```toml
[skills]
universal_updates_enabled = true
```

| Key | Default | Description |
|-----|---------|-------------|
| `universal_updates_enabled` | `true` | Set to `false` to disable every skill-update network request. |

### Update cadence

The release check runs at the start of a run, at most once per day, as a
background attempt, so it never fails a run or noticeably slows one. An
offline, rate-limited, slow, or malformed upstream leaves the installed skills
exactly as they are and is retried later. There is no bundled copy of the
universal skills, so nothing can go stale; a machine that is never online
simply has no universal skills, while the artifact skills still work.

What the check has to say without asking anything of you, such as "up to date" or
"attempted within the last 24 h", is one INFO line. A problem is a warning.

The artifact skills that ship with Ralph Workflow have a copy in the project,
which a start updates and commits itself, and a copy in your home folder, which a
start leaves alone. If the home copies are missing or older than the installed
version, a start says so once per version and home folder. `ralph
--force-init-skills` updates them, and `ralph --diagnose` always shows the state.

A project or home folder can be used by two versions of Ralph Workflow. The
`.ralph-managed.json` beside each artifact skill therefore records a
`text_number`, which goes up with every change of that skill. A version that finds
a higher number than its own leaves the skill as it is, makes no commit, and says
so in one line. Update that version, or run `ralph --force-init-skills` with it to
replace the newer skills. Two cases are not covered: version 0.9.35 and older do not
know the number and still write their own text, and two builds from separate
branches that changed the same skill can have the same number and still replace each
other's text.

A publication that reaches only some user-global roots reports itself as
incomplete. A later run restores the missing skill, with its companion files,
from the installed copy, without fetching the release archive again. A skill
you own at that root is preserved and reported instead.

### Kill switches

Two independent switches disable **all** skill-update network activity. When
either one is off, Ralph Workflow makes no skill-related network requests.

| Switch | Where | Default |
|--------|-------|---------|
| `universal_updates_enabled = false` | `[skills]` in `~/.config/ralph-workflow.toml` (or `$XDG_CONFIG_HOME/ralph-workflow.toml`) | `true` |
| `RALPH_DISABLE_SKILL_UPDATES` | Environment variable, set to `1`, `true`, `yes`, or `on` | unset |

Either switch alone is enough — they do not depend on each other. An
unreadable or malformed config file never silences the updater: the config
side fails open, so the updates stay enabled unless the key is explicitly
`false`.

### Update safety

The updater has hard-coded allowed origins and fetches release tags only:

| Upstream | Purpose | URL |
|---|---|---|
| `obra/superpowers` | Release check | `https://api.github.com/repos/obra/superpowers/releases/latest` |
| `obra/superpowers` | Archive | `https://codeload.github.com/obra/superpowers/tar.gz/refs/tags/<tag>` |
| `miqdadbadjuber/anti-slop` | Release check | `https://api.github.com/repos/miqdadbadjuber/anti-slop/releases/latest` |
| `miqdadbadjuber/anti-slop` | Archive | `https://codeload.github.com/miqdadbadjuber/anti-slop/tar.gz/refs/tags/<tag>` |

The bounds on what those requests may deliver are listed in
[Trust](#trust).

### Trust

The upstream skill text enters the agent's context, so Ralph Workflow fetches
from two reputable, actively maintained, MIT-licensed upstreams at release
tags only, and never from arbitrary sources:

- **`obra/superpowers`** (MIT license, release-tagged): the upstream for three
  of the four universal skills (`test-driven-development`,
  `systematic-debugging`, and `verification-before-completion`).
- **`miqdadbadjuber/anti-slop`** (MIT license, release-tagged): the upstream for
  the fourth, the core `antislop` skill. A second upstream is a deliberate,
  named exception to the single-upstream rule, so it gets the same bounds as
  the first — not looser ones — and the same once-daily release check and the
  same kill switches.

Both upstreams are trusted for one reason: their release-tagged skill text
reaches your agent as prompt context. The anti-slop skill is installed by
default, user-global, with its companion files, on the first online run. The
anti-slop project also ships an npm installer; Ralph Workflow never runs
`npx antislop-ai`, `npx skills`, or any other package-manager command, installs
no agent plugin, and never edits an agent entry file such as `CLAUDE.md` or
`AGENTS.md`. The skills arrive as files in the user-global skill roots, like
the other three.

Ralph Workflow reads both upstreams inside fixed bounds:

- Release versions only. The updater resolves a release tag and fetches
  that tag's archive, never the moving `main` branch.
- Size caps. The release check, the archive download, every single file,
  and the total extracted payload each carry their own cap.
- An allowlist of file types. A member with any other extension refuses
  the whole release instead of installing part of it.
- No writes outside the skill directories. The updater touches only the
  user-global skill roots and its own updater state, and never writes into
  your project.

A skill the user has edited is preserved and reported, never overwritten.

### Symbolic links in skill folders

Ralph Workflow never writes through a symbolic link to one of its skills. This
also holds for `--force-init-skills`:

- A skill folder, its `SKILL.md`, or its `.ralph-managed.json` that is a link
  counts as yours. Ralph Workflow names it once at a start and leaves it as it
  is, so it can become older than the version in use. To get the shipped skill
  back, delete the link and start again.
- A linked `metadata.json` is not written either.
- Several skill roots may be the same folder, for example `.claude/skills` as a
  link to `.opencode/skills`. The skills are then installed there once.
- Skills that link to themselves or to each other hold nothing. Ralph Workflow
  installs them again.
- A project skill root that leads out of the project is not used. In the home
  folder a root may be a link, for example to a folder with your dotfiles.
  Ralph Workflow keeps its own skills there up to date and touches no others.

In the other skill roots Ralph Workflow sets links to its main copy itself. It
points such a link to the main copy again if it leads to another copy that
Ralph Workflow installed.

Only one process at a time changes the skill folders. A start that finds
another one at work on them leaves them as they are and goes on with the run.
`--force-init-skills` waits up to 10 seconds and then reports
`skills-busy-in-another-run`; run it again.

### Policy versus skills

Policy states the rules; skills hold the technique. When they conflict,
policy wins.

### Retired default skills

On the first run after upgrading, Ralph Workflow removes the default skills it
manages — in the project scope, in sibling agent locations, and user-global —
and only those it manages. You are free to add your own skills to those
directories: Ralph Workflow never touches a skill it does not manage, so
user-owned and user-edited skills are untouched. Project-level removals land in
the usual single automatic skill-sync commit.

## Auto-integration

Auto-integration keeps a feature branch and its configured local mainline in
lockstep. It runs at five seams: startup, commit, phase boundary, parallel
worker startup/boundary, and the Ralph-managed parallel fan-out join.

Integration rebases the feature onto the target, falls back to an endpoint
merge when resolution fails, and fast-forwards the target to the resulting
feature tip. Planning waits until both committed tips are synchronized.
Right before a phase with the role `execution` starts its agent or its parallel
workers, as planning and development do, a branch without commits of its own moves
to the newest local target. This step never contacts the
remote and leaves local files alone that the target also changed. Analysis phases,
planning analysis included, start without it.
An unsuccessful landing raises a critical log and transcript alarm, saves
recovery state, and retries instead of terminating the pipeline.

When the feature is ahead of the target and not behind it, the committed
commits land while the worktree has uncommitted tracked changes: the target is
fast-forwarded to the feature tip and pushed without a rebase, and the
uncommitted changes are not touched. When the target has moved ahead, the
rebase waits for a clean worktree, the integration records a skip, and one
INFO line per new state says `<n> committed commits wait for a clean worktree
to rebase onto <target>`. A push that fails because the remote is unreachable
or times out is retried after 1, 2, 4, 8 and 16 seconds with a WARNING for
each retry; if it still fails, every following seam pushes again.

The publication gate is advisory and never blocks, delays or holds a landing
or a push. The gate is the command declared by the project policy fact
`RALPH-FACT: authoritative_verify_command:` in
`docs/ralph-workflow-policy/verification-policy.md` (for this repository,
`make -C ralph-workflow verify`). After a landing from a clean worktree, it
runs in the run's worktree on the landed tree, bounded at 30 minutes, and its
result is recorded in `.agent/publication_gate.json` against that tree SHA, so
a new tree runs it again. The complete output, without colour codes and with
recognised credentials redacted, is kept in `.agent/publication_gate/output.log`
(at most 10 MiB; a longer output loses its middle, which is marked). That
directory ignores itself in Git, so the output never enters a commit. A landing
made while the worktree has uncommitted changes, or while Ralph Workflow has set
unfinished work aside for a policy landing, does not run the gate. A line in the
log then names the commit that has not been checked and says that the gate runs
with the next integrated commit.
A landing that contains nothing but the skill update Ralph Workflow committed at
the start of the run leaves the gate out for now, if the same command last passed
on exactly the files before that update. An INFO line says so. The gate record
stays as it is, so nothing counts as passed on the new files, and the gate runs
after the next landing, also if that is another skill update. If it is red then,
its message names the skill update as one of the changes since the last pass.
A red gate, or a timeout, routes the run back to
the development loop with the gate output as its retry feedback, through the
analysis loopback the policy already declares, at most five times until the gate
passes again, whatever fails in between. Such a round uses up none of the analyses
that `loop_counters` allows, because no analysis ran. With the bundled limits (five
analyses, five red rounds in a row), a cycle takes at most 36 development rounds to
its final commit, if no agent fails, and the time limit of the cycle usually ends it
earlier.
When the verify command passes, Ralph Workflow notes the commit in the shared Git
directory, so the repository's other worktrees know of it. In a worktree where
the command has not passed yet, a red gate goes back to development once if the
command passed on an ancestor of the landed commit: the failures are newer than
that pass. It goes back only once, because the cause may also be the worktree
itself, such as a missing package. It does not go back if the command passed
elsewhere on the same commit.
A verify command without such a pass sends nothing back,
because new failures cannot be told from old ones. The warning at the landing
says so, and every planning prompt then names the failed steps and the output
file, whatever the tree, and asks for the repair of what the run's own work
caused, not for a mass clean-up. It stays until the command passes or changes, also
after a run that was killed, reached a time limit or could not start. A new
worktree without a pass, or a gate record that cannot be read, counts as not
passed yet.
The feedback names the failed step, the lines around it and the output file.
When nothing but a time limit went wrong (exit code 124, or an output that says
that a limit was reached and shows no other failure), the feedback names the
limit, the time of the last pass, the CPU pressure, the slowest steps, the steps
that reported in the last pass but not now if the step names are comparable, and
the rounds left. When a time limit and another failure come together, it still
names the limit, the last pass and the CPU pressure. A hung test is suggested only when Ralph Workflow's own limit stopped the gate or it ran ten times as
long as the last pass. After the fifth round the run moves on with a
warning, and planning is told that the gate is red or too slow. When the verify
command changes, the count restarts and the new command counts as not passed
yet. A new Ralph Workflow run with the same command continues the count.
While rounds are left, a planning prompt says in a few lines that the gate is red
and why only if the checked-out tree is the one the gate found red.
The development analysis is told the gate's last result if the gate ran on exactly
the tree under review, with no changed or untracked files before and after the
run (ignored files do not count) and none now: passed, failed, ended at a time
limit without a failed check, or not passed for an unclear reason, with the
duration, the named failures and the output file. After a pass it is asked not to repeat the full command, and that a
repeat cut off by a time limit alone is no reason to request changes. Otherwise
the prompt says that there is no confirmed result for this tree; without a readable record
it says nothing. The analysis still decides by itself.
A project whose policy declares no resolved verify command publishes the same
way, and policy readiness says once at the start of the run that there is no
project check; a value of `none` or `RALPH-PENDING` counts as undeclared. A
declared value that is not a runnable shell command, such as
`make verify (runs the checks)`, is never cut down to a guess: the gate does not
run, every landing logs that, every phase close shows `project check did not
run: …`, and every planning prompt asks for the repair of that line, whatever
the tree. Policy readiness refuses the value at a fresh start or when a run
resumes in its entry phase; a run resumed in the middle of a cycle only shows
the notice. Write the bare command, or put the command in backticks. Gate runs from every Ralph Workflow
process on the host share a limiter: a file-lock semaphore in
`$XDG_RUNTIME_DIR/ralph-workflow/publication-gate-slots` (or
`$XDG_STATE_HOME/ralph-workflow/publication-gate-slots`, overridable with
`RALPH_PUBLICATION_GATE_SLOT_DIR`) with `RALPH_PUBLICATION_GATE_SLOTS` slots,
by default one per 16 CPU cores and at least one. A gate that waits for a slot
logs once and waits for at most 30 minutes; without a slot it is re-tried after
the next landing and never counted as a failure. Once
the command has passed in a checkout, every red run there goes back to
development, at most five times until the next pass. No time or budget marker in
the output clears it. If the command has never passed in the checkout, a red run
is only told to planning, except that one goes back once when the command passed
on an earlier commit in another worktree. The output decides the wording alone:

- **too slow**: the command hit its own time limit, or every step that failed was
  cut off at its limit, and no other failure was seen. A step that was cut off may
  still hold a failure.
- **unproven**: the run ended early, or it failed although every step it reported
  passed, and Ralph Workflow cannot tell from the output whether a check failed.
- **red**: everything else.

For the first two, development is told which steps passed, which were cut off and
after how many seconds, how long the last pass took and how high the CPU pressure
was. Instead of repeating the full gate, it is told to run each step that was cut
off once on its own, and, if they pass alone but not together, to find out what
they compete for. If a memory limit of the run's process group was reached and the
run waited for memory for a relevant time, every notice also names the seconds and
the limit.
If the next commit phase then ends on the same tree without uncommitted changes
or new files that git does not ignore,
the gate runs once more, also when there was nothing to commit. A pass clears the
result and resets the five rounds; another red run goes back as the next round. A
result with a recognised failure is not repeated on an unchanged tree.

A run that is stopped from outside (SIGTERM, SIGINT, SIGHUP or SIGKILL) or prints
`[verify] CANCELLED` has no result if its output shows no sign of a failure. The
gate then runs again after the next landing. The third such run in a row counts
as unproven and is handled like any other red run. A command that crashes, for
example with a segmentation fault, has failed. So has a command whose shell or
`make` turns the signal into an exit code such as 143, 137 or 2: Ralph Workflow sees only
the code.

Interrupted
operations retain their durable record and backup refs until recovery succeeds.

An interrupted conflict-resolution record routes back to the configured
resolution chain before ordinary phase dispatch. When a paused rebase's
unmerged index set is empty, the pipeline finishes the stop itself: it stages
the resolved files and runs `git rebase --continue`, without consulting the
resolution chain, the retry gate or an agent. If git was killed while it began a
rebase, its branch has not moved yet, but files in the worktree can be missing or be
those of the target. Ralph Workflow never continues such a rebase. If its own record
shows that it began the rebase, it puts the files back as they were and starts
afresh; what it replaces is kept for at least 90 days under
`refs/ralph-kept/half-rebase/`. It does this only if every file that differs between
the two branches is missing or is exactly what git writes there, or the beginning of
it. A lock file the killed git left in this worktree is removed only if it is older
than the start of Ralph Workflow, no git program works there, and it stays unchanged
for two seconds; otherwise the message names it. Of a program with another name that
writes to git's index, such as an editor, Ralph Workflow only notices that the lock
changes. If a file differs, or somebody else began the rebase, nothing is changed,
no agent starts, and a message names the way out. A rebase that had changed nothing
yet is simply ended.

If git was killed later, while it applied a commit, `git rebase --continue` can leave
that commit out without a word. Ralph Workflow notices this. In its own rebase it puts
the files of that commit back, after keeping what it found under
`refs/ralph-kept/half-applied/`, and lets git apply the commit again. If git had
finished the rebase and only its folder was left, Ralph Workflow first checks that
every commit came along and then ends the rebase. If git was stopped between two
commits, Ralph Workflow goes on with the rebase by itself.

Before each landing, every commit the branch had before the rebase must be accounted
for: it is in the new history, its change is already in the target, or its conflict was
resolved to nothing. Its author and message must be unchanged. Otherwise nothing lands,
and one message names the commit and the command that brings it back.
`git commit --allow-empty -C <commit>` leaves a commit out for good. A backup of the branch is deleted only after the
same check; if a commit is missing, the old branch stays for at least 90 days under
`refs/ralph-kept/left-out/`.

Recovery continues the owned
operation using its recorded target. A completed rebase must be verified and
its record advanced to landing; a retained resolution flag alone must not keep
planning in a retry loop. Planning resumes only after the target fast-forward
succeeds.
An outstanding integration record remains blocking even when Git reports a
clean worktree. A successful commit, including an empty commit, is not retried
because its subsequent integration needs recovery. Ralph Workflow preserves
the phase result and resumes integration before dispatching the next phase.
If the target advances before landing, recovery retains the same obligation
and reintegrates against the moved target under its existing worktree lease.
Missing targets and failed ancestry queries retain ownership and block ordinary
dispatch. Reintegration waits when the feature tip has changed or unfinished
edits would make it unsafe. Disabling new integration does not abandon a
retained landing. Standalone commit generation runs this recovery boundary too;
see [commit-message helpers](cli.md#commit-message-helpers).
Missing completion evidence reaches a supervised inspection agent. Its success
does not authorize publication: recovery still requires Git proof, and changed
protected evidence remains blocked until the original evidence is restored.

If Git rejects the commit after merge conflicts are resolved, Ralph Workflow
retains the resolved index and merge parents and reports Git's failure reason.
Recovery retries that commit without repeating completed conflict resolution
and hands persistent blockers to the configured resolution agent chain.
It verifies the saved tree and parents before allowing the target to advance;
changed or unreadable evidence keeps publication blocked and the work retained.
A crash after commit is recovered by verifying the completed commit and
continuing the target fast-forward.
The same recovery ownership protects a verified rebase stop whose
`git rebase --continue` fails. Repair agents receive the command diagnostic;
required source corrections must declare their paths and pass fresh index,
conflict, and parent verification before the normal Git checks run again.
Existing unfinished edits are excluded from those corrections.

When paused rebase conflict resolution or auto-integration cannot proceed because
a configuration file is malformed (such as syntax errors in `.agent/ralph-workflow.toml`
or workspace context), the resolver terminates with a non-charged `CONFIG_FAILURE`
cause. This failure does not debit the agent's conflict-attempt budget or increment
`merge_commit_repair_attempts`. Ralph Workflow enters a non-busy waiting state
displaying the exact unreadable file and actionable remediation (`fix <path> then run ralph --check-config`).
While waiting, Ralph Workflow monitors the failing file: once repaired on disk,
the paused rebase is retried automatically without requiring a process restart.
Automatic retries are bounded to execute at most once per distinct file
fingerprint (SHA-256 hash of file contents), preventing tight retry loops or
CPU spinning during active editing.

When an integration or paused rebase conflict resolution is retained, subsequent
process invocations enforce a durable continuation retry gate across processes.
If conflict identity, eligible resolver agents, and configuration files are
unchanged, continuation resolution is suppressed to avoid repeated execution
and critical log flooding. Operators can force immediate re-entry into the
retained resolution flow at any time by running `ralph --retry` (or
`ralph --retry-integration`). This bypasses the retry gate for exactly one
attempt. If the failure stemmed from configuration issues, running
`ralph --check-config` validates the repaired files before retrying.

Interrupted target reconciliation also retains partial resolver edits in the
worktree that owns the target branch. Recovery resumes that operation before
starting feature integration; it does not abort completed resolution work to
restart the same remote conflict.

Ralph Workflow does not stash unfinished edits or sweep them into preservation commits.
Dirty files that Git refuses to merge remain intact. When additional pending
work blocks integration, recovery uses the configured commit-review and commit
phases before retrying planning synchronization. Repeated identical integration failures
yield to a retry cooldown instead of exhausting the resolver budget in a tight loop.
Crash recovery uses
`git reset --keep`, which refuses to overwrite local edits. A verified conflict
resolution may accept the target version of a file. Once Git proves the
integration finished and the feature contains the target, Ralph Workflow
fast-forwards the target to the resulting feature tip.

It never force-pushes or pushes a feature branch. Local integration is on by
default. Ralph Workflow refreshes the configured
remote at every seam when it exists; set `auto_integrate_remote_enabled = false`
for local-only operation, or set a positive interval to throttle probes.

With remote sync on, the local target follows the remote. The commit seam
(including a run on the target branch itself), startup recovery and the
background catch-up ticker each fast-forward the local target to the remote tip
when that is a true fast-forward. A checked-out target moves through its own
worktree. The ticker fetches at most every five minutes and applies an
already-fetched remote tip on every tick. A dirty checkout of the target, or a
diverged target whose reconciliation conflicts, is left untouched and retried
later.

When the ticker moves a checkout while an agent works in it, the agent is told
once, with its next Ralph Workflow tool reply: the old and the new commit, the
time and the number of changed files. An agent that starts later in the same
phase reads the same note in its prompt. An analysis agent's prompt also names
the moves since the development round it reviews began, as changes from others
and not by that developer. If the changed files cannot be counted, the note comes
without their number. Two limits: policy remediation runs get no note, and an
agent and its subagents share it, so only the first of them to call a tool reads
it.

When Ralph Workflow must reclaim the target-owning worktree, it first writes a recoverable
snapshot ref under `refs/ralph-reclaim/<target>/...`, then resets that worktree.
If a saved file there changes after the snapshot, nothing is reset and the next landing tries again.
Bring your changes back on top of today's files with
`git -C <target-owner-path> cherry-pick --no-commit <snapshot-ref>`. It applies only what you had
changed, so work that has landed since stays. If both changed the same lines, git marks the conflict
in the file; if a file has newer uncommitted changes, git refuses and changes nothing. To get out of a
conflict, run `git -C <target-owner-path> reset --merge`: the snapshot and your other unstaged edits
stay, but anything else that you had staged is dropped, so commit that first. Your staged
and unstaged changes come back together, as staged. If the snapshot has a file that git ignores
today, move your current one away first, because git would replace it without asking.
Ralph Workflow retains at most 20 snapshots per target and prunes snapshots older than 30 days; the
newest snapshot is always retained. Feature worktrees are never reclaimed. Setting
`auto_integrate_reclaim_target_worktree = false` retains refuse-and-retry behavior.

The auto-integrate line shows `[base: verified-fresh]` after a healthy fetch
or shared-local-ref read, `[base: degraded]` when an unavailable remote leaves
the local target in use, and `[base: unverified]` when a configured interval
suppresses a probe. An unsafe target reconciliation renders `[base: unsafe]`
and skips feature integration for that seam; `[target refresh: ...]` and
`[remote: ...]` name the recorded source outcome.

Setting `auto_integrate_enabled = false` guarantees byte-identical manual git
behavior from this feature: no rebase, merge, ref movement, fetch, or push.

The `[general]` table above documents the settings this reference covers; it is
not the shipped default set. The bundled template
(`ralph/policy/defaults/ralph-workflow.toml`) ships nine `[general]` keys, and
every other `[general]` key takes its value from the built-in defaults on
`GeneralConfig` (`ralph/config/general_config.py`).

## Agent chains and drains

Most operator customization happens in `[agent_chains]` and `[agent_drains]` inside `ralph-workflow.toml`:

```toml
[general]
max_retries = 3
retry_delay_ms = 1000

[agent_chains]
planning = ["claude/opus"]
development = ["claude/sonnet"]
analysis = ["claude/opus"]
commit = ["claude/haiku"]

[agent_drains]
planning = "planning"
planning_analysis = "analysis"
development = "development"
development_analysis = "analysis"
development_commit = "commit"
```

Valid agent names include `claude`, `claude-headless`, `codex`, `opencode`,
`nanocoder`, `agy`, `pi`, and `cursor`. Each agent's model alias has its own
syntax; see the complete [model and provider syntax reference](agent-compatibility.md#model-and-provider-syntax-reference)
for all eight aliases, examples, and the literal CLI flags Ralph Workflow emits.

In practice: **chains** define fallback order for one kind of work; **drains** map workflow steps to those chains. Multiple drains can point at the same chain, which lets you change agent policy without rewriting the workflow itself.

CCS is the alternative to the built-in Claude agents: a `ccs/<alias>` chain entry runs the `ccs <alias>` command through Claude Code Switch. The alias is your CCS profile name, so `ccs/work` needs a `work` profile in your CCS installation. Declare an alias under `[ccs_aliases]` when it needs its own command or flags:

```toml
[ccs_aliases]
work = "ccs work"

[agent_chains]
planning = ["ccs/work"]
```

See [Claude Code Switch (CCS)](agent-compatibility.md#ccs_aliases) for the transport, the flags Ralph Workflow emits, and the measured caveats.

### Per-agent CLI flags

Each built-in agent has a documented CLI flag shape in `ralph/policy/defaults/ralph-workflow.toml` (`[agents.<name>]`). The per-agent flag tables and compatibility caveats (CCS/GLM, ZhipuAI, Aider, Gemini CLI) live on [Agent Compatibility](agent-compatibility.md).

### `[agents.*] subagent_capability`

Each entry under `[agents.<name>]` accepts an optional `subagent_capability` switch that controls whether the agent's native sub-agent / task tooling is used to dispatch parallel work declared in a plan's `work_units` / `parallel_plan` block. The default value depends on the resolved transport:

| Agent transport | Default `subagent_capability` |
|-----------------|-------------------------------|
| `claude` | `true` |
| `claude_interactive` | `true` |
| `codex` | `None` — agent decides at runtime |
| `opencode` | `None` — agent decides at runtime |
| `nanocoder` | `None` — agent decides at runtime |
| `agy` | `None` — agent decides at runtime |
| `pi` | `None` — agent decides at runtime |
| `generic` | `None` — agent decides at runtime |

The override precedence is the same as every other Ralph Workflow setting: **CLI flags > worktree-local `.agent/ralph-workflow.toml` > project `.agent/ralph-workflow.toml` > user-global `~/.config/ralph-workflow.toml` > bundled defaults** (see the precedence list at the top of this page). Set the switch explicitly to override the transport-inferred default — for example, to force a Claude Code run to be sequential without changing every other Claude setting:

```toml
[agents.claude]
subagent_capability = false
```

This is the documented escape hatch: Ralph-managed fan-out stays dormant in this build, and the bundled default never falls back to it automatically. See [Parallel Mode](advanced-pipeline-configuration.md#parallel-execution-agent-driven) for the full agent-driven parallelism model.

## User stories: what to edit for common goals

### I want Ralph Workflow to use different coding agents

Edit `ralph-workflow.toml` → `[agent_chains]`.

### I want one repo to behave differently from my defaults

Create or edit `.agent/ralph-workflow.toml`.

### I want to change the workflow shape itself

Edit `.agent/pipeline.toml`, not `ralph-workflow.toml`. Then read [Advanced Pipeline Configuration](advanced-pipeline-configuration.md).

### I want to enable or customize MCP / web tools

Edit `ralph-workflow-mcp.toml` or `.agent/mcp.toml`. Then read [Advanced MCP Configuration](advanced-mcp-configuration.md).

### I want to change artifact contracts, choice vocabularies, or summary file outputs

Edit `.agent/artifacts.toml`. Then read [Advanced Artifact Configuration](advanced-artifact-configuration.md).

### I want to understand what my policy now does after editing it

Run `ralph --check-policy` followed by `ralph --explain-policy`.

### I broke my config and want to get back to a known-good baseline

Run `ralph --regenerate-config`. Ralph Workflow rewrites user-global files
(including `ralph-workflow-agents.toml`) and backs up overwritten files with a `.bak` suffix,
recording the trigger in the write log line. Existing project-local TOMLs are refreshed too, but missing
`.agent/` files are not created. If an agent configuration was corrupted, this restores
the known-good bundled defaults while preserving the broken file as a `.bak` backup.
To create the local override set, use `ralph --init-local-config` explicitly.

## `pipeline.toml` in plain language

`pipeline.toml` defines the workflow shape Ralph Workflow uses for a run. The top-level ideas are:

- `entry_block` — where the run starts
- `terminal_phase` — what counts as successful completion
- `[blocks.<name>.phase]` — the individual steps in the workflow
- transitions — where Ralph Workflow goes next on success, failure, or loopback
- counters and budgets — how Ralph Workflow limits iteration and retry behavior
- post-commit routes — what happens after a commit-producing step
- parallel execution — how independent extracted work units can fan out concurrently in safe waves

Each phase can declare a `display_style` override to control its banner colour. Available theme keys include `theme.phase.planning`, `theme.phase.development`, `theme.phase.development_analysis`, `theme.phase.commit`, and others defined in `ralph.display.theme`.

### Commit review configuration

The commit review phases (`development_commit_review` and `development_final_commit_review`) run immediately before their corresponding commit phases. Commit review is a **damage gate and an edit phase**, not a code review: Stage 1 applies deterministic tripwires, and Stage 2 may apply validated housekeeping edits. It decides whether the pending diff looks like accidental damage. Code quality and plan adherence stay with `development_analysis`. Defaults match `CommitReviewPolicy`: `max_deleted_files` 50, `max_deleted_fraction` 0.25, `binary_size_limit` 1_000_000, `proposal_retention` 10, `max_rejections` 2.

Commits that an agent makes itself with `git commit` go through this review too. Before each integration at a phase transition or at startup, Ralph Workflow moves the agents' unpublished commits of the current phase back into the pending change; files, file modes and other uncommitted work stay as they are. Commits that are already on a remote or on the integration target, commits from before the agents started, and Ralph Workflow's own commits are left alone, also when one of them sits on top of an agent's commit. A commit with another author or committer than the checkout's own git identity is left alone as well.

A commit that a person makes by hand in the same worktree with that same identity cannot be told apart from an agent's. It is folded too when it is made while the run is going on, from the moment the agents have started until Ralph Workflow has ended, even if no agent is working at that moment. It is never folded when it was made before the agents started, or after the run ended and before it is resumed: your commits then keep their message and author. When Ralph Workflow ends its agents itself, also after Ctrl-C, it records where their work stopped. If nothing was committed after that, `--resume` still sends the agents' commits through the review. If anything was committed after it, or if there is no record because the run was killed (`kill -9`, power loss), a resumed run cannot fold the commits made before it without touching yours. It then lands all of them as they are and lists them in a warning. The content of a folded commit always ends up in the reviewed commit, but its message and author do not appear in the published history.

Each fold prints one warning line with the number of commits, their short hashes and subjects, and a `git log` command that shows the originals. The originals of the last 20 folds in a worktree stay reachable under `refs/worktree/ralph/folded-agent-commits/`, and the commit agent is pointed to a list of the subjects. Nothing is folded while a merge, rebase, cherry-pick or revert is unfinished. Commits that an agent itself rebased (also with `git pull --rebase`) or cherry-picked are folded too: Ralph Workflow recognizes the copy by its author, author date and subject. It folds the unbroken run of agent commits at the tip. Merge commits, copies with a new subject or author date, and agent commits below a commit of Ralph Workflow or of a person are not folded; they are integrated without this review. One warning line lists the hashes and subjects of all commits made since the agents started that land this way. It is printed once for the same commits. If git keeps no reflog in the worktree (`core.logAllRefUpdates=false`), no commit can be recognized, and the warning names the setting to change. If folding fails, Ralph Workflow prints the reason as a warning and integrates the commits as they are.

#### Loop counters

- **`[loop_counters.commit_review_iteration]`** (default: `3`): Maximum review passes per iteration.
- **`[loop_counters.commit_review_identity]`** (default: `3`): Maximum identical no-progress review attempts before the commit review gate fails closed to `failed_terminal`. Reaching the bound means the reviewer made no progress on the same pending tree (a missing or invalid artifact), so the gate treats it as a reviewer malfunction and never approves the pending tree.
- **`commit_review_rejections`** (default: `2`): The consecutive-rejection count at which Ralph Workflow emits an elevated warning. Unlike iteration counters, this counter survives loop resets; an approved review resets it to zero. Every rejection preserves the proposal ref, restores the complete run-start baseline, and returns to development.

#### Deterministic tripwire thresholds

Configured under the commit review policy settings (`[commit_review]` in `pipeline.toml`):

| Setting | Default | Description |
|---|---|---|
| `max_deleted_files` | `50` | Maximum count of non-plan-approved deleted tracked files allowed; the hard tripwire fires above this value. |
| `max_deleted_fraction` | `0.25` (25%) | Maximum ratio of deleted tracked files to total tracked files. Exceeding this triggers a hard tripwire. |
| `binary_size_limit` | `1000000` (1 MB) | Maximum size in bytes for binary files before flagging them for cleanup review. This is a **soft** finding at Stage 1: it is review evidence, not an automatic rejection. A binary that is still over the limit after the edit step is rejected on the engine's own evidence. The development agent is told once about such a file when it declares its work complete, so that it can fix it in the same session; a file stored through a git filter such as Git LFS is left to the review. |
| `proposal_retention` | `10` | Number of proposal refs to retain before pruning historical proposals. |
| `max_rejections` | `2` | The consecutive-rejection count at which Ralph Workflow emits an elevated warning. Every rejection preserves its proposal ref, restores the complete run-start baseline, and returns to development. An approved review resets the count. The `[loop_counters.commit_review_rejections]` counter takes precedence when declared. |

Stage 1 evaluates tracked changes and untracked pending files. A **hard**
tripwire rejects without an agent: mass deletion beyond the thresholds above,
or a protected deletion (`.git` internals, `PROMPT.md`, `AGENTS.md`, a project
manifest or lockfile, or an entire top-level source/test directory). Protected
documents and `.git` content are also protected from overwrite. A **soft**
finding proceeds to Stage 2: paths outside a phase's `allowed_directories`,
recognized secret paths or secret-content patterns, and oversized binaries.
The bundled commit-review phases declare no `allowed_directories`, so that
restriction is disabled by default. Secret detection has no numeric threshold:
any recognized match is evidence. A secret or oversized binary that survives
the validated edit actions is rejected on the engine's evidence.

#### Transitions and recovery

- **`on_success`**: Advances to the commit phase (`development_commit` or `development_final_commit`).
- **`on_reject`**: Saves the rejected proposal ref, then resets every pending-commit file to `HEAD` (or the run-start baseline) and returns to `development`. Rejection is a whole-proposal damage disposition, not source review. The rejection count and cycle timebox never turn this recovery path into a terminal failure.
- **`on_failure`**: Fail-closed transition to `failed_terminal` on reviewer malfunction (invalid artifact, unresolvable HEAD preflight, or unverifiable reason citation). No rollback is performed on malfunction.
- **Manual recovery**: A rejected iteration's files can be read at any time:
  ```bash
  git diff refs/ralph/proposals/<run>/<iteration>^ refs/ralph/proposals/<run>/<iteration>
  git show refs/ralph/proposals/<run>/<iteration>:<path>
  ```
  Restore only files that the diff lists, one at a time, with `git show <proposal-ref>:<path> > <path>`. Do not write the whole proposal over the working tree: it holds old versions of files that later commits changed. If a later commit changed a file you restore, carry your part over by hand.

#### Operational assumptions

These four behaviours are part of the contract and are not configurable:

- **The rollback uses neither `git stash` nor a saved patch.** The rollback is driven by the sealed proposal ref: the proposal diff identifies the files the proposal added, and `git read-tree --reset -u` restores the tracked files to `HEAD` (or the dirty run-start baseline). Nothing is stashed, and no patch file is written.
- **A rejection after the cycle timebox expires still returns to `development`.** It preserves the rejected proposal ref and requests a complete rollback to the run-start baseline. Review rejection itself is never a terminal condition.
- **The deletion bypass is closed.** Only exact deletions listed in the planning-analysis-approved plan may bypass the mass-deletion tripwire. Protected deletions never bypass it, and developer or reviewer input cannot widen the list.
- **Old phase names are not migrated.** The phase, role, artifact, counter, template, and skill identifiers that commit review replaced are gone, and Ralph Workflow performs no checkpoint migration for them; see [Concepts → Phase rename and checkpoint compatibility](concepts.md#phase-rename-and-checkpoint-compatibility) for the checkpoint consequence. A checkpoint that still names a pre-rename phase is not rewritten: the run cannot route that phase and fails. Start a fresh run after upgrading.

## `artifacts.toml` in plain language

`artifacts.toml` defines the typed outputs Ralph Workflow expects from each drain (`drain`, `artifact_type`, `decision_vocabulary`, `prompt_template`, `markdown_summary_path`). Canonical artifacts are markdown documents stored at `.agent/artifacts/<artifact_type>.md`. Plans receive only a sanity check: readable, non-empty text with at least ten words, no more than 4,000,000 raw UTF-8 bytes, and recognizable plan intent. Other artifact types retain their structural validation. Plan quality is assessed by the planning analyzer, not configuration rules. See [Advanced Artifact Configuration](advanced-artifact-configuration.md) for the deeper reference.

## `mcp.toml` in plain language

`mcp.toml` configures external tool servers and web-capability integrations (`stdio` / `http` MCP servers, web search backends, web-visit / readable-page fetching, advanced crawling like Crawl4AI). See [Advanced MCP Configuration](advanced-mcp-configuration.md).

## Inspecting the active policy

`ralph --explain-policy` prints a human-readable summary of the active policy bundle, and `ralph --check-policy` runs a faster pass/fail validation. Use both when you want to know what a pipeline will do without running a real workflow.

### `ralph --explain-policy`

```bash
ralph --explain-policy
ralph --explain-policy --explain-policy-dir /path/to/policy/dir
```

This reads the active `pipeline.toml` (project-local `.agent/pipeline.toml` when present, otherwise the bundled defaults) and prints a structured summary to stdout. To inspect a custom policy directory, pass `--explain-policy-dir`.

### `ralph --check-policy`

```bash
ralph --check-policy
ralph --check-policy --explain-policy-dir /path/to/policy/dir
```

This validates the same policy source as `--explain-policy` and prints a brief summary of both the authored block model and the compiled runtime phases:

```
Policy OK: /path/to/.agent
  entry block: developer_iteration
  blocks: 10
  lifecycle completion phases: 1
  phases: 10
  drains: 11
  artifact contracts: 6
  loop counters: 3
  budget counters: 1
  workflow fallbacks: 0
  terminal failure phase: failed_terminal
```

Exit codes: 0 = valid, 2 = `PolicyValidationError`, 1 = other error.

### What the explanation covers

The explanation covers the ASCII workflow diagram, the entry block, the entry phase, the terminal phase, the authored blocks, the lifecycle completion markers, each compiled runtime phase with role and drain, the loop counters, the budget counters, the terminal outcomes, the parallel execution source, and the recovery cycle cap.

### Why the diagram matters

Every routing choice the pipeline makes traces back to a single declared field in `pipeline.toml`. When a run routes somewhere unexpected, run `ralph --explain-policy` and find the corresponding `Explanation:` sentence — it names the exact policy field that produced the route. If the field is wrong, update `pipeline.toml`; if the field is correct but the runtime ignores it, that is a bug. The explanation output is deterministic for the same `pipeline.toml`; pin it in a review artifact, CI log, or runbook to record the exact workflow a run used.

## When to read further

- [Concepts](concepts.md) — terms like phase, drain, and artifact
- [CLI Reference](cli.md) — runtime flags and shortcuts
- [Advanced Pipeline Configuration](advanced-pipeline-configuration.md) — phases, routing, counters, recovery, and fan-out
- [Advanced Artifact Configuration](advanced-artifact-configuration.md) — artifact contracts, choice vocabularies, and summaries
- [Advanced MCP Configuration](advanced-mcp-configuration.md) — MCP servers, search, crawl, and web tooling
- [Developer Reference](developer-internals.md) — implementation-oriented detail
- [Agent Compatibility Guide](agent-compatibility.md) — per-agent CLI, transport, and model-string reference

## Type checking and tooling

The maintained Python package enforces strict mypy on every supported
configuration. The strict-typing contract lives in
`ralph-workflow/mypy.ini`, with the no-plugin Pydantic contract (no
upstream Pydantic typing plugin; solve Pydantic `Any` leaks with
first-party typed helpers and adapters instead) and the strict flags
`disallow_any_explicit`, `disallow_any_decorated`,
`disallow_any_unimported`, `disallow_any_expr`, `strict_equality`,
`warn_return_any`, `warn_unused_ignores`, `warn_unused_configs`, and
`enable_error_code = ignore-without-code`.

### Suppression policy

- Tracked Python sources carry no inline suppression directive of any
  kind: the absolute comment gate `ralph.testing.audit_comments` fails
  on every comment token, so a suppression lives in tool configuration
  (`ralph-workflow/mypy.ini`).
- Prefer a typed helper, guard, adapter, or `cast(...)` over a
  suppression.
- The suppression policy for this project is
  [docs/agents/type-ignore-policy.md](../agents/type-ignore-policy.md):
  it lists the mypy configuration keys that weaken type checking, and
  it states that a suppression is expressed only in tool configuration.
  The gate `ralph.testing.audit_typecheck_bypass` it names runs in
  `make verify`.

### Verification

Run `cd ralph-workflow && make verify` for the canonical gate. The gate
runs the docs build, ruff, mypy --strict, the 75-second-capped
pytest suite, and the audit scripts. See
[docs/agents/verification.md](https://github.com/Ralph-Workflow/Ralph-Workflow/blob/main/docs/agents/verification.md)
for the full ordered step list, the combined test budget, and the
non-circumvention rules.

### Watchdog and retention keys

The bundled defaults ship these keys with literal values in
`ralph/policy/defaults/ralph-workflow.toml`; a project carries a key only
when it overrides it. The semantics live here, in the page that owns the
configuration.

```toml
agent_idle_activity_evidence_ttl_seconds = 30.0
agent_workspace_change_weights = { source = 1.0, log = 0.0, cache = 0.0, artifact = 0.0, other = 0.0 }
retention_max_age_days = 7.0
```

`agent_idle_activity_evidence_ttl_seconds` sets the per-channel activity TTL. It
defers `NO_OUTPUT_DEADLINE` while MCP tool calls, subagent work, or workspace
events are fresher than the TTL. Workspace evidence is collected whenever a run
has a `workspace_path`, even when `show_progress` is disabled. A subagent that is
alive but silent on every channel is not treated as activity. Set it to `0.0` to
disable and count stdout-only activity.

`agent_workspace_change_weights` sets the per-kind workspace file-change weights.
Values are binary: `0.0` drops the kind, `1.0` counts it as full activity. The
default is conservative and counts only source-code changes. The five kinds are
`source` (source code and documentation), `log` (`*.log`, `*.tmp`, `*.bak`,
`*.swp`, `*~`, `*.pyc`, `*.pyo`), `cache` (`.git`, `__pycache__`,
`.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `node_modules`, `.venv`,
`.agent/tmp`, `.agent/raw`, `.agent/ralph-explore`, `.agent/receipts`,
`.agent/prompt_history`, `.agent/artifact-formats`, `.agent/logs`,
`completion_seen_*.json`, `.agent/workers/<unit>/{tmp,logs,handoffs}`, the root
`checkpoint.json`, transport MCP overlays, and every file directly under
`.agent/` such as `state.db`, `.workspace-awareness.json`, `PLAN.md` and
`active_runs.json`), `artifact` (`.agent/artifacts`), and `other` (anything
else). See [Watchdogs](concepts.md#watchdogs) for the watchdog rules.

`retention_max_age_days` sets the Ralph-managed retention window. Aged run
bookkeeping, receipts, scratch, Codex homes, session files, `state.db` rows and
operational logs older than the window are reclaimed at run start and by cleanup
planning; active runs are always protected. Tool server
snapshots of all projects in `~/.cache/ralph-workflow/dev/mcp-snapshots` are
removed after the same age, but never before seven days, so that a short window
in one project does not clear the snapshots of another. Each run start spends at most half a second removing old ones and keeps every
folder that a running tool server uses. The value must be greater than `0`
and at most `3650`; invalid values are rejected at config load. The same key
applies to the project-level override in `.agent/ralph-workflow.toml`, where it
governs the retention for that project only.

Agents put temporary files under `.agent/scratch`, also when the project's
rules name its own `tmp/` folder. When an attempt ends, Ralph Workflow removes
a top-level entry of that directory once nothing in it was written, copied in
or changed for two hours. One recently written file keeps the whole entry, and
so does something mounted inside it or a part that cannot be read. An entry also
stays while a running process works in it, runs a program from it, has a file in
it open or names it on its command line, also as `$RALPH_SCRATCH_DIR/<name>`.
A project's own `tmp/` folder is never cleaned.
