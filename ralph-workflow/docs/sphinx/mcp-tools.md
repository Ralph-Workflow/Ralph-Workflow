# MCP Tools Reference

This page documents the MCP tools that ralph-workflow exposes and the timeout contract every tool call must satisfy.


Ralph Workflow runs a private MCP (Model Context Protocol) server for each agent invocation. Agents connect to it automatically; you do not need to wire it up by hand. The server exposes workspace access, artifact submission, coordination, and web tools, all gated by the capability set for the current session drain.

## Native Tools

The following tools are exposed directly by Ralph Workflow's MCP server. The
capability gate column lists the capability that must be present in the session for
the tool to be callable.

The table below uses a few drain groupings:

- **all** — every drain: planning, development, development\_analysis, development\_commit,
  review, review\_analysis, review\_commit, fix, commit
- **write drains** — development, fix only
- **commit drains** — development\_commit, review\_commit, commit
- **non-analysis/commit** — planning, development, review, fix (web.search opt-in)

| Tool name | Capability gate | Granted to drains | Brief description |
|-----------|----------------|-------------------|-------------------|
| `read_file` | `workspace.read` | all | Read a UTF-8 file, with optional partial read params (line_start/line_end, head, tail, offset/limit). Returns structured JSON when partial params are used. |
| `read_multiple_files` | `workspace.read` | all | Read multiple files in one call, per-file success/failure |
| `stat_path` | `workspace.metadata_read` | all | Get file metadata/stat (type, size, created, modified, mode) |
| `list_allowed_roots` | `workspace.read` | all | Return configured allowed workspace root paths |
| `write_file` | `workspace.write_tracked` | write drains | Write or overwrite a tracked file |
| `list_directory` | `workspace.read` | all | List entries in a directory |
| `list_directory_recursive` | `workspace.read` | all | Recursive directory listing (text dump) |
| `directory_tree` | `workspace.read` | all | Structured JSON tree with max_depth and exclude_patterns support |
| `search_files` | `workspace.read` | all | File search by path pattern (`*`, `?`, `**`, `[abc]`, `{a,b}`), with exclude and limit; files excluded by `.gitignore` are not searched unless `include_ignored=true` or `path` is an ignored folder |
| `grep_files` | `workspace.read` | all | Content search through ripgrep (regex/literal, case/whole-word, context lines, include/exclude, `include_ignored`), returned as compact text |
| `edit_file` | `workspace.edit` | write drains | Structured edit with dry_run preview and unified diff; every edit needs `oldText` and `newText`, an empty `newText` deletes, `replaceAll` replaces every match |
| `append_file` | `workspace.edit` | write drains | Append content to a file |
| `create_directory` | `workspace.edit` | write drains | Create a directory and all parents |
| `move_file` | `workspace.edit` | write drains | Move or rename a file/directory |
| `copy_file` | `workspace.edit` | write drains | Copy a file/directory |
| `delete_path` | `workspace.delete` | write drains | Delete file or directory (distinct destructive capability) |
| `git_status` | `git.status_read` | all | Current git status |
| `git_diff` | `git.diff_read` | all | Current git diff, or the diff against `ref`; `staged` shows the index and `path` limits it to files or folders; for a file inside a linked repository pass that repository as `cwd` |
| `git_log` | `git.status_read` | all | Recent commit log, from `ref` and for `path` when they are given |
| `git_show` | `git.status_read` | all | Show a git object; `path` limits a commit to its change of these files |
| `exec` | `process.exec_bounded` | write drains | Execute a bounded subprocess, from the workspace root unless `cwd` names another folder |
| `unsafe_exec` | `process.exec_unbounded` | write drains | Execute an unrestricted shell command in the real workspace directory (use when `exec` sandbox overhead is too high) |
| `raw_exec` | `process.exec_unbounded` | write drains | Alias for `unsafe_exec` — same handler, same permissions, unrestricted shell execution with no sandbox overhead |
| `ralph_submit_md_artifact` | `artifact.submit` | all | Validate and submit one complete markdown artifact document |
| `ralph_verify_md_artifact` | `artifact.plan_read` | all | Check a markdown artifact without persisting it; diagnostics match submission |
| `ralph_stage_md_artifact` | `artifact.submit` | all | Stage a large markdown artifact incrementally: append to (or replace) a persisted draft; returns section outline and non-gating diagnostics |
| `ralph_edit_md_artifact` | `artifact.submit` | all | Edit a staged markdown artifact in place via `oldText`/`newText` pairs; the edit is itself a canonical submission |
| `ralph_get_md_draft` | `artifact.plan_read` | all | Return the staged markdown draft and its current diagnostics (resume after interruption) |
| `ralph_discard_md_draft` | `artifact.submit` | all | Discard the staged markdown draft for one artifact type |
| `ralph_finalize_md_artifact` | `artifact.submit` | all | Validate the assembled draft with the submission gate and submit it canonically; on failure the draft is kept for repair |
| `ralph_index_status` | `workspace.metadata_read` | all | Report the indexed exploration index health and freshness (lexical + Python/Markdown structure + graph) |
| `ralph_reindex` | `workspace.read` | all | Run a bounded changed/full reindex of the indexed exploration index |
| `report_progress` | `run.report_progress` | write drains, commit drains | Report progress to the pipeline |
| `declare_complete` | `artifact.submit` | all | Declare that the agent has finished; an error names the next step while the phase's required artifact is not submitted and no valid fallback file exists; after three refusals the reply also tells an agent that cannot do it to end its turn |
| `coordinate` | `artifact.plan_write` | planning | Parallel worker coordination |
| `read_env` | `env.read` | write drains | Read an environment variable as a command run with `exec` would see it |
| `web_search` | `web.search` | non-commit drains (default-enabled) | Search the web via configured backends |
| `visit_url` | `web.visit` | non-commit drains (granted by default) | Fetch and extract text from a single URL |
| `download_url` | `web.visit` | non-commit drains (granted by default) | Download a URL to a workspace path; bounded by `max_bytes`; same SSRF posture as `visit_url` |
| `read_media` | `media.read` | all (default-on; opt-out via mcp.toml) | Read a media file — images, PDFs, documents, audio, video; inline or resource-reference delivery based on model capability |
| `read_image` | `media.read` | all (default-on; opt-out via mcp.toml) | Compatibility alias for `read_media` for image inputs; follows the same capability-aware delivery contract (inline image when supported, resource reference or explicit error otherwise) |
| `ralph_graph` | `workspace.read` | all | Graph-native queries against the indexed substrate (`neighbors` / `path` / `impact` / `hubs` / `tests`) with bounded `timeout_ms` and cooperative `cancel`; see [Indexed exploration](#indexed-exploration) below |

Claude exposes every tool as `mcp__ralph__<tool>` (e.g., `mcp__ralph__read_file`).
See `ralph.mcp.tools.names` for the canonical name constants.

### exec invocation notes

`exec` accepts any of these calling styles:

- `{"command": "python", "args": ["-m", "pytest"]}`
- `{"command": "python -m pytest"}`
- `{"command": ["python", "-m", "pytest"]}`
- `{"argv": ["python", "-m", "pytest"]}`

Quoted arguments inside string forms are preserved, so values containing spaces stay as a single argument. When a command **string** carries an unquoted control operator (`|`, `&&`, `||`, `;`, `>`, `<`), `exec` runs it through `sh -c` so the pipeline is interpreted normally — but the command blacklist (privilege escalation, destructive system commands, external `curl`/`wget`, network tunnels, container escapes, bulk file operations) is enforced against **every** command in the pipeline first, so a blacklisted command hiding after a separator (`echo hi; sudo rm -rf /`) is still denied. An argv **array** (`{"command": ["ls", "|", "grep", "py"]}`) is always literal argv and is never shell-interpreted. If you need file edits, git operations, or structured reads, prefer the dedicated MCP tools.

`exec` runs inside a private, resettable sandbox pool keyed by the absolute workspace path. The pool keeps the isolation contract strict while avoiding per-run overlay churn:

- each leased sandbox slot is fully reset before the subprocess starts
- the slot worktree is removed again when the exec call finishes
- writes and git mutations stay inside the leased sandbox slot, never the real workspace
- same-workspace concurrent exec calls can run in parallel by leasing different sandbox slots from the pool
- cross-workspace exec calls remain isolated because each workspace hash gets its own pool namespace
- Ralph Workflow persists a small learned target slot count per workspace and can grow or shrink the pool over time based on observed contention

This pooling behavior is an internal optimization and concurrency contract, not a public API surface. The observable `exec` semantics stay the same: bounded subprocess execution from the workspace root with strict workspace isolation.

A result with a non-zero exit code is an error, with one exception: when the whole command is one `grep`, `rg` or `git grep`, exit code 1 with nothing on stderr means that nothing matched. The result then says `Exit code: 1 (no match)` and is not an error.

`cwd` names the folder the command starts in, absolute or relative to the workspace root, for `exec`, `unsafe_exec` and `raw_exec` (`ralph/mcp/tools/_exec_directory.py`). Without it the command starts in the workspace root. The folder must lie inside a folder that `list_allowed_roots` names, after symlinks and `..` are resolved. The command policy, the script check and the host gate slot use this folder. The result names it when it is not the workspace root.

### Long command output

When stdout or stderr is longer than 128 KiB, `exec`, `unsafe_exec`, `raw_exec` and `exec_wait` show the first and the last 8192 characters of it and name a file in `.agent/tmp` (`ralph-exec-*.txt`) with the rest. stdout and stderr have separate files.

- Up to 4 MiB per stream the file holds the complete output, and `read_file` can read it whole.
- Beyond that the file holds the start and the end, with a line in between that says how many bytes are missing. The reply gives the same number.
- While the command runs, the file grows with it, up to the first 2 MiB. The end is added when the command finishes.
- If a process still holds the output open after the command ended, the reply says that later output may be missing.
- Each byte that is not valid UTF-8 is replaced by `?`, so a saved file is always readable text and keeps its size. The reply says so, for short output too.
- Ralph Workflow keeps at most 40 of these files and 64 MiB in total, and removes the oldest first. It never removes a file that a running command still writes.

### exec vs unsafe_exec / raw_exec

`exec` interprets shell operators (`&&`, `|`, `||`, `;`, `>`, `<`) in a command string, but keeps its command blacklist enforced against every command in the pipeline. Reach for `unsafe_exec` (or its alias `raw_exec`) only when you need a command the blacklist forbids on the bounded path — those tools run the command directly with **no** command blacklist (the only policy enforcement left is the VCS policy: `hg` / `svn` are NEVER allowed; `git` is allowed for subcommands that are known to read, such as `status`, `log`, `ls-files` or `cat-file`, for the reading forms of `branch`, `config`, `remote`, `stash` and `tag`, for index-only commands such as `write-tree`, for `submodule add` and `submodule update --init`, and for `worktree list`, `add` and `remove`; `worktree remove --force` works only in a temporary folder or inside your own worktree, and only if the command names the folder so that it is known before the command runs; every other subcommand, also an unknown one or an alias, is denied, and the reply names what works) and require the separate `process.exec_unbounded` capability. For repository-state reads, prefer the dedicated `git_status`, `git_diff`, `git_log`, and `git_show` MCP tools regardless of which exec surface you choose. Use with caution.

### read_file response shapes

`read_file` returns different response shapes depending on which parameters are supplied
and how large the file is.

**1. Plain text** — full file is UTF-8 and at or below the size limit (default 5 MB):
returned as a single text content block with no JSON envelope.

**2. Partial-read JSON envelope** — when any of `line_start`/`line_end`, `offset`/`limit`,
`head`, or `tail` is supplied. **These groups are mutually exclusive; use exactly one.**
The one exception is `limit` beside `line_start`: there it counts lines, and `note` names the
lines returned. If `line_end` is given too and `limit` ends the read before it, `note` also names
the `line_start` to go on with. Without `line_start`, `offset` and `limit` count bytes; a cut-off window of at most
1000 bytes says so in `note` and names the call for the same numbers as lines.
Combining two active groups (e.g. `line_start` with a non-zero `offset`) raises `InvalidParams`,
and the message names the calls that work with the given numbers.
Broker-supplied zero defaults (`offset=0`, `limit=0`, `head=0`, `tail=0`, `line_start=0`,
`line_end=0`) are treated as absent and do not count as choosing a mode.

Line-range / head / tail mode returns `total_lines` and `returned_lines`:

```json
{
  "path": "/workspace/src/example.py",
  "content": "line 10\nline 11\nline 12",
  "total_lines": 120,
  "returned_lines": 3,
  "truncated": false
}
```

Byte-window mode (`offset`/`limit`) returns `total_bytes` and `returned_bytes`:

```json
{
  "path": "/workspace/src/example.py",
  "content": "partial file content here",
  "total_bytes": 50000,
  "returned_bytes": 1000,
  "truncated": true
}
```

**3. Oversize/error JSON envelope** — when the file exceeds `max_bytes` (default
`5_000_000`) or fails UTF-8 decoding. The JSON envelope only appears in these
error/truncation cases.

Oversize truncation (`is_error: false`):

```json
{
  "path": "/workspace/logs/huge.log",
  "content": "first kilobytes of the file...",
  "truncated": true,
  "total_bytes": 12400000,
  "max_bytes": 5000000,
  "reason": "oversize"
}
```

Non-UTF-8 / binary file (`is_error: true`):

```json
{
  "status": "binary_or_invalid_utf8",
  "path": "/workspace/assets/logo.png",
  "error": "utf-8 decode failed at byte 128",
  "byte_offset": 128
}
```

Pass an explicit `max_bytes` parameter to override the 5 MB ceiling for a single call.

### Capability grant rules

Capability grants follow these rules (implemented in `ralph.mcp.session_plan`):

- **Base capabilities** (all drains): `workspace.read`, `workspace.metadata_read`, `git.status_read`, `git.diff_read`, `artifact.submit`
- **Write drains** (development, fix) additionally receive: `workspace.write_ephemeral`, `workspace.write_tracked`, `workspace.edit`, `workspace.delete`, `process.exec_bounded`, `run.report_progress`, `env.read`
- **Commit drains** (development\_commit, review\_commit, commit) are strictly read-only; they additionally receive only `run.report_progress`. `git.write` is reserved to the orchestrator and is never granted to agents.
- **`web.search`** is granted when enabled in MCP config AND the drain class is not `analysis` (development\_analysis, review\_analysis) or `commit`
- **`web.visit`** is granted to non-commit drains when enabled in MCP config; commit-class drains (development\_commit, review\_commit, commit) do not receive `web.visit`
- **`upstream.tool_use`** is granted whenever upstream MCP servers are configured, except for commit-class drains

## Artifact Submission

Agents use `ralph_submit_md_artifact` to submit one complete markdown document per
artifact type (parameters: `artifact_type`, `content`). Each type has a registered
markdown spec (`ralph/mcp/artifacts/markdown/specs/`); validation returns line-anchored
diagnostics (`line`, `section`, `rule_id`, `message`, `severity`). Any `error`-severity
diagnostic rejects the submission and nothing is persisted; `warning` diagnostics are
reported but do not block. The repair loop is: fix the markdown the diagnostics point
at (the format docs under `.agent/artifact-formats/` describe each type's expected
shape), optionally re-check with `ralph_verify_md_artifact`, then retry
`ralph_submit_md_artifact`. Because every submission stages its document as the
artifact's draft, a rejected document can be repaired in place with
`ralph_edit_md_artifact` (`oldText`/`newText` edits) — which is itself a submission:
it is `ralph_submit_md_artifact` starting from the existing draft, and it persists the
artifact canonically as soon as the edited draft validates, with no separate
`ralph_finalize_md_artifact` call. Resending the whole document via
`ralph_stage_md_artifact` (`mode="replace_all"`) is the wholesale-rewrite fallback.

Large documents can be authored incrementally: `ralph_stage_md_artifact` accumulates
markdown into a persisted per-type draft (reporting a section outline and non-gating
diagnostics after each call), `ralph_get_md_draft` returns the draft for resumption
after an interruption, `ralph_discard_md_draft` deletes it, and
`ralph_finalize_md_artifact` runs the full submission gate over the assembled draft —
submitting canonically on success and keeping the draft either way. `ralph_edit_md_artifact`
applies `oldText`/`newText` edits to the draft with the same engine `edit_file` uses
(sequential first-occurrence replacement, all-or-nothing on a miss, optional `dry_run`
and `expected_content_hash`), then submits the result canonically whenever it validates;
its response reports `submitted`, and a `dry_run` edit submits nothing. Submission is not
phase completion — `declare_complete` stays separate — so a later edit within the same
phase attempt simply resubmits. `ralph_discard_md_draft` is for a genuine wholesale
restart only, never for validation-error recovery or a revision substantially similar to
the draft. Drafts survive a same-phase retry or an analysis loopback
and are cleared on genuine fresh phase entry; on a retry or loopback with no draft on
disk, the canonical artifact is loaded back as the draft so a rejected document is
immediately editable.

| Artifact type | Submitted by | Description |
|---------------|-------------|-------------|
| `plan` | planning agent | Structured implementation plan with steps, summary, and optional work units |
| `development_result` | developer agent | Free-form implementation result; the validator mechanically checks only the frontmatter `status` enum and accepts any markdown body |
| `issues` | reviewer agent | List of issues found during review, each with severity and fix guidance |
| `fix_result` | fix agent | Summary of fixes applied and residual issues |
| `commit_message` | commit agent | Conventional commit message for the changes |
| `commit_review` | commit-review agent | Commit review verdict (approve / reject) against sealed proposal tree, actions to delete / gitignore / git-exclude, and cited reasons on rejection |
| `development_analysis_decision` | analysis agent (development) | Choice on whether to proceed, loop, or escalate after development |
| `planning_analysis_decision` | analysis agent (planning) | Choice on whether to approve, revise, or restart the plan |
| `review_analysis_decision` | analysis agent (review) | Choice on whether to pass, loop review, or escalate after review |
| `smoke_test_result` | smoke-test agent | Structured result of a smoke-test run |
| `product_spec` | planning/product-spec agent | Structured product spec artifact |

Format docs for each type live in `ralph/mcp/artifacts/format_docs/`. Agents are
directed to read the relevant format doc before retrying a failed submission.

## Upstream MCP Servers

Ralph Workflow can proxy tools from user-configured MCP servers. Register a server in
`.agent/mcp.toml`, optionally with an environment table:

```toml
[[servers]]
name = "my-docs"
command = ["npx", "my-mcp-server"]

[servers.env]
MY_API_KEY = "..."
```

Once registered, every tool exposed by `my-docs` becomes available to agents under the
prefix `ralph_upstream__my-docs__<tool>`. Ralph Workflow proxies calls through and translates
responses back to the agent.

Validate your upstream server registration:

```bash
ralph --check-mcp
```

Run this from the human operator shell outside any Ralph-managed agent session.

See [Local Web Access](advanced-mcp-configuration.md#web-access-search-visit-crawl) for a worked example using Crawl4AI.

## Capability Flags

Each session drain receives a set of capability flags. Flags gate which tools are
callable. The capability strings are:

| Capability | What it gates |
|------------|--------------|
| `workspace.read` | `read_file` (full), `read_multiple_files`, `list_allowed_roots`, `list_directory`, `list_directory_recursive`, `directory_tree`, `search_files`, `grep_files` |
| `workspace.metadata_read` | `stat_path` (file metadata/stat) |
| `workspace.write_ephemeral` | Write to files not tracked by git |
| `workspace.write_tracked` | `write_file` (git-tracked files) |
| `workspace.edit` | `edit_file`, `append_file`, `create_directory`, `move_file`, `copy_file` |
| `workspace.delete` | `delete_path` (distinct destructive capability) |
| `process.exec_bounded` | `exec` (with command blacklist enforced) |
| `artifact.submit` | `ralph_submit_md_artifact`, `ralph_stage_md_artifact`, `ralph_finalize_md_artifact`, `ralph_discard_md_draft`, `declare_complete` |
| `artifact.plan_read` | `ralph_verify_md_artifact`, `ralph_get_md_draft` |
| `artifact.plan_write` | `coordinate` |
| `run.report_progress` | `report_progress` |
| `git.status_read` | `git_status`, `git_log`, `git_show` |
| `git.diff_read` | `git_diff` |
| `env.read` | `read_env` |
| `upstream.tool_use` | Upstream proxy tools (granted when upstream servers are configured) |
| `web.search` | `web_search` (default-enabled; restricted to non-commit drains) |
| `web.visit` | `visit_url` (default-enabled; non-commit drains) |
| `media.read` | `read_media` (primary, default-on; opt-out via `mcp.toml`), `read_image` (compatibility alias) |

Ralph-managed same-workspace parallel workers are dormant in the bundled default (see [Parallel Mode](advanced-pipeline-configuration.md#parallel-execution-agent-driven)). The note below describes the opt-in contract for the `ralph_fan_out` dispatch mode.

**Same-workspace parallel workers** — Parallel workers in same-workspace mode inherit the parent phase's `SessionMcpPlan` contract, which includes the resolved capability profile, model identity, and drain. This means workers expose the same multimodal capability surface as serial execution: delivery verdicts (inline image, typed block, resource reference replay, explicit unsupported) are provider-specific and consistent with the serial path, and worker-produced media artifacts are written under the worker's namespace with the phase-scoped handoff path.

See `ralph.mcp.protocol.capability_mapping` for the full capability-to-tool mapping and
`ralph-workflow/ralph/mcp/ARCHITECTURE.md` for the capability system design.

## Indexed exploration

Ralph Workflow maintains a deterministic SQLite indexed exploration
substrate under `.agent/ralph-explore/` for the current workspace. The
substrate is:

* disposable — deleting `.agent/ralph-explore/` forces a cold rebuild and never affects source files or workflow artifacts;
* versioned — the file name `index-v3.sqlite` carries the schema version, so a run on another Ralph Workflow version in the same folder keeps its own index. An unused `index.sqlite` from an earlier version is deleted at run start once it is a week old and no other run is active;
* git-ignored — the existing `.agent/` rule in `ralph/config/bootstrap.py:_DEFAULT_GITIGNORE_PATTERNS` covers it (no new entry required);
* fail-open — agents never block indefinitely on a refresh; tools return stale metadata instead of hanging.

### Lifecycle

Ralph Workflow refreshes the index deterministically:

* before every development/fix agent invocation (bounded changed-file refresh);
* after the agent invocation returns (bounded changed-file refresh);
* on every successful workspace mutation (`write_file`, `edit_file`, `append_file`, `move_file`, `copy_file`, `delete_path`), which marks the affected paths dirty;
* on demand via `ralph_reindex`.

Agents do not need to call `ralph_reindex`; the lifecycle hooks keep the index fresh enough.

### `ralph_index_status`

Reports the live index health:

```
{
  "enabled": true,
  "index_exists": true,
  "generation": 1,
  "indexed_at": 1717000000.0,
  "files_indexed": 12,
  "files_stale": 0,
  "last_job": {...},
  "capabilities": ["evidence_lookup"],
  "graph_backend": "sqlite",
  "dirty_paths_count": 0,
  "cold_index_required": false,
  "last_refresh_kind": "changed",
  "is_stale": false,
  "stale_paths_count": 0,
  "index_storage_bytes": 4096,
  "gitignore_coverage": {"present": true, "rule": ".agent/"},
  "managed_ignore_rule_present": true,
  "managed_ignore_rule_repair": {
    "required": false,
    "action": "none",
    "reason": "managed_ignore_rule_present"
  }
}
```

When the managed ignore rule is absent, `managed_ignore_rule_repair` carries
the next Ralph Workflow seeding instruction so callers can repair the
`.agent/ralph-explore/` coverage without guessing:

```
"managed_ignore_rule_repair": {
  "required": true,
  "action": "seed_default_gitignore",
  "reason": "managed_ignore_rule_missing",
  "target_file": "/path/to/.gitignore",
  "patterns_to_append": [".agent/"],
  "next_command": "ralph",
  "description": "Run a normal `ralph` invocation (or `auto_seed_default_gitignore`) to seed the default .gitignore so .agent/ralph-explore/ stays a disposable cache and is not committed."
}
```

The status handler never mutates the gitignore; the repair is a documented
next step. The disabled payload (no handle) carries the same repair field so
callers do not have to special-case the `enabled=False` path.

### `ralph_reindex`

Required param: `mode` in `changed | full`. Optional: `timeout_ms` (1-60000,
default 5000; out-of-range or malformed values are rejected), `path_scope`
(list of relative paths). Returns `job_status`, `generation`, `changed_files`,
`failed_files`, `parse_count`, `dirty_paths_count`, `elapsed_seconds`,
`error_summary`. The handler enforces a maximum permissible `timeout_ms` so
callers cannot extend the budget arbitrarily. `mode='full'` rebuilds into a
temp generation and atomically swaps metadata only after success.

Cold index detection automatically schedules a bounded background rebuild
with cross-process single-flight locking, persisting batch checkpoints in the
staging directory so that interrupted or timed-out builds resume rather than
restarting from scratch. Readers detect committed generation swaps on disk
and reopen their handles lazily.

### `grep_files`

`grep_files` runs [ripgrep](https://github.com/BurntSushi/ripgrep) over the files on disk and returns text: a summary line, then for each file its path and one `line:text` row per match (`line-text` for a context row). Lines over 500 characters are cut around the match, and the row says how long the line is; for a line over 64 KB it also gives the byte at which the match starts.

* Files excluded by `.gitignore` are left out unless `include_ignored=true`. Version-control metadata, binary files, symlinks and files larger than `max_file_bytes` are always left out, and a search without matches says so. A large file that `path` names is searched.
* `path` takes one file or folder or a list of them. They are searched in the given order, with one `limit` and one time limit for all; a place inside another one is reported once. Paths that do not exist are named in a first line that starts with `NOT SEARCHED`, the first three with a similar name if the folder has one, and the others are searched; if none exists, or one lies outside the workspace, the call is an error.
* Path patterns (`include` and `exclude` here, `pattern` and `exclude` in `search_files`, `exclude_patterns` in `directory_tree`) support `*`, `?`, `**`, `[abc]` and `{a,b}`; a backslash takes the next character literally. Except for `pattern`, each takes one pattern or a list of them, and the list may be written as text, such as `["*.rb", "*.erb"]`. A pattern without `**` applies at any depth, so `docs/*.md` also covers `x/docs/a.md`; one with `**` starts at the workspace root. A pattern that cannot work is an error that says why.
* When more than `limit` lines match, the summary starts with `TRUNCATED` and says how to narrow the search.
* A missing path, a path outside the allowed roots, a pattern that spans lines and an unknown argument are errors that say what to pass.
* Without `rg` on `PATH`, or for a pattern that ripgrep rejects (look-around, backreferences), the same rules run in a Python child process with `re`: slower, with the same output format. Either engine is stopped after 30 s, and the summary then starts with `TRUNCATED`.
* A line that starts with `INCOMPLETE` names files that were not searched to the end and why: a NUL byte after the first matches, a missing read permission, or a regex that exceeded a match limit.

### Argument names

Every Ralph Workflow tool accepts the argument names in its schema. It also accepts other spellings that can mean only one of them, such as `file_path` for `path`, `start_line` for `line_start` or `rev` for `ref` (`ralph/mcp/tools/bridge/_argument_names.py`). An argument that cannot change what the call does, such as `description` or `max_output_tokens`, is ignored, and the result says so. Any other argument is refused with the list of accepted names and one line that names the right one, and the tool does not run. Arguments of proxied upstream tools pass through unchanged.

`null` counts as not given. The same argument under two names is accepted when the values are equal; paths are equal when they lead to the same place. Different values are refused with both names. A value beside `edits`, such as `replaceAll`, is the default for every edit that does not set its own, and a contradiction is refused.

The tools that change files never guess what was left out. Every edit needs `oldText` and `newText`; only an explicit empty `newText` deletes, and one incomplete edit refuses the whole call, so the file stays as it was. The refusal names what is missing and which names were given, never their values, and shows an example. `overwrite`, `recursive`, `dry_run` and `replaceAll` take `true` or `false`, also as text; anything else is refused. So is an `expected_content_hash` or a `target` selector that is not text, and a `match_strategy` other than `exact` without a `target`.

Some arguments say the same thing in another shape, and `ralph/mcp/tools/bridge/_argument_meanings.py` converts them:

* One old and one new text beside `path` (`old_string`/`new_string`, `target`/`replacement` and similar) become the single entry of `edits`.
* A number of lines for `read_file` (`line_count`, `num_lines`) counts from `line_start` and becomes `line_end`. With `offset`, which counts bytes, it is refused.
* `context` for `grep_files` sets `context_before` and `context_after`.
* `timeout` for `exec` becomes `timeout_ms` from 10000 upwards, because such a value can only be milliseconds. A smaller value is refused.

### Indexed arguments on existing tools

The shipped indexed exploration adds optional indexed arguments to existing read/search tools; the legacy behavior is preserved when the argument is absent or set to `use_index="never"`. `span_id`, `symbol`, `contains_symbol`, `return_evidence_ids`, `ranked`, `role`, and `changed_only` are backed by the live spans/symbols/edges tables and never return `disabled:phase2` for shipped capabilities:

* `search_files(ranked, role, contains_symbol, changed_only, return_evidence_ids)`. `contains_symbol` awards the indexed `SEARCH_SYMBOL_MENTION` score component when the index has symbol rows; otherwise the rank degrades to deterministic path/role scoring with an explicit `+0 component:no_indexed_data` reason. It keeps the files that define the symbol. When the index is not built, is stale, or does not know the symbol, the answer comes from a text search for the name, `contains_symbol_note` gives the reason (`index_not_built`, `index_stale`, `no_matching_symbol`, `no_explore_index_handle`), and `advice` gives a `grep_files` call for the definition. It also counts and names files that were not searched because of their size or an error. `limit` applies after all filters.
* `read_file(evidence_id, span_id, symbol, context_lines, expected_content_hash, return_metadata)`. `span_id` and `symbol` resolve via the explore index when present; missing span/symbol lookups return `unknown_evidence` (or `ambiguous_symbol` when multiple candidates match) with an `advice` field; `reason` is `index_not_built` for a symbol asked before the first build. `expected_content_hash` fails closed before any mutation.
* `read_multiple_files(items, per_item_max_bytes, return_metadata, fail_fast)`. Items may mix `{"path": ...}`, `{"path": ..., "line_start": ..., "line_end": ...}`, `{"path": ..., "line_start": ..., "limit": ...}` (`limit` counts lines), `{"evidence_id": ...}`, `{"span_id": ...}`, or `{"symbol": ...}`. Per-item metadata reports truncation, freshness, and fallback reason. A path that cannot be read does not stop the call unless `fail_fast=true` is given: its entry has the error, and `not_read` at the top names it. A call that stops early names the rest in `not_tried`.

### Indexed selection exclusivity

`read_file` accepts exactly one of `path`, `evidence_id`, `span_id`, or `symbol`. Passing two or more selectors, or none, fails closed with a structured invalid-parameter error so the legacy wire shape is preserved while the indexed path is strictly exclusive. `read_multiple_files` accepts either a legacy `paths` list or an `items` list of mixed selectors; passing both, or neither, fails closed.

### `ralph_graph`

`ralph_graph` is registered alongside the read/search tools and answers graph-native questions. Shared inputs: `query_type` in `neighbors | path | impact | hubs | tests`, `target`, `relations`, `limit` (default 25, max 100), `freshness` in `required | prefer_fresh | allow_stale`, `timeout_ms` (1-30000, default 5000), `cancel` (bool, default false). Per-query inputs: `direction`/`depth` (neighbors); `target_b`/`max_paths`/`depth` (path); `change_kind` in `rename | signature | behavior | delete | unknown` (impact); `scope_path`/`relation`/`role` (hubs and tests). Every response includes `nodes`, `edges`, `paths`, `impacted_files`, `suggested_tests`, `confidence`, `provenance`, `evidence_ids`, `missing_data`, `index_generation`, `is_stale`, `truncated`, `cancelled`, `deadline_exceeded`. When a result has no links, `advice` says how far that can be trusted and names the `grep_files` alternative. Graph output is evidence-backed and labels inferred or unknown data rather than claiming runtime certainty.

**Bounded timeout and cancellation:** `timeout_ms` is a bounded per-call budget (1-30000). When the deadline elapses, the dispatcher returns a bounded, truthful incomplete result with `deadline_exceeded=true` and `missing_data=("deadline_exceeded",)`. `cancel=true` returns the same bounded contract with `cancelled=true` and `missing_data=("cancelled",)`. No mutable work is exposed to readers on either path.

### `list_directory` and `directory_tree` indexed views

`view` accepts `raw | compact | ranked | outline`. The raw view preserves the legacy plain-text/tree shape unless an explicit indexed selector is requested (for example `view=compact`, `include_counts=true`, `include_symbols=true`, `changed_only=true`, or `use_index=always`). `use_index` accepts `auto | always | never`; `never` is an unconditional bypass of the explore index. `changed_only` keeps changed files and the directories above them: what git reports as changed or untracked, plus the paths the mutation handlers recorded. A symbol count or list of `null` means that the index does not know the file, and `symbols_note` says why. Until the index is built, `use_index=always` fails with the reason `index_not_built`. `directory_tree` decorates every node with a `path` field and decorates children before ranking, so `view=ranked` orders by indexed symbol counts.

### `edit_file` indexed safety arguments

`edit_file` accepts `expected_content_hash`, `target` (`evidence_id` / `span_id` / `symbol`), `match_strategy` in `exact | within_target | all_in_target`, `reindex` in `auto | skip | changed_blocking`, `impact_preview` (requires `dry_run=true`), and `return_evidence_updates`. Hash mismatches and stale evidence fail closed before any mutation. `impact_preview` runs a conservative `ralph_graph` impact query when the index has the target; otherwise it returns `impact_preview_unavailable` plus `impact_preview_unavailable_reason`.

### Mutation freshness metadata

`write_file`, `edit_file` and `copy_file` write to a staging file next to the target (`.ralph-write.*`, hidden from git, search and the file watcher) and then swap it in, so a full disk or a killed process leaves the old file whole. Permissions and symbolic links stay. A file with more than one hard link, with extended attributes or another owner, or in a folder that cannot be written, is written in place after a check of the free space; if that write fails, the old content is put back, and a kill in that moment can still cut the file off. Any other error while the staging file is written leaves the old file alone. On macOS a swap does not keep extended attributes. `append_file` takes a partial addition back when the disk is full; a kill in the middle can leave part of it. The error names the cause and says whether the file is unchanged or damaged; for a full disk it also names the free bytes. Staging files left by a kill are removed at the next run start, once they are an hour old. In a folder that `.gitignore` excludes they stay until you delete them. `copy_file` with a directory copies file by file: if it stops in the middle, each file is whole, but some are not copied yet.

Every successful `write_file`, `edit_file`, `append_file`, `move_file`, `copy_file`, and `delete_path` call returns a freshness block: `index_used`, `index_generation`, `is_stale`, `dirty_paths_count`, `stale_paths_count`, `reindex_in_progress`, and `changed_paths`. The block is omitted only when the explore index is disabled; the prompt never requires an agent to call `ralph_reindex` to keep the index current.

### Indexed responses

Every indexed response includes `index_used`, `index_generation`, `is_stale`, `stale_paths_count`, `dirty_paths_count`, `fallback_reason`. When `index_used=false`, the response came from live behavior; the caller can decide whether to retry.

`fallback_reason` carries one of the canonical reason codes defined in `docs/agents/explore-index-fault-matrix.md` (`no_committed_generation`, `version_mismatch`, `index_corrupt`, `interrupted_build`, `index_locked`, `index_unwritable`, `index_read_only`, `index_stale_scope`, `ignore_rule_changed`, `hard_file_skipped`, `timeout_exceeded`, `indexer_error`, `resource_pressure`, `workspace_moved`, `no_index_handle`). Each reason code identifies exactly one failure mode so the caller can route recovery (or refuse to retry) deterministically. The reason code is `None` when `index_used=true`; any other value is a closed set the server validates at the response boundary.

The freshness/staleness block also reports `stale_paths_count`, `last_refresh_age` (seconds since the most recent committed generation), and `recovery_willfallback` (the soft signal the freshness guard will fall through on the next query in this scope). The default staleness threshold (5% of the indexed file count) is documented in `ralph/mcp/explore/serving.py:DEFAULT_STALENESS_THRESHOLD` and in the fault matrix; raising it requires updating both the constant and the docs together.

### Health, fallback, and recovery semantics

* **Health states.** `ralph_index_status` reports one of `healthy | building | stale | degraded | unhealthy`. `healthy` means the index is committed and within the staleness threshold; `building` means a reindex is in progress; `stale` means the index is committed with at least one hard failure recorded; `degraded` means the index is readable but a writer-side fault prevents updates (e.g. F10 read-only mount); `unhealthy` means repeated indexer errors after the bounded retry budget exhausted.
* **Fallback behavior.** Every index-capable tool falls through to the live path in `auto` mode whenever the index cannot serve the query. `use_index="always"` fails closed with a structured error carrying the canonical reason code so the caller can decide whether to recover, switch modes, or surface the degradation to the user. The fallback is silent in `auto` (the response still carries the reason code for audit) and explicit in `always`.
* **Recovery.** The recovery scheduler drives every F1–F20 fault mode in `ralph/mcp/explore/recovery.py`. Recovery is bounded by exponential backoff with a finite attempt cap; after the cap, the scheduler marks the index `unhealthy` and continues serving from the live path. Cold builds run in the background with checkpoint resume so timed-out builds make forward progress, and reader handles automatically reopen when a new generation is committed. The status handler reports `recovery_attempts`, `next_recovery_at`, and the most recent failure code so callers can predict when the next attempt will fire. No failure mode in the fault matrix requires the agent or user to delete files, run a command, or restart the session.

### Resource guarantees

* The explore index never holds long-lived OS watch handles (inotify watches or instances) that grow with repository size; the freshness probe is bounded by `workspace_root` and never fans out a watcher. Steady-state open file descriptors are bounded by the SQLite connection count, and the recovery scheduler releases every handle on failure paths (verified in `tests/test_explore_resource_lifecycle.py` and `tests/test_explore_crash_safety.py`).
* Disk usage is bounded: job history caps at 100 jobs / 14 days, evidence tombstones at 10k / 30 days, and old generations + temporary files are cleaned after every successful or failed build. The index directory is disposable (deleting it forces a cold rebuild) and is git-ignored via the parent `.agent/` rule seeded by `ralph/config/bootstrap.py:_DEFAULT_GITIGNORE_PATTERNS`.

### Performance targets

Performance is measured against committed baselines in `docs/performance/explore-index-baseline.json` and bounded by targets in `docs/performance/explore-index-targets.json`. The regression gate is wired into `tests/test_explore_perf_regression_gate.py` and `tests/test_explore_bench_gates.py`; it fails the build when a metric drifts past the documented tolerance. The before/after report (`docs/performance/explore-index-report.md`) covers every R6.2 metric × R6.3 workload pair. Cold-build throughput is optimized via batched transactions (per 50 files) and zero redundant full-text payload caching (`content_cache_payload` dropped in favor of authoritative FTS5 text), with the recorded self-workload comparison showing lower cold-build wall-clock time.

### Phase 1 / Phase 2 / Phase 3 / Phase 4 scope

* Phase 1 is the lexical layer: line chunking + content hash + evidence handles. Storage is bounded: job history caps at 100/14 days, evidence tombstones at 10k/30 days, and the index lives under `.agent/ralph-explore/`. The bootstrap seeder appends both the parent `.agent/` rule and the explicit `.agent/ralph-explore/` child rule so the disposable cache coverage is reported transparently in `.gitignore`.
* Phase 2 ships Python AST and Markdown structure extraction in `ralph.mcp.explore.structure`. Spans, symbols, and edges live in the `spans`, `symbols`, and `edges` tables with `provenance` (`extracted` / `inferred` / `ambiguous`), `confidence`, and `extractor_version`. The relation set covers `contains`, `defines`, `imports`, `calls_syntax`, `references_text`, `inherits_syntax`, `tests`, and `mentions`. Malformed Python raises a typed `PythonExtractionError` that the reindex pipeline catches in its preflight so lexical/structure rows for the path remain queryable while the path is reported in `failed_files` and retried on the next pass. `ralph_graph` is the graph-native query surface (`neighbors`, `path`, `impact`, `hubs`, `tests`) with bounded per-call deadlines and cooperative cancellation.
* Phase 3 wires `edit_file` safety arguments (`expected_content_hash`, `target`, `match_strategy`, `reindex`, `impact_preview`, `return_evidence_updates`) and the conservative impact preview through `ralph_graph`.
* Phase 4 ships the compact/summary output modes for `git_status` (`format=compact`), `git_diff` (`format=summary`), and `exec` (`format=summary`). Phase 4 also ships `format=summary` for `git_log` and `git_show`, `format=summary` for `web_search` and `download_url`, `format=metadata` for `visit_url`, and `format=metadata` for `read_image` and `read_media`. The audit register records these as `add_argument` outcomes with a deterministic Phase 0 reason; the per-tool `AuditCounters` are seeded in `ralph.mcp.explore._audit_seed_*` and can be overlaid by measured `run_benchmark` results via `refresh_audit_register(measurements)` (see `tests/test_explore_audit_register.py` for the deterministic overlay contract); `unsafe_exec` and its `raw_exec` alias are kept unchanged (`keep`) because the summary mode is intentionally only on the bounded exec path. The markdown artifact tools and the coordination tools are audited as `keep` because their existing structured behavior (bounded validation-diagnostic envelopes, bounded coordination payloads with structured marker suffixes) already matches the Phase-4 acceptance contract. No audited tool remains in an `audit found inefficient but no decision` state. `exec` summary mode returns `stdout_resource_id` and `stderr_resource_id` handles of the form `ralph://exec/<spill-name>`; production sessions attach an `ExecResourceResolver` in `ralph.mcp.tools._exec_resource_uri` so those handles are replayable through `resources/read` (the resource template `ralph://exec/{spill_name}` is registered alongside `ralph://media/{artifact_id}`). Sessions without the resolver return a structured "resolver not attached" error so legacy clients get a consistent failure mode while the raw output remains available.
* Phases 0-4 are all shipped; the only remaining deferred register entry is `phase_5` (NetworkX / Kuzu / hybrid ranking / Tree-sitter) tracked in `ralph.mcp.explore.deferred_phases` and gated on measured SQLite bottleneck evidence.

### Compact format args (Phase 4)

The following format args are added by Phase 4. Each is opt-in: the default value preserves the legacy output byte-for-byte so existing callers are unaffected. Invalid values return a structured `is_error=true` result naming the closed enum.

| Tool | Format arg | Default | Summary/Metadata shape |
|------|------------|---------|------------------------|
| `git_log` | `format='raw'\|'summary'` | `'raw'` | `{"format": "summary", "count": int, "commits": [{"short_sha", "sha", "subject"}], "bytes_in", "bytes_out"}` |
| `git_show` | `format='raw'\|'summary'` | `'raw'` | `{"format": "summary", "ref", "kind" (commit\|tag), "sha", "short_sha", "author_name", "author_email", "author_date", "subject", "parents", "bytes_in", "bytes_out", "truncated": false}` (no patch body) |
| `web_search` | `format='raw'\|'summary'` | `'raw'` | `{"format": "summary", "query_length", "result_count", "results": [{title, url, snippet (<=240 chars), snippet_budget_bytes}], "backend_chain_used", "bytes_in", "bytes_out"}` |
| `visit_url` | `format='raw'\|'metadata'` | `'raw'` | `{"format": "metadata", "status", "title", "effective_url", "content_type", "byte_count", "head_preview" (<=480 chars), "bytes_in", "bytes_out", "truncated", optional links (<=10)}` (full text body dropped) |
| `download_url` | `format='raw'\|'summary'` | `'raw'` | `{"format": "summary", ..., "sha256" (16 hex chars), "head_preview" (<=240 bytes), "bytes_in", "truncated"}` (downloaded body NOT echoed inline) |
| `read_image` | `format='inline'\|'metadata'` | `'inline'` | `{"format": "metadata", "media_kind": "image", "mime_type", "size_bytes", "sha256", "width", "height" (PNG only), "resource_handle" (null when the image was inline-deliverable; a `ralph://media/<artifact-id>` handle when delivery degraded to a resource reference), "inline_only", "how_to_view", ...}`; `path` also takes a `ralph://media/<artifact-id>` handle |
| `read_media` | `format='inline'\|'metadata'` | `'inline'` | `{"format": "metadata", "media_kind", "mime_type", "size_bytes", "sha256", "resource_handle" (`ralph://media/<artifact-id>` when registered, else null), "inline_only", "title", "path", "how_to_view" (the call that shows the file, or why this client cannot view it), ...}` |

Example payloads:

```json
// git_log format=summary
{"format": "summary", "count": 2, "commits": [{"short_sha": "abc1234", "sha": "abc1234", "subject": "first commit"}], "bytes_in": 32, "bytes_out": 128}

// visit_url format=metadata (no inline text body)
{"format": "metadata", "status": "ok", "title": "Hello", "effective_url": "https://example.com/", "content_type": "text/html; charset=utf-8", "byte_count": 1024, "head_preview": "...", "bytes_in": 4096, "bytes_out": 256, "truncated": true}

// read_media format=metadata (resource_handle preserved for resource-reference deliveries)
{"format": "metadata", "media_kind": "pdf", "mime_type": "application/pdf", "size_bytes": 1024, "sha256": "abcdef0123456789", "resource_handle": "ralph://media/12345678", "inline_only": false, "title": "report.pdf", "path": "report.pdf", "how_to_view": "To open it, ...", "bytes_in": 1024, "bytes_out": 256, "truncated": false}
```

The optional `ralph_explore` wrapper remains deferred and is tracked in `ralph.mcp.explore.deferred_phases`. Optional NetworkX offline metrics, Kuzu adapters, and additional Tree-sitter parsers are also deferred until measured evidence justifies them.

## Related pages

- [Concepts](concepts.md) — MCP, drains, capabilities, and artifact types
- [Local Web Access](advanced-mcp-configuration.md#web-access-search-visit-crawl) — `visit_url` SSRF posture and upstream crawlers


## Configuration examples

The bundled MCP configuration template is `ralph/policy/defaults/mcp.toml`.
The blocks below show the supported server shapes; copy one into the template
and edit it. Keep the file secret-free and prefer `api_key_env` over inline
secrets.

```toml
[mcp_servers.github]
transport = "stdio"
command = "npx"
args = ["-y", "@modelcontextprotocol/server-github"]

[mcp_servers.github.env]
GITHUB_TOKEN = "$GITHUB_TOKEN"
```

```toml
[mcp_servers.docs]
transport = "http"
url = "https://mcp.example.com/docs"
```

```toml
[mcp_servers.angular-cli]
transport = "stdio"
command = "npx"
args = ["-y", "@angular/mcp"]
```

```toml
[mcp_servers.docs-mcp]
transport = "http"
url = "http://localhost:6280/mcp"
```

```toml
[web_search]
enabled = true
backend = "duckduckgo"
```

The docs-mcp server runs locally through `npx -y docs-mcp-server` and listens
on port 6280 by default; see https://github.com/arabold/docs-mcp-server for
setup. The modern streamable HTTP endpoint (`/mcp`) is preferred; the legacy
SSE endpoint (`/sse`) stays supported for clients that require it. The
angular-cli server uses the published package name from
https://angular.dev/tools/mcp.
