from pathlib import Path

import pytest


@pytest.mark.parametrize("has_index", [False, True])
def test_inventory_preserves_note_selection_and_file_items(tmp_path, monkeypatch, has_index):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import lm_sync_other_mac as sync

    home = tmp_path
    root = "repos"
    prefix = sync.encoded(home / root)
    shared = "---\n  scope: shared\n---\nA shared note.\n"
    index_line = "- [Shared note](shared.md): context"
    folder = home / sync.PROJECTS / (prefix + "-alm") / "memory"
    folder.mkdir(parents=True)
    if has_index:
        (folder / "MEMORY.md").write_text(index_line + "\n")
    (folder / "shared.md").write_text(shared)
    (folder / "unlisted.md").write_text(shared)
    (folder / "private.md").write_text("Only on this Mac.\n")
    (folder / "linked.md").symlink_to(folder / "shared.md")
    (folder / "binary.md").write_bytes(b"\xff")

    for suffix in ("other", "-alm--claude-worktrees-topic"):
        excluded = home / sync.PROJECTS / (prefix + suffix) / "memory"
        excluded.mkdir(parents=True)
        (excluded / "MEMORY.md").write_text(index_line + "\n")
        (excluded / "shared.md").write_text(shared)

    app = home / ".authorlm"
    app.mkdir()
    (app / ".env").write_text("API_KEY=synthetic\nPORT=8700\n")

    result = sync.inventory(home, root)

    assert result == {
        "checkouts": [],
        "items": {
            ".authorlm/.env#API_KEY": {"value": "synthetic"},
            "note:-alm/shared.md": {"value": shared, "index": index_line if has_index else ""},
            "note:-alm/unlisted.md": {"value": shared, "index": ""},
        },
        "kept": {
            ".authorlm/.env#PORT": "per Mac",
            "note:-alm/private.md": "this Mac only",
        },
        "note_folders": ["-alm"] if has_index else [],
        "state": {},
    }
