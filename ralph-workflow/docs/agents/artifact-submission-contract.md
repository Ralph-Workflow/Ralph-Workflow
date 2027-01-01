# Artifact submission canonical-path contract

All artifact submission side effects in Ralph Workflow must route through a
single canonical backend entry point. This document explains the contract,
what it protects, and how to stay on the right side of the audit.

## Problem

Artifact submission touches several run-scoped files:

- ``.agent/artifacts/<artifact_type>.md`` — the canonical artifact file: the
  validated markdown document itself, stored byte-for-byte (artifacts are
  markdown source documents; there is no JSON envelope)
- ``.agent/<TYPE>.md`` handoff copies (for example ``.agent/PLAN.md``) — a
  byte-identical copy of the canonical markdown, written in the same
  canonical submission step for the types listed in
  ``ralph.mcp.artifacts.handoffs.HANDOFF_PATHS``
- ``.agent/state.db`` (RFC-013 P3) — the **canonical** durable store for
  completion receipts and completion sentinels, backed by
  ``RunStateDB`` (one WAL-mode SQLite database per workspace, ``state.db``
  alongside the auxiliary ``state.db-wal`` / ``state.db-shm`` files that
  the kernel manages for the WAL)
- ``.agent/receipts/<run_id>/<artifact_type>.json`` — the legacy
  completion-receipt file path; **read-fallback** during the dual-read
  rollout window and **durable-fallback** when the canonical database write
  fails. A normal successful database-backed submission does not create it.
- ``.agent/completion_seen_<run_id>.json`` — the legacy completion-sentinel
  file path; **read-fallback / durable-fallback only** (used when the DB
  write fails and during the dual-read rollout window). A normal successful
  database-backed completion write does not create it.
- ``.agent/tmp/<artifact_type>.json`` — the **obsolete** prompt-side JSON
  fallback file from the pre-markdown era; nothing recognizes or promotes
  it, and Markdown fallback cleanup does not treat unrelated JSON state as
  an artifact fallback
- ``.agent/tmp/<artifact_type>.md`` — an agent-written markdown fallback;
  ``promote_fallback_artifact`` validates it through the same registered
  markdown spec as the MCP tools before routing it through canonical submit

The classification matters: ``.agent/receipts/<run_id>/<artifact_type>.json``
and ``.agent/completion_seen_<run_id>.json`` are **legacy paths**, not the
normal canonical store. The receipt and coordination persistence helpers may
write them only when the database path fails; normal-case direct writers are
contract bypasses.

When different code paths write these files directly, the following failures
become possible:

- A receipt is stamped but the artifact file is malformed or missing.
- A model writes an artifact file directly, but no receipt is stamped, so the
  gate reports "no artifact submitted".
- A bypass write evades validation, logging, history snapshotting, or the
  markdown handoff copy.
- A bypass writer writes to the legacy file paths under the impression
  that they are still the canonical store, which silently breaks the DB-
  backed completion gate for any reader that does not also fall back to
  the file path.

## Contract

The only allowed writers are:

1. ``ralph.mcp.artifacts.canonical_submit.submit_artifact_canonical`` —
   the canonical backend for the MCP ``ralph_submit_md_artifact``,
   ``ralph_finalize_md_artifact``, and ``ralph_edit_md_artifact`` tools
   (``handle_submit_md_artifact`` / ``handle_finalize_md_artifact`` /
   ``handle_edit_md_artifact`` in ``ralph.mcp.tools.md_artifact``).
   The remaining draft tools (``ralph_stage_md_artifact`` /
   ``ralph_get_md_draft`` / ``ralph_discard_md_draft``) write only the
   per-type draft file ``.<artifact_type>.draft.md`` via
   ``ralph.mcp.artifacts.md_draft_io``, never the canonical artifact,
   receipt, or sentinel surfaces.

   ``ralph_edit_md_artifact`` is a submission tool: it is
   ``ralph_submit_md_artifact`` starting from the existing draft rather than
   a whole retyped document. It applies its ``oldText``/``newText`` edits to
   the draft and, whenever the edited draft passes the submission gate,
   routes it through ``submit_artifact_canonical`` — the same call the other
   two make. An edited draft that still carries error diagnostics is written
   back as a draft and nothing is submitted; a ``dry_run`` edit writes and
   submits nothing. Submission is not phase completion: ``declare_complete``
   remains separate, so a later edit within the same phase attempt simply
   resubmits.

   All three submission tools also write that draft: they stage the submitted
   document before validating it, and retain it after a successful submit,
   so a rejected or superseded document can be repaired in place with
   ``ralph_edit_md_artifact`` instead of being re-transcribed. The draft is
   never authoritative — it is an authoring surface, and only
   ``submit_artifact_canonical`` produces canonical content and receipts.

   Draft lifetime is one phase attempt.
   ``ralph.pipeline.phase_entry_cleaner`` clears every draft on genuine
   fresh phase entry (independent of ``clear_drains_on_fresh_entry``, since
   canonical artifacts legitimately outlive their producing phase but their
   drafts must not). Same-phase retry and analysis loopback preserve the
   draft, and seed it from the canonical artifact when none is on disk, so
   an agent sent back for changes finds the rejected document loaded and
   editable.
