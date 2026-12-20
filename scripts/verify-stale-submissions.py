#!/usr/bin/env python3
"""Exercise the shell step of stale-submissions.yml with a mocked gh CLI.

Run from the SeiIndex repository root:

    uv run python scripts/verify-stale-submissions.py

The workflow YAML is parsed for its `run: |` block, which is executed under
bash with a small `gh` shell function serving fixed open issues, labels and
pull requests while recording issue closes, PR closes and branch deletions.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "stale-submissions.yml"


class VerificationError(Exception):
    pass


def run_blocks(text: str) -> list[str]:
    lines = text.splitlines()
    blocks: list[str] = []
    index = 0
    while index < len(lines):
        match = re.match(r"^(\s*)run:\s*\|\s*$", lines[index])
        if not match:
            index += 1
            continue
        indent = len(match.group(1))
        index += 1
        block: list[str] = []
        while index < len(lines):
            line = lines[index]
            if line.strip() and len(line) - len(line.lstrip()) <= indent:
                break
            block.append(line[indent:] if line.strip() else "")
            index += 1
        while block and not block[-1]:
            block.pop()
        first = next((line for line in block if line.strip()), "")
        common = len(first) - len(first.lstrip())
        if common:
            block = [line[common:] if line.strip() else "" for line in block]
        blocks.append("\n".join(block) + "\n")
    return blocks


MOCK_GH = r"""
gh() {
  printf '%s\n' "$*" >> "$MOCK_CALL_LOG"
  if [ "$1" = "issue" ] && [ "$2" = "list" ]; then
    label=""
    prev=""
    for arg in "$@"; do
      if [ "$prev" = "--label" ]; then label="$arg"; fi
      prev="$arg"
    done
    awk -F '\t' -v label="$label" '
      {
        count = split($3, parts, ",")
        for (i = 1; i <= count; i++)
          if (parts[i] == label) { print $1 " " $2; break }
      }
    ' "$MOCK_ISSUES"
    return 0
  fi
  if [ "$1" = "issue" ] && [ "$2" = "view" ]; then
    number="$3"
    awk -F '\t' -v number="$number" '
      $1 == number {
        count = split($3, parts, ",")
        for (i = 1; i <= count; i++) print parts[i]
      }
    ' "$MOCK_ISSUES"
    return 0
  fi
  if [ "$1" = "issue" ] && [ "$2" = "close" ]; then
    number="$3"
    reason=""
    prev=""
    for arg in "$@"; do
      if [ "$prev" = "--reason" ]; then reason="$arg"; fi
      prev="$arg"
    done
    printf 'issue-close %s %s\n' "$number" "$reason" >> "$MOCK_LOG"
    return 0
  fi
  if [ "$1" = "pr" ] && [ "$2" = "list" ]; then
    branch=""
    prev=""
    for arg in "$@"; do
      if [ "$prev" = "--head" ]; then branch="$arg"; fi
      prev="$arg"
    done
    awk -F '\t' -v branch="$branch" '$1 == branch { print $2 }' "$MOCK_PRS"
    return 0
  fi
  if [ "$1" = "pr" ] && [ "$2" = "close" ]; then
    number="$3"
    printf 'pr-close %s\n' "$number" >> "$MOCK_LOG"
    if [ -n "${MOCK_FAIL_PR:-}" ] && [ "$number" = "$MOCK_FAIL_PR" ]; then
      return 1
    fi
    return 0
  fi
  if [ "$1" = "api" ]; then
    url=""
    method=""
    prev=""
    for arg in "$@"; do
      case "$arg" in repos/*) url="$arg" ;; esac
      if [ "$prev" = "--method" ]; then method="$arg"; fi
      prev="$arg"
    done
    if [ "$method" = "DELETE" ]; then
      printf 'delete-branch %s\n' "${url#*refs/heads/}" >> "$MOCK_LOG"
      return 0
    fi
  fi
  return 1
}
"""


def run_bash(script: str, env: dict[str, str]) -> None:
    bash = shutil.which("bash")
    if bash is None:
        raise VerificationError("bash is required")
    proc = subprocess.run(
        [bash, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise VerificationError(
            f"workflow step failed ({proc.returncode}): {proc.stdout}{proc.stderr}"
        )


def write_lines(path: Path, lines: list[str]) -> None:
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8", newline="\n")


def main() -> int:
    if not WORKFLOW.is_file():
        raise VerificationError(f"workflow not found: {WORKFLOW}")
    blocks = run_blocks(WORKFLOW.read_text(encoding="utf-8"))
    if len(blocks) != 1:
        raise VerificationError(f"expected one run step, found {len(blocks)}")
    step = blocks[0]

    now = datetime.now(timezone.utc)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    old = (now - timedelta(days=35)).strftime(stamp)
    recent = (now - timedelta(days=5)).strftime(stamp)
    issues = [
        ("1", old, "validation-pending"),
        ("2", old, "validation-failed,validation-passed"),
        ("3", recent, "validation-pending"),
        ("4", old, "validation-pending,validation-failed"),
        ("5", old, "validation-failed"),
    ]
    open_prs = [
        ("submission/issue-1", "101"),
        ("submission/issue-1", "102"),
        ("submission/issue-2", "201"),
        ("submission/issue-5", "301"),
    ]

    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".verify-stale-") as tmp:
        work = Path(tmp)
        issues_file = work / "issues.tsv"
        prs_file = work / "prs.tsv"
        action_log = work / "actions.txt"
        call_log = work / "calls.txt"
        tmp_dir = work / "tmp"
        tmp_dir.mkdir()
        write_lines(issues_file, ["\t".join(entry) for entry in issues])
        write_lines(prs_file, ["\t".join(entry) for entry in open_prs])
        write_lines(action_log, [])
        write_lines(call_log, [])

        env = os.environ.copy()
        env.update(
            {
                "GH_TOKEN": "verify",
                "REPO": "owner/repo",
                "MOCK_ISSUES": issues_file.as_posix(),
                "MOCK_PRS": prs_file.as_posix(),
                "MOCK_LOG": action_log.as_posix(),
                "MOCK_CALL_LOG": call_log.as_posix(),
                "MOCK_FAIL_PR": "102",
                "TMPDIR": tmp_dir.as_posix(),
            }
        )
        run_bash(MOCK_GH + step, env)

        actions = [line for line in action_log.read_text(encoding="utf-8").splitlines() if line]
        issue_closes = sorted(line for line in actions if line.startswith("issue-close "))
        pr_closes = sorted(line for line in actions if line.startswith("pr-close "))
        deletes = sorted(line for line in actions if line.startswith("delete-branch "))

        expected_issue_closes = [
            "issue-close 1 not planned",
            "issue-close 4 not planned",
            "issue-close 5 not planned",
        ]
        expected_pr_closes = ["pr-close 101", "pr-close 102", "pr-close 301"]
        expected_deletes = [
            "delete-branch submission/issue-1",
            "delete-branch submission/issue-4",
            "delete-branch submission/issue-5",
        ]
        if issue_closes != expected_issue_closes:
            raise VerificationError(
                f"issue closes were {issue_closes}, expected {expected_issue_closes}"
            )
        if pr_closes != expected_pr_closes:
            raise VerificationError(f"PR closes were {pr_closes}, expected {expected_pr_closes}")
        if deletes != expected_deletes:
            raise VerificationError(f"branch deletes were {deletes}, expected {expected_deletes}")

    print("ok stale submissions close old issues, open PRs, and branches")
    print("stale-submissions workflow checks passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except VerificationError as ex:
        print(f"FAIL: {ex}", file=sys.stderr)
        raise SystemExit(1)
