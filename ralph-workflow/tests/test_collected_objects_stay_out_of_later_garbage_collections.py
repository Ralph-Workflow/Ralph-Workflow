from __future__ import annotations

import gc


def test_objects_from_collection_are_not_scanned_again_during_tests() -> None:
    assert gc.get_freeze_count() > 0
    assert gc.isenabled()