2. ``ralph.mcp.artifacts.completion_receipts.write_artifact_receipt`` —
   the receipt writer used by canonical submit. It writes
   ``.agent/state.db`` first and uses the legacy receipt file only as a
   durable fallback.
3. ``ralph.mcp.tools.coordination.handle_declare_complete`` — the sole
   phase-completion operation. It writes the sentinel through
   ``_write_completion_sentinel``, using ``.agent/state.db`` first and the
   legacy sentinel file only as a durable fallback.

``promote_fallback_artifact`` supports the markdown fallback path used when an
agent writes ``.agent/tmp/<artifact_type>.md`` instead of calling the MCP tool.
It validates the document with ``check_submission``, the same checks that a
submission through the MCP tools has to pass, routes valid
content through ``submit_artifact_canonical``, and removes the fallback only
after successful submission. Invalid or absent fallback documents return
``None`` and never stamp a receipt.

No other module may:

- call ``write_artifact_receipt`` or ``delete_artifact_receipt`` directly,
- write to ``.agent/receipts/`` as a **production** write (the audit
  recognises the read-fallback / durable-fallback surfaces only; a
  direct write of a fresh receipt file outside the documented fallback
  path is a contract bypass),
- write to ``.agent/completion_seen_*.json`` as a **production** write
  (same caveat as above),
- write to ``.agent/state.db`` directly — the SQLite surface is owned by
  ``RunStateDB`` and the receipt/completion persistence helpers; bypass
  writers bypass validation and durability handling,
- write to the canonical artifact files under ``.agent/artifacts/`` or
  their ``.agent/<TYPE>.md`` handoff copies outside the canonical chain
  (the audit's static path patterns flag canonical ``.md`` names and the
  obsolete ``.agent/artifacts/<canonical-type>.json`` and
  ``.agent/tmp/<canonical-type>.json`` names).

The set of canonical artifact types is defined by the public read-only
``ralph.mcp.tools.artifact.KNOWN_ARTIFACT_TYPES`` constant. The audit imports
that source directly.

## Canonical entry point

Use ``submit_artifact_canonical`` for every artifact submission. The caller
(normally ``handle_submit_md_artifact``) validates the markdown first via
``parse_and_validate``; the function persists the already-validated markdown
source:

```python
from pathlib import Path
from ralph.mcp.artifacts.canonical_submit import submit_artifact_canonical

result = submit_artifact_canonical(
    workspace_root=Path("."),
    artifact_type="commit_message",
    parsed_content=parsed,          # retained for validate-before-persist callers
    markdown=document,              # required: the markdown source of truth
    run_id="run-123",
)
```

The function:

1. Requires the ``markdown`` source (raises ``ValueError`` without it); the
   stored artifact is always ``.md``, never a JSON envelope.
2. Snapshots the existing artifact into history first (when history is
   enabled and a canonical file already exists).
3. Atomically persists the markdown under ``.agent/artifacts/<type>.md``
   (write a sibling temporary file, then replace; byte-identical content is not
   rewritten). A crash leaves either the previous complete file or the new one,
   never a partial file.
4. Atomically writes the byte-identical handoff copy (for example
   ``.agent/PLAN.md``) with the same temporary-file replacement when the type
   has a handoff path.
5. Stamps the run-scoped receipt by upserting one row into
   ``.agent/state.db`` via ``RunStateDB.upsert_receipt`` (RFC-013 P3).
   When the DB write raises ``OSError``, ``RuntimeError``, or
   ``sqlite3.Error`` on open or upsert, a durable-fallback write lands at the legacy
   ``.agent/receipts/<run_id>/<artifact_type>.json`` path so the gate
   still has evidence.
