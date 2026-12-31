# MCP Tool Restriction Guarantees

Ralph Workflow adds its MCP tools without disabling the harness's native tool surface. This preserves native orchestration and the native file, shell, edit, lifecycle, and recursive-delegation tools required by sub-agents. This document describes the additive configuration for each supported CLI.

## 1. Overview

Ralph Workflow's MCP surface remains available for audited operations, but it is additive. Native sub-agents are not Ralph Workflow workers and are not forced through a Ralph Workflow broker-only tool path.

- **Claude Code** receives additive MCP and permission flags without `--tools`, so its native tool pool remains intact.
- **OpenCode** keeps its existing native tool configuration and force-enables `task` plus its permission.
- **Codex** explicitly enables native shell, undo, apps, and `agents.enabled`.
- **Google Anti Gravity** uses the Ralph Workflow-owned MCP proxy contract and reads existing user config files for upstream discovery, but does not have a documented environment-variable home override.

### Strict Ralph Workflow Authority Mode

In strict Ralph Workflow authority mode, provider CLIs receive only the Ralph Workflow MCP endpoint. User-configured upstream MCP servers are loaded by Ralph Workflow itself and re-exposed as Ralph Workflow-owned proxied tool aliases under the `ralph_upstream__<server_name>__<tool_name>` naming scheme. Provider-side MCP permissions must not be relied on for these proxied tools. Ralph Workflow enforces capability policy before forwarding any proxied tool call to its upstream backend. This contract applies consistently to Claude, OpenCode, Codex, and Google Anti Gravity integrations.

## 2. Per-CLI Guarantees

### Claude Code - Additive Native Tools

Claude Code supports CLI flags that together restrict the native toolset of a session:

- Ralph Workflow does not pass `--tools`; Claude's native tool pool remains available to the parent and its sub-agents. `--allowedTools` pre-approves Ralph Workflow MCP tools and native orchestration lifecycle tools without restricting other native tools.
- Ralph Workflow does not pass `--strict-mcp-config`. Claude therefore retains its configured global, workspace, plugin-provided, session, and account-connected MCP sources alongside Ralph Workflow's generated `--mcp-config` entry. Ralph Workflow may also discover on-disk upstream definitions for its own proxied aliases, but that discovery is additive and does not remove the provider-native source.

Ralph Workflow passes `--allowedTools` for Claude using the exact live Ralph Workflow MCP tool names reported by the runtime endpoint, plus the orchestration keep-list. It does not pass `--tools`, so native workspace and execution tools remain available.

Reference: https://docs.anthropic.com/en/docs/claude-code/cli-reference

### OpenCode - Additive Native Tools

OpenCode reads configuration from a JSON object passed via the `OPENCODE_CONFIG_CONTENT` environment variable. Ralph Workflow preserves the existing native tool map rather than writing `false` overrides.

Ralph Workflow also sets `OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX=48000` for the OpenCode processes it starts, so that long answers are not cut off at OpenCode's default of 32,000 output tokens. A model with a smaller limit keeps its own. To use another value, set the variable yourself before you start Ralph Workflow.

The orchestration keep-list stays enabled and is auto-allowed in the generated `permission` section so it cannot wedge a headless run on an approval prompt (`OPENCODE_NATIVE_TOOLS_TO_KEEP` in `ralph/mcp/tools/names.py`):

```
skill, task, todowrite, webfetch, websearch
```

The generated configuration preserves existing native tool entries and overlays only positive orchestration enables.

The `mcp` field Ralph Workflow writes into `OPENCODE_CONFIG_CONTENT` names only the Ralph Workflow MCP server, but that does **not** make it the only MCP server the session gets. OpenCode's config loader (`Config.loadInstanceState`, verified against the installed 1.18.25 binary) folds its sources together with a deep merge — global `opencode.json`, then `OPENCODE_CONFIG`, then project configs, then `.opencode/*`, then `OPENCODE_CONFIG_CONTENT` — and `mcp` is merged key-by-key rather than replaced. The operator's own servers therefore survive alongside the Ralph Workflow entry. Running `opencode debug config` with a Ralph Workflow-shaped `OPENCODE_CONFIG_CONTENT` shows the operator's servers and `ralph` together in the resolved `mcp` map.

This is the intended outcome, not a defect to fix: Ralph Workflow must not delete the plugins, extensions, and MCP servers an operator installed in their own harness. The same deep merge is why dropping the forced `--pure` flag restored the plugin that supplied an operator's model provider. The cost is stated in the limitations below.

