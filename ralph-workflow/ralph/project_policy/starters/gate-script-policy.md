<!-- ralph-policy-schema: v7 -->
<!-- ralph-policy-id: gate-script-policy.md -->
<!-- RALPH-STARTER-TEMPLATE: this file ships COMPLETE. Unlike every other
policy starter, its requirements are NORMATIVE STANDARD TEXT, not a template
to rewrite: a remediation agent READS this file and OBEYS it when writing gate
scripts. Resolve ONLY the three facts under "Project facts to resolve" and the
one line under "Verification", then delete this banner. Rewording or
condensing the requirement sections is permitted when the meaning and the
failure-sensitivity of every requirement are preserved. The protected
properties are meaning (every MUST, every failure mode, every cited
incident) and failure sensitivity (a reworded rule that a real failure
no longer catches is a regression). The current text is the authoritative
form; if a reworded form differs in meaning, the reworded form loses and
the current text is restored. -->

# Gate Script Policy

## Purpose and scope

This policy governs the **scripts and commands that implement the project's
gates** — the shell scripts, batch files, task-runner targets, and helper
programs that a verification, lint, typecheck, test, or CI gate actually
executes. It defines what such a script must look like, which platforms it
must run on, how it reports success and failure, how it is tested, and how it
is wired into the authoritative verification entry point.

Read this policy when changing the build process, a gate, a gate script, or
CI. It does NOT apply to application source code — the clean-code, linting,
and testing policies own that.

A gate script is code. It is held to the same standard as the code it checks.

## Default requirements

* **Exit-code contract.** A gate script MUST exit 0 on pass and non-zero on
  fail. It MUST fail **closed**: an unexpected error inside the script is a
  gate FAILURE, never a silent pass. A script that swallows an error and exits
  0 is worse than no gate at all, because it manufactures false confidence.
  (The Fail-closed verification and Bounded execution kernel rules apply;
  this starter owns their gate-specific instantiation.)
* **Strict mode.** A shell gate script MUST enable the strongest available
  error handling for its dialect — for `bash`/`sh`, `set -euo pipefail`; for
  PowerShell, `$ErrorActionPreference = 'Stop'`. An unset variable or a failed
  stage of a pipeline MUST NOT be silently ignored.
* **Bounded.** Every gate MUST have a timeout. A gate that can hang forever is
  a broken gate. (Implements the Bounded execution kernel rule.)
* **Deterministic and offline.** A gate MUST NOT depend on network access
  unless it is explicitly declared as requiring it. A gate whose result
  depends on the weather of the internet is not a gate.
* **No phantom dependencies.** Every tool, library, package, flag, and path a
  gate script invokes MUST actually exist, and every tool it needs MUST be
  declared as a prerequisite. A script that calls a command nobody installed,
  or passes a flag the tool does not have, is a BROKEN SCRIPT — not a broken
  environment. Inventing a plausible-looking tool, flag, or package name is
  fabrication and is forbidden. (Implements the Truthful evidence kernel
  rule.)
* **Reproducible by a human.** A developer with a clean clone who follows the
  declared prerequisites MUST be able to run every gate. An undeclared setup
  step is a defect in this policy, not a failing of the developer.
* **Scripts are tested code.** Every gate script MUST be covered by a test
  that drives it as a black box through its real entry point, asserting both
  that it passes when it should AND that it FAILS when it should. A gate whose
  failure path was never exercised is an untested gate. A script too tangled
  to test is a script to refactor.
* **Wired into default or declared named profile.** Every gate script MUST be
  reachable from the authoritative verification entry point declared in the
  verification policy, or belong to a declared, owned, and triggered named
  profile specified in the verification policy. A check that runs only in an
  unowned, untriggered opt-in suite the verification policy does not declare
  will rot unnoticed: wire it into the default gate or a declared named
  profile, or delete it.
* **No hollow gates.** A script that technically exits 0 while verifying
  nothing — `echo ok`, a test target matching zero tests, a linter pointed at
  an empty directory — is non-compliant. The gate MUST actually exercise the
  thing it claims to check.
* **A gate script owns only its own correctness.** The script MUST be correct.
  Whether the checks it RUNS pass is the project's concern, not the script's.
  A script that exits non-zero because the tests it invoked legitimately failed
  is a WORKING script and MUST NOT be "fixed" to make the build green.

## Failure output

A gate that fails silently, or that fails with nothing but a stack trace, wastes
the time of every agent and human who hits it. **A failing gate MUST teach the
reader how to fix it, and MUST cite the policy that says so.**

* **On any failure**, a gate script MUST print: what failed, and the policy
  requirement that governs fixing it, cited by path and section — for example
  `docs/ralph-workflow-policy/testing-policy.md § AI execution instructions`.
  The citation is not decoration: it is how an agent that hits a red gate finds
  the rule it must satisfy, without loading every policy into context.
