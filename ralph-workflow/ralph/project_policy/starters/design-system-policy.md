<!-- ralph-policy-schema: v7 -->
<!-- ralph-policy-id: design-system-policy.md -->
<!-- RALPH-STARTER-TEMPLATE: this file is a starter template, not yet this
project's policy. A remediation agent rewrites it with verified project
facts (every RALPH-FACT and RALPH-COMMAND below), adapts the defaults to the
project's established practice, and deletes this banner. Readiness stays
blocked while this banner or any placeholder token remains. -->

# Design-System Policy

This policy applies while the project ships a visual interface
(UI framework, component library, theme, or CSS-family styling).
If the project permanently stops shipping a visual interface,
remove this policy file in the same workflow.

## Purpose and scope

This policy governs the project's design system: the component
library, theme, tokens, styling architecture, and the rules for
introducing new visual primitives. It applies to every change that
touches the GUI, the component library, the theme, or the styling
surface.

## Default requirements

* The agent MUST reuse the project's existing components, variants,
  tokens, utilities, and theming APIs before introducing any new visual
  primitive. A reusable or system-level primitive MUST be added to the
  design system; a domain-local component MAY remain local when its scope
  does not justify promotion.
* The agent MUST prefer the project's established theming or styling
  system over raw CSS when the system can express the requirement.
* When raw CSS is permitted, it MUST consume existing tokens or
  variables (color, spacing, typography) rather than introduce
  unexplained values.
* Typography, color, spacing, layout, responsive behaviour, states,
  iconography, and motion MUST follow the project's design system
  conventions.
* Accessibility and contrast requirements applicable to visual changes
  MUST be verified before merge.

## Guard inventory

<!-- REPLACE-ME: resolve each row's Enforcement column to 'deterministic: <command-id>'
matching a declared RALPH-COMMAND or 'advisory: <reason>; review: <trigger>'.
Then delete this comment. -->

| Guard | Owner | Protected outcome | Detected condition | Claim scope | Enforcement | Retirement trigger |
|---|---|---|---|---|---|---|
| Distinct-risk inventory | Design-system owner | every retained UI journey covers a distinct browser-only risk that no other check covers | per-journey justification is recorded; reviewer can name the distinct risk each journey covers | per-journey justification is recorded | deterministic: PROJECT-FACT-UNRESOLVED | when the journey's risk class is covered by a cheaper test |

## Project facts to resolve

The `RALPH-FACT:` lines below record verified project facts. Agents rely
on them when enforcing this policy and MUST keep them current as the
project evolves.

<!-- REPLACE-ME: record one verified, machine-checkable value per fact
below (commands, paths, names, versions — not adjectives or aspirations).
If a fact cannot be resolved yet (project too young, tool not chosen, value
not knowable), defer it with the RALPH-PENDING form "RALPH-PENDING (assumed
<date>); review trigger: <trigger>" — it reaches readiness and a dev-cycle
agent resolves it when its trigger fires. Then
delete this comment. -->

RALPH-FACT: design_system_name: PROJECT-FACT-UNRESOLVED
RALPH-FACT: component_library_path: PROJECT-FACT-UNRESOLVED
RALPH-FACT: theme_path: PROJECT-FACT-UNRESOLVED
RALPH-FACT: tokens_path: PROJECT-FACT-UNRESOLVED
RALPH-FACT: styling_architecture: PROJECT-FACT-UNRESOLVED
RALPH-FACT: raw_css_policy: PROJECT-FACT-UNRESOLVED
RALPH-FACT: accessibility_standard: PROJECT-FACT-UNRESOLVED
RALPH-FACT: visual_regression_command: PROJECT-FACT-UNRESOLVED

## AI execution instructions

This section is the design-system-specific procedure only. The five
generic rules (truthful evidence, fail-closed verification, bounded
execution, no weakening of checks, explicit unverified-claim
reporting), the precedence over domain policies, the
selective-applicability rule, and the claim-scope rule are owned by
the kernel starter (`execution-kernel.md`) and MUST be loaded from
there — do not re-derive them here.

To follow this policy, an agent making any change MUST:

* PREFER existing components, variants, tokens, utilities, and theming
  APIs over new visual primitives.
* ADD new reusable patterns to the design system, not across screens.
* RUN every `RALPH-COMMAND:` gate declared under Verification before
  claiming the change complies.
* UPDATE this policy (facts, commands, requirements) in the same
  workflow that changes the design system, theme, tokens, or styling
  architecture.

An agent MUST NOT:

