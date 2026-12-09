"""Preserve planning decisions for items present on only one Mac."""

from pathlib import Path

import pytest


@pytest.mark.parametrize("present_side", ["here", "there"])
@pytest.mark.parametrize(
    "key,checkouts,folders,previous,action",
    [
        ("repos/app/.env#EXAMPLE_KEY", ["app"], [], None, "copy"),
        ("repos/app/.env#EXAMPLE_KEY", [], [], None, "skip"),
        (".config/demo/keys#EXAMPLE_KEY", [], [], None, "copy"),
        ("note:-app/example.md", [], ["-app"], None, "copy"),
        ("note:-app/example.md", [], [], "same", "copy"),
        ("note:-app/example.md", [], ["-app"], "same", "remove"),
        ("note:-app/example.md", [], ["-app"], "old", "settle"),
    ],
)
def test_missing_item_plan(monkeypatch, present_side, key, checkouts, folders, previous, action):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import lm_sync_other_mac as sync

    salt = "shared-test-salt"
    present = {"value": "same", "index": ""}
    baseline = {} if previous is None else {key: sync.fingerprint(salt, key, {"value": previous, "index": ""})}
    inventories = {
        side: {
            "items": {},
            "kept": {},
            "state": {"salt": salt, "items": dict(baseline)},
            "checkouts": [],
            "note_folders": [],
        }
        for side in ("here", "there")
    }
    empty_side = "there" if present_side == "here" else "here"
    inventories[present_side].update(items={key: present}, checkouts=["app"], note_folders=["-app"])
    inventories[empty_side].update(checkouts=checkouts, note_folders=folders)

    result = sync.plan(inventories["here"], inventories["there"], {})

    expected = {"here": [], "there": [], "settle": {}, "state": {"salt": salt, "items": {}}, "known": {key}}
    if action == "copy":
        expected[empty_side] = [{"key": key, "new": present, "expected": None}]
        expected["state"]["items"][key] = sync.fingerprint(salt, key, present)
    elif action == "remove":
        expected[present_side] = [{"key": key, "new": None, "expected": present}]
    elif action == "settle":
        expected["settle"][key] = "changed on one Mac, removed on the other"
        expected["state"]["items"] = baseline
    assert result == expected