6. If both receipt stores fail, restores the previous artifact and handoff,
   removes history entries created by the failed attempt, and propagates
   ``ReceiptPersistenceError``. A failed submission therefore leaves neither
   new canonical content nor a false receipt. A file that is put back also gets
   its earlier modification time back, so it does not count as a new result.

The receipt carries the SHA-256 of the accepted document and the time of its
acceptance. An agent whose result file did not change still has a result if the
receipt was renewed since the agent was started and the file still holds that
text. Resuming the agent in the same run is not a new start, so a result that it
submitted before it was resumed counts. Receipts outlive an agent start, so a
receipt alone does not show that this agent submitted something. Parallel
workers do not use this comparison.

Canonical submit never writes a completion sentinel. After a successful
submission, the agent must call ``declare_complete``. That handler upserts
``RunStateDB.upsert_completion_sentinel`` and falls back durably to
``.agent/completion_seen_<run_id>.json`` for the same persistence exceptions.
If neither store succeeds, the tool returns an error and does not claim
completion.

When the phase requires an artifact and this run has neither its receipt nor a
valid markdown fallback file, ``declare_complete`` answers with an error that
names the next step: submit the artifact, or write the fallback file, then
declare again. The fallback file is checked like a submission, and the error
carries the validator's messages. After a rejected submission a valid fallback
file counts only if it is newer than the rejection; it then replaces an older
draft. A draft that differs from the submitted artifact, or a newer draft that
differs from the fallback file, keeps the task open: ``declare_complete``
answers with an error that names both files and the two ways out, submitting or
discarding the draft. It asks ``unsubmitted_draft_divergence``, as the
completion gate does. The session goes on. After three refused declarations the
next one gets a reply that is no error. It repeats the next step and tells an agent that cannot
do it to end its turn, so repeated invalid files cannot keep a session busy
forever; the attempt then fails for the missing receipt. The same limit holds
for declarations refused because of a rejected submission.

Only an accepted declaration writes the sentinel, so a refused one never stops
an agent that is still working, whatever it submits or writes afterwards. A
refused declaration, including the reply after three refusals, leaves a separate
note under ``refused_declaration_id(run_id)``. Only the checks after the agent's
process has ended read it (``counting_refused_declaration``): an agent that was
refused, then delivered a valid artifact or fallback file and ended without
declaring again, has completed. A fallback file can be promoted as soon as it is
valid: write it in one step, or under another name and then rename it.

Only the main agent can end a phase. A subagent's submission, finalization,
draft removal or ``declare_complete`` is refused, stores nothing and leaves no
note. OpenCode names the caller through Ralph Workflow's plugin, which is added
once OpenCode's own packages are installed, or if the user has configured
plugins. Claude Code gets a plugin of its own through ``--plugin-dir``
(``claude_caller_plugin.py``): a hook that adds the caller to each of these
calls. It needs Claude Code 2.1.76, where a hook knows the subagent and the
option takes one path; an older or unclear version starts without the plugin. A call whose caller is unknown is accepted, and the server log says so
once.

Parallel workers, conflict resolution and sessions outside a pipeline phase are
not told about a required artifact, so this check does not apply to them.

A rejected submission stops ``declare_complete`` only if it was the artifact
that the phase requires; a rejected optional one, such as a ``design_verdict``
beside a ``development_result``, does not. A session that is not told about a
required artifact cannot make that distinction, so there every rejected
submission stops it. The limit of three refusals above also ends that case.

A ``design_verdict`` with ``pass`` is refused when one of its handles belongs to
a set of pictures that Ralph recorded as incomplete (``DV013``). Two cases are
not caught: a set whose entry Ralph no longer keeps, and incomplete pictures
that the verdict does not name.

For a required-artifact phase, terminal completion is the conjunction of:

- a valid run-scoped receipt for the required artifact, and
- a valid run-scoped sentinel written by an accepted ``declare_complete``, or,
  after the agent's process has ended, the note of a refused one.

A receipt alone says only “artifact persisted”; a sentinel alone says only
“agent declared completion”. Optional-artifact and artifact-free phases relax
the receipt requirement, not the sentinel requirement. Plain transcript text
is never authoritative.

## Run-id binding rule

