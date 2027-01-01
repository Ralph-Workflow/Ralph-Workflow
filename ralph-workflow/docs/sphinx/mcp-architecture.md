# MCP Architecture

This page documents how ralph-workflow exposes itself as an MCP server and how the transport layer is structured.


> **New to Ralph Workflow?** See [Getting Started](getting-started.md) first — it introduces MCP in context before these internals.

This page explains how Ralph Workflow's local MCP server is put together, how it decides which tools an agent may use, and how it proxies tools from upstream MCP servers.

## Overview

Ralph Workflow runs a local MCP (Model Context Protocol) server for each agent invocation. That server exposes the tools the agent can use during its session — workspace reads and writes, artifact submission, coordination, web search, bounded command execution, and more. Each tool call is filtered through a capability model derived from the active session drain.

```
Agent subprocess
    │
    │  MCP (stdio or SSE)
    ▼
Ralph Workflow MCP server  (ralph.mcp.server)
    │
    ├── Capability gate  (ralph.mcp.protocol.capability_mapping)
    ├── Tool dispatch    (ralph.mcp.tools.*)
    │
    └── Upstream proxy  (ralph.mcp.upstream)
            │
            └── Upstream MCP servers (e.g. filesystem MCP, search MCP)
```

## Capability model

Before any MCP tool call runs, Ralph Workflow checks it against the current session's capability set. The capability vocabulary lives in `ralph.mcp.protocol.capability_mapping`:

- `Capability` — internal Ralph Workflow capability vocabulary (e.g. `workspace.read`, `artifact.submit`)
- `McpCapability` — typed MCP-level capability vocabulary (e.g. `WorkspaceRead`, `ArtifactSubmit`)
- `SessionDrain` — the pipeline drain that determines the capability defaults
- `DrainClass` — coarser grouping (planning, development, analysis, review, fix, commit)

The `check_mcp_capability_policy` function is the single entry point for access decisions. Development and fix drains get read-write workspace access; all other drains are read-only.

Capability grants in a session are declared in `ralph.mcp.session_plan` and are injected into the MCP server at startup via the session context.

### Multimodal tool visibility

The `[media] enabled` setting in `mcp.toml` is the single multimodal opt-out. It defaults to `true`; enabled sessions receive `media.read`, and the server registers `read_media` plus the `read_image` compatibility alias. Setting it to `false` withholds the capability and both registrations.

MCP `initialize` has no image, media, or multimodal negotiation key. A default `capabilities: {}` handshake therefore leaves capability-granted media tools in `tools/list`. The session's provider/model `ResolvedCapabilityProfile` controls whether each call returns inline content, a typed block, a replayable resource reference, or an explicit unsupported result.

Key capability classes in the extended vocabulary:

| Capability | Description |
|---|---|
| `workspace.read` | Read files and list directories |
| `workspace.metadata_read` | Read file metadata/stat without reading content |
| `workspace.write_ephemeral` | Write to non-git-tracked files |
| `workspace.write_tracked` | Write to git-tracked files |
| `workspace.edit` | Edit, append, create, move, and copy files |
| `workspace.delete` | Delete files and directories (distinct destructive capability) |
| `web.visit` | Fetch and extract text from a URL (opt-in; non-commit drains) |
| `media.read` | Read images, PDFs, documents, audio, and video when `[media] enabled = true` |
| `git.write` | Perform git write operations — **orchestrator-only; never granted to agents** |

Commit drains are strictly read-only: they receive only base read capabilities plus `run.report_progress`. They do not receive `git.write`, `workspace.write_ephemeral`, `workspace.write_tracked`, `workspace.edit`, or `process.exec_bounded`. The orchestrator is solely responsible for performing the actual git write operation after a commit agent proposes a commit message via `artifact.submit`.

## Session plan

`ralph.mcp.session_plan` constructs the capability grant set for a given drain and policy configuration. It resolves which capabilities the agent receives, validates that required capabilities are present, and produces the `SessionPlan` object consumed by the server factory.

