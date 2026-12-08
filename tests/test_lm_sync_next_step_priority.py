"""Next-step guidance preserves priority when several sync outcomes coexist."""

from pathlib import Path


def test_next_step_preserves_outcome_priority(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import lm_sync

    rows = [lm_sync.Row("alm", "failed", warnings=["local work"])]
    other = {
        "failed": [{"id": "copy"}],
        "to_settle": [{"id": "manual", "take": False}, {"id": "choice", "take": True}],
        "copied_here": [{"id": "incoming"}],
        "copied_there": [{"id": "outgoing"}],
        "unfinished_there": {"alm": ["remote work"]},
    }
    assert lm_sync.next_step(rows, "GitHub unavailable", True, other, "SSH failed") == "gh auth status"
    assert lm_sync.next_step(rows, "", True, other, "SSH failed") == "fix the failed repos, then run lm-sync again"

    rows[0].state = "would update"
    assert lm_sync.next_step(rows, "", True, other, "SSH failed") == "see the error, then run lm-sync again"
    assert lm_sync.next_step(rows, "", True, other, "") == "fix what could not be copied, then run lm-sync again"

    other["failed"] = []
    assert lm_sync.next_step(rows, "", True, other, "") == "lm-sync --take here|there 'choice'"
    other["to_settle"] = [{"id": "manual", "take": False}]
    assert lm_sync.next_step(rows, "", True, other, "") == ("make what is named alike on both Macs (a note: the same scope), then run lm-sync again")

    other["to_settle"] = []
    warning = "commit and push the work listed, on a branch, before switching Macs"
    assert lm_sync.next_step(rows, "", True, other, "") == "lm-sync"
    assert lm_sync.next_step(rows, "", False, other, "") == warning
    other["copied_here"] = []
    assert lm_sync.next_step(rows, "", True, other, "") == "lm-sync"
    other["copied_there"] = []
    assert lm_sync.next_step(rows, "", True, other, "") == warning

    rows[0].warnings = []
    assert lm_sync.next_step(rows, "", True, other, "") == warning
    other["unfinished_there"] = {}
    assert lm_sync.next_step(rows, "", True, other, "") == "lm-sync"
    assert lm_sync.next_step(rows, "", False, other, "") == "nothing to do"
    rows[0].state = "current"
    assert lm_sync.next_step(rows, "", True, {}, "") == "nothing to do"
