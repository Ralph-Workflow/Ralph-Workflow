# Project-policy readiness traceability (v6)

## What the v6 readiness gate reports

Readiness is now reported across **three dimensions**, not two:

| Dimension | What it proves | When it flips True |
|---|---|---|
| `structure_complete` | The deterministic validator passes — every required core file exists with the right schema marker, headings, facts, commands, citations, and guard inventory. | When `validators.validate_readiness` returns an empty findings list. |
| `implementation_verified` | Every recorded outcome that could run is verified: it exited 0, or it carries a seed proof (a `wiring` file that exists and contains `guard`, `probe`, a violation in `seed_exit_code`, 0 in `clean_exit_code`), where a non-zero `exit_code` also needs a `product_violation`. An outcome with a `missing_dependency` is a residual blocker and verifies nothing by itself. The recorded `policy_content_hash` also matches the current readiness-evidence signature. Wiring that does not match is reported with the reason; `external: <where>` states wiring kept outside the repository and never verifies. A ledger recorded against a pre-edit policy tree cannot certify the present policy. Hash-bound and recorded-outcome-bounded, NOT declared-gate-bounded. | When at least one outcome could run, every such outcome is verified, and the recorded `policy_content_hash` matches the current hash. |
| `outcome_evidence_reviewed` | True iff `implementation_verified` AND every declared `RALPH-COMMAND` appears in the recorded-outcome ledger (command-completeness). The analysis/approval gate is a separate pipeline gate, not a dimension flip. | When `implementation_verified` is True AND every declared `RALPH-COMMAND` is in the ledger. |

`structure_complete` is the **caching gate**: the project enters READY only when
this dimension is True. `implementation_verified` and
`outcome_evidence_reviewed` are **advisory dimensions**: the project
remains structurally READY without them, but agents and humans see
that semantic correctness is *separate* from structural completeness.

## Why three states, not two

The previous behavior reported only `READY` / `NOT READY`. That
projection collapsed two different facts into one label:

* "the validator is clean" (a structural property of the policy pack)
* "the declared gates actually prove the project's claims" (a
  semantic property of the run that produced the evidence)

A green gate that never ran is a worse signal than a red gate the
operator can see. Three states separate these facts so a structural
READY is not presented as semantic correctness.

## Surfaces that report the three dimensions

| Surface | File | What the user sees |
|---|---|---|
| CLI emit | `ralph/project_policy/cli_integration.py` | `readiness-assessment: Policy files: complete. Declared checks: confirmed in the last policy review.` The second sentence can also say that the review confirmed only some of them, that it did not confirm them, or that they have not been assessed yet. |
| Status bar | `ralph/project_policy/status_bar.py` | The footer says `Policy ready, declared checks confirmed`, `partly confirmed` or `not confirmed`, or `Policy files incomplete`. It shows none of them when the declared checks have not been assessed. |
| AGENTS.md managed block | `ralph/project_policy/agents_md.py` | The condensed READY block names all three dimensions and separates structural READY from semantic correctness. It holds no values: the file is tracked, and the values differ between the worktrees of one project. A block with values from an earlier version keeps them until the next policy round that ends READY. |
| Remediation prompt | `ralph/project_policy/remediation.py` + `analysis.py` | The materialized prompts report the current values (`Current readiness: structure_complete=..., implementation_verified=..., outcome_evidence_reviewed=...`) as `yes`, `no` or `not assessed`. |

`implementation_verified` and `outcome_evidence_reviewed` are **not assessed**
while no policy review has recorded an outcome that could run. That is not a
failure: the project became READY without a review, or its policies or its
detected stack changed since the last one. A policy round that adds the project's
first tests changes the stack too, so the result of its review is not kept. The
values of the last review are saved with the READY state (`.agent/`, one per
worktree), and a start keeps them as long as that state holds.

`structural READY remains the cache gate` — a project is not READY if
`structure_complete` is False. A project is `READY` if all three are
True. A project is `READY (advisory)` if only `structure_complete` is
True; agents see the gap in the result body.

## Which files a policy commit contains

`ralph/project_policy/publication.py` commits the corpus and its guard rails
together, after each remediation round and at the start of a run.

- A file that was already uncommitted when the round started stays with the
  operator, unless Ralph Workflow recorded writing exactly that content and has
  not committed it yet.
- **Do not edit files in the same checkout while a remediation agent runs.**
  Ralph Workflow cannot tell such an edit from the agent's own, so the round
  commits it.
- While a round runs, Ralph Workflow records what is uncommitted every five
  seconds, and once more when the round ends or is interrupted, so the next start
  commits an interrupted round, even after a hard kill. Until the round ends or
  is interrupted, an edit made in the same checkout is recorded with it.
- A recorded file whose content has changed since is the operator's: it stays
  uncommitted, and every start names it until it is committed.
- When git cannot make the commit, the files stay in the working tree, a warning
  gives the reason, the round is not landed, and the next start tries again. No
  agent is started for it.

## Selective applicability (B2)

The kernel is loaded on every change. Domain policies are loaded
selectively: the agent reads the per-starter "Applicability"
section and the AGENTS.md managed block to decide which conditional
policy to apply. The default for a conditional starter is "do not
load it" — the starter's own trigger must fire.

The `execution-kernel.md` starter is the generic layer (introduced in v5,
carrying the v6 schema marker); every other starter shrinks its
`## AI execution instructions` to domain-specific steps plus a kernel pointer.
The kernel rules are not rephrased in domain starter body prose.

## Guard inventory (B9)

Every applicable starter (core and conditional) carries a
`## Guard inventory` section. The table is the only way a domain
rule survives a kernel bump: a rule in body prose without an
inventory row is not enforceable. The grammar is pinned:

