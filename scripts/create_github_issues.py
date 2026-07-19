#!/usr/bin/env python3
"""Create GitHub issues from .github/issues-backlog.yml (idempotent by title)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    raise SystemExit(1)


def _run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=check)


def _gh_available() -> bool:
    try:
        result = _run(["gh", "auth", "status"], check=False)
        return result.returncode == 0
    except FileNotFoundError:
        return False


def _normalize_title(title: str) -> str:
    text = unicodedata.normalize("NFKC", title.strip())
    for arrow in ("\u2192", "\u2794", "\u27a1", "\u27a1\ufe0f", "->"):
        text = text.replace(arrow, "->")
    return text


def _existing_titles(repo: str) -> set[str]:
    result = _run(
        ["gh", "issue", "list", "--repo", repo, "--state", "all", "--limit", "500", "--json", "title"],
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "gh issue list failed")
    items = json.loads(result.stdout or "[]")
    return {_normalize_title(str(item.get("title", ""))) for item in items}


def _existing_label_names(repo: str) -> set[str]:
    result = _run(
        ["gh", "label", "list", "--repo", repo, "--limit", "200", "--json", "name"],
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "gh label list failed")
    items = json.loads(result.stdout or "[]")
    return {str(item.get("name", "")).strip() for item in items}


def _ensure_labels(repo: str, labels_file: Path) -> None:
    """Create labels from .github/labels.yml when gh label sync is unavailable."""
    if not labels_file.is_file():
        return
    raw = yaml.safe_load(labels_file.read_text(encoding="utf-8"))
    definitions = raw if isinstance(raw, list) else []
    if not definitions:
        return

    existing = _existing_label_names(repo)
    for item in definitions:
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        color = str(item.get("color", "")).strip().lstrip("#")
        description = str(item.get("description", "")).strip()
        cmd = ["gh", "label", "create", name, "--repo", repo, "--force"]
        if color:
            cmd.extend(["--color", color])
        if description:
            cmd.extend(["--description", description])
        result = _run(cmd, check=False)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or f"failed to create label: {name}")
        action = "updated" if name in existing else "created"
        print(f"label {action}: {name}")


def _create_issue(repo: str, *, title: str, body: str, labels: list[str]) -> str:
    cmd = ["gh", "issue", "create", "--repo", repo, "--title", title, "--body", body]
    for label in labels:
        cmd.extend(["--label", label])
    result = _run(cmd, check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"failed to create: {title}")
    return (result.stdout or "").strip()


def _issues_by_title(repo: str) -> dict[str, list[int]]:
    result = _run(
        ["gh", "issue", "list", "--repo", repo, "--state", "all", "--limit", "500", "--json", "number,title"],
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "gh issue list failed")
    items = json.loads(result.stdout or "[]")
    grouped: dict[str, list[int]] = {}
    for item in items:
        title = _normalize_title(str(item.get("title", "")))
        number = int(item.get("number", 0))
        if title and number:
            grouped.setdefault(title, []).append(number)
    return grouped


def _update_issue_body(repo: str, issue_number: int, body: str) -> None:
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False, encoding="utf-8") as handle:
        handle.write(body)
        body_path = handle.name
    try:
        result = _run(
            ["gh", "issue", "edit", str(issue_number), "--repo", repo, "--body-file", body_path],
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or f"failed to update issue #{issue_number}")
    finally:
        Path(body_path).unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path(__file__).resolve().parents[1] / ".github" / "issues-backlog.yml",
    )
    parser.add_argument("--repo", default="", help="owner/repo (default: gh default remote)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--sync-labels", action="store_true", help="create/update labels from .github/labels.yml first")
    parser.add_argument(
        "--repair-bodies",
        action="store_true",
        help="update existing issue bodies from the manifest (fixes broken doc links)",
    )
    args = parser.parse_args(argv)

    if not _gh_available():
        print(
            "GitHub CLI is not authenticated. Run:\n"
            "  gh auth login -h github.com\n"
            "Then re-run this script.",
            file=sys.stderr,
        )
        return 1

    manifest = yaml.safe_load(args.manifest.read_text(encoding="utf-8")) or {}
    issues = manifest.get("issues") or []
    if not issues:
        print("No issues in manifest.")
        return 0

    repo = args.repo.strip()
    if not repo:
        remote = _run(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"])
        repo = remote.stdout.strip()

    labels_file = args.manifest.parent / "labels.yml"
    if args.sync_labels and not args.dry_run:
        _ensure_labels(repo, labels_file)

    if args.repair_bodies:
        by_title = _issues_by_title(repo)
        repaired = 0
        for item in issues:
            title = _normalize_title(str(item.get("title", "")))
            if not title:
                continue
            body = str(item.get("body", "")).strip()
            numbers = by_title.get(title, [])
            if not numbers:
                print(f"missing {title}")
                continue
            for number in numbers:
                if args.dry_run:
                    print(f"repair #{number} {title}")
                else:
                    _update_issue_body(repo, number, body)
                    print(f"repaired #{number} {title}")
                repaired += 1
        print(f"Done. repaired={repaired} repo={repo}")
        return 0

    titles = _existing_titles(repo)
    created = 0
    skipped = 0

    for item in issues:
        title = _normalize_title(str(item.get("title", "")))
        if not title:
            continue
        if title in titles:
            print(f"skip  {title}")
            skipped += 1
            continue
        body = str(item.get("body", "")).strip()
        labels = [str(label).strip() for label in (item.get("labels") or []) if str(label).strip()]
        if args.dry_run:
            print(f"create {title} [{', '.join(labels)}]")
            created += 1
            continue
        url = _create_issue(repo, title=title, body=body, labels=labels)
        print(f"created {title} -> {url}")
        created += 1
        titles.add(title)

    print(f"Done. created={created} skipped={skipped} repo={repo}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
