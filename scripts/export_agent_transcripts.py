#!/usr/bin/env python3
"""Export Cursor Agent-mode JSONL transcripts to SpecStory-style markdown.

SpecStory reads Composer/IDE chat storage only. Agent sessions live under
~/.cursor/projects/<workspace-slug>/agent-transcripts/<session-id>/*.jsonl.
This script copies them into .specstory/history/ for version control.

Usage:
  PYTHONPATH=. python scripts/export_agent_transcripts.py
  PYTHONPATH=. python scripts/export_agent_transcripts.py --session 4a3f635d
  PYTHONPATH=. python scripts/export_agent_transcripts.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePath
from typing import Any, Iterator

USER_QUERY_RE = re.compile(r"<user_query>\s*(.*?)\s*</user_query>", re.DOTALL)
TIMESTAMP_RE = re.compile(r"<timestamp>(.*?)</timestamp>", re.DOTALL)
SESSION_COMMENT_RE = re.compile(
    r"<!-- Cursor Agent Session ([0-9a-f-]{36})",
    re.IGNORECASE,
)
NOISE_PREFIXES = (
    "<manually_attached_skills>",
    "<agent_skills>",
    "<mcp_file_system>",
    "<mcp_meta_tools>",
    "<git_status>",
    "<agent_transcripts>",
    "<rules>",
    "<user_info>",
    "<agent_skills>",
)


@dataclass
class TranscriptMessage:
    role: str
    text_parts: list[str] = field(default_factory=list)
    tool_uses: list[dict[str, Any]] = field(default_factory=list)
    timestamp: str | None = None


def project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def cursor_projects_dir() -> Path:
    return Path.home() / ".cursor" / "projects"


def workspace_slug(repo_root: PurePath) -> str:
    """Cursor's folder name for a workspace.

    Takes a pure path so the Windows form can be exercised from any platform —
    a `Path` built from a Windows literal on POSIX is one long filename, not a
    path, so the drive branch below would never be reached in a test. Concrete
    paths are still resolved, because Cursor keys off the real location.
    """
    path = repo_root.resolve() if isinstance(repo_root, Path) else repo_root
    posix = path.as_posix()
    if path.drive:
        tail = posix.split(":", 1)[-1].lstrip("/")
        drive = path.drive.rstrip(":").lower()
        return f"{drive}-{tail.replace('/', '-')}"
    return posix.lstrip("/").replace("/", "-")


def agent_transcripts_dir(repo_root: Path) -> Path:
    return cursor_projects_dir() / workspace_slug(repo_root) / "agent-transcripts"


def discover_main_transcripts(transcripts_root: Path) -> list[Path]:
    if not transcripts_root.is_dir():
        return []
    paths: list[Path] = []
    for child in sorted(transcripts_root.iterdir()):
        if not child.is_dir():
            continue
        candidate = child / f"{child.name}.jsonl"
        if candidate.is_file():
            paths.append(candidate)
    return paths


def _strip_noise(text: str) -> str:
    cleaned = text.strip()
    for prefix in NOISE_PREFIXES:
        if cleaned.startswith(prefix):
            return ""
    return cleaned


def _extract_user_text(raw: str) -> tuple[str | None, str | None]:
    ts_match = TIMESTAMP_RE.search(raw)
    timestamp = ts_match.group(1).strip() if ts_match else None
    query_match = USER_QUERY_RE.search(raw)
    if query_match:
        return query_match.group(1).strip(), timestamp
    body = TIMESTAMP_RE.sub("", raw).strip()
    body = _strip_noise(body)
    return (body or None), timestamp


def _format_tool_input(tool_input: Any) -> str:
    if isinstance(tool_input, dict):
        return json.dumps(tool_input, indent=2, ensure_ascii=False)
    return str(tool_input)


def _format_tool_use(tool: dict[str, Any]) -> str:
    name = tool.get("name") or "unknown"
    tool_input = tool.get("input", {})
    description = ""
    if isinstance(tool_input, dict):
        description = str(tool_input.get("description") or tool_input.get("command") or "").strip()
    summary = description or f"Tool: {name}"
    body = _format_tool_input(tool_input)
    return (
        f'<tool-use data-tool-type="unknown" data-tool-name="{name}">\n'
        f"<details><summary>Tool use: **{name}**"
        + (f" • {summary}" if description and description != summary else "")
        + "</summary>\n\n"
        f"```json\n{body}\n```\n"
        f"</details>\n</tool-use>"
    )


def parse_transcript_lines(lines: Iterable[str]) -> tuple[list[TranscriptMessage], str | None]:
    messages: list[TranscriptMessage] = []
    session_timestamp: str | None = None

    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue

        if payload.get("type") == "turn_ended":
            continue
        role = payload.get("role")
        if role not in {"user", "assistant"}:
            continue

        content = (payload.get("message") or {}).get("content") or []
        text_parts: list[str] = []
        tool_uses: list[dict[str, Any]] = []
        timestamp: str | None = None

        for block in content:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "text":
                raw = str(block.get("text") or "")
                if role == "user":
                    user_text, ts = _extract_user_text(raw)
                    if ts and not session_timestamp:
                        session_timestamp = ts
                    if user_text:
                        text_parts.append(user_text)
                        timestamp = ts or timestamp
                else:
                    cleaned = _strip_noise(raw)
                    if cleaned:
                        text_parts.append(cleaned)
            elif block_type == "tool_use":
                tool_uses.append(block)

        if not text_parts and not tool_uses:
            continue

        messages.append(
            TranscriptMessage(
                role=role,
                text_parts=text_parts,
                tool_uses=tool_uses,
                timestamp=timestamp,
            )
        )

    return messages, session_timestamp


def _parse_specstory_timestamp(value: str) -> datetime | None:
    value = value.strip()
    utc_match = re.match(
        r"^(?P<body>.+?)\s*\(UTC(?P<offset>[+-]?\d+)\)\s*$",
        value,
    )
    if utc_match:
        offset_hours = int(utc_match.group("offset"))
        body = utc_match.group("body").strip()
        tz = timezone(timedelta(hours=offset_hours))
    else:
        body = value
        tz = timezone.utc
    for fmt in (
        "%A, %b %d, %Y, %I:%M %p",
        "%A, %B %d, %Y, %I:%M %p",
    ):
        try:
            parsed = datetime.strptime(body, fmt)
            return parsed.replace(tzinfo=tz).astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def session_start_utc(messages: list[TranscriptMessage], fallback: Path) -> datetime:
    for message in messages:
        if message.timestamp:
            parsed = _parse_specstory_timestamp(message.timestamp)
            if parsed:
                return parsed.astimezone(timezone.utc)
    return datetime.fromtimestamp(fallback.stat().st_mtime, tz=timezone.utc)


def output_basename(started_at: datetime, session_id: str, title: str | None = None) -> str:
    stamp = started_at.astimezone(timezone.utc).strftime("%Y-%m-%d_%H-%M-%SZ")
    slug = _slugify(title) if title else f"agent-{session_id[:8]}"
    return f"{stamp}-{slug}.md"


def _slugify(value: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    if not slug:
        slug = "agent-session"
    return slug[:max_len].rstrip("-")


def _infer_title(messages: list[TranscriptMessage]) -> str | None:
    for message in messages:
        if message.role != "user" or not message.text_parts:
            continue
        first = message.text_parts[0].strip()
        if first:
            return first.splitlines()[0][:80]
    return None


def find_existing_output(history_dir: Path, session_id: str) -> Path | None:
    if not history_dir.is_dir():
        return None
    needle = f"<!-- Cursor Agent Session {session_id}"
    for path in sorted(history_dir.glob("*.md")):
        try:
            head = path.read_text(encoding="utf-8", errors="replace")[:500]
        except OSError:
            continue
        if needle in head:
            return path
    return None


def render_markdown(
    session_id: str,
    messages: list[TranscriptMessage],
    started_at: datetime,
) -> str:
    title = _infer_title(messages)
    heading_time = started_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    lines: list[str] = [
        "<!-- Generated by export_agent_transcripts.py -->",
        "<!-- SpecStory-style export (Cursor Agent mode) -->",
        "",
        f"# {heading_time}",
        "",
        f"<!-- Cursor Agent Session {session_id} ({heading_time}) -->",
        "",
    ]
    if title:
        lines.extend([f"_{title}_", ""])

    current_role: str | None = None
    for message in messages:
        if message.role != current_role:
            if current_role is not None:
                lines.append("")
            label = "User" if message.role == "user" else "Agent"
            lines.append(f"_**{label}**_")
            lines.append("")
            current_role = message.role

        for text in message.text_parts:
            lines.append(text)
            lines.append("")
        for tool in message.tool_uses:
            lines.append(_format_tool_use(tool))
            lines.append("")

    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def export_transcript(
    jsonl_path: Path,
    history_dir: Path,
    *,
    dry_run: bool = False,
) -> Path | None:
    session_id = jsonl_path.parent.name
    raw_lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
    messages, _ = parse_transcript_lines(raw_lines)
    if not messages:
        return None

    started_at = session_start_utc(messages, jsonl_path)
    existing = find_existing_output(history_dir, session_id)
    if existing:
        out_path = existing
    else:
        out_path = history_dir / output_basename(
            started_at,
            session_id,
            title=_infer_title(messages),
        )

    markdown = render_markdown(session_id, messages, started_at)
    if dry_run:
        print(f"[dry-run] {jsonl_path.name} -> {out_path} ({len(messages)} messages)")
        return out_path

    history_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_text(markdown, encoding="utf-8", newline="\n")
    print(f"Wrote {out_path} ({len(messages)} messages)")
    return out_path


def _match_session(session_id: str, candidate: str) -> bool:
    return candidate == session_id or candidate.startswith(session_id)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        type=Path,
        default=project_root(),
        help="Repository root (default: parent of scripts/)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Markdown output directory (default: <repo>/.specstory/history)",
    )
    parser.add_argument(
        "--session",
        action="append",
        default=[],
        help="Export only session id(s); prefix match allowed",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned exports without writing files",
    )
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    history_dir = (args.output_dir or repo / ".specstory" / "history").resolve()
    transcripts_root = agent_transcripts_dir(repo)

    if not transcripts_root.is_dir():
        print(f"No agent transcripts directory: {transcripts_root}", file=sys.stderr)
        return 1

    paths = discover_main_transcripts(transcripts_root)
    if args.session:
        paths = [
            path
            for path in paths
            if any(_match_session(prefix, path.parent.name) for prefix in args.session)
        ]

    if not paths:
        print("No matching agent transcript sessions found.", file=sys.stderr)
        return 1

    exported = 0
    for jsonl_path in paths:
        result = export_transcript(jsonl_path, history_dir, dry_run=args.dry_run)
        if result is not None:
            exported += 1

    if exported == 0:
        print("No transcript content to export.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
