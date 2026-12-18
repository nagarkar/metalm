"""Installed schedule diagnostics preserve comparisons and repair guidance."""

import plistlib

import pytest
from ops_fixtures import make_cfg

from metalm_ops import doctor, schedule

SLOTS = ("09:00", "13:30")
INTERVALS = [{"Hour": 9, "Minute": 0}, {"Hour": 13, "Minute": 30}]


@pytest.mark.parametrize(
    "contents, ok, detail",
    [
        (plistlib.dumps({"StartCalendarInterval": INTERVALS}), True, "09:00, 13:30"),
        (plistlib.dumps({"StartCalendarInterval": list(reversed(INTERVALS))}), False, "installed times differ from improve.slots"),
        (plistlib.dumps({}), False, "installed times differ from improve.slots"),
        (b"broken plist", False, None),
        (None, False, None),
    ],
)
def test_installed_schedule_diagnostic(tmp_path, monkeypatch, contents, ok, detail):
    cfg = make_cfg(tmp_path, databases=[])
    installed = tmp_path / "installed-agent"
    if contents is not None:
        installed.write_bytes(contents)

    def installed_path(configuration, job):
        assert configuration is cfg and job == "improve"
        return installed

    def install_command(configuration, job):
        assert configuration is cfg and job == "improve"
        return "repair improve schedule"

    monkeypatch.setattr(schedule, "installed_path", installed_path)
    monkeypatch.setattr(schedule, "install_command", install_command)
    result = doctor._improve_schedule_check(cfg, SLOTS)
    assert result.detail
    assert result == doctor.Finding("improve plist matches slots", ok, result.detail if detail is None else detail, "repair improve schedule")
