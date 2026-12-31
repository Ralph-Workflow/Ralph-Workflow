# MCP Package Architecture

The `ralph/mcp/` package is organized into five sub-packages that make the boundaries between Ralph's roles as MCP server and MCP client explicit.

## Sub-packages

### `ralph.mcp.upstream/` — MCP Client (Ralph → external servers)

Ralph acts as an **MCP client** when talking to user-defined upstream servers configured in `mcp.toml`.

| File | Purpose |
|------|---------|
| `client.py` | `HttpUpstreamClient`, `StdioUpstreamClient`, `make_upstream_client` |
| `config.py` | `UpstreamMcpServer` model, config loading/serialization |
| `models.py` | `UpstreamTool`, `UpstreamCallError` |
| `registry.py` | `UpstreamRegistry`, `ProxiedTool` — tracks tools from upstream servers |
| `validation.py` | Preflight validation of upstream servers (`validate_upstream_mcp_servers`) |
| `agent_probe.py` | Agent transport probe (`probe_agent_transports`) |

**Canonical import path:** `from ralph.mcp.upstream import ...` or `from ralph.mcp.upstream.<module> import ...`

### `ralph.mcp.tools/` — MCP Server Tools (Ralph → agents)

Ralph acts as an **MCP server** when advertising tools to connected AI agents.

| File | Purpose |
|------|---------|
| `names.py` | Tool name constants (`RALPH_MCP_SERVER_NAME`, `READ_FILE_TOOL`, etc.) |
| `bridge/` | `ToolBridge` registry, spec helpers, lazy handler dispatchers, `_specs_file_read/_file_write/_file_list/_git_exec/_web_media/_artifacts/_explore.py` MCP schemas; canonical re-export `ralph.mcp.tools.bridge.tool_specs` |
| `workspace/` | `handle_read_file`, `handle_read_multiple_files`, `handle_stat`, `handle_list_allowed_roots`, `handle_write_file`, `handle_list_directory`, `handle_search_files`, `handle_grep_files`, `handle_directory_tree`, `handle_edit_file`, `handle_append_file`, `handle_create_directory`, `handle_move_file`, `handle_copy_file`, `handle_delete_path`, `handle_read_media`, `handle_read_image`; sub-modules split by concern (`_read_handlers`, `_grep_handlers`, `_write_handlers`, `_list_ops`, `_media_handlers`, `_media_blocks`, `_media_io`, `_media_session`, `_utils`) |
| `git_read.py` | `handle_git_status`, `handle_git_diff`, `handle_git_log`, `handle_git_show`; `format='summary'` compact cards for git_log/git_show |
| `exec.py` / `_exec_run_deps.py` | `handle_exec_command`, `run_command`, `build_effective_exec_deps` — bounded subprocess execution routed through the reusable sandbox pool; dependency composition captures the thread-owned sink from `session.current_thread_tool_output_sink()` once at dispatch and wires it into `on_output_chunk` for SSE streaming; `format='summary'` returns a compact envelope plus replayable `ralph://exec/<spill-name>` handles |
| `unsafe_exec.py` | `handle_unsafe_exec` — unrestricted shell command execution in the real workspace; `raw_exec` is its spec-level alias. Intentionally kept without `format='summary'` so legacy behavior stays unchanged (audited as `keep`). |
| `exec_sandbox.py` | `ExecSandboxManager` — lock-free bounded round-robin sandbox pool: per-workspace `_next_slot_index` counter selects slot `(counter % max_slots) + 1` without filesystem locks; `_active_slots` set prevents capacity recovery from deleting live slots; cleanup runs only when `base_dir > max_total_bytes` (capacity-gated, never under budget) |
| `md_artifact.py` | `handle_submit_md_artifact`, `handle_verify_md_artifact`, `handle_stage_md_artifact`, `handle_edit_md_artifact`, `handle_get_md_draft`, `handle_discard_md_draft`, `handle_finalize_md_artifact` — the markdown artifact tool surface (canonical contract: `docs/agents/artifact-submission-contract.md`) |
| `artifact.py` | `ArtifactHandlerDeps` and workspace/session resolution helpers shared by the markdown handlers (JSON artifact authoring was removed) |
| `coordination.py` | `handle_report_progress`, `handle_declare_complete`, `handle_coordinate`, `handle_read_env`; `handle_declare_complete` is the sole explicit completion-sentinel operation |
| `websearch.py` | `handle_web_search` with `format='summary'` compact envelopes and UTF-8-accurate `snippet_budget_bytes` |
| `webvisit.py` | `handle_visit_url` and `handle_download_url` with `format='metadata'` / `format='summary'` replayable resource handles |
| `_envelope_bytes.py` | `finalize_envelope_bytes_out` shared helper for self-referential `bytes_out` envelopes used by git_read, websearch, webvisit, and read_image/read_media |

**Canonical import path:** `from ralph.mcp.tools import ...` or `from ralph.mcp.tools.<module> import ...`

### `ralph.mcp.artifacts/` — Artifact Storage

Persistent artifact storage and per-type validators. Used by **both** Ralph's server-side tool handlers and the upstream client.

| File | Purpose |
|------|---------|
| `markdown/` | Per-type markdown boundaries (sanity-only for plans): `MdArtifactSpec`, `parse_and_validate`, `Diagnostic`, per-type specs under `markdown/specs/`, spec registry |
| `canonical_submit.py` | `submit_artifact_canonical` — the transactional writer for `.agent/artifacts/<type>.md`, handoff copies, and receipts; receipt failure restores prior canonical state, and completion remains a separate `declare_complete` operation |
| `completion_receipts.py` | DB-first run-scoped artifact receipts with a durable legacy-file fallback |
| `state_db.py` | `RunStateDB` — the SQLite persistence boundary for receipts and completion sentinels |
| `file_backend.py` | `FileBackend`, `PathFileBackend`, `DEFAULT_FILE_BACKEND` |
| `plan/` | Best-effort plan metadata extraction and permissive normalization; prose remains authoritative |
| `commit_message.py` | Commit message artifact helpers |
| `development_result.py` | Development result validation |
| `format_docs/` | Package of bundled dumb-proof Markdown reference docs — `load_bundled_format_doc`, `materialize_format_doc`, `FORMAT_DOC_ARTIFACT_TYPES`; one `.md` per artifact type loaded via `importlib.resources` |
| `policy_outcomes.py` | `is_policy_approved` — shared policy interpretation |
| `audit_adapter.py` | `RalphAuditSinkAdapter`, audit record translation |

