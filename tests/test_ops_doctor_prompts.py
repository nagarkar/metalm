"""Packaged prompt diagnostics retain validation outcomes and repair guidance."""

import json

import pytest

from metalm_ops import doctor
from metalm_ops.improve import agents, lenses
from metalm_ops.improve import run as improve_run


@pytest.mark.parametrize(
    "problem, detail",
    [
        ("", "all packaged front matter parses"),
        ("flags", "example.md: invalid lens flags"),
        ("schema", "example.md: missing output schema"),
    ],
)
def test_packaged_prompt_validation(tmp_path, monkeypatch, problem, detail):
    for folder in ("lenses", "prompts", "schemas"):
        (tmp_path / folder).mkdir()
    flags = {"may_change_behaviour": "true", "needs_measurement": "false"}
    if problem == "flags":
        flags["needs_measurement"] = "invalid"
    (tmp_path / "lenses" / "example.md").write_text(json.dumps(flags))
    (tmp_path / "prompts" / "example.md").write_text(json.dumps({"output_schema": "result.json"}))
    if problem != "schema":
        (tmp_path / "schemas" / "result.json").write_text("{}")
    loaded, prompts = [], []
    monkeypatch.setattr(agents, "ROOT", tmp_path)
    monkeypatch.setattr(lenses, "load", loaded.append)
    monkeypatch.setattr(lenses, "metadata", json.loads)
    monkeypatch.setattr(improve_run, "newest_prompt", prompts.append)

    result = doctor._improve_prompts_check()

    fix = "reinstall metalm from its main checkout" if problem else ""
    assert result == doctor.Finding("improve lenses and prompts", not problem, detail, fix)
    assert loaded == [*lenses.NAMES, lenses.HUNT]
    assert prompts == ([] if problem == "flags" else ["propose", "hunt", "review_senior", "review_boundaries", "verify"])


@pytest.mark.parametrize("error_type", [ValueError, OSError, improve_run.ImproveError])
def test_packaged_prompt_load_errors_become_findings(monkeypatch, error_type):
    def fail(name):
        raise error_type("cannot load packaged lens")

    monkeypatch.setattr(lenses, "load", fail)
    assert doctor._improve_prompts_check() == doctor.Finding(
        "improve lenses and prompts", False, "cannot load packaged lens", "reinstall metalm from its main checkout"
    )