| Guard | Owner | Protected outcome | Detected condition | Claim scope | Enforcement | Retirement trigger |
|---|---|---|---|---|---|---|

Seven cells per row; pipes balanced; the `Detected condition` cell
must mirror any broad-guarantee phrase in `Protected outcome` (the
deterministic claim-scope rule, B7). The `Enforcement` column
declares `deterministic: <id>` or `advisory: <reason>; review: <trigger>`.
The validator emits a stable `RWP-INVENTORY:*` finding on a missing or
malformed table.

## Portfolio schema v3

The shipped `policy-portfolio.toml` carries schema version `v3`.
v3 adds a required control field:

* `enforcement` — `deterministic: <id>` or `advisory: <reason>; review: <trigger>`.

Earlier schema versions:
* v2 required `detects` (the observable condition) and `retirement_trigger`.
* v1 was the legacy unbounded/implicit schema.

A control whose `protected_outcome` carries a broad-guarantee phrase
that does NOT also appear in `detects` is rejected on parse. Frozen
packs keep their schema validation (the `spec_for_version` helper
selects the manifest and grammar a frozen pack is validated against, so
frozen v1/v2 portfolios and v4/v5 frozen policy packs remain supported).

## Frozen-pack manifest (B2)

A frozen policy pack is validated against the manifest for the
schema version in its freeze marker, NOT the current manifest:

* `freeze v4` → the v4 manifest (the original eleven core files).
  `security-policy.md` is still required; `execution-kernel.md` is
  exempt (introduced in v5).
* `freeze v5` → the v5 manifest (twelve core files including
  `execution-kernel.md`).
* Unfrozen → the current `CORE_POLICY_FILES`.

A frozen v4 pack missing `security-policy.md` stays NOT READY
because the v4 manifest still requires it. Only files introduced
AFTER a frozen version are exempt.

## Verification commands

Run the focused project-policy tests:

```bash
cd ralph-workflow
python -m pytest tests/project_policy/ -q
```

Run the full gate:

```bash
cd ralph-workflow
make verify
```

Run the v6-specific tests:

```bash
cd ralph-workflow
python -m pytest tests/project_policy/test_v6_enforcement.py tests/project_policy/test_fresh_init_v6.py -q
```

## What ships in the v6 contract

* 12 required core files (`execution-kernel.md` plus the 11 domain policies; all carrying schema marker `<!-- ralph-policy-schema: v6 -->`).
* 10 conditional files (unchanged; carrying the v6 schema marker).
* 7-column `## Guard inventory` table on every applicable starter with the new `Enforcement` column.
* Starters fill model: starters ship with explicit placeholders (`deterministic: PROJECT-FACT-UNRESOLVED`), with no Ralph audit IDs pre-filled.
* Portfolio schema v3: every control needs `enforcement`
  (`deterministic: <id>` or `advisory: <reason>; review: <trigger>`), in
  addition to `detects` and `retirement_trigger`.
* Instruction-surface hygiene checks in readiness gate (line budgets, hidden/bidi Unicode, citation freshness).
* Measured time-budget contract in `verification-policy.md` and `testing-policy.md`: every time cap binds only the time above the project's measured cost floor, recorded in the required `verification_cost_floor` and `fast_path_time_budget` facts. A project already over a cap records its measured figure as the enforced budget and the excess, owner, and reduction plan in the required `verification_budget_overage` fact; the budget can only shrink and new default-lane cost must be offset. Fixed universal cap wording (`HARD CAP` 30 seconds, 60 seconds, or 2 minutes not followed by "above") raises a blocking `RWP-TIME-BUDGET:<file>:fixed-cap` finding in every pack, frozen packs included.
* Durable evidence in every policy file: a line citation into worktree-local or append-only evidence (`tmp/`, `.agent/`, `log/`, `logs/`, or an `*.ndjson`/`*.jsonl`/`*.log` file) raises one blocking `RWP-VOLATILE-EVIDENCE:<file>` finding per file that counts the citations and names the first three, in every pack, frozen packs included. Such records differ in every checkout, so the required outcome is to remove the citation and any check comparing committed text with a local record, never to re-point it; a profile's last run is recorded as a calendar date with a durable source (`verification-policy.md`, High-churn evidence). A ledger row count on the same line as a volatile record path counts as a citation. Because starter edits never reach an already-seeded pack, the required `RALPH-FACT: durable_evidence_rule` raises `RWP-PLACEHOLDER:verification-policy.md:fact-durable_evidence_rule` in every pack that lacks it, with a required outcome naming the rule and the amendment to the pack's own last-run-date rule.
* Schema upgrades: a policy whose marker claims the current schema while keeping wording that schema retired (`RETIRED_SCHEMA_WORDING`) raises a blocking `RWP-SCHEMA-CONTENT:<file>` finding naming the replacement rule; a marker below the current schema raises `RWP-MARKER:schema-<file>`, whose required outcome is a full rewrite into the bundled starter, never a marker-only change, a freeze, or a lower schema. A recorded Upgrade choice (`.agent/policy_schema_choice.json`) suppresses the repeat prompt for that schema version.
* Three readiness dimensions on every surface (`structure_complete`, `implementation_verified`, `outcome_evidence_reviewed`).

## What does NOT ship in v6

* No hand edits under `docs/ralph-workflow-policy/`. The consumer
  docs are auto-regenerated by the readiness preflight; a hand edit
  gets overwritten on the next run.
* No bypass for the kernel. The five rules are absolute.
* No "READY" claim without `structure_complete` True.