Reference: https://opencode.ai/docs

### Codex - Best-Effort Only

Codex is configured via a `config.toml` file, and Ralph Workflow points `CODEX_HOME` at a run-scoped directory of its own. Because that replaces the operator's `~/.codex/config.toml` rather than layering on top of it, `prepare_codex_home()` (in `ralph/mcp/transport/codex.py`) has to combine the two: it parses the operator's config with `tomllib`, layers Ralph Workflow's settings over the resulting mapping, and re-serializes the merge with `tomli_w`. Merging mappings rather than splicing text is deliberate -- TOML rejects a duplicate key, and a mapping cannot hold one, so no combination of operator settings can produce a config Codex refuses to load. Every operator key Ralph Workflow does not own is carried through untouched; the keys it does own are `model_instructions_file`, the `[mcp_servers]` table, and the following entries of `[features]` (`CODEX_NATIVE_FEATURE_OVERRIDES` in `ralph/mcp/tools/names.py`):

Login, plugins, skills and other settings are linked from the operator's Codex home. Session history is not: threads, transcripts and Codex's SQLite databases stay in the run-scoped directory and are removed with it, so Ralph Workflow runs never appear in the operator's own thread list.

```
features.shell_tool = true
features.undo = true
features.apps = true
```

`agents.enabled` is set explicitly so Codex keeps its native sub-agent dispatch. Ralph Workflow leaves `features.multi_agent` and its older name `collab` out of the run-scoped config, also when the operator set them, because Codex warns about `multi_agent` at every start. The operator's own file stays as it is. Native shell, undo, apps, apply-patch, and core editing primitives remain enabled.

```
Codex MCP tool restriction is best-effort: apply_patch and core editing primitives cannot be disabled.
```

In strict Ralph Workflow authority mode, the provider-visible `[mcp_servers]` section contains only the run-scoped `ralph` entry for the Ralph Workflow MCP server. In unsafe mode the operator's own servers are kept alongside it, minus any stale `ralph` entry the live endpoint replaces. User upstream MCP server definitions are extracted and passed to Ralph Workflow separately; they are not included in the provider-visible config. Ralph Workflow re-exposes upstream tools as Ralph Workflow-owned proxied aliases.

Do not rely on Codex for environments that require strict tool isolation. Ralph Workflow's best-effort for Codex is explicitly logged as a warning at runtime.

Reference: https://github.com/openai/codex

### Google Anti Gravity

The latest v1.1.8 live smoke exited 0 after AGY created its requested file and
showed parser/tool activity without a permission prompt. It wrote a valid fallback
`smoke_test_result`; Ralph Workflow validated and promoted it to the canonical
artifact at `.agent/artifacts/smoke_test_result.md` and recorded its receipt in
`.agent/state.db`; because AGY missed the MCP completion call, completion
evidence was absent and the verdict was `DEGRADED (absent)` (the host does not
synthesize completion evidence). Direct MCP submission and fallback promotion use
the same validation and canonical receipt transaction.

