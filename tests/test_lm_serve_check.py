"""lm-serve-check against a faked tailnet: which Macs it asks, and what it tells the session to do."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import lm_serve_check  # noqa: E402

STATUS = {
    "Self": {"DNSName": "here.example.ts.net.", "OS": "macOS", "Online": True},
    "Peer": {
        "a": {"DNSName": "other.example.ts.net.", "OS": "macOS", "Online": True},
        "b": {"DNSName": "phone.example.ts.net.", "OS": "iOS", "Online": True},
        "c": {"DNSName": "asleep.example.ts.net.", "OS": "macOS", "Online": False},
    },
}


def found(up: set[str]) -> dict:
    asked: list[str] = []

    def probe(host, port, timeout):
        asked.append(host)
        return host in up

    result = lm_serve_check.check(20443, status=STATUS, probe=probe)
    assert sorted(asked) == ["here.example.ts.net", "other.example.ts.net"]  # no phones, no Mac that is offline
    return result


def test_no_mac_answers_so_serving_here_is_fine():
    line, code = lm_serve_check.report(found(set()))
    assert code == lm_serve_check.FREE and "answers on no Mac" in line and "https://here.example.ts.net:20443" in line


def test_another_mac_answers_so_the_owner_is_asked():
    result = found({"other.example.ts.net"})
    line, code = lm_serve_check.report(result)
    assert result["served_elsewhere"] == ["other.example.ts.net"] and not result["served_here"]
    assert code == lm_serve_check.ELSEWHERE
    assert "https://other.example.ts.net:20443" in line and "open it there, or serve it here?" in line


def test_served_here_only_is_not_a_conflict():
    line, code = lm_serve_check.report(found({"here.example.ts.net"}))
    assert code == lm_serve_check.FREE and "served here only" in line


def test_both_macs_serving_is_named():
    line, code = lm_serve_check.report(found({"here.example.ts.net", "other.example.ts.net"}))
    assert code == lm_serve_check.ELSEWHERE and "two Macs are serving it" in line


def test_tailscale_stopped_is_an_error_with_the_fix():
    line, code = lm_serve_check.report(lm_serve_check.check(20443, status={}, probe=lambda *a: True))
    assert code == lm_serve_check.NO_TAILSCALE and "Open the Tailscale app" in line
