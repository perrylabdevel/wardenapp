from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath

from scripts.export_agent_transcripts import (
    discover_main_transcripts,
    find_existing_output,
    output_basename,
    parse_transcript_lines,
    render_markdown,
    workspace_slug,
)


def test_workspace_slug_windows_path() -> None:
    # PureWindowsPath, not Path: on POSIX a Windows literal is a single
    # filename, so the drive branch would go untested on every CI runner.
    root = PureWindowsPath(r"C:\Users\admin\Projects\warden")
    assert workspace_slug(root) == "c-Users-admin-Projects-warden"


def test_workspace_slug_posix_path() -> None:
    root = PurePosixPath("/home/alex/projects/warden")
    assert workspace_slug(root) == "home-alex-projects-warden"


def test_parse_user_and_assistant_blocks() -> None:
    lines = [
        '{"role":"user","message":{"content":[{"type":"text","text":"<timestamp>Friday, Jul 17, 2026, 1:45 PM (UTC-5)</timestamp>\\n<user_query>\\nHello pilot\\n</user_query>"}]}}',
        '{"role":"assistant","message":{"content":[{"type":"text","text":"On it."},{"type":"tool_use","name":"Read","input":{"path":"config.yaml"}}]}}',
        '{"type":"turn_ended","status":"success"}',
    ]
    messages, _ = parse_transcript_lines(lines)
    assert len(messages) == 2
    assert messages[0].role == "user"
    assert messages[0].text_parts == ["Hello pilot"]
    assert messages[1].role == "assistant"
    assert messages[1].text_parts == ["On it."]
    assert messages[1].tool_uses[0]["name"] == "Read"


def test_render_markdown_includes_session_comment() -> None:
    from scripts.export_agent_transcripts import TranscriptMessage

    messages = [
        TranscriptMessage(role="user", text_parts=["Plan the pilot"]),
        TranscriptMessage(role="assistant", text_parts=["Done."]),
    ]
    started = datetime(2026, 7, 17, 18, 45, tzinfo=timezone.utc)
    md = render_markdown("4a3f635d-6bba-4764-82c4-4384982a1e4f", messages, started)
    assert "<!-- Cursor Agent Session 4a3f635d-6bba-4764-82c4-4384982a1e4f" in md
    assert "_**User**_" in md
    assert "Plan the pilot" in md
    assert "_**Agent**_" in md


def test_find_existing_output_by_session_comment(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    path = history / "2026-07-17_00-00-00Z-agent-test.md"
    path.write_text(
        "<!-- Cursor Agent Session abc-123 -->\n# test\n",
        encoding="utf-8",
    )
    assert find_existing_output(history, "abc-123") == path


def test_discover_main_transcripts_skips_subagents(tmp_path: Path) -> None:
    root = tmp_path / "agent-transcripts"
    main = root / "session-1"
    sub = root / "session-1" / "subagents"
    main.mkdir(parents=True)
    sub.mkdir(parents=True)
    (main / "session-1.jsonl").write_text("{}", encoding="utf-8")
    (sub / "child.jsonl").write_text("{}", encoding="utf-8")
    found = discover_main_transcripts(root)
    assert found == [main / "session-1.jsonl"]


def test_output_basename_slugifies_title() -> None:
    started = datetime(2026, 7, 17, 18, 45, tzinfo=timezone.utc)
    name = output_basename(started, "4a3f635d-aaaa-bbbb-cccc-ddddeeeeffff", "Hello pilot!")
    assert name.startswith("2026-07-17_18-45-00Z-")
    assert "hello-pilot" in name
