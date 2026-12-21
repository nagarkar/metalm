"""metalm's own main checkout off `main` fails doctor, so the nightly run alerts (metalm_ops.doctor)."""

from __future__ import annotations

import pytest

from metalm_ops import doctor, status


@pytest.mark.parametrize("branch, ok", [("main\n", True), ("superlm-notify-status\n", False), ("\n", False)])
def test_metalm_off_main_is_a_required_failure(monkeypatch: pytest.MonkeyPatch, branch: str, ok: bool) -> None:
    monkeypatch.setattr(status, "RUNNER", lambda argv, cwd: (0, branch))
    found = doctor.metalm_checkout_check()
    assert found.ok is ok and found.required
    assert doctor.failed([found]) is not ok
    if not ok:
        assert "git switch main" in found.fix