### Same-workspace parallel worker session contract

Ralph-managed same-workspace parallel workers are dormant in the bundled default (see [Parallel Mode](advanced-pipeline-configuration.md#parallel-execution-agent-driven)). This section documents the opt-in contract for the `ralph_fan_out` dispatch mode.

Same-workspace parallel workers inherit the parent phase's session contract verbatim. The contract includes the drain, capabilities, resolved `MultimodalModelIdentity`, and `ResolvedCapabilityProfile`. This ensures that parallel workers expose the same multimodal capability surface as serial execution:

- `read_media` and `read_image` are available by default when the parent phase has `media.read` capability
- Delivery verdicts (inline image, typed block, resource reference replay, explicit unsupported) are resolved from the provider AND the transport, and are consistent with the serial path. A CLI that calls exactly one vendor's API (`claude`, `claude_interactive`, `codex`, `agy`) also bounds delivery to what that vendor accepts, so a worker carrying a model flag from another vendor is never promised more than the CLI on the other end can carry; a router CLI reaches the provider its model names and is bounded by that provider alone
- Worker-produced media artifacts are written under the worker's namespace with the phase-scoped handoff path, not a standalone fallback

The session contract is propagated via `SameWorkspaceContext` fields (`session_drain`, `session_capabilities`, `session_model_identity`, `session_capability_profile`) from the runner's `build_session_mcp_plan` call into `_fan_out_worker_context`, then into `build_worker_session` where it constructs the worker `AgentSession`.

## Server lifecycle

The MCP server lifecycle is managed by three modules:

| Module | Responsibility |
|---|---|
| `ralph.mcp.server.lifecycle` | Start, stop, and health-check the server process |
| `ralph.mcp.server.factory` | Public factory interface — `create_server(session_plan)` |
| `ralph.mcp.server.factory_impl` | Concrete factory implementation; wires tools to the capability gate |
| `ralph.mcp.server.runtime` | Runtime context shared across tool handlers during a session |

The server is started before the agent subprocess is spawned and stopped after the agent exits.

### Restart-choice durability

`RestartAwareMcpBridge.check_health_and_restart_if_needed` records every
restart choice to a per-bridge JSONL sink so an incident triage can
classify a runaway restart loop without parsing loguru output. The sink
is configured once per bridge by `start_mcp_server` and survives
shutdown, so evidence from a previous bridge is never overwritten by a
fresh one.

| Field | Source | Meaning |
|---|---|---|
| Sink path | `<workspace>/.agent/mcp-health-events-<bridge-id>.jsonl` | One file per bridge; `bridge-id` is the 12-hex-char value assigned in `start_mcp_server` (`ralph.mcp.server.mcp_health_event:configure_bridge_sink`). |
| `reason` | `RestartReason.value` | `"process_exited"` when the child died; `"probe_failed"` when `_PROBE_FAILURES_BEFORE_RESTART` consecutive probes missed while the child was still alive. |
| `exit_status` | `process.poll()` | Raw process exit code, present only when `reason == "process_exited"`. |
| `probe_duration_s` | wall-clock from probe start | Duration of the failed probe, present only when `reason == "probe_failed"`. |
| `log_tail` | last 10 lines of the child server log | `null` when the log was unavailable at choice time; an empty list when the log was captured but empty. |
| `stage` | `"process_exited"` or `"probe_failed"` | Free-form label the supervisor was on at choice time. |

The enum lives at `ralph.mcp.server.mcp_health_event:RestartReason`
(`PROCESS_EXITED`, `PROBE_FAILED`); the sink writer is
`record_restart_decision(...)` and the reader is
`read_durable_sink(path=...)`. When a future incident triggers a
respawn, classify the trigger from this file first; the previous bridge
record is what `RestartReason` should map to.

For the 2026-10 ECONNREFUSED incident the per-bridge sink was not yet
durable enough to retain the run's restart decisions, so the trigger
class for that respawn (`RestartReason.PROCESS_EXITED` vs
`RestartReason.PROBE_FAILED`) cannot be determined from retained
evidence. The sink described above is the durable artifact the next
incident is triaged from; every restart choice now lands in
`<workspace>/.agent/mcp-health-events-<bridge-id>.jsonl` with the
exit status, probe duration, and the last ten child log lines so the
classification has direct evidence instead of a loguru scrape.

### Readiness probe and wire ledger

While an agent runs, `ralph.process.mcp_supervisor.McpSupervisor` asks the
server every 2 seconds whether it still answers, so that a dead or hung server
is restarted before the agent loses its tools. The three messages of this probe
(`initialize`, `notifications/initialized`, `tools/list`) carry the mark
`ralph-workflow/readiness-probe` in `_meta`, and the server does not write them
to its wire ledger, `.agent/tmp/mcp-wire-ledger-<id>.jsonl`. The mark works for
these three messages only: a `tools/call` is always recorded, whatever the
client calls itself.

Each run has a ledger of its own. At the start of a run, ledgers whose last
write is older than `retention_max_age_days` are removed, but only if the run
holds the run lock of the folder, so the ledger of a run that is still going is
never removed.

### Startup serving bound and platform contract

The MCP server startup path establishes an enforceable bound on elapsed time from child process spawn to answering JSON-RPC requests on the listening socket:

1. **Parent-owned listening socket (R1):** The parent bridge binds and listens on the endpoint socket at initialization, passing the listening file descriptor to the child process via `MCP_INHERITED_FD_ENV`. The child adopts the socket without rebinding. Connecting clients never receive `ECONNREFUSED` during startup or respawn windows; connections wait in the kernel backlog until the child serves.
2. **Deterministic pre-serve path (R2):**
   - **Respawn with catalog:** When respawned, the child receives `UPSTREAM_MCP_TOOL_CATALOG_ENV` and performs zero network discovery, reconstructing its upstream registry entirely in-memory.
   - **First-start discovery budget:** Upstream MCP probes are bounded in aggregate by `mcp_discovery_budget_from_env()`, clamped strictly below `mcp_preflight_timeout_from_env()`.
   - **Diagnostic-vs-deadline split:** Startup stage budgets (`_PRE_SERVE_BUDGET_S`, `_CONFIG_LOAD_BUDGET_S`, `_REGISTRY_BUILD_BUDGET_S`, `_READY_TO_SERVE_BUDGET_S`) are diagnostic warnings only; overruns are logged and appended to sibling JSONL `.overruns` files (`<stage_file_path>.overruns`) without raising or aborting. The only fatal startup deadline is `_check_real_startup_deadline` (`mcp_preflight_timeout_from_env() - _PROBE_SAFETY_S`).
3. **Platform and operating assumptions:**
   - The serving bound guarantees that under healthy host conditions (accessible local filesystem for session/config reads, non-starved CPU, sufficient memory), the child begins processing requests within `mcp_whole_startup_budget_from_env()`, which is strictly smaller than the parent preflight deadline (`mcp_preflight_timeout_from_env()`).
   - Under catastrophic host-level contention or an unresponsive filesystem that stalls synchronous disk I/O, the parent supervisor fails closed at the preflight deadline (`mcp_preflight_timeout_from_env()`), terminates the unresponsive child, and records the last reached stage in the durable health sink (`RestartReason.PROBE_FAILED` or `RestartReason.PROCESS_EXITED`).

## Standalone entry point

`ralph.mcp.server.__main__` provides a standalone `ralph-mcp` entry point that starts the MCP server outside of a full pipeline run. This is useful for debugging tool calls or connecting an agent manually during development.

```bash
python -m ralph.mcp.server --drain development --workspace .
```

## Upstream MCP proxy

`ralph.mcp.upstream` implements a transparent proxy that forwards selected tool calls to one or more upstream MCP servers configured by the operator. This lets agents use tools from external MCP servers — for example a filesystem or search server — without Ralph Workflow having to implement every tool itself.

Key submodules:

| Module | Purpose |
|---|---|
| `ralph.mcp.upstream.client` | Low-level MCP client that connects to an upstream server |
| `ralph.mcp.upstream.registry` | Manages the set of active upstream connections |
| `ralph.mcp.upstream.agent_probe` | Probes whether an upstream MCP server is reachable |
| `ralph.mcp.upstream.config` | Configuration models for upstream server entries |
| `ralph.mcp.upstream.models` | Shared data models |
| `ralph.mcp.upstream.validation` | Validates upstream server responses |

## MCP tools

The full tool list is in [MCP Tools](mcp-tools.md). Tools are implemented in `ralph.mcp.tools.*`:

| Package | Tools provided |
|---|---|
| `ralph.mcp.tools.md_artifact` | `ralph_submit_md_artifact`, `ralph_verify_md_artifact`, `ralph_stage_md_artifact`, `ralph_edit_md_artifact`, `ralph_get_md_draft`, `ralph_discard_md_draft`, `ralph_finalize_md_artifact` |
| `ralph.mcp.tools.workspace` | `read_file`, `read_multiple_files`, `stat_path`, `list_allowed_roots`, `write_file`, `list_directory`, `search_files`, `grep_files`, `edit_file`, `append_file`, `create_directory`, `move_file`, `copy_file`, `delete_path`, `directory_tree`, `list_directory_recursive`, `read_media`, `read_image` |
| `ralph.mcp.tools.exec` | `exec` (bounded shell execution) |
| `ralph.mcp.tools.git_read` | `git_status`, `git_diff`, `git_log`, `git_show` |
| `ralph.mcp.tools.websearch` | `web_search` |
| `ralph.mcp.tools.webvisit` | `visit_url` |
| `ralph.mcp.tools.coordination` | `coordinate` (parallel work unit coordination) |
| `ralph.mcp.tools.bridge` | `report_progress`, `read_env`, `declare_complete` |

Tool names are defined in `ralph.mcp.tools.names`.

### One listed name per tool, two accepted names per call

The MCP server lists every registered tool in `tools/list` **once**, under its
raw name (e.g. `read_file`). MCP clients add their own prefix to it before the
model sees it: Claude Code shows `mcp__ralph__read_file`, OpenCode shows
`ralph_read_file`. A second listed entry with the prefix already in it would
be shown as a second tool, so there is none.

The `tools/call` handler accepts BOTH `read_file` and
`mcp__ralph__read_file` and dispatches them to the same registered handler,
with the same permission checks and the same activity records.
`McpServer._resolve_alias_to_canonical(name)` strips the `mcp__<server>__`
prefix when it matches the server name
(`ralph.mcp.tools.names.RALPH_MCP_SERVER_NAME = "ralph"`).

- A runtime invariant enforces no duplicate `name` values in the
  returned `tools` list.
- An import-time invariant in `ralph.mcp.server._mcp_server` asserts that
  the long name of every member of `RalphToolName` differs from its raw
  name.
- The preflight (`ralph.mcp.protocol.startup.preflight_http_mcp_server_tools`)
  requires each visible tool under its raw name, exactly once. After a
  tool-registry reset the bridge requires the same of `read_file` on the
  replacement server.

## Protocol modules

| Module | Purpose |
|---|---|
| `ralph.mcp.protocol.session` | Session context passed to tool handlers |
| `ralph.mcp.protocol.startup` | Startup negotiation and handshake |
| `ralph.mcp.protocol.transport` | Transport type selection (stdio / SSE) |
| `ralph.mcp.protocol.env` | Environment variable injection into MCP sessions |

## Property test matrix

The MCP server's target architecture (A–N) is pinned by 13 black-box
property tests in `ralph-workflow/tests/test_property_*.py`. Each
test exercises the production transport through the in-memory harness
with no real time, no real sockets, and no real subprocess; the
contract is asserted by observable behavior on the shipped path.

| Property | Test file | Proof obligation (PROMPT.md Foundations) |
|---|---|---|
| A | `test_property_a_one_transport_one_behavior.py` | an audit/test confirms tool dispatch, streaming, session handling, concurrency control, and error framing are reachable only through the production transport; no alternate path carries them. |
| B | `test_property_b_session_contract_conformance.py` | both session implementations are checked for conformance against the session contract, so a member added to one and not the other fails; and an audit confirms no cast() sits at the session factory boundary (the specific laundering that hid the storm), so the type checker cannot be told to look away there. |
| C | `test_property_c_liveness_contract.py` | the documented liveness endpoint exists and responds; it reports unhealthy for an injected wedged server and healthy for a serving one; and recovery fires within the configured latency bound on an injected clock. |
| D | `test_property_d_failure_observability.py` | an injected post-header failure produces the structured record and increments the counter; startup emits the configuration banner. |
| E | `test_property_e_streaming_terminates.py` | the production transport, driven over in-memory buffers, terminates every committed response with a frame on every path - including injected exceptions and recovery-initiated shutdown. |
| F | `test_property_f_retry_side_effects.py` | a stream failed after partial execution surfaces the may-have-run-outcome-unknown classification, and a retry does not silently re-execute a side-effecting command. |
| G | `test_property_g_recovery_signal.py` | the watchdog ignores the agent own descendant processes when judging liveness, and the breaker trips on repeated identical failures fed from the transport layer - both on scripted signals with an injected clock and no real waiting. |
| H | `test_property_h_bounded_resources.py` | spawned servers are reaped (no orphans), concurrency saturation produces backpressure rather than silent queueing, and every cleanup loop terminates under an adversarial respawn fake. |
| I | `test_property_i_timing_safety.py` | a test asserts server worst-case resolution < client timeout by summing the real bounded constants for dispatch, drain, and kill escalation - an end-to-end ceiling computed from constants, not a measured run. |
| K | `test_property_k_trust_boundary.py` | the exec surface rejects connections outside its defined trust boundary and accepts those inside it, asserted over the in-memory transport. |
| L | `test_property_l_zero_progress_and_resume.py` | a pure guard, unit-tested, aborts after a fixed cap of consecutive identical failure signatures (and a fingerprint test confirms volatile tokens do not let a spiral evade the cap); a resume test confirms a retry continues rather than re-emitting the original task from scratch. |
| M | `test_property_m_structured_cause.py` | a watchdog-SIGTERM failure is classified by its preserved fire-reason, not relabeled by a stderr substring match, asserted on a fabricated failure whose text contains a misleading timeout token. |
| N | `test_property_n_spill_inside_workspace.py` | without an injected spill dir, oversized exec/unsafe_exec output spills to a path inside the workspace root (readable by the agent read tools), asserted over an in-memory workspace. |

A property is "done" only when the proof obligation
above is demonstrable as a fast, deterministic, black-box test that
asserts observable behavior on the shipped path.

## Related pages

- [MCP Tools](mcp-tools.md) — full tool reference
- [Artifacts](artifacts.md) — the artifact submission tools

## Indexed exploration substrate

Ralph Workflow maintains a deterministic, disposable SQLite indexed
exploration substrate under `.agent/ralph-explore/` for the current
workspace. The substrate is owned by `ralph.mcp.explore` and exposes three
new MCP tools:

* `ralph_index_status` — reports generation, freshness, dirty paths, job history, storage bytes, and gitignore coverage. Side-effect free: it inspects the existing on-disk state and never creates SQLite files or `.agent/ralph-explore/` directories. The response carries `managed_ignore_rule_repair`, a structured next-run seeding instruction surfaced when the managed `.agent/` gitignore rule is absent so callers can repair the disposable-cache coverage without guessing.
* `ralph_reindex` — runs a bounded `changed`/`full` refresh (timeout-based, fail-closed for the job, fail-open for the agent). `timeout_ms` is bounded in `[1, 60000]`; out-of-range or malformed values are rejected before any I/O. Returns `job_id`, `job_status`, `generation`, `changed_files`, `failed_files`, `parse_count`, `dirty_paths_count`, `elapsed_seconds`, `error_summary`.
* `ralph_graph` — graph-native queries (`neighbors`, `path`, `impact`, `hubs`, `tests`) with bounded traversal, evidence-backed output, and `freshness` policy (`required` / `prefer_fresh` / `allow_stale`). The query path is bounded by a per-call `timeout_ms` (1-30000) and an explicit `cancel` flag; deadline expiry and cancellation return a bounded, truthful incomplete result (`deadline_exceeded=true` / `cancelled=true` plus `missing_data`) without exposing mutable work to readers.

Existing read/search tools gain optional indexed arguments (`use_index`,
`evidence_id`, `span_id`, `symbol`, `return_evidence_ids`,
`ranked`, `role`, etc.) so agents can choose indexed or live behavior per
call. Indexed responses carry `index_used`, `index_generation`, `is_stale`,
`stale_paths_count`, `dirty_paths_count`, and `fallback_reason` so callers
can detect fall-back without inspecting tool internals. `grep_files` does not
use the index: it runs ripgrep over the files.

The substrate is:

* **deterministic** — no LLM, no embedding, no network call. The index can be deleted and rebuilt without affecting source files or workflow artifacts.
* **git-ignored** — `auto_seed_default_gitignore` in `ralph/config/bootstrap.py` appends both the parent `.agent/` rule and the explicit `.agent/ralph-explore/` child rule so the disposable cache coverage is reported transparently in the seeded default gitignore.
* **bounded** — job history caps at 100/14 days; evidence tombstones cap at 10k/30 days; SQLite WAL mode + busy-timeout guarantee concurrent readers.
* **fail-open for the agent** — bounded reindex runs before and after every development/fix agent invocation; timeout never blocks the agent.
* **idempotent** — running reindex twice against the same tree produces the same logical rows (generation metadata aside); unchanged files are detected by content hash and skipped.

### Module layout

The substrate is split into focused submodules under `ralph.mcp.explore`:

* `store` — SQLite DDL, manifest, evidence, tombstones, dirty_paths, jobs, settings, plus the structure tables (`spans`, `symbols`, `edges`).
* `pipeline` — manifest/hash/generation lifecycle, idempotent reindex, single-writer coalescing.
* `dirty_paths` — persisted queue + `mark_dirty` seam for write handlers.
* `ranking` — deterministic score components (lexical, symbol, graph, changed) for `search_files`.
* `structure` — Python AST and Markdown heading/link/anchor extractors (Phase 2).
* `graph` — bounded recursive-CTE graph queries for `ralph_graph` (Phase 2).
* `handlers` — `ralph_index_status`, `ralph_reindex`, and `ralph_graph` MCP handlers.
* `bench` — scripted-flow benchmark harness (no LLM, deterministic Clock seam).
* `audit_register` — Phase 0 per-tool outcome register (keep / add_argument / rework_internals / defer).
* `deferred_phases` — tracked deferral register for remaining optional work.
* `lifecycle` — before/after dev-fix session refresh hooks used by the pipeline runner.

### Phase scope

* **Phase 1 (lexical, shipped)** — line chunking, content-hash evidence, idempotent reindex, mutation dirty marking. The `.agent/ralph-explore/` index lives under a parent `.agent/` plus an explicit `.agent/ralph-explore/` child rule in the bootstrap-managed gitignore so the disposable cache coverage is reported transparently.
* **Phase 2 (structure + graph, shipped)** — Python AST and Markdown structure extraction in `structure.py`, the `spans`/`symbols`/`edges` SQLite tables, and `ralph_graph` for callers/path/impact/hubs/tests queries. The structure and graph tables also feed `+100 / +80 / +60 / +50 / +40 / +30 / +20 / -50` score components for `search_files`; when the index lacks the corresponding data, those components report `+0 component:no_indexed_data` with an explicit zero-applied reason rather than `disabled:phase2`. See `ralph-workflow/ralph/mcp/explore/structure.py` for the Python AST + Markdown extractors, `ralph-workflow/ralph/mcp/explore/graph.py` for the `ralph_graph` neighbors/path/impact/hubs/tests queries, and the `ralph-workflow/ralph/mcp/explore/ranking.py` score-component ladder.
* **Phase 3 (impact-aware editing, shipped)** — `edit_file` accepts `expected_content_hash`, `target` (`evidence_id` / `span_id` / `symbol`), `match_strategy` (`exact` / `within_target` / `all_in_target`), `reindex` (`auto` / `skip` / `changed_blocking`), `impact_preview`, and `return_evidence_updates`. `impact_preview` runs a conservative `ralph_graph` impact query when the index has the target symbol. Phase 3 wiring lives in `ralph-workflow/ralph/mcp/tools/bridge/_specs_file_write.py` (edit_file MCP schema for `match_strategy`/`target`/`expected_content_hash`/`impact_preview`/`reindex`/`return_evidence_updates`) and `ralph-workflow/ralph/mcp/tools/workspace/_write_handlers.py:handle_edit_file` (the spec enforcement), with the conservative `rename`/`signature`/`behavior`/`delete`/`unknown` labels defined in `ralph-workflow/ralph/mcp/explore/graph.py:_IMPACT_RELATIONS`. Malformed Python extraction raises a typed `PythonExtractionError` that the reindex pipeline catches in its preflight so lexical/structure rows for the path remain queryable while the path is reported in `failed_files` and retried on the next pass.
* **Phase 4 (audited non-index remediation, shipped)** — `git_status` (`format=compact`), `git_diff` (`format=summary`), `git_log` (`format=summary`), `git_show` (`format=summary`), `exec` (`format=summary`), `web_search` (`format=summary`), `download_url` (`format=summary`), `visit_url` (`format=metadata`), `read_image` (`format=metadata`), and `read_media` (`format=metadata`) are shipped with the compact/summary output modes; `unsafe_exec` and its `raw_exec` alias are kept unchanged (`keep`) because the summary mode is intentionally only on the bounded exec path. The compact/format tools are audited as `add_argument` in `audit_register` with a deterministic Phase 0 reason; the markdown artifact tools and coordination tools are audited as `keep` because their existing structured behavior already matches the Phase-4 acceptance contract. The per-tool `AuditCounters` are seeded in `ralph.mcp.explore._audit_seed_*` and can be overlaid by measured `run_benchmark` results via `refresh_audit_register(measurements)` (see `tests/test_explore_audit_register.py` for the deterministic overlay contract); a bench-fed `Measurement` carries a `source` like `bench_fixtures/Q1` so the audit consumer can trace the counter back to the exact fixture. `exec` summary mode returns `stdout_resource_id` and `stderr_resource_id` handles of the form `ralph://exec/<spill-name>`; production sessions attach an `ExecResourceResolver` in `ralph.mcp.tools._exec_resource_uri` so those handles are replayable through `resources/read` (the resource template `ralph://exec/{spill_name}` is registered alongside `ralph://media/{artifact_id}`). Sessions without the resolver return a structured "resolver not attached" error so legacy clients get a consistent failure mode while the raw output remains available.
* **Optional deferred work** — `phase_5` is the only entry in `ralph.mcp.explore.deferred_phases`. It tracks the `ralph_explore` wrapper, NetworkX offline metrics, Kuzu adapters, and additional Tree-sitter parsers, all gated on measured SQLite bottleneck evidence and never shipped by default.
