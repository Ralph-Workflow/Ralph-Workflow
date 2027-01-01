from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ralph.project_policy._point_kind import DUPLICATE, ESCAPE, FALSE_ALARM

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.project_policy._judged_point import JudgedPoint
    from ralph.project_policy._open_point import OpenPoint


def _about(point: OpenPoint, judged: Sequence[JudgedPoint]) -> list[JudgedPoint]:
    return [item for item in judged if item.identifier == point.identifier]


def _is_repaired(point: OpenPoint, judged: Sequence[JudgedPoint]) -> bool:
    about_it = _about(point, judged)
    if point.escaped:
        return bool(about_it) and all(
            item.state == "caught" and item.kind in {"", ESCAPE} for item in about_it
        )
    return bool(about_it) and all(item.closed and item.kind == point.kind for item in about_it)


def _stands_in(other: OpenPoint, judged: Sequence[JudgedPoint]) -> bool:
    if any(item.closed for item in _about(other, judged)):
        return other.escaped and _is_repaired(other, judged)
    return not other.constructed


def _stand_in(
    point: OpenPoint, points: Sequence[OpenPoint], judged: Sequence[JudgedPoint]
) -> OpenPoint | None:
    about_it = _about(point, judged)
    if point.escaped or point.kind == FALSE_ALARM or len(about_it) != 1:
        return None
    (item,) = about_it
    if not item.closed or item.kind != DUPLICATE:
        return None
    named = (other for other in points if other.identifier == item.same_as)
    return next((other for other in named if _stands_in(other, judged)), None)


def points_left_open(points: Sequence[OpenPoint], judged: Sequence[JudgedPoint]) -> list[OpenPoint]:
    unrepaired = [point for point in points if not _is_repaired(point, judged)]
    stand_ins = {
        point.number: other
        for point in unrepaired
        if (other := _stand_in(point, points, judged)) is not None
    }
    sent_back = {
        stand_ins[point.number].number
        for point in unrepaired
        if point.sent_back and point.number in stand_ins
    }
    return [
        replace(point, sent_back=point.sent_back or point.number in sent_back)
        for point in unrepaired
        if point.number not in stand_ins
    ]