The bridge ``run_id`` is the receipt key. There is no separate label or
secondary source of truth for the receipt namespace. Every caller — the MCP
handler and the completion-signal layer — threads the same ``run_id`` into
``submit_artifact_canonical``. After RFC-013 P3, the canonical receipt write
first targets ``.agent/state.db`` (one row keyed on ``(run_id,
artifact_type)``) via ``RunStateDB.upsert_receipt``. The later, explicit
``declare_complete`` call targets the same database with a separate row keyed
on ``run_id`` via ``RunStateDB.upsert_completion_sentinel``.
The legacy file paths ``.agent/receipts/<run_id>/<artifact_type>.json`` and
``.agent/completion_seen_<run_id>.json`` are **legacy read-fallback and
durable-fallback paths only**. They exist so an in-flight run that was
upgraded mid-run still passes its completion gate, and so a DB write failure
(``OSError``, ``RuntimeError``, or ``sqlite3.Error`` on open or upsert) can
still produce durable evidence through the legacy file path. See
``ralph/pipeline/plumbing/commit_plumbing.py`` for commit-path run-id
threading and ``ralph/mcp/artifacts/state_db.py`` for the canonical SQLite
surface.

## Markdown fallback promotion

When an agent cannot call the submit tool, it writes the complete document to
``.agent/tmp/<type>.md`` and still calls ``declare_complete`` as its final
action. The completion gate then uses the same validation and submission path
as an MCP submission:

- ``promote_fallback_artifact`` reads ``.agent/tmp/<type>.md``, validates it
  with ``check_submission``, and calls
  ``submit_artifact_canonical`` only when there are no error diagnostics.
- ``keep_refused_fallback`` runs when an attempt ends without its artifact. It
  keeps a refused file as the draft, unless the draft is newer, and writes the
  retry hint, so the next attempt learns what to repair. The attempt still
  counts as one without its artifact.
- ``take_result_file`` promotes the file at the end of an attempt whose
  transport did not check completion itself, for example Codex after a clean
  exit.
- A document written straight to ``.agent/artifacts/<type>.md`` passes the same
  ``check_submission`` before it counts. A refused one is moved to the draft,
  with the same retry hint.
- Successful promotion replaces an older draft and removes the temporary
  markdown file. Missing, unreadable, unknown-type, and invalid documents remain
  unsubmitted and stamp no receipt.
- ``_clear_fallback_artifacts`` removes stale registered
  ``.agent/tmp/<type>.md`` documents when a new run starts and leaves JSON
  state untouched.
- ``is_artifact_submitted`` first checks for the run-scoped receipt. If no
  receipt exists, it attempts markdown fallback promotion and reports
  submission only when that canonical promotion succeeds.
- A valid required-artifact fallback therefore produces the missing receipt
  and joins the completion sentinel, or, once the agent's process has ended, the
  note of its refused declaration. An invalid fallback produces no receipt, so a
  declaration alone cannot terminate the phase and the session remains retryable
  instead of hanging.

The MCP tools, staged-draft finalization, and markdown fallback promotion all
converge on ``submit_artifact_canonical``.

## Audit

``make verify`` runs
``ralph.testing.audit_artifact_submission_canonical_path``. The audit scans
``ralph/`` with Python's ``ast`` module and flags any bypass outside the
allowlisted sites.

It detects:

- ``Path(...).write_text(...)``, ``write_bytes(...)``, or
  ``backend.write_text(...)`` targeting a protected path.
- ``open(...)`` targeting a protected path.
- File-copy and rename operations targeting a protected path.
- Calls to ``write_artifact_receipt`` / ``delete_artifact_receipt``.

It skips:

- ``tests/``
- ``ralph/testing/audit_artifact_submission_canonical_path.py``
- ``ralph/mcp/artifacts/canonical_submit.py``

The audit is enforced as a mandatory ``make verify`` step. A bypass fails
verification with output like:

```
ralph/evil.py:42: [ARTIFACT-BYPASS] receipt_write: direct write to .agent/receipts/ outside canonical submit
```

## Adding a new canonical artifact type

1. Add the type to ``KNOWN_ARTIFACT_TYPES`` in
   ``ralph/mcp/artifacts/_artifact_types.py``. The public
   ``ralph.mcp.tools.artifact.KNOWN_ARTIFACT_TYPES`` re-export and the
   audit's ``_CANONICAL_TYPES`` are derived from that set, so no separate
   audit update is needed.