**Canonical import path:** `from ralph.mcp.artifacts import ...` or `from ralph.mcp.artifacts.<module> import ...`

### `ralph.mcp.protocol/` — Shared Protocol Plumbing

Used by **both** the MCP server (Ralph → agents) and upstream client (Ralph → external MCPs).

| File | Purpose |
|------|---------|
| `transport.py` | `MCPTransport`, `StdioTransport`, `MCPMessage`, `TransportError` |
| `session.py` | `AgentSession`, `session_has_capability` |
| `capability_mapping.py` | `Capability`, `McpCapability`, `AccessMode`, policy mapping functions |
| `env.py` | `McpEnvVar`, environment variable constants |
| `startup.py` | Preflight helpers, `HeartbeatPolicy`, `access_mode_for_drain` |

**Canonical import path:** `from ralph.mcp.protocol import ...` or `from ralph.mcp.protocol.<module> import ...`

### `ralph.mcp.server/` — Standalone MCP Server

The standalone `ralph-mcp` runtime (not changed in this reorganization).

| File | Purpose |
|------|---------|
| `runtime.py` | Server runtime (`build_standalone_http_server`) — single transport path |
| `factory.py` / `factory_impl.py` | Server factory |
| `lifecycle.py` | Server lifecycle; spawns the standalone process via `ProcessManager`; owns the `RestartAwareMcpBridge` restart policy |
| `__main__.py` | Entry point |

#### MCP server restart contract

`start_mcp_server(...)` returns a `RestartAwareMcpBridge` that wraps the live process and session.
The bridge reserves one localhost port at startup and reuses it on every restart so the
`MCP_ENDPOINT_ENV` value remains constant for the full lifetime of the bridge — agents that are
already executing never see a changed endpoint after a mid-run crash.

Active supervision runs via `McpSupervisor` (in `ralph.process.mcp_supervisor`) which polls
`check_mcp_bridge_health(bridge)` in a background thread for the duration of each agent attempt.

The bridge treats a server as **unhealthy** when either:

