"""Source: guidelines/coding.md#surfaces: skill files are 80 columns wide."""

import pytest

from metalm_skill_width import main, rewrap

LONG = "This sentence is deliberately long so that it runs well past the eighty " "column limit that skill files keep."


def widths_ok(text: str) -> bool:
    body = text.split("\n")
    return all(len(line) <= 80 for line in body)


def words(text: str) -> list[str]:
    return text.replace("- ", " ").split()


def test_prose_is_broken_without_changing_words():
    out = rewrap(LONG)
    assert widths_ok(out) and out.count("\n") == 1
    assert words(out) == words(LONG)


def test_short_neighbours_untouched():
    text = f"key: one\n{LONG}\nkey: two"
    out = rewrap(text).split("\n")
    assert out[0] == "key: one" and out[-1] == "key: two"


def test_list_item_continues_at_text_indent():
    out = rewrap(f"  12. {LONG}").split("\n")
    assert out[0].startswith("  12. ") and out[1].startswith("      ")
    assert widths_ok("\n".join(out))


def test_quote_keeps_its_marker():
    out = rewrap(f"> {LONG}").split("\n")
    assert all(line.startswith("> ") for line in out)


def test_code_span_is_never_split():
    span = "`authorlm filter run --native --skip-reason`"
    text = "word " * 12 + span + " tail of the line that goes on"
    out = rewrap(text)
    assert span in out and widths_ok(out)


def test_no_list_marker_starts_a_continuation():
    text = "x" * 60 + " rule one and rule two met so the next is - a dash"
    for line in rewrap(text).split("\n")[1:]:
        assert not line.startswith(("- ", "-\n")) and line.split()[0] != "-"


def test_frontmatter_heading_html_and_markers_are_kept():
    text = f"---\ndescription: {LONG}\n---\n# {LONG}\n<p>{LONG}</p>\n" f"<!-- tools-index:start -->\n| a | {LONG} |\n<!-- tools-index:end -->"
    assert rewrap(text) == text


@pytest.mark.parametrize("delimiter", ["---", "  ---  "])
def test_frontmatter_ends_at_first_closing_delimiter(delimiter):
    block = f"{delimiter}\ndescription: {LONG}\n{delimiter}"
    text = block + "\n" + LONG + "\n---"
    assert rewrap(text) == block + "\n" + rewrap(LONG) + "\n---"


def test_unterminated_frontmatter_is_formatted_as_prose():
    assert rewrap("---\n" + LONG) == "---\n" + rewrap(LONG)


@pytest.mark.parametrize(
    "block,suffix",
    [
        (f"<!-- tools.index:start -->\n<!-- toolsXindex:end -->\n{LONG}\n<!-- tools.index:end -->", "\n" + LONG),
        (f"<!-- tools-index:start -->\n{LONG}\n<!-- other:end -->\n{LONG}", ""),
        ("<!-- tools-index:start --><!-- tools-index:end -->", "\n" + LONG),
    ],
)
def test_generated_block_boundaries(block, suffix):
    assert rewrap(block + suffix) == block + rewrap(suffix)


def test_fence_comment_moves_above_command():
    text = "```bash\n" + "python3 $H index --write" + " " * 8 + "# " + "regenerate " * 6 + "\n```"
    out = rewrap(text).split("\n")
    assert out[1].startswith("# regenerate") and out[2] == "python3 $H index --write"


def test_fence_without_comment_is_kept():
    text = "```\n" + "a" * 120 + "\n```"
    assert rewrap(text) == text


@pytest.mark.parametrize("marker", ["`", "~"])
@pytest.mark.parametrize("inner_length,suffix", [(3, ""), (4, "example")])
@pytest.mark.parametrize("closing_length", [4, 5])
def test_fence_closes_only_on_a_matching_delimiter(marker, inner_length, suffix, closing_length):
    inner = marker * inner_length + suffix
    block = f"{marker * 4}markdown\n{inner}\n{LONG}\n{marker * 3}\n{marker * closing_length}"
    text = block + "\n\n" + LONG
    out = rewrap(text)
    assert out == block + "\n\n" + rewrap(LONG)
    assert rewrap(out) == out


def test_wide_table_becomes_list():
    text = f"| pass | who | does what |\n|---|---|---|\n| **scan** | the script | {LONG} |"
    out = rewrap(text)
    assert out.startswith("- **scan** — who: the script; does what: This sentence")
    assert widths_ok(out)


def test_two_column_table_drops_the_label():
    text = f"| Ask | Verb |\n|---|---|\n| {LONG} | `x help` |"
    assert rewrap(text).split("\n")[-1].endswith("— `x help`")


def test_narrow_table_is_kept():
    text = "| a | b |\n|---|---|\n| 1 | 2 |"
    assert rewrap(text) == text


def test_table_conversion_resumes_at_following_prose():
    table = f"| Ask | Verb |\n|---|---|\n| {LONG} | `x help` |"
    converted = rewrap(table)
    assert converted.startswith("- This sentence")
    assert rewrap(table + "\n" + LONG) == converted + "\n" + rewrap(LONG)


def test_pipe_rows_without_separator_are_kept():
    rows = f"| {LONG} |\n| another row |"
    assert rewrap(rows) == rows
    assert rewrap(rows + "\n" + LONG) == rows + "\n" + rewrap(LONG)


def test_indented_code_block_is_kept():
    text = "para\n\n    " + "x " * 60
    assert rewrap(text) == text


def test_hard_break_survives():
    out = rewrap(LONG + "  ")
    assert out.endswith("  ")


def test_idempotent():
    text = f"- {LONG}\n  - {LONG}\n> {LONG}\n| a | b |\n|---|---|\n| c | {LONG} |"
    once = rewrap(text)
    assert rewrap(once) == once


def test_cli_rewrites_and_exits_one(tmp_path, capsys):
    path = tmp_path / "SKILL.md"
    path.write_text(LONG)
    assert main(["--check", str(path)]) == 1 and path.read_text() == LONG
    assert main([str(path)]) == 1 and widths_ok(path.read_text())
    assert main([str(path)]) == 0
    assert "rewrapped" in capsys.readouterr().out
