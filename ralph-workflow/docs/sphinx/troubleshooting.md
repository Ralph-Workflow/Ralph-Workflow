# Troubleshooting

> **New to Ralph Workflow?** Start with the [Getting Started](getting-started.md) walkthrough — it explains the same flow with more context.

Use this page when a run does not behave the way you expect. It is organized around symptoms, likely causes, and the next command or file to check. Open bugs and their workarounds are in [Known issues](known-issues.md).

## I just installed Ralph Workflow and don't know what to do

See the [Getting Started](getting-started.md) walkthrough — it takes you from install to your first pipeline run step by step, without assuming any prior knowledge.

## PROMPT.md still has the starter sentinel

**Symptom:** Running `ralph` fails immediately with an error about the starter template.

**Cause:** The `PROMPT.md` file still contains the `<!-- ralph:starter-prompt ... -->` sentinel that `ralph --init` places at the top. Ralph Workflow refuses to run while this sentinel is present so you cannot accidentally run the pipeline against the placeholder task.

**Fix:** Open `PROMPT.md`, replace the example content with your actual task description, and remove the sentinel comment at the top. Then the human operator can re-run `ralph` from their shell.

## No agents on PATH

**Symptom:** `ralph --diagnose` shows agents as `missing` in the PATH column, or the pipeline fails when it tries to invoke an agent.

**Fix:** Install the agent binary and ensure it is on your `PATH`:

- **Claude Code**: see <https://docs.claude.com/claude-code>
- **Codex CLI**: see <https://github.com/openai/codex>
- **opencode**: see <https://opencode.ai>
- **Nanocoder**: see <https://docs.nanocollective.org/nanocoder/docs>
- **Google Anti Gravity (agy)**: see <https://github.com/google-antigravity/antigravity-cli>
- **Pi.dev (pi)**: see <https://pi.dev/docs/latest/usage>
- **Cursor Agent (agent)**: see <https://docs.cursor.com/agent>

Verify after installation:

```bash
ralph --diagnose
```

The PATH column in the Agents table should show `on PATH` in green.

## Checkout install fails or `rdev` did not refresh

**Symptom:** `make install` or `make dev` stops before installing `rdev`, says
that `uv` is required, reports lock drift, names a locked sync failure, or says
another install is updating `rdev`.

**Fix:** Run checkout installs only on Linux, macOS, or WSL. On native Windows,
install the published package with `pipx install ralph-workflow` or `pip install
ralph-workflow`. On a supported checkout platform:

1. Install or upgrade `uv` until `uv --version` reports 0.7.0 or newer.
2. If `uv lock --check` reports drift, run `uv lock` from the checkout and
   commit the resulting `uv.lock` change.
3. Fix the dependency or interpreter error named by `uv sync --locked --extra
   dev`, then retry.
4. If another installer holds the shared lock, wait for it to finish and retry.