1. The subprocess has exited (`process.poll() is not None`), or
2. The subprocess is alive but the **responsiveness probe** fails — `probe_mcp_http_endpoint`
   (in `ralph.mcp.protocol.startup`) sends an isolated `initialize` → `notifications/initialized`
   → `tools/list` JSON-RPC handshake using a fresh, independent MCP session (never reusing the
   agent's active session) and raises `PreflightError` if the server does not respond within the
   probe timeout (default 5 s, configurable via `RALPH_MCP_PROBE_TIMEOUT_MS`).

On an unhealthy result, the bridge terminates the stale process via `StandaloneMcpProcess.shutdown()`,
respawns via `_spawn_mcp_process` (which re-runs full preflight), and increments the bounded
restart counter up to `McpRestartPolicy.max_restarts` (default: 20). Once the budget
is exhausted it raises `McpServerError` so the caller gets a crisp MCP-specific failure rather
than an opaque agent timeout.

All process spawning and termination during restart routes through `ProcessManager` as normal;
the bridge never holds a raw `Popen` handle outside that boundary.

**GET /health route (property C):** the production transport exposes a real `GET /health`
HTTP route on the same `_FallbackHttpHandler` that serves every other request. The route
invokes the existing `probe_mcp_http_endpoint` (via an injected `health_probe_fn`) and
returns 200 healthy / 503 unhealthy application/json. Saturation-rejected requests
(property H) return 503 + JSON-RPC -32001 `server saturated: try again later` from the
do_POST path; the transport-repetition breaker (property G) returns 503 + JSON-RPC -32001
`transport_loop_detected` when 3 identical failures within 60s are observed.

**Trust boundary (property K):** the bind host is hard-coded to `127.0.0.1` (never
`0.0.0.0`). When `MCP_AUTH_TOKEN` is set, the `Authorization: Bearer <token>` header is
verified via `hmac.compare_digest` before any further dispatch. An empty/unset
`MCP_AUTH_TOKEN` is treated as no-op (the loopback bind is the trust boundary).

**Startup banner:** the standalone server logs a single line on start that announces the
live configuration (transport, session class, dispatch cap, drain ceiling, kill escalation,
probe timeout, auth token set) so an operator can confirm what is running.

#### Target architecture properties (A–N)

The MCP server realizes the target architecture from `docs/PROMPT.md` (PROMPT.md).
Each property is paired with a fast, deterministic, black-box test in `tests/`,
and each row's Description column is the proof-obligation sentence from
PROMPT.md Foundations (verbatim) — the acceptance gate that the test
must demonstrably satisfy.

| Property | Test | Description |
|----------|------|-------------|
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
| Foundation | `test_in_memory_transport_round_trip.py` | In-memory transport harness — drives A, B, C, E, K |

Key guarantees:

- Both exited and alive-but-unresponsive MCP servers trigger the restart path.
- Restart is only reported successful after a full preflight re-validates endpoint tool reachability.
- The responsiveness probe uses an **isolated session** — it never touches the agent's active
  MCP session or mutates any shared server state.
- The bridge endpoint URI is **stable for the full bridge lifetime** — the port is reserved once
  and reused on every respawn; `bridge.agent_endpoint_uri()` never changes after the bridge starts.
- `check_mcp_bridge_health(bridge)` is a safe no-op on any non-`RestartAwareMcpBridge` object.
- When at least one restart occurs, the count is forwarded to `PipelineSubscriber.record_mcp_restart()`
  and surfaced as `mcp_restarts: <n>` in the run-end debug output. Active process labels from
  `ProcessManager.list_active()` are likewise included as `active_processes:` when non-empty.

**Canonical import path:** `from ralph.mcp.server import ...` or `from ralph.mcp.server.<module> import ...`

## Exec Long-Running Job Flow

To prevent client-side MCP timeouts during long-running commands while preserving full observability and process control, Ralph implements an asynchronous job flow architecture:

### 1. Soft Reply Budget and Job Handles
- **Soft Reply Budget (45s)**: Synchronous execution (`exec`, `unsafe_exec`) blocks up to `EXEC_SOFT_REPLY_BUDGET_MS` (45,000 ms, defined in `ralph.timeout_defaults`). If a command completes within this soft budget, the tool returns the final result directly.
- **Job Handles**: If a command exceeds the 45s soft budget without completion, execution detaches asynchronously. The server returns a structured response containing a persistent job handle (`job_id`), allowing the client to monitor or manipulate the command across successive MCP tool calls without risking client connection timeouts.
- **Running-job cap**: At most `EXEC_MAX_RUNNING_JOBS` (4) commands run at once. A further `exec` or `unsafe_exec` call waits up to `EXEC_SLOT_WAIT_MS` (5,000 ms) for a slot, charged to the soft reply budget. If none is free by then, the job that has been idle and unpolled longest is stopped as `abandoned`, provided that is at least `EXEC_JOB_ABANDON_S` (120s). A command made only of plain file reads and searches (`head`, `rg`, `git grep` and similar, with only the options listed in `_exec_read_options.py`, optionally after a `cd` inside the workspace) does not wait: `EXEC_MAX_QUICK_JOBS` (1) of them may run beyond the cap. In that slot git runs without external diff tools, text converters, signature checks, pager and optional locks. It is stopped after `EXEC_QUICK_JOB_MAX_S` (10s), whatever runtime it asked for, unless a normal slot is free by then. Otherwise the call is refused with each running job's `job_id`, age and command so the caller can use `exec_wait` or `exec_cancel`. It also says why the command did not fit the extra slot.

### 2. Job Control Surface
- `exec_wait`: Polls or blocks on an active job handle until completion or until the next wait timeout. Returns incremental streaming output chunks and exit status. Each reply for a running job names the time left until its limit as `remaining_s`, and adds a `limit_warning` in the last `EXEC_JOB_LIMIT_WARNING_S` (180s). With `max_runtime_ms`, the caller asks for a longer limit: the new total from the start of the job, at most `EXEC_JOB_CEILING_MAX_S`. It is granted only if, within the last `EXEC_JOB_EXTENSION_WORK_WINDOW_S` (180s), the job wrote output, its live processes used at least `EXEC_CPU_BUSY_MIN` (2 %) CPU, its live and ended processes together used at least `EXEC_CPU_BUSY_MAX` (20 % of a core), or it used at least `EXEC_IO_KBPS_ACTIVE` (64 KiB/s) disk. The higher bound keeps a loop that only starts `sleep` from counting as work. macOS does not report the CPU time of ended processes, so only the live ones count there. New child processes and wake-ups do not count, because a loop that waits for a lock has them too. An extended job is treated like one started with that limit; `limit_change` states the answer. A limit is never extended without being asked for, and never shortened. The end of the session still stops the job.
- `exec_cancel`: Explicitly aborts a running job handle, terminating child processes and reclaiming process table entries and resources.

### 3. Shift in `timeout_ms` Semantics: Stall Window
Under the job flow architecture, `timeout_ms` no longer represents a rigid absolute ceiling on execution duration. Instead, it defines the **stall window** — the maximum duration of inactivity or unproductivity permitted before the execution is classified as stalled. Legitimate long-running tasks that continuously demonstrate progress can run up to the multi-hour job ceilings (`EXEC_JOB_CEILING_S` = 1 hour default, `EXEC_JOB_CEILING_MAX_S` = 4 hours max).

**Ramp-offset timing (default `OutputRecent` breakpoints).** The literal Sugeno weighted-average `s = Σ wᵢzᵢ / Σ wᵢ` collapses to `s = OutputRecent(o)` in the all-idle dead phase (only R1 with `z=1.0` and R5 with `z=0.0` fire, weights `w₁ = output_recent` and `w₅ = 1 − output_recent`, total weight = 1), so the StallIntegrator `P_{n+1} = max(0, P_n + Δt · (θ − s)/θ)` accrues pressure **only while `s < θ = 0.5`**. With the shipped breakpoints `OutputRecent(o) = 1.0 at o ≤ 10` and `OutputRecent(o) = 0.0 at o ≥ 60` (`EXEC_OUTPUT_RECENT_MAX_S` = 10.0, `EXEC_OUTPUT_RECENT_MIN_S` = 60.0), the dead-phase score is exactly `s(o) = (60 − o) / 50` on `o ∈ (10, 60]`, so the score first falls below `θ` at `o = 35` seconds past the last output and then ramps 0.5 → 0.0 over `o ∈ (35, 60]`. The per-step accrual rate on that ramp is `(o − 35) / 25`, and its trapezoidal integral is

```
ramp_accrued_pressure = ∫[35 → 60] (o − 35) / 25 do = ½ · 25 = 12.5 s
```

of stall pressure before the score saturates at 0. The all-idle effective kill time (relative to the last output instant) is therefore

```
t_kill = last_output + ramp_end + (stall_window − ramp_accrued)
       = last_output + 60    + (stall_window − 12.5)
       = last_output + (stall_window + 47.5)
```

evaluated on the coarse 2 s sample grid (`EXEC_LIVENESS_SAMPLE_INTERVAL_S` = 2.0). For the shipped defaults (`stall_window = 90` s, from `EXEC_DEFAULT_TIMEOUT_MS` = 90_000) `t_kill = last_output + 137.5 s` continuous. The two trace-library worked numbers confirm the closed form:

- scenario 8 ("short burst then idle", `tests/test_exec_liveness_scenarios.py::test_scenario_08_short_burst_then_idle_stalled_at_window_after_activity`) — `burst_stop = 30`, kill at **168 s** (continuous 167.5 s, coarse-within-`dt`)
- scenario 13 ("mid-run deadlock", `tests/test_exec_liveness_scenarios.py::test_scenario_13_mid_run_deadlock_all_children_asleep_stalled`) — `deadlock_at = 120`, kill at **258 s** (continuous 257.5 s, coarse-within-`dt`)

**Reconciled semantics against acceptance criterion 3 (PENDING-RECONCILIATION).** C3 and trace-library scenario 8 ask for `stalled` at `stall_window` after activity stops, i.e. a kill within `stall_window + 1 sample interval` = **92 s** of the last output byte. The shipped behaviour is **not** within that tolerance, and the deviation is **provable, not a tuning miss**:

```
PROOF 1 (aggregate-independent and θ-independent)
  For every age o ≤ EXEC_OUTPUT_RECENT_MAX_S the membership saturates at 1,
  so R1 alone fires with z₁ = 1.0 > θ and the D3 delta dt·(θ − s)/θ is
  non-positive: P cannot rise at all (the burst's own samples leave P
  clamped at 0). Every z ∈ [0,1] ⇒ s ≥ 0 ⇒ (θ − s)/θ ≤ 1 for EVERY θ > 0.
  Hence  t_kill ≥ last_output + EXEC_OUTPUT_RECENT_MAX_S + stall_window
               = last_output + 100 s  (at the shipped defaults)
```

That floor (`100 s`) is already `8 s` past the criterion's `92 s` deadline, so no aggregate and no retune of `EXEC_STALL_THETA` can satisfy the literal criterion — `θ` cannot help because the unit-rate bound of the first bullet holds at `θ = 1.0` too, where the kill still lands at `124.73 s` (measured; the bound is swept by `tests/test_liveness_pa002_properties.py::test_proof1_floor_holds_for_every_theta`). The two machine-locked deviations (PENDING-RECONCILIATION) are therefore:

- **45.5 s** late against the criterion's own anchor (`167.5 − 92 − 30 = 45.5`): `25 s` of extra flat top between `EXEC_OUTPUT_RECENT_MAX_S` = 10 and the `θ` crossing at `o = 35`, plus the `12.5 s` ramp penalty.
- **12.5 s** late against the most charitable anchor, pressure onset (`o = 35`): elapsed to kill is `stall_window + ramp_accrued = 102.5 s`. Both exceed the `± 2 s` tolerance, so no reading of the anchor rescues the criterion.

The only candidate change that reaches C3 — collapsing the mandated breakpoints to `OutputRecent: 1 at o ≤ 0` / `0 at o ≥ 2` — was measured and **refused**: it lands the kill at exactly `stall_window`, but it re-creates cause #1 of this feature, killing a suite that prints one line every 5 s with no CPU / I/O / tree / awake evidence at **218 s** instead of letting it run to completion. That trades C3 against C2 ("A command that is working should not time out easily"), so it is not available; the counterfactual is pinned by `tests/test_liveness_pa002_properties.py::test_collapsed_output_recent_breakpoints_would_break_c2` and the floor itself by `::test_burst_then_idle_kill_never_beats_proof1_floor`. Full proofs are PROOF 1 and PROOF 2 in the module docstring of `ralph/process/manager/_liveness_assessor.py`.

**C3 IS met literally for the never-output shape.** A trace that shows no evidence of work from the first sample scores `0.0` throughout, so pressure accrues at the full per-tick rate `dt · (θ − s) / θ = dt` with no flat top and no ramp penalty, and the kill lands at `stall_window = 90 s ± dt`. Two equivalent encodings of that shape are both covered: `seconds_since_output = None` — which is what production produces, because the sampler initialises `last_output_at = None` and `_output_recent(None, c) = 0.0` — and `seconds_since_output ≥ EXEC_OUTPUT_RECENT_MIN_S` (the "output is long stale" encoding). Locked by `tests/test_exec_liveness_scenarios.py::test_scenario_01_idle_sleep_stalled_at_window`, `tests/test_exec_liveness_scenarios.py::test_scenario_10_every_signal_except_output_unknown_matches_baseline` and the parametric property `tests/test_liveness_properties.py::test_all_idle_kills_at_stall_window_plus_minus_one_interval`.

**Reconciled semantics against Verification §3 "Monotonic" (PENDING-RECONCILIATION).** "Raising any working signal never lowers `s` or speeds up a kill" is also unsatisfiable under D2, and is carried as a locked deviation rather than asserted away pending external product authority reconciliation. PROOF 2 in `ralph/process/manager/_liveness_assessor.py` refutes every candidate aggregate: on fresh novel output `w₁ = 1` is constant and raising `io` admits R2 with `z₂ = 0.9 < z₁ = 1.0`, so `s(a) = (1 + 0.9a)/(1 + a)` with `ds/da = −0.1/(1 + a)² < 0` at every interior ramp point (case (a), `1.0 → 0.95`); the `effective_novelty` gate makes `o: 30 → 29` drop `s` from `0.6` to `0.2/1.38` because `s(29) ≤ max(z₆, z₅) = 0.2` for *every* aggregate while `s(30) = 0.6` for every normalised one (case (b)); and the resulting drain shortfall moves the post-idle crossing earlier, so raising I/O on a changing trace kills at tick `129` instead of `130` (case (c), locked by `tests/test_liveness_pa002_properties.py::test_kill_timing_non_monotone_under_changing_io`). The surviving monotone guarantees are classification safety, the `P ≥ 0` clamp, baseline-relative score monotonicity, and the C3 literal timing above.

### 4. Fuzzy Liveness Assessment and Stall Pressure Integration
Rather than relying solely on raw stdout/stderr output timestamps, process health is monitored via a pure, multi-signal fuzzy liveness assessor (`ralph.process.manager._liveness_assessor`):
- **Telemetry Signals**: Evaluates output recency (`OutputRecent`), CPU utilization ratio (`CpuBusy`), I/O throughput in KiB/s (`IoActive`), child subprocess tree activity (`TreeActive`), output novelty (`Repetitive`), and voluntary context switches (`Awake`). All breakpoints are the named constants in `ralph/timeout_defaults.py`: `EXEC_OUTPUT_RECENT_MAX_S` = 10.0 (fresh) / `EXEC_OUTPUT_RECENT_MIN_S` = 60.0 (stale), `EXEC_CPU_BUSY_MIN` = 0.02 / `EXEC_CPU_BUSY_MAX` = 0.20, `EXEC_IO_KBPS_INACTIVE` = 4.0 / `EXEC_IO_KBPS_ACTIVE` = 64.0, `EXEC_TREE_ACTIVE_THRESHOLD` = 1, `EXEC_REPETITIVE_MAX` = 0.1 / `EXEC_REPETITIVE_MIN` = 0.5, `EXEC_AWAKE_PER_S_INACTIVE` = 0.5 / `EXEC_AWAKE_PER_S_ACTIVE` = 5.0, with novelty measured over `EXEC_LIVENESS_EVIDENCE_WINDOW_S` = 30.0.
- **Rules and score**: zero-order Sugeno over the fixed Part A table — R1 `OutputRecent AND NOT Repetitive` (`z = 1.0`), R2 `IoActive` (0.9), R3 `TreeActive` (0.9), R4 `CpuBusy AND NOT OutputRecent AND NOT IoActive` (0.6, **suspicious**), R5 all-negated (0.0, **idle/stalled**), R6 `Repetitive AND NOT IoActive` (0.2, same-line loop), R7 `Awake AND NOT CpuBusy AND NOT IoActive AND NOT OutputRecent` (0.55, **suspicious**) — with `s = Σ wᵢzᵢ / Σ wᵢ` and `Σwᵢ < 0.05` ⇒ verdict `unknown`, no extension (D5).
- **Stall Integrator**: Integrates verdict scores into cumulative stall pressure $P$:
  $$P_{n+1} = \max(0, P_n + \Delta t \cdot \frac{\theta - s}{\theta})$$
  where $\theta = \text{EXEC\_STALL\_THETA}$ (0.5). Pressure accrues **only while the aggregate score $s < \theta$**; when $s \geq \theta$ the per-step delta is non-positive and the `max(0, …)` clamp drains $P$ toward zero without ever letting it go negative. A kill is signaled when cumulative stall pressure $P$ reaches the configured stall window (`stall_window_s`). Because every $z_i \in [0, 1]$, $s \geq 0$ and the accrual rate $(\theta - s)/\theta \leq 1$ for **every** $\theta > 0$: pressure never grows faster than 1 s/s. That unit-rate bound, combined with the flat top below, is the **ramp-offset reconciliation** in §3 above: a fully-idle post-output trace kills at `last_output + 60 + (stall_window − 12.5)` rather than at `last_output + stall_window`, and no aggregate or $\theta$ can do better than `last_output + EXEC_OUTPUT_RECENT_MAX_S + stall_window`.
- **Suspicion clock (D4)**: a separate clock counts consecutive time with R4 or R7 as the strongest rule; past `EXEC_SUSPICIOUS_REPORT_S` (60 s) every snapshot reports `suspicious` with the evidence, and past `EXEC_NO_PROGRESS_WINDOW_S` (900 s / 15 min) the command is killed with cause `no_progress`. It never touches the stall-pressure state, so an R7 wait (`z = 0.55 > θ`) slowly drains $P$ and never builds it, while an R4 spin (`z = 0.6 > θ`) also never builds $P$ — which is why a silent CPU spin reaches `no_progress` at 15 min rather than `stalled`. A new or ended child process counts as activity (R3) and resets this clock, so a silent job of short steps may run until its time limit, while a silent job with one long busy process ends after `EXEC_NO_PROGRESS_WINDOW_S`.

### 5. Bounded Kill Causes
All job terminations enforce bounded, explicit cause classifications:
- `stalled`: Cumulative stall pressure exceeded the stall window (`timeout_ms`) without sufficient liveness evidence. For a job with a declared `max_runtime_ms`, the pressure never exceeds the time since `EXEC_JOB_ABANDON_S` (120s) after the last `exec_wait` call, so each poll starts the window afresh.
- `no_progress`: Continuous lack of progress across the system-wide threshold `EXEC_NO_PROGRESS_WINDOW_S` (900s / 15 minutes). For a job with a declared `max_runtime_ms`, polls limit this time exactly as they limit the pressure of `stalled`.
- `hard_cap`: Overall job duration reached the absolute ceiling (`EXEC_JOB_CEILING_S` / `EXEC_JOB_CEILING_MAX_S`). The reply says whether the job was still working, where its output is, and to use a longer limit for the next start.
- `abandoned`: No `exec_wait` call arrived for any job, and this job scored below the stall threshold for `EXEC_JOB_ABANDON_S` (120s), or for `EXEC_JOB_UNPOLLED_MAX_S` (900s) if it declared `max_runtime_ms`. Waiting for a lock or a slot scores below the threshold. Only time in which the sampler saw the job counts: a gap of more than `EXEC_LIVENESS_EVIDENCE_WINDOW_S` (30s) between two samples is unknown, not idle. A job without `max_runtime_ms` is also stopped after 900s unpolled, even if it works. A working job with a declared `max_runtime_ms` may run unpolled until that limit. Waiting on one job counts for all of them. Every running snapshot states its limits in `unpolled_limit`.
- `session_end`: The MCP agent session ended or was torn down by the orchestrator.
- `restart_lost`: MCP server restarted and the running job could not be recovered across the restart boundary.

## Artifact Submission Error Contract

When markdown validation fails, `ralph_submit_md_artifact` / `ralph_verify_md_artifact` return a structured payload of line-anchored diagnostics — `{line, section, rule_id, message, severity}` — with `valid: false` and `is_error` set when any diagnostic has `error` severity. Nothing is persisted on error; the agent fixes the document the diagnostics point at and retries. `InvalidParamsError` is reserved for malformed tool calls (missing `artifact_type`/`content`, or an unregistered artifact type).

The bundled Markdown format references under `.agent/artifact-formats/<type>.md` are materialized into the workspace before each agent invocation (see `ralph/pipeline/session_bridge.py`), so agents can consult the expected document shape at any time.

## Capability System

### Ralph Capabilities

Ralph uses an internal capability vocabulary for session access control:

| Capability | Value | Description |
|------------|-------|-------------|
| `workspace.read` | `workspace.read` | Read files and list directories |
| `workspace.metadata_read` | `workspace.metadata_read` | Read file metadata/stat (distinct from content read) |
| `workspace.write_ephemeral` | `workspace.write_ephemeral` | Write to non-git-tracked files |
| `workspace.write_tracked` | `workspace.write_tracked` | Write to git-tracked files |
| `workspace.edit` | `workspace.edit` | Edit, append, create, move, copy files and directories |
| `workspace.delete` | `workspace.delete` | Delete files and directories (distinct destructive capability) |
| `process.exec_bounded` | `process.exec_bounded` | Execute bounded shell commands |
| `process.exec_unbounded` | `process.exec_unbounded` | Execute shell commands without limits |
| `artifact.submit` | `artifact.submit` | Submit structured artifacts |
| `run.report_progress` | `run.report_progress` | Report progress to pipeline |
| `git.status_read` | `git.status_read` | Read git status and history |
| `git.diff_read` | `git.diff_read` | Read git diffs |
| `git.write` | `git.write` | Perform git operations (orchestrator-only; never granted to agents) |
| `env.read` | `env.read` | Read environment variables |
| `env.write` | `env.write` | Write environment variables |
| `upstream.tool_use` | `upstream.tool_use` | Use upstream MCP tools |
| `web.search` | `web.search` | Search the web |
| `web.visit` | `web.visit` | Fetch and extract text from a URL (default-enabled; non-commit drains) |
| `media.read` | `media.read` | Read media files (images, PDFs, documents, audio, video) — default-on |

### MCP Capability Mapping

MCP capabilities are mapped to Ralph capabilities:

| MCP Capability | Ralph Capability |
|----------------|-------------------|
| `FileRead` | `workspace.read` |
| `WorkspaceRead` | `workspace.read` |
| `WorkspaceMetadataRead` | `workspace.metadata_read` |
| `WorkspaceWriteEphemeral` | `workspace.write_ephemeral` |
| `WorkspaceWriteTracked` | `workspace.write_tracked` |
| `WorkspaceEdit` | `workspace.edit` |
| `WorkspaceDelete` | `workspace.delete` |
| `WorkspaceWriteAny` | Composite (ephemeral OR tracked) |
| `GitStatusRead` | `git.status_read` |
| `GitRead` | `git.status_read` |
| `GitWrite` | `git.write` |
| `ProcessExec` | `process.exec_bounded` |
| `ProcessExecBounded` | `process.exec_bounded` |
| `ProcessExecUnbounded` | `process.exec_unbounded` |
| `ArtifactSubmit` | `artifact.submit` |
| `EnvRead` | `env.read` |
| `EnvWrite` | `env.write` |
| `UpstreamToolUse` | `upstream.tool_use` |
| `WebSearch` | `web.search` |
| `WebVisit` | `web.visit` |
| `MediaRead` | `media.read` |

### Multimodal Capability (MediaRead)

The `MediaRead` capability gates access to the `read_media` and `read_image` tools. It is:

- **Always granted** to every drain (``media.read`` is unconditional)
  because the multimodal MCP endpoints always stay enabled (criterion 1)
- **Visible to clients** whenever the active session has `media.read`;
  `initialize` does not negotiate multimodal support
- **Enforced at runtime** via session capability check

The `[media] enabled = false` key is accepted (so existing
`mcp.toml` files keep parsing) but is INERT: the resolved
``MediaConfig.enabled`` is always ``True`` and a single
``logger.warning`` names the ignored key on construction. ``max_inline_bytes``
is the only genuine tunable in the ``[media]`` section.

## Multimodal MCP Support

Ralph supports broad multimodal MCP tools as a default-on, capability-gated feature. `read_media` is the primary tool; `read_image` is a compatibility alias for inline-image workflows.

Supported modality classes: images (PNG, JPEG, GIF, WebP), PDFs, documents, audio, video, and resource/file-reference-based flows. Ralph automatically determines what the active provider/model supports and selects inline vs resource-reference delivery accordingly.

### Multimodal Endpoints Always Stay Enabled

No supported configuration disables the multimodal endpoints. The
``[media] enabled`` key is accepted but coerced to ``True`` at the
``MediaConfig`` validator (criterion 1). The only genuine tunable is
``max_inline_bytes``:

```toml
[media]
max_inline_bytes = 10485760  # 10 MiB to allow larger images
```

A ``[media] enabled = false`` line is permitted for backward compatibility
with existing configs; it emits one ``logger.warning`` naming the ignored
key and the resolved value is ``True``.

### Multimodal Tool Visibility

``media.read`` is granted unconditionally on every drain, and Ralph always
registers both ``read_media`` and the ``read_image`` compatibility alias.
The legacy opt-out (``[media] enabled = false``) used to withhold both
registrations; that counterexample is now retired (see criterion 1).

MCP `initialize` does not define image, media, or multimodal negotiation keys. Ralph therefore leaves capability-granted media tools in `tools/list` after a default `capabilities: {}` handshake. The session's provider/model `ResolvedCapabilityProfile` provides text-only safety by selecting inline content only when supported and otherwise returning a typed block, a replayable resource reference, or an explicit unsupported result.

### Upstream Multimodal Normalization Policy

When an upstream MCP server returns a content block with `type != "text"`, Ralph normalizes it to a `resource_link` rather than rejecting or silently dropping it:

- **URI-backed content**: the external URI is preserved as-is in a `resource_link` block
- **Embedded-data content**: the bytes are stored in the session `MediaManifest` and a `resource_link` block with a `ralph://media/...` URI is returned, making it retrievable via `resources/read`. A text block after each link names the file, its type and its handle and says how to open it, and an embedded image that the client can show is also returned as an `image` block.

This policy:
- Preserves multimodal meaning across upstream tool boundaries
- Makes multimodal content retrievable rather than discarded
- Maintains a clear boundary between supported delivery modes and genuinely unsupported block shapes

### Same-Workspace Parallel Worker Session Contract

Same-workspace parallel workers inherit the parent phase's `SessionMcpPlan` contract verbatim. The session contract includes the drain, capabilities, resolved `MultimodalModelIdentity`, and `ResolvedCapabilityProfile`. This ensures that parallel workers expose the same multimodal capability surface as serial execution:

- `read_media` and `read_image` are available by default when the parent phase has `media.read` capability
- Delivery verdicts (inline image, typed block, resource reference replay, explicit unsupported) are provider-specific and consistent with the serial path
- Worker-produced media artifacts are written under the worker's namespace with the phase-scoped handoff path, not a standalone fallback

The session contract is propagated via `SameWorkspaceContext` fields (`session_drain`, `session_capabilities`, `session_model_identity`, `session_capability_profile`) from the runner's `build_session_mcp_plan` call into `_fan_out_worker_context`, then into `build_worker_session` where it is used to construct the worker `AgentSession`.

## Canonical Import Paths

The following table lists the canonical import path for each public symbol:

| Symbol | Canonical Import |
|--------|-----------------|
| `MCPTransport`, `StdioTransport`, `TransportError` | `from ralph.mcp.protocol.transport import ...` |
| `AgentSession`, `session_has_capability` | `from ralph.mcp.protocol.session import ...` |
| `Capability`, `McpCapability`, `AccessMode`, etc. | `from ralph.mcp.protocol.capability_mapping import ...` |
| `McpEnvVar`, env constants | `from ralph.mcp.protocol.env import ...` |
| `HeartbeatPolicy`, `access_mode_for_drain`, etc. | `from ralph.mcp.protocol.startup import ...` |
| `ToolBridge`, `ToolDefinition`, `build_ralph_tool_registry` | `from ralph.mcp.tools.bridge import ...` |
| `READ_FILE_TOOL`, `WRITE_FILE_TOOL`, etc. | `from ralph.mcp.tools.names import ...` |
| `handle_read_file`, `handle_write_file`, etc. | `from ralph.mcp.tools.workspace import ...` |
| `handle_git_status`, `handle_git_diff`, etc. | `from ralph.mcp.tools.git_read import ...` |
| `handle_exec_command` | `from ralph.mcp.tools.exec import ...` |
| `handle_submit_md_artifact`, `handle_verify_md_artifact`, the draft staging handlers, `handle_edit_md_artifact` | `from ralph.mcp.tools.md_artifact import ...` (canonical contract: `docs/agents/artifact-submission-contract.md`) |
| `handle_report_progress`, `handle_declare_complete`, etc. | `from ralph.mcp.tools.coordination import ...` |
| `handle_web_search` | `from ralph.mcp.tools.websearch import ...` |
| `handle_visit_url`, `handle_download_url` | `from ralph.mcp.tools.webvisit import ...` |
| `handle_unsafe_exec` (`raw_exec` is its spec alias) | `from ralph.mcp.tools.unsafe_exec import ...` |
| `finalize_envelope_bytes_out` | `from ralph.mcp.tools._envelope_bytes import ...` |
| `AUDIT_REGISTER`, `bench_results_to_measurements`, `refresh_audit_register` | `from ralph.mcp.explore.audit_register import ...` |
| `ralph_index_status`, `ralph_reindex`, `ralph_graph` handlers | `from ralph.mcp.explore.handlers import ...` |
| `HttpUpstreamClient`, `StdioUpstreamClient`, `make_upstream_client` | `from ralph.mcp.upstream.client import ...` |
| `UpstreamMcpServer`, `load_upstream_mcp_servers`, etc. | `from ralph.mcp.upstream.config import ...` |
| `UpstreamTool`, `UpstreamCallError` | `from ralph.mcp.upstream.models import ...` |
| `UpstreamRegistry`, `ProxiedTool` | `from ralph.mcp.upstream.registry import ...` |
| `validate_upstream_mcp_servers` | `from ralph.mcp.upstream.validation import ...` |
| `probe_agent_transports` | `from ralph.mcp.upstream.agent_probe import ...` |
| `SubmitResult`, `submit_artifact_canonical`, `promote_fallback_artifact` | `from ralph.mcp.artifacts.canonical_submit import ...` |
| `FileBackend`, `PathFileBackend` | `from ralph.mcp.artifacts.file_backend import ...` |
| `RalphAuditSinkAdapter` | `from ralph.mcp.artifacts.audit_adapter import ...` |
| `PlanStep`, `normalize_plan_artifact_content`, etc. | `from ralph.mcp.artifacts.plan import ...` |
| `is_policy_approved` | `from ralph.mcp.artifacts.policy_outcomes import ...` |
| `commit_message_artifact_path`, etc. | `from ralph.mcp.artifacts.commit_message import ...` |
| `normalize_development_result_content` | `from ralph.mcp.artifacts.development_result import ...` |
| `FORMAT_DOC_ARTIFACT_TYPES`, `materialize_format_doc`, etc. | `from ralph.mcp.artifacts.format_docs import ...` |

## Package Directory Structure

```
ralph/mcp/
├── __init__.py          # Public API: ToolBridge, access_mode_for_drain, etc.
├── ARCHITECTURE.md      # This file
├── artifacts/           # Artifact storage (both Ralph-as-server and Ralph-as-client)
│   ├── __init__.py
│   ├── audit_adapter.py
│   ├── commit_message.py
│   ├── development_result.py
│   ├── file_backend.py
│   ├── format_docs/     # Package: bundled Markdown reference docs (one per artifact type)
│   │   ├── __init__.py  # Public API: FORMAT_DOC_ARTIFACT_TYPES, materialize_format_doc, etc.
│   │   ├── artifact_formats_index.md
│   │   ├── <type>.md    # One per registered artifact type (plan, issues, ...)
│   │   └── examples/    # Validator-backed example documents
│   ├── markdown/        # Per-type boundaries; sanity-only plan spec
│   ├── plan/            # Best-effort metadata and permissive normalization
│   └── policy_outcomes.py
├── explore/             # Phase 0-4 indexed exploration substrate (SQLite + graph)
│   ├── __init__.py
│   ├── audit_register.py  # Per-tool outcome register (keep/add_argument/rework_internals/defer)
│   ├── bench.py          # Scripted-flow benchmark harness, no LLM, deterministic Clock seam
│   ├── dirty_paths.py    # Persisted queue + mark_dirty seam for write handlers
│   ├── graph.py          # Bounded recursive-CTE graph queries for ralph_graph
│   ├── handlers.py       # ralph_index_status / ralph_reindex / ralph_graph MCP handlers
│   ├── lifecycle.py      # Before/after dev-fix session refresh hooks
│   ├── pipeline.py       # Manifest/hash/generation lifecycle, idempotent reindex
│   ├── ranking.py        # Deterministic score components for search_files
│   ├── recovery.py       # Per-workspace recovery scheduler (S-4): bounded backoff, cross-process lock, health states
│   ├── serving.py        # Canonical serving metadata shared by every index-capable tool (S-2): index_used, fallback_reason, index_staleness
│   ├── store.py          # SQLite schema, manifest, evidence, tombstones, dirty_paths, jobs, settings
│   ├── structure.py      # Python AST and Markdown heading/link extractors
│   └── deferred_phases.py

### Indexed exploration serving contract (R1)

Every index-capable tool response (`search_files`,
`read_file`, `read_multiple_files`, `list_directory`,
`directory_tree`, `ralph_graph`, `ralph_index_status`,
`ralph_reindex`) carries the same three machine-readable fields
produced by `ralph.mcp.explore.serving.serving_metadata`:

* `index_used` — whether the index served the call (`True` / `False`).
* `fallback_reason` — canonical reason code from the fault matrix
  (see `docs/agents/explore-index-fault-matrix.md`), or `None` when
  the index served the call.
* `index_staleness` — `{stale_paths_count, last_refresh_age, recovery_willfallback}`.

`use_index="always"` failures return a structured error carrying
the same reason code; the handler never returns an empty success
on an explicitly-indexed call.

### Recovery semantics (R2)

`ralph.mcp.explore.recovery.RecoveryScheduler` drives every
applicable F1-F20 failure mode with bounded exponential backoff
and a cross-process advisory file lock under
`.agent/ralph-explore/.recovery.lock`. Health states:
`healthy | building | stale | degraded | unhealthy`. The status
handler surfaces `health`, `recovery_attempts`, `last_failure`,
and `next_recovery_at` so the agent can audit the index state
without guessing.

### Staleness threshold (R4)

`DEFAULT_STALENESS_THRESHOLD = 0.05` (5% stale share).
`serving_metadata` sets `index_staleness.recovery_willfallback` when the
dirty paths and deleted files exceed that share of the indexed files.

### Performance (R6)

`docs/performance/explore-index-baseline.json` carries the S-8
baseline (every R6.2 metric on every R6.3 workload, captured
BEFORE any behaviour change). `docs/performance/explore-index-baseline.md`
states the targets derived from that baseline. The S-9 gate is
`tests/test_explore_perf_regression_gate.py` (in-budget schema +
scaled synthetic checks) plus the subprocess_e2e full-measurement
layer (registered alongside S-5 in
`REQUIRED_AUTO_INTEGRATE_E2E_FILES`). The S-10 before/after
report is `docs/performance/explore-index-report.md` with
explicit `improved | regression | within-tolerance` disposition
per metric per workload.
├── protocol/            # Shared protocol plumbing (both server and client)
│   ├── __init__.py
│   ├── capability_mapping.py
│   ├── env.py
│   ├── session.py
│   ├── startup.py
│   └── transport.py
├── server/              # Ralph-as-MCP-server runtime
│   ├── __init__.py
│   ├── __main__.py
│   ├── factory.py
│   ├── factory_impl.py
│   ├── lifecycle.py
│   └── runtime.py
├── tools/               # Ralph-as-MCP-server tools (Ralph → agents)
│   ├── __init__.py
│   ├── _envelope_bytes.py  # Shared self-referential bytes_out helper
│   ├── artifact.py
│   ├── bridge/             # ToolBridge registry, lazy dispatchers, spec helpers
│   │   ├── __init__.py
│   │   ├── _registry.py
│   │   ├── _tool_bridge.py
│   │   ├── _specs_file_read.py
│   │   ├── _specs_file_write.py
│   │   ├── _specs_file_list.py
│   │   ├── _specs_git_exec.py
│   │   ├── _specs_web_media.py
│   │   ├── _specs_artifacts.py
│   │   └── _specs_explore.py
│   ├── coordination.py
│   ├── exec.py
│   ├── git_read.py
│   ├── names.py
│   ├── unsafe_exec.py
│   ├── websearch.py
│   ├── webvisit.py        # handle_visit_url, handle_download_url
│   └── workspace/         # handle_read_file, handle_write_file, etc., split into:
│       ├── __init__.py
│       ├── _read_handlers.py
│       ├── _content_search.py  # grep_files engines: ripgrep, or the same rules in a worker
│       ├── _content_query.py, _found_line.py, _unsearched.py, _missing_paths.py, _search_timed_out_error.py  # what a search asks for and answers
│       ├── _line_search_worker.py  # stdlib-only child process that matches lines without rg
│       ├── _search_output.py  # reads matches from a grep_files engine in bounded parts
│       ├── _grep_handlers.py
│       ├── _write_handlers.py
│       ├── _list_ops.py
│       ├── _path_patterns.py  # path globs of search_files, grep_files and directory_tree
│       ├── _media_handlers.py
│       ├── _media_blocks.py
│       ├── _media_io.py
│       ├── _media_session.py
│       └── _utils.py
└── upstream/            # Ralph-as-MCP-client (Ralph → external servers)
    ├── __init__.py
    ├── agent_probe.py
    ├── client.py
    ├── config.py
    ├── models.py
    ├── registry.py
    └── validation.py
```

## Import Boundaries

```
ralph.mcp (public API via __init__.py)
├── ralph.mcp.artifacts.*         → artifacts/*
├── ralph.mcp.protocol.*          → protocol/*
├── ralph.mcp.server.*            → server/*
├── ralph.mcp.tools.*             → tools/*

tools/ (Ralph as server)
└── tools/bridge.py
    ├── tools/names.py
    ├── protocol/capability_mapping.py

upstream/ (Ralph as client)
├── upstream/client.py
├── upstream/config.py
├── upstream/registry.py
└── upstream/validation.py
```

## Dead Code Cleanup Outcome

During the multimodal MCP implementation, the following previously-dormant MCP paths were evaluated:

- **Upstream multimodal content handling** — Previously would have silently stringified non-text blocks. Now normalized to `resource_link` blocks (embedded-data content stored in the session manifest; URI-backed content preserved as external reference) rather than rejected or dropped.
- **MediaRead capability** — Was defined but not wired to any tool. Now integrated with `read_media` and `read_image` registration plus the session capability check.
- **Client capability extraction** — Removed because MCP `initialize` does not negotiate multimodal support. Tool visibility now derives from `[media] enabled` and the session's `media.read` grant.

The MCP subsystem now has zero dormant paths: every defined capability is either used by a registered tool or explicitly documented as not applicable to the maintained implementation.
