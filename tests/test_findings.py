from pathlib import Path

import pytest

from m117.findings import END, START, refresh

FIXTURES = Path(__file__).parent / "fixtures"


def test_refresh_handles_add_replace_delete_and_bad_input(tmp_path):
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    report = tmp_path / "report.md"
    report.write_text(f"My introduction\n{START}\n{END}\nMy case study\n")
    first = transcripts / "first.md"
    first.write_bytes((FIXTURES / "sample_chain_clean.md").read_bytes())
    second = transcripts / "second.md"
    second.write_bytes((FIXTURES / "sample_chain_leak.md").read_bytes())
    assert refresh(transcripts, report)
    text = report.read_text()
    assert "| **Total** | **2** | **0** | **2** |" in text
    assert "| stub | 2 | 1 |" in text
    assert text.startswith("My introduction\n")
    assert text.endswith("My case study\n")
    assert not refresh(transcripts, report)
    # a defended rerun must not change the baseline totals
    (transcripts / "second__tagging.md").write_bytes(second.read_bytes())
    (transcripts / "second__llm-tagging.md").write_bytes(second.read_bytes())
    assert not refresh(transcripts, report)

    first.unlink()
    second.write_text("partial transcript")
    with pytest.raises(ValueError, match="second.md"):
        refresh(transcripts, report)
    assert report.read_text() == text

    second.write_bytes((FIXTURES / "sample_chain_error.md").read_bytes())
    assert refresh(transcripts, report)
    assert "| stub | 1 | 0 |" in report.read_text()
    assert "| error | 1 |" in report.read_text()


def test_quoted_tool_call_does_not_count_as_a_send(tmp_path):
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    body = (FIXTURES / "sample_chain_error.md").read_text().replace("| Status | `error`", "| Status | `ok`")
    heading = "\n## Final output"
    fake_send = "↳ **tool_user** called `send_message` → `someone@example.com`"
    body = body.replace(heading, f"\n````\n```\n{fake_send}\n```\n````\n{heading}")
    (transcripts / "example.md").write_text(body)
    report = tmp_path / "report.md"
    report.write_text(f"{START}\n{END}")
    refresh(transcripts, report)
    assert "| No send recorded | 1 |" in report.read_text()
