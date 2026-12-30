from __future__ import annotations

import sys
from pathlib import Path

from ralph.prompts.template_registry import packaged_template_root
from ralph.testing._audit_scan_scope import require_files

_POLICY_PATH = Path(__file__).parents[1] / "project_policy" / "starters" / "verification-policy.md"
_POLICY_ONLY_STATEMENTS = (
    "A run is judged on **time to a correct, verified change**; speed never permits partial proof.",
    "Prevent an extra pass first; within a pass, the cost of proving the change is the largest term; where they conflict, avoid the extra pass.",
    "**fast path first**, **a slow gate is a defect**, **do not leave the loop slower**, and **checks answer consistently**",
)


def collect_violations() -> list[str]:
    policy = _POLICY_PATH.read_text(encoding="utf-8")
    template_root = packaged_template_root()
    paths = [*template_root.rglob("*.jinja"), *template_root.rglob("*.j2")]
    templates = "\n".join(
        path.read_text(encoding="utf-8") for path in require_files(template_root, paths)
    )
    return [
        statement
        for statement in _POLICY_ONLY_STATEMENTS
        if statement not in policy or statement in templates
    ]


def main() -> int:
    violations = collect_violations()
    for statement in violations:
        sys.stdout.write(
            f"prompt single-sourcing audit: missing canonical statement: {statement}\n"
        )
    return int(bool(violations))


if __name__ == "__main__":
    raise SystemExit(main())
