"""doctor: superlm-notify installed, and SuperLM banners allowed (asked, never posted)."""

from __future__ import annotations

from pathlib import Path

from metalm_ops import doctor


def test_missing_notifier_is_one_failing_finding(tmp_path: Path):
    found = doctor.notifier_findings(tmp_path / "superlm-notify", run=lambda argv: (0, ""))
    assert [(f.name, f.ok) for f in found] == [("superlm-notify", False)]


def test_allowed_and_denied_are_read_from_status(tmp_path: Path):
    notifier = tmp_path / "superlm-notify"
    notifier.write_text("")
    seen = []

    def allowed(argv):
        seen.append(argv)
        return 0, "SuperLM notifications: allowed\n"

    found = doctor.notifier_findings(notifier, run=allowed)
    assert seen == [[str(notifier), "--status"]]
    assert [(f.name, f.ok, f.detail) for f in found][1] == ("SuperLM notifications allowed", True, "allowed")

    found = doctor.notifier_findings(notifier, run=lambda argv: (1, "SuperLM notifications: denied\n"))
    assert (found[1].ok, found[1].detail) == (False, "denied")
    assert "System Settings → Notifications → SuperLM" in found[1].fix