2. Declare an ``MdArtifactSpec`` for the type under
   ``ralph/mcp/artifacts/markdown/specs/`` and register it (the specs
   package registers every spec on import via
   ``ralph.mcp.artifacts.markdown.registry``).
3. Add a format doc under ``ralph/mcp/artifacts/format_docs/``.
4. Keep persistence in ``submit_artifact_canonical``. A new type-specific
   parser or validator is not a reason to add a writer exemption.

## Audit invariants

Three module-level constants are guarded by ``if``/``raise RuntimeError``
checks at import time: ``_CANONICAL_TYPES``, ``_FILE_ALLOWLIST``, and
``_SKIP_DIRS``.
``RuntimeError`` is used instead of ``assert`` because Python's ``-O`` flag
strips all ``assert`` statements, which would silently disable the invariants
in optimized builds. The path-existence check on ``_FILE_ALLOWLIST`` entries
ensures every allowlisted module actually exists on disk; a renamed or deleted
canonical writer causes an immediate import failure rather than a silent audit
gap. The allowlist contains only ``canonical_submit.py``; comments or
type-specific modules do not create exemptions.

Every invariant is tested in ``test_audit_artifact_submission_canonical_path.py``
under normal ``python`` execution and under ``python -O`` to confirm immunity
to optimization stripping.

## Detection coverage

The audit also covers these filesystem operations:

- ``shutil.copy``, ``shutil.copy2``, ``shutil.copyfile``, ``shutil.copytree``,
  ``shutil.move`` — file-copy operations that could duplicate a protected file
  outside the canonical chain.
- ``os.rename``, ``os.renames``, ``os.replace`` — filesystem renames that could
  place a receipt or artifact at a protected destination outside canonical
  bookkeeping.
- ``pathlib.Path.replace``, ``pathlib.Path.rename`` — the pathlib equivalents
  of the ``os``-module rename operations.

All ``shutil`` and ``os`` detections work through import aliasing (e.g.
``import shutil as s; s.copy(src, dst)`` is caught, not just
``import shutil; shutil.copy(src, dst)``). A call to ``shutil.move(src, dst)``
where ``dst`` resolves to ``.agent/receipts/x.json`` would be flagged.

## Canonical types sync

The audit module derives ``_CANONICAL_TYPES`` directly from
``ralph.mcp.tools.artifact.KNOWN_ARTIFACT_TYPES`` instead of maintaining a
separate hardcoded set. That source stays aligned with the registered markdown
spec types, including ``plan``, every ``*_analysis_decision`` type,
``development_result``, ``product_spec``, ``issues``, ``fix_result``,
``smoke_test_result``, ``commit_review``, and ``commit_message``.

This single-source-of-truth arrangement means any future canonical type added
to ``KNOWN_ARTIFACT_TYPES`` propagates automatically to the audit — no
manual sync is needed. ``test_audit_artifact_submission_canonical_types_sync.py``
pins the equality so drift is caught at test time.

### ``commit_review`` artifact contract

The ``commit_review`` artifact records the Stage 2 verdict and repository cleanup actions of the damage gate (see ``docs/sphinx/artifacts.md``).

- **Frontmatter**:
  - ``type``: must be ``commit_review``.
  - ``verdict``: strict closed enum (``approve`` or ``reject``).
  - ``tree_sha``: 40-character hex SHA of the sealed proposal tree evaluated.
- **Sections**:
  - ``## Actions``: required section (may be empty) containing items of the form ``<action> | <value>`` (separator is space-pipe-space), supporting actions ``delete_file``, ``add_to_gitignore``, and ``add_to_git_exclude``. Values must be printable ASCII and adhere to the delete-safety boundary.
  - ``## Reason``: mandatory when ``verdict: reject``; optional when ``approve``. Rejection reasons must cite concrete paths or counts present in the proposal diff against ``HEAD``.

## Smoke plumbing

``artifact_submitted`` in ``SmokeRunResult`` is computed by calling
``is_artifact_submitted`` instead of a raw file-presence check. That helper
accepts an existing canonical receipt; if no receipt exists, it validates and
promotes ``.agent/tmp/smoke_test_result.md`` through canonical submission. A
run counts as submitted only when the receipt already exists or promotion
succeeds and stamps one, so a stray or malformed artifact file never reports
``artifact_submitted=True``.