The failed candidate is not published. The prior immutable generation and
`rdev` launcher stay available; abandoned staging is discarded safely on the
next install. See [CONTRIBUTING](../../CONTRIBUTING.md#dev-build-vs-stable-build)
for the full checkout transaction contract.

## Cursor agent not detected

**Symptom:** `ralph --diagnose` reports the Cursor agent (`agent` binary) is
`missing` even though `which agent` returns a path, or `ralph
smoke-interactive-cursor` fails with a `cursor binary not found` diagnostic.

**Fix:** Verify the `agent` binary is on `PATH` from the same shell you
launch `ralph` from:

```bash
agent --version
```

The Cursor CLI resolves its own default credentials; `CURSOR_API_KEY` is
an optional explicit override. Set `RALPH_CURSOR_BINARY` to a custom wrapper,
alternate live binary, or operator-wired test stub if the binary is not on
`PATH`; non-executable paths are ignored with a WARNING.

## Cursor authentication required

**Symptom:** A Cursor run reports `Authentication required` or asks you to run
`agent login` or set `CURSOR_API_KEY`.

**Cause:** Cursor Agent could not resolve an API key or projected file-backed
login. Ralph-managed Cursor runs never touch the macOS Keychain: every run uses
`AGENT_CLI_CREDENTIAL_STORE=file`, or `memory` when explicitly requested, and
removes inherited `SSH_CLIENT`, `SSH_TTY`, and `SSH_CONNECTION` markers before
spawning Cursor. A login stored only in the Keychain is unusable by Ralph Workflow.

**Fix:** Create a file-backed login once as the operator:

```bash
AGENT_CLI_CREDENTIAL_STORE=file agent login
```

Cursor may store this file at `~/.config/cursor/auth.json` (or
`$XDG_CONFIG_HOME/cursor/auth.json`) or at `~/.cursor/auth.json`; Ralph Workflow
projects a valid file into both private locations. If neither file is valid, it
extracts the logged-in Cursor IDE token from the local state database into those
private file-store paths. Alternatively, set `CURSOR_API_KEY`. A missing, empty,
or invalid schema credential raises `MissingCredentialsError` before Cursor is
spawned, so macOS and Linux cannot trigger a Keychain prompt or dialog. Re-run
`ralph smoke-interactive-cursor --agent 'cursor/auto'` to verify the credential path.

## AGY transport unavailable on Windows

**Symptom:** The AGY transport fails immediately on Windows, or the run log reports that PTY-backed terminal handling is supported only on POSIX platforms.

**Cause:** Ralph Workflow invokes AGY via a PTY so AGY's `isatty()` check in `--print` mode succeeds. That transport depends on POSIX terminal APIs (`openpty`, `fork`, controlling-terminal setup), so it supports Linux and macOS directly but not native Windows terminals through the same code path.

**Fix:**

- Use WSL2 or a POSIX-compatible environment on Windows.
- Or route the phase to another headless transport such as Codex, OpenCode, or Nanocoder.

The full AGY and Pi end-to-end smoke walkthroughs (including mock-backed deterministic verification, parity table column meanings, mock-vs-live diagnostic paths, and how the upstream `agy` binary or the local `pi` binary is exercised) live in [ralph-workflow/docs/agents/architecture.md](agents/architecture.md#agy-and-pi-end-to-end-smoke-walkthroughs). That page is the canonical home for the per-transport smoke details; the troubleshooting index stays short on purpose.

## MCP servers fail to start

**Symptom:** `ralph --check-mcp` or `ralph --diagnose` reports MCP server errors.

**Common causes and fixes:**

1. **Wrong command path** — check the `command` field in `.agent/mcp.toml`. Ensure the binary exists and is executable.
2. **Missing environment variables** — some MCP servers require API keys or tokens. Add them to your shell environment or to the `env` section in `.agent/mcp.toml`.
3. **Port conflict** — if your MCP server uses a fixed port, check that no other process is using it.

Validate after fixing:

```bash
ralph --check-mcp
```

## Agent run times out even though the transcript showed activity

**Symptom:** Ralph Workflow reports an inactivity timeout or a stale session retry after an agent run that appeared active.

**Cause:** Ralph Workflow decides idleness from real provider activity, not just from what happened to appear on screen. Streaming deltas, lifecycle events, tool calls, and tool results count as activity; blank heartbeat lines do not. If Ralph Workflow has to kill the subprocess for inactivity, any captured session ID is treated as unsafe and the retry starts fresh unless the transport explicitly supports safe resume after forced termination.

**Fix:** Read `<workspace>/.agent/watchdog-fire-events.jsonl`: every watchdog kill appends one JSON line with the `rule` that fired (for example `no_output_deadline`, `repeated_error_loop`, `repeated_identical_tool_call`, `children_persist_too_long`), the `timeout_seconds`, the kill `message`, and a `snapshot` of the watchdog state (`live_subagent_count`, `mcp_tool_call_count`, `last_activity_kind`, `idle_elapsed_seconds`). If a command was still running, the message and the snapshot (`open_command`, `open_command_seconds`) name its program, or only the command tool if the program is unclear, and how long ago it started. The retry prompt carries the same rule and snapshot facts as `watchdog rule <rule>: ...`. A loop-breaker rule means the agent was stopped for repeating itself, not for silence. The watchdog log line still shows `reason`, `last_activity_kind`, and `resume_safe`. If the next attempt reports `No conversation found with session ID`, recovery treats it as a stale session and retries fresh within the remaining budget.

## Conflict resolution ended while rebasing or merging

**Symptom:** The run output names `CONFLICT_INACTIVITY`, `OPERATOR_CAP_REACHED`, or `SUPERVISION_INFRASTRUCTURE_FAILURE` while resolving a merge or paused rebase.

**Cause and next action:**

- **`CONFLICT_INACTIVITY`** means no recognized activity arrived for the fixed `900`-second conflict-resolution window. The output includes the last activity kind and time, total attempt duration, and unresolved paths. Inspect that path list and the resolver transcript before retrying.
- **`OPERATOR_CAP_REACHED`** means `[conflict_resolution].total_resolution_cap_seconds` was configured and elapsed across the entire merge resolution or multi-stop rebase. This is not an idle or hang diagnosis. Remove the cap or increase it in `ralph-workflow.toml` if active large conflicts need more time.
- **`SUPERVISION_INFRASTRUCTURE_FAILURE`** means the authenticated standalone-MCP activity relay could not deliver or acknowledge an MCP tool event. Ralph Workflow stops rather than falsely classifying the resolver as idle. Check the local MCP process log, repair the tool surface, and re-run; do not treat this as a conflict-resolution failure.
- **`TRANSPORT_LOOP_DETECTED`** means repeated failing transport activity was evidence that the attempt could not succeed. Ralph Workflow hands over through the configured chain without charging the conflict work; inspect the relay/tool logs before retrying.
- **No-progress observation** means activity continued without a recorded resolver advance. It is reported separately from a hang or conflict verdict; inspect unresolved paths and tool availability before deciding whether to retry.
- **Out-of-reach** means Ralph Workflow classified a binary, unreadable, or otherwise unsafe conflict before handing it to an agent. Choose and record a safe side or resolve the repository state manually, then retry.
- **Budget suppression** means the same durable identity already failed without relevant new information. Change the conflict inputs or resolve it manually; Ralph Workflow will not start another identical resolver attempt.

Ralph Workflow reaps the resolver and MCP process tree before it scans markers, continues a rebase, commits a merge, or hands a non-success result to the existing deterministic abort path. Landed rebase-stop SHAs and remaining conflict identity are persisted in `.ralph/conflict-resolution-progress.json`; abort does not drop already-landed stops, and the next attempt resumes at the first unlanded stop. Recovery uses the configured `rebase_conflict_resolution` chain's retry, backoff, and fallback behavior; add a second chain candidate if the load-time no-fallback warning applies.

See [Configuration](configuration.md#conflict_resolution) for the fixed window, routing caps, and optional operator cap.

## Interactive agent reports an invalid provider or model

**Symptom:** An interactive agent starts, prints a provider/model configuration error, and makes no task progress. For Nanocoder this can look like `Provider '...' not found in agents.config.json`.

**Cause:** Interactive agents can validate provider/model configuration inside their TUI after the PTY has already started. Ralph Workflow treats these startup/configuration lines as terminal invocation failures, not as normal model output.

**Fix:** Run the smoke test with the exact alias from the pipeline chain, for example:

```bash
python -m ralph smoke-interactive-nanocoder --agent 'nanocoder/MiniMax Coding/MiniMax-M3'
```

If the smoke report shows the same provider/model error, fix the agent's provider/model alias or local agent config before starting an unattended run.

## Nanocoder shows the welcome screen but does not start the task

**Symptom:** Nanocoder prints its banner and `Tips for getting started`, then shows the task text as pasted input or sits at `What would you like me to help with?` without tool or model progress.

**Cause:** Nanocoder has two bad integration traps. Its JSON/plain automation path has a hidden long-run action limit, observed around 100 actions, so Ralph Workflow must keep Nanocoder on the PTY-backed Ink runtime. At the same time, Nanocoder's interactive editor buffer is not a stable prompt-submission API. If Ralph Workflow drives the editor by pasted PTY input, startup output can leave the task text in the editor instead of submitting a model turn.

**Fix:** Run the Nanocoder smoke test with the same alias used by the pipeline:

```bash
python -m ralph smoke-interactive-nanocoder --agent 'nanocoder/MiniMax Coding/MiniMax-M3'
```

The smoke test should fail if prompt submission regresses. If an older run is already stuck at the Nanocoder welcome screen, stop that run and restart it after upgrading Ralph Workflow.

## Nanocoder exits with "Conversation exceeded 50 turns"

**Symptom:** A Nanocoder run fails partway through a complex task with the message `Conversation exceeded 50 turns` in the run log.

**Cause:** Nanocoder's JSON/plain automation path has a hidden long-run action limit. The visible failure may appear as `Conversation exceeded 50 turns`, and longer JSON/plain runs have also been observed to bug out around 100 actions. Ralph Workflow's maintained Nanocoder path must stay on the PTY-backed Ink runtime instead of relying on JSON/plain mode as the durable backend.

**Fix options:**

- **Use a different agent for complex tasks.** Claude Code, OpenCode, and Google Anti Gravity do not have an equivalent per-run turn cap when invoked headlessly. If your task regularly exceeds 50 tool exchanges, route that phase to one of those agents.
- **Keep Nanocoder on the maintained interactive path.** Do not switch Ralph Workflow's Nanocoder backend to JSON/plain mode to avoid TUI complexity; that reintroduces the hidden action-limit bug.
- **Break the task into smaller phases.** If Nanocoder is your only option, split the `PROMPT.md` task into smaller steps. Ralph Workflow's checkpoint and phase system is designed to compose smaller phase outputs.

## `make verify` fails after editing config

**Symptom:** `ruff`, `mypy`, or `pytest` fails after editing configuration or source files.

**Fix sequence:**

1. Run `make ruff-fix` to auto-fix lint issues.
2. Run `uv run python -m mypy ralph/` to find type errors and fix them manually.
3. Run `uv run pytest tests/ -q` to find failing tests and fix root causes.
4. Re-run `make verify` to confirm all checks pass.

Do not lower coverage thresholds or suppress warnings — fix the underlying issue.

## How to read a `[run-end]` block

The `[run-end]` block is emitted at the end of every pipeline run. Ralph Workflow exposes exactly ONE display mode: ``default``. There is no width-based dispatch. The block always uses the same multi-line shape at every terminal width, with counters grouped on the second and third lines:

```
MILESTONE META [run-end] ◆ Ralph Workflow run end
INFO     META [run-end] phase=complete elapsed=42.3s exit=completed
INFO     META [run-end] agent_calls=7 content_blocks=12 thinking_blocks=4 tool_calls=28 errors=0
```

Key fields:

| Field | Meaning |
|-------|---------|
| `phase` | Final phase reached (`complete` = success, `failed` = error) |
| `elapsed` | Total wall-clock time for the run |
| `exit` | Why the run ended: `completed`, `failed`, `interrupted`, or `exited` |
| `content_blocks` | Number of agent text output blocks |
| `tool_calls` | Total MCP tool calls made by all agents |
| `errors` | Number of agent error events |
| `agent_calls` | Total agent subprocess invocations |

## When to use `--no-resume` vs `--resume`

These are operator-side shell flags for the human running Ralph Workflow. They are not instructions for an in-session agent to spawn another `ralph` process recursively.

| Flag | When to use |
|------|------------|
| `--resume` | You interrupted a run and want Ralph Workflow to continue from the saved checkpoint |
| `--no-resume` | You want to ignore any saved checkpoint and start fresh |
| (neither) | Default: Ralph Workflow starts a fresh run without loading checkpoint state |

From the human operator shell, `ralph --inspect-checkpoint` shows what the current checkpoint contains before deciding.

## Background child work seems to hang indefinitely

**Symptom:** Ralph Workflow keeps saying that an agent *"is still waiting for its background work"* even after the agent subprocess has returned. The run never completes.

**Cause:** A child counts as alive only when it renews its progress or heartbeat lease within the configured TTL. If a process still exists but no fresh evidence remains, Ralph Workflow stops treating it as healthy active work and moves toward retry or recovery.

The waiting line says how long ago the agent or one of its subagents was last active, how much of the limit is used and what shows that work goes on:

```
agy/gemini is still waiting for its background work, last activity 9 min ago (4 of 30 min used): a process it started is using the CPU
```

The wait, and with it the used part of the limit, starts only after 5 minutes without output, so the first number is usually the larger one. The used part adds up over the whole agent run, except for an OpenCode model that thinks for a long time and then delivers an answer or a finished tool call: that wait no longer counts. An AGY agent whose subagents work and that runs no tool itself is shown as waiting after 30 seconds, but the limit still starts to count after 5 minutes. The line appears when the wait starts or ends and when something changes, otherwise every 2 minutes and, after 10 minutes, every 5 minutes. The limit shown is the one that ends first: the limit for waiting or, while subagents make progress, the limit for the whole agent run (95 minutes by default). Within the last 5 minutes before the limit it starts with `STOP NEAR` and appears every minute. If the agent is stopped, the last line names the limit and the reason.

The status bar shows `WAITING: subagents, active, 9 min so far`, or `WAITING: busy process, quiet 12 min` (the time since the last activity) when nothing happened for longer than the watchdog's report interval (30 s by default), as long as there is evidence of work, and `STALLED` only when there is none.

If the line ends with *"nothing shows that it is still working"* or *"a process it started is alive but shows no work"*, the child has gone quiet and the watchdog applies the shorter **no-progress ceiling** (default: 600 s) instead of the full ceiling (1800 s). A stuck child that makes no progress is therefore detected and escalated faster.

If the line ends with *"a process it started is using the CPU"*, a process the agent started (for example a long shell command) is still using CPU even though the agent prints nothing. Ralph Workflow keeps waiting instead of firing the no-output deadline, up to the full ceiling (1800 s); once that process stops using CPU, the normal no-output deadline applies again.

A command that an agent runs with its own command tool and that uses no CPU, for example because it waits for the network, gets up to 600 s without output when Codex, agy, Claude or Pi runs it. If several commands run, this extra time ends for all of them as soon as one reports its end. Nanocoder reports a command only after it has ended, so Ralph Workflow cannot tell that such a command is running there and stops Nanocoder after the normal no-output deadline (300 s); run long commands with Ralph Workflow's `exec` tool instead.

The internal evidence name (`alive_by=`) is in the debug log.

If you see `alive_by=child_task_alive`, a subagent waits for a command that is still alive but neither prints nor uses CPU, for example one that queues for a free slot. This wait also counts toward the full ceiling (1800 s).

**Fix if child genuinely hangs:** Check the child agent log for errors. The parent will fire `CHILDREN_PERSIST_TOO_LONG` when the applicable ceiling is reached:
- No-progress ceiling (default 600 s) if child is alive but not making progress
- Full ceiling (default 1800 s) if child is making genuine progress

## Default Claude transport exited without completing

**Symptom:** The pipeline retried the default Claude transport, or the run log shows `RESUMABLE_CONTINUE` after a Claude invocation.

The detailed completion-evidence walkthrough (canonical SQLite store, fallback paths, repair loop, single-shot and staged-flow checks) lives in [Recovery](recovery.md).

## Default Claude transport unavailable on Windows

**Symptom:** The default Claude transport fails immediately on Windows, or the run log reports that PTY-backed terminal handling is supported only on POSIX platforms.

**Cause:** Ralph Workflow may use PTY-backed terminal handling for the default Claude transport on POSIX systems. That transport depends on POSIX terminal APIs (`openpty`, `fork`, controlling-terminal setup), so it supports Linux and macOS directly but not native Windows terminals through the same code path.

**Fix:**

- Use `claude-headless` on Windows when you need Claude specifically.
- Or route the phase to another headless transport such as Codex or OpenCode.
- For a live semantic check of the transport behavior, the human operator can run `python -m ralph smoke-interactive-claude` on Linux or macOS from a shell outside the managed agent session.

## Ctrl+C ignored on a stuck PTY run

**Symptom:** The agent appears wedged (no output for > the idle timeout). Pressing Ctrl+C once does not interrupt the run. The user has to press Ctrl+C a second time to force a kill, which terminates the entire pipeline.

**Cause:** On a wedged PTY agent run, a shutdown that does not target the agent's process group does not interrupt the run quickly enough, so the first SIGINT appears to be ignored.

**Fix:** `InterruptController` has a `shutdown_all_for_label` field and a `kill_label` keyword argument on `begin_interrupt`. The factory `controller_from_process_manager` wires a closure that calls `manager.shutdown_all_for_label(label_prefix, grace_period_s=...)`. The runner passes `kill_label="invoke:"` so the first SIGINT targets the agent's specific label (e.g. `invoke:claude`). The controller is the single source of truth for interrupt-driven shutdown — there is no parallel `kill_label` mechanism in `handle_keyboard_interrupt`.

## Successful tool result, then wedge

**Symptom:** The agent produces a successful tool result, the live MCP server logs the result, and then nothing meaningful is emitted before the inactivity timeout fires.

See [MCP Architecture](mcp-architecture.md#mcp-tools) for the dual-alias rule and [Recovery](recovery.md#tool-availability-failures) for the bounded recovery path.

## Tool-availability failures

**Symptom:** The recovery controller reports `reset_tool_registry=True` on a failure that recurs multiple times. The error message in the recovery log contains the substring `tool-registry-reset exhausted` and the run terminates with a hard cap error.

See [Recovery](recovery.md#tool-availability-failures) for the three additive caps and the bounded recovery path.

## Conflict resolution looks healthy but never finishes

**Symptom:** Status shows recent activity, the unresolved file count does not fall, and the run later reports an unresolvable conflict.

**Cause:** A dead tool surface or `transport_loop_detected` / supervision-relay failure does not count as liveness. A relay sender failure fails MCP health probes, allowing Ralph Workflow to interrupt the affected attempt even without agent output. Repeated fault markers in agent activity provide a fallback after five observations; a single quoted marker does not end the attempt. Conflict resolution hands over to the next chain candidate without charging the conflict budget. Fresh error output cannot keep a confirmed failing attempt alive. Elapsed child-wait time does not kill a progressing resolver. Silence ends the session as `CONFLICT_INACTIVITY` after `inactivity_timeout_seconds` (default 900s). The optional `total_resolution_cap_seconds` is off by default and is named `OPERATOR_CAP_REACHED` when it fires.

**Fix:** Read the ending line for the typed reason, last activity vs last progress, candidates tried, and unresolved paths. If the chain has a single agent, add a fallback in `[agent_chains.rebase_conflict_resolution]` — load warns when there is no fallback. If output says the conflict budget is exhausted, Ralph Workflow has stopped starting rebases for that identity; a distinct remote conflict can still run because it uses `scope=remote`.

## Commit review rejected the run

**Symptom:** The run stops in `failed_terminal` during or after a commit review phase (`development_commit_review` or `development_final_commit_review`), reporting that the pending changes were rejected.

**Cause:** Commit review is a damage gate and edit phase against accidental mass deletion or protected-path modification. Consecutive rejections are tracked by the `commit_review_rejections` counter (default warning threshold: `2`, matching `CommitReviewPolicy.max_rejections`). Every rejection preserves the rejected proposal ref, restores the complete run-start baseline, and returns to development; reaching the threshold or the cycle timebox only raises the warning severity.

**Recovery:** A rejected run preserves the full rejected tree in a Git proposal ref before resetting the workspace:

- Proposal ref: `refs/ralph/proposals/<run>/<iteration>`

To see what the rejected proposal changed, and to read one file of it, run:

```bash
git diff refs/ralph/proposals/<run>/<iteration>^ refs/ralph/proposals/<run>/<iteration>
git show refs/ralph/proposals/<run>/<iteration>:<path>
```

Restore only files that the diff lists, one at a time, with `git show <proposal-ref>:<path> > <path>`. Do not write the whole proposal over the working tree: it holds old versions of files that later commits changed. If a later commit changed a file you restore, carry your part over by hand.

Inspect the rejection reason in the run output or proposal metadata, adjust your prompt or configuration if needed, and re-run `ralph`.

## Related pages

- [Getting Started](getting-started.md) — step-by-step first-run walkthrough
- [CLI Reference](cli.md) — all flags and sub-commands
- [Configuration Reference](configuration.md) — config file structure and FAQ
- [Recovery](recovery.md) — failure classification and retry behavior
- [MCP Architecture](mcp-architecture.md) — MCP server, tool registry, and dual-alias exposure
