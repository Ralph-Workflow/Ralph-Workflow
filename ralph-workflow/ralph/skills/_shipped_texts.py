from __future__ import annotations

from typing import Final

SHIPPED_SKILL_TEXTS: Final[dict[str, tuple[str, ...]]] = {
    "submit-artifact": ("7d2b0ef2817993b014353d7a2cbafb3ac63f4ee35fa12b058b3e1563d6e940f5",),
    "submit-commit-message-artifact": (
        "6cb14b37d5618d9e3c63e472ff1ec3522242f625d0cef540881dd36c97e3f36d",
    ),
    "submit-commit-review-artifact": (
        "f491915599a72f639bf02625eb64e4efe4cc7a33c37153457ceada06f6d67f57",
    ),
    "submit-design-verdict-artifact": (
        "aac2eecb264c2efe21163c8b02fb860bdf42e09288de70b125499767345f1062",
    ),
    "submit-development-analysis-decision-artifact": (
        "ceb31c1c9b37710986d32b60fd4b585f82ae56b393080c28832a75e94c0ade5c",
    ),
    "submit-development-result-artifact": (
        "bada7a7db6b533567971f4ae60d8da1d30f875caf3706ffa2920d41a2e2b1d75",
    ),
    "submit-fix-result-artifact": (
        "78e0759eb3fac135769ae5a8736499a9f378f96144ad282ca748d321b5951b90",
    ),
    "submit-issues-artifact": ("f9308c367188c5e8fe9e6f512b48471ee7041822bbe1d7d820fae931678d834a",),
    "submit-plan-artifact": ("4c78f1cd8cdb41e0acd4f858506f0e292cc63fdaca3a366263186dfe91f97045",),
    "submit-planning-analysis-decision-artifact": (
        "346c75fcc1904b9dc33962d9592f9c88f353663ab574b54c20ad72b75531168b",
    ),
    "submit-policy-remediation-analysis-decision-artifact": (
        "4d050c8dd708dac6230d0eeceff90272a83bfcef49185f7fccc2b9c35a7851fe",
    ),
    "submit-product-spec-artifact": (
        "beb5482c2e14fac242e31ceffd597003ddf0367d75056190e97b3bdaaae19247",
    ),
    "submit-review-analysis-decision-artifact": (
        "d6fa83a512fec1fa11b51bab46164dd154fa04af5b65c5f99a6943c95ad9909f",
    ),
    "submit-run-time-report-artifact": (
        "f7b360062283932bcfa223b3f8b0f14bcec624f8be303985506cf73e0c72dd5c",
    ),
    "submit-smoke-test-result-artifact": (
        "f213816f42e4b2d96e006c95708e270f9877b61dbbdcaebf9674f84a249059b8",
    ),
}


def own_text_number(name: str) -> int:
    return len(SHIPPED_SKILL_TEXTS.get(name, ()))


def recorded_text_number(marker: dict[str, object]) -> int:
    number = marker.get("text_number")
    if isinstance(number, int) and not isinstance(number, bool):
        return number
    shipped = SHIPPED_SKILL_TEXTS.get(str(marker.get("skill")), ())
    digest = marker.get("installed_content_sha256")
    if not isinstance(digest, str) or digest not in shipped:
        return 0
    return shipped.index(digest) + 1


__all__ = ["SHIPPED_SKILL_TEXTS", "own_text_number", "recorded_text_number"]