The same fallback-promotion path remains available if an agent cannot call the
submission tool: write `.agent/tmp/<type>.md`, then
`promote_fallback_artifact` validates and promotes it to the identical canonical
receipt. See [Markdown fallback promotion](../agents/artifact-submission-contract.md#markdown-fallback-promotion).

Run the manual paid diagnostic deliberately after an AGY update and record the
result in `tmp/agy-source-of-truth.txt`.

## 3. Known Bugs and Limitations

### Claude Code

- **Bug #25589**: `--disallowedTools` ignores MCP tools when combined with `--mcp-config`. Ralph Workflow does not use a disallowed-list or a restrictive `--tools` keep-list.
- **Bug #13077**: `--allowedTools` wildcards do not match MCP tools. Ralph Workflow avoids wildcard-based Claude approvals and instead derives an exact per-session Ralph Workflow MCP allowlist from the live runtime endpoint.
- **Bug #32079**: `--tools ""` combined with `--mcp-config` and a system prompt larger than 18 KB causes Claude Code to exit silently. Ralph Workflow does not pass `--tools`, so this empty-string combination is not used.

### OpenCode

- The `OPENCODE_CONFIG_CONTENT` mechanism is verified empirically. OpenCode does not document an official API contract for config injection at startup. If a future OpenCode release changes how this is processed, enforcement may regress without warning.
- **An operator's OpenCode MCP servers run outside Ralph Workflow's capability gate.** Because the `mcp` map is deep-merged rather than replaced, the operator's servers stay in the session. Ralph Workflow discovers them (`load_existing_opencode_upstream_servers`) and reports the ones that run outside its gate, but it does not re-expose them as `ralph_upstream__*` proxies: `OpencodeRuntimeResolver` seeds `build_opencode_provider_config` from the `OPENCODE_CONFIG_CONTENT` environment variable alone, which is normally unset, so the computed upstream set is empty. Those servers' tools are therefore reachable by the agent without passing through `ToolBridge` metadata or session capability policy, and their calls do not appear in Ralph Workflow's tool ledger. Nothing is taken away from the operator; what is missing is the audit and policy layer Ralph Workflow applies to the Claude, Codex, AGY, Cursor, and Kimi transports.

### Codex

- No `--tools` CLI flag or equivalent exists for Codex. There is no native-tool-free mode.
- `apply_patch` and core editing primitives remain active regardless of `[features]` settings.

### Google Anti Gravity

- `serverUrl` is the AGY HTTP field name; `url` is used by Ralph Workflow Workflow's internal upstream normalization.

## 4. How Ralph Workflow Verifies Enforcement

Ralph Workflow's test suite covers enforcement through agent invocation tests:

- **`tests/test_agents_invoke_1.py`** through **`tests/test_agents_invoke_5.py`** verify Claude, OpenCode, Codex, and AGY invocation enforcement.
- **`tests/test_agy_execution_contract.py`** proves AGY uses `AgyExecutionStrategy` with `supports_session_continuation()=False` and `supports_completion_enforcement()=True`, and that clean exit without `declare_complete` raises `AgentInvocationError` (non-retryable — no retry loop).
- **`tests/test_agy_runner_no_retry.py`** verifies that AGY missing-completion reaches `AGENT_FAILURE` via the `check_process_result` seam with exactly one invoke attempt (no retry loop), and that a completion-evidenced AGY run is accepted by the runner, returning `PipelineEvent.AGENT_SUCCESS`.
- **`tests/mcp/test_claude_transport.py`** verifies Claude upstream discovery across all five on-disk sources, the `plugin_<plugin>_<server>` namespacing, and the `disabledMcpjsonServers` precedence (a declined project server is dropped while a same-named user-scope server survives).
- **`tests/agents/invoke/test_claude_strict_mcp_config_gap.py`** verifies that building the Claude command does not pass `--strict-mcp-config`, preserving provider-native MCP sources.
- **`tests/mcp/test_agy_transport.py`** verifies the AGY transport helpers, including `serverUrl` normalization for HTTP upstream servers.
- **`tests/test_agy_workspace_mcp.py`** verifies workspace-level MCP config injection/restore and that the written config is Ralph Workflow-only.
- **`tests/agents/test_invoke_mcp_merge.py`** verifies `invoke_agent()` writes and restores `.agents/mcp_config.json` with only the Ralph Workflow entry.

Transport selection and alias routing are verified in **`tests/test_agent_registry.py`**, which checks that `ccs` aliases resolve to the correct CLI and that each CLI receives the appropriate transport configuration.

Run these tests with:

```bash
cd ralph-workflow
pytest tests/test_agents_invoke_1.py tests/test_agents_invoke_2.py tests/test_agents_invoke_3.py tests/test_agents_invoke_4.py tests/test_agents_invoke_5.py tests/test_agy_workspace_mcp.py tests/agents/test_invoke_mcp_merge.py -q
```

## 5. Follow-Up

### MCP Reachability Preflight

An unreachable required MCP server can still prevent an agent from submitting Ralph Workflow artifacts even though its native tools remain available.

Ralph Workflow ships a built-in MCP reachability preflight via `ralph --check-mcp`. Running this command validates all configured MCP servers and exits with code 0 on success or non-zero on failure. The preflight is implemented in `ralph/cli/main.py` (`handle_check_mcp`) and calls `validate_custom_mcp_servers` from `ralph/pipeline/runner.py`, which probes each configured server for reachability. Running `ralph --check-mcp` before the first AGY (or any agent) run is the recommended way to catch unreachable MCP servers before they produce confusing agent failures.

### Prompt Size Monitoring

The Claude Code bug #32079 limitation (18 KB system prompt threshold) should be monitored. If Ralph Workflow's system prompt grows significantly, a check should be added to `invoke.py` that fails fast with a clear error rather than silently exiting.