* Introduce a new framework, replace a functioning theme, or invent
  design tokens the project does not need.
* Introduce raw CSS where the project's theming or styling system can
  express the requirement.

## Verification

Run every gate below before claiming a change complies with this policy.

<!-- REPLACE-ME: set the project's real gate command. The first token must
be an approved gate tool (wrap anything else in `make`, `uv run`, or
`npx`). If the project has no such gate yet, create the smallest real one
(a make target running the actual check) rather than declaring a hollow
command; a gate that applies but is not wired yet (for example the tool is
not installed on a new project) is recorded as a RALPH-PENDING deferral —
`RALPH-PENDING: <approved-tool> (assumed <date>); review trigger: <trigger>`
— which reaches readiness and is resolved by a later dev cycle when its
trigger fires; only a gate that truly cannot EVER exist is recorded as
inapplicable with a reason and the condition that would create it. Then
delete this comment. -->

RALPH-COMMAND: PROJECT-FACT-UNRESOLVED
RALPH-REVIEW: proportionately review material visual changes across affected states, breakpoints, themes, semantics, and contrast; evidence: dated visual review, with automation as supporting evidence; owner: design-system owner

The expected successful result is a clean visual-regression audit (or
its project equivalent). On failure, report the affected component and
the regression.

## Exceptions

A new visual primitive introduced outside the design system requires a
documented reason, scope, owner, and review date.

## Maintenance triggers

This policy MUST be reviewed in the same workflow as any of:

* A new component or variant is added to the design system.
* A new token or theme is introduced.
* The raw CSS policy changes.
* The accessibility standard changes.

## Research basis

* publisher: Nielsen Norman Group
  title: "10 Usability Heuristics for User Interface Design"
  http: https://www.nngroup.com/articles/ten-usability-heuristics/
  review date: 2026-07-11

* publisher: W3C
  title: "Web Content Accessibility Guidelines (WCAG) 2.2"
  http: https://www.w3.org/TR/WCAG22/
  review date: 2026-07-11

* publisher: Brad Frost
  title: "Atomic Design"
  http: https://bradfrost.com/blog/post/atomic-web-design/
  review date: 2026-07-11

* publisher: Google Material Design
  title: "Design Tokens Specification"
  http: https://m3.material.io/foundations/design-tokens/overview
  review date: 2026-07-11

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

* Policy id: `<!-- ralph-policy-id: design-system-policy.md -->`
* Schema version: `<!-- ralph-policy-schema: v7 -->`

## Review authority

Criterion 8 verdict authority: a capture-backed criterion 8 verdict is agent-produced evidence and does not close the design review lane; the named human review verdict remains required.

The capture path applies to web UI only. A missing declared renderer or a non-web UI is a recorded visual-review blocker; it never silently falls back to a partial capture.

Ralph Workflow runs `design_capture_command` once per viewport, theme and state. It appends the design target as the last argument, or substitutes it for a literal `{target}` placeholder when the command contains one, and passes each cell's settings in the environment: `RALPH_CAPTURE_OUTPUT` (the PNG path to write), `RALPH_CAPTURE_TARGET`, `RALPH_CAPTURE_VIEWPORT_WIDTH`, `RALPH_CAPTURE_VIEWPORT_HEIGHT`, `RALPH_CAPTURE_THEME` and `RALPH_CAPTURE_STATE`. Declare a command that accepts that invocation; a command that rejects the appended target fails every capture. Ralph Workflow does not wait for the page: the command must wait until the page shows the requested state (for example until its loading indicator is gone, or until the loading state itself is on screen), write the PNG within 30 seconds, and exit non-zero without a PNG when that state does not appear.

<!-- REPLACE-ME: set design_target to the URL or route the capture command renders
(for example the local dev server's root URL), keep or adjust the viewports, themes and
states to the ones the UI actually supports, and delete this comment. -->
RALPH-FACT: design_capture_command: <declared capture command that renders the managed repo UI to PNG>
RALPH-FACT: design_target: PROJECT-FACT-UNRESOLVED
RALPH-FACT: narrow_viewport: 375x812
RALPH-FACT: wide_viewport: 1440x900
RALPH-FACT: themes: light, dark
RALPH-FACT: states: default, empty, loading, error, overflow
RALPH-FACT: visual_verdict_artifact: design_verdict
RALPH-FACT: visual_capture_handle: ralph://media/{artifact_id}

An appearance assertion (CSS/class/style/DOM) is NOT evidence of design quality. Design proof requires captures graded visually via the criterion 8 verdict.