* **On a TIMEOUT specifically**, a gate script MUST print the policy requirements
  governing time budgets — the verification time budget, its enforcement
  mechanism, and the rule that a slow gate is a DEFECT to be diagnosed, never a
  budget to be raised, while a run cut off on a busy machine has no result and
  is not repeated to wait for a quiet one; the step that was cut off is run
  once on its own — and cite the policy that states them. A timeout is the
  one failure mode most likely to be "fixed" by weakening the gate, so the
  correct rule must be in front of the reader at the moment it happens.
* The failure output MUST name the specific policy file, not "the policy". A
  citation the reader cannot follow is not a citation.
* The output MUST be actionable: the requirement that was violated and the
  outcome that satisfies it, not a restatement of the error.

**This output is addressed to development agents and humans working on the
project's code.** It is NOT addressed to the policy-authoring agents that write
these documents: an agent whose task is to fill out a policy form must not be
diverted into fixing a failing test because a gate script told it to. See the AI
execution instructions below.

## Security

* Secrets MUST NOT be embedded in a gate script, and MUST NOT be passed on a
  command line, where they leak into process listings and CI logs. Use the
  environment or the platform's secret store.
* Piping a remote payload straight into an interpreter (`curl … | sh`) is
  forbidden. Tool installs MUST be pinned to a version and, where the ecosystem
  supports it, verified by checksum or signature.
* A gate MUST NOT execute unpinned remote code, and MUST NOT fetch from the
  network without an explicit, bounded timeout.
* Temporary files MUST be created with restrictive permissions in a private
  directory. World-writable temp paths are a local privilege-escalation
  surface.
* A gate script MUST NOT weaken repository security to pass: it MUST NOT
  disable signature verification, skip a hook, or introduce a bypass flag.

## Cross-platform

The platforms a gate must run on are recorded as `supported_platforms` and
resolved from real project evidence — the CI matrix, `.gitattributes`, the
presence of `.ps1`/`.cmd` scripts, packaging metadata — never assumed.

**If `supported_platforms` includes Windows, the following bind:**

* Gate scripts MUST NOT rely on bash-only syntax or POSIX-only utilities that
  are absent on Windows, or MUST ship a maintained, tested Windows equivalent
  invoked through the same task-runner target.
* Line endings MUST be handled explicitly and committed as configuration
  (`.gitattributes`). A script that breaks under a CRLF checkout is broken.
* Path separators MUST NOT be hardcoded to `/`, and paths containing spaces
  MUST be quoted.
* The gate MUST actually be exercised on Windows in CI. A Windows support
  claim that no CI job ever runs is unverified, and is treated as a defect.

**If `supported_platforms` does not include Windows**, the four requirements
above do not apply. They begin to apply the moment the project ships a Windows
artifact or adds a Windows CI job.

## Guard inventory

<!-- REPLACE-ME: resolve each row's Enforcement column to 'deterministic: <command-id>'
matching a declared RALPH-COMMAND or 'advisory: <reason>; review: <trigger>'.
Then delete this comment. -->

| Guard | Owner | Protected outcome | Detected condition | Claim scope | Enforcement | Retirement trigger |
|---|---|---|---|---|---|---|
| Bounded gate execution | Gate-script owner | every gate script exits inside a runner-enforced timeout | gate script uses an approved tool first-token; the recipe wraps the command in a runner-enforced timeout | gate script uses an approved tool first-token | deterministic: PROJECT-FACT-UNRESOLVED | when the gate is no longer long-running |
| No phantom dependencies | Gate-script owner | every gate script runs from a clean clone using only documented setup and secret mechanism | no gate script hard-codes a developer-local path; no gate script requires a hand-provisioned credential | no gate script hard-codes a developer-local path | deterministic: PROJECT-FACT-UNRESOLVED | when the gate is retired |
| Meaning-preserving rewording | Gate-script owner | the gate-script policy protects meaning and failure sensitivity, not wording volume | the banner permits meaning-preserving rewording; the prohibited-actions list also permits meaning-preserving rewording; no other starter freezes gate-script prose | the banner permits meaning-preserving rewording | deterministic: PROJECT-FACT-UNRESOLVED | when the prohibited-actions list is retired by the kernel |

## Project facts to resolve

The `RALPH-FACT:` lines below record verified project facts. Agents rely on
them when enforcing this policy and MUST keep them current as the project
evolves.

<!-- REPLACE-ME: resolve these three facts from real evidence and delete this
comment. supported_platforms comes from the CI matrix, .gitattributes, or
packaging metadata — never from assumption. shell_dialect is the dialect the
project's existing gate scripts are actually written in (bash, sh, pwsh,
python, none). script_directory is where they live. If the project has no gate
scripts at all, record `none` for the dialect and directory — do NOT invent
them. -->

RALPH-FACT: supported_platforms: PROJECT-FACT-UNRESOLVED
RALPH-FACT: shell_dialect: PROJECT-FACT-UNRESOLVED
RALPH-FACT: script_directory: PROJECT-FACT-UNRESOLVED

## AI execution instructions

This section is the gate-script-specific procedure only. The five
generic rules (truthful evidence, fail-closed verification, bounded
execution, no weakening of checks, explicit unverified-claim
reporting), the precedence over domain policies, the
selective-applicability rule, and the claim-scope rule are owned by
the kernel starter (`execution-kernel.md`) and MUST be loaded from
there — do not re-derive them here. The banner and the
prohibited-actions list below protect meaning and failure
sensitivity, not prose volume: a meaning-preserving rewrite is a
fix, not a violation.

**Who the gate scripts' failure output is for.** When a gate fails it prints the
policy requirement for fixing the failure, and cites it (see "Failure output").
That instruction is addressed to **development agents working on the project's
code**. It is explicitly NOT addressed to a policy-authoring agent — an agent
whose task is to record this project's policy is FILLING OUT A FORM, and must not
be diverted into repairing the project's tests, types, or lint findings because a
script it probed told it to. A policy-authoring agent that runs a gate as a
bounded probe reads only ONE thing from the result: did the gate RESOLVE. It
ignores the citation, the fix instructions, and the exit code.

To follow this policy, an agent writing or changing a gate script MUST:

* VERIFY every tool, flag, package, and path the script references actually
  exists before declaring the script done. Never invent one.
* GIVE the script the exit-code contract and strict mode required above.
* MAKE the script print, on failure, the governing policy requirement and a
  followable citation to the policy file that states it — and on timeout, the
  time-budget requirements specifically.
* COVER the script with a test that proves it both passes AND fails correctly.
* WIRE the script into the authoritative verification entry point, or into a
  declared, owned, and triggered named profile, in the same change that
  creates it.
* CHECK the script against `supported_platforms` before claiming compliance.
* UPDATE this policy's facts in the same workflow that changes the shell
  dialect, the script directory, or the supported platforms.

An agent MUST NOT:

* Write a gate script that fails open, or that exits 0 on internal error.
* Invent a tool, flag, or dependency the project does not have.
* Create a hollow gate solely to satisfy a policy requirement.
* Weaken, disable, or delete a gate script so that a failing change passes.
* "Fix" a working gate script because the checks it runs report real failures.
  A red gate reporting a real problem is the gate doing its job.
* Reword or condense the requirement sections in a way that changes the meaning
  or weakens the failure sensitivity of any requirement. Tightening (adding a
  stricter rule) is always permitted; relaxing (dropping a MUST, dropping a
  failure mode, dropping a citation) is not. The text on disk is the
  authoritative form; if a reworded form differs in meaning, the reworded form
  loses.

## Verification

<!-- REPLACE-ME: set the project's real gate-script lint command. The first
token must be an approved gate tool (wrap anything else in `make`, `uv run`,
or `npx`). `shellcheck` is the standard choice for POSIX shell; use the
dialect's equivalent when the project's scripts are not shell. If the project
genuinely has NO gate scripts, replace the line below with a
`RALPH-INAPPLICABLE:` declaration naming that fact and the condition that
would create one. You are FILLING OUT THIS FORM, not fixing the project:
record the real command and confirm it EXISTS (you MAY run it once as a
bounded probe). Do NOT fix the findings it reports. Then delete this comment. -->

RALPH-COMMAND: PROJECT-FACT-UNRESOLVED

The expected successful result is exit 0 from the script linter. On failure,
report the offending script, line, and rule.

## Exceptions

A documented exception — a vendored third-party script that cannot be modified,
or a gate that legitimately requires network access — requires a documented
reason, scope, owner, and removal or review date. Undocumented exceptions
are non-compliant. A script exempted from the lint gate MUST still be tested.

## Maintenance triggers

This policy's FACTS MUST be reviewed in the same workflow as any of:

* A gate script is added, removed, or moved.
* The shell dialect or task runner changes.
* `supported_platforms` changes (a platform is added to or dropped from CI).
* The authoritative verification entry point changes.

## Research basis

* publisher: Google
  title: "Shell Style Guide"
  http: https://google.github.io/styleguide/shellguide.html
  review date: 2026-07-13

* publisher: OpenSSF
  title: "Source Code Management Best Practices"
  http: https://best.openssf.org/SCM-BestPractices/
  review date: 2026-07-13

* publisher: ShellCheck
  title: "ShellCheck Wiki"
  http: https://www.shellcheck.net/wiki/
  review date: 2026-07-13

## Portfolio ownership

Shared admission, composition, aggregate-budget, evidence, exception, and
lifecycle rules are owned by `policy-portfolio.toml`; they are not repeated
here. This file owns only its domain-specific observable outcomes, verified
facts, commands, and review triggers. Amendments update the effective portfolio
while its mandatory outcomes remain protected.

## Living document contract

This policy is a living document. Keep its domain-specific facts, commands,
requirements, and review triggers aligned with verified project reality.
Shared amendment admission and retention are governed once by
`policy-portfolio.toml`; generic rule protection and non-weakening are
governed by `execution-kernel.md §Kernel rules`.

## Ralph markers

* Policy id: `<!-- ralph-policy-id: gate-script-policy.md -->`
* Schema version: `<!-- ralph-policy-schema: v7 -->`
