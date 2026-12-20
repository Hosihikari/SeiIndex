#!/usr/bin/env python3
"""Exercise the shell steps of prune-branches.yml with a mocked gh CLI.

Run from the SeiIndex repository root:

    uv run python scripts/verify-prune-branches.py

The workflow YAML is parsed for its `run: |` blocks, which are then executed
under bash with a small `gh` shell function that serves fixed branch data and
records deletions.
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
WORKFLOW = ROOT / ".github" / "workflows" / "prune-branches.yml"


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
  if [ "$1" = "pr" ]; then
    branch=""
    prev=""
    for arg in "$@"; do
      if [ "$prev" = "--head" ]; then branch="$arg"; fi
      prev="$arg"
    done
    if grep -Fxq -- "$branch" "$MOCK_OPEN_FILE"; then printf '1\n'; else printf '0\n'; fi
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
      printf '%s\n' "${url#*refs/heads/}" >> "$MOCK_DELETE_LOG"
      return 0
    fi
    case "$url" in
      *"branches?per_page=100"*)
        cat "$MOCK_BRANCHES_FILE"
        return 0
        ;;
      *"git/ref/heads/"*)
        branch="${url#*heads/}"
        awk -F '\t' -v branch="$branch" '$1 == branch { print $2 }' "$MOCK_REFS_FILE"
        return 0
        ;;
      *"commits/"*)
        sha="${url##*/}"
        awk -F '\t' -v sha="$sha" '$2 == sha { print $3 }' "$MOCK_REFS_FILE"
        return 0
        ;;
    esac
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
    closed = [block for block in blocks if "pull_request" not in block and "HEAD_REPO" in block]
    sweep = [block for block in blocks if "--paginate" in block]
    if len(closed) != 1 or len(sweep) != 1 or len(blocks) != 2:
        raise VerificationError(f"expected closed and sweep steps, found {len(blocks)}")
    closed_block = closed[0]
    sweep_block = sweep[0]

    now = datetime.now(timezone.utc)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    old_date = (now - timedelta(days=3)).strftime(stamp)
    recent_date = (now - timedelta(hours=2)).strftime(stamp)

    refs = [
        ("submission/issue-1", "sha-old-open", old_date),
        ("submission/issue-2", "sha-old-closed", old_date),
        ("register/issue-3", "sha-recent-closed", recent_date),
        ("maintainers/issue-4", "sha-old-closed-2", old_date),
        ("refresh/5", "sha-old-refresh", old_date),
        ("refresh/6", "sha-recent-open", recent_date),
        ("feature/topic", "sha-feature", old_date),
    ]
    open_branches = ["submission/issue-1", "refresh/6"]

    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".verify-prune-") as tmp:
        work = Path(tmp)
        runner_temp = work / "runner"
        runner_temp.mkdir()
        branches_file = work / "branches.txt"
        open_file = work / "open.txt"
        refs_file = work / "refs.tsv"
        delete_log = work / "deleted.txt"
        call_log = work / "calls.txt"
        write_lines(branches_file, [entry[0] for entry in refs])
        write_lines(open_file, open_branches)
        write_lines(refs_file, ["\t".join(entry) for entry in refs])
        write_lines(delete_log, [])
        write_lines(call_log, [])

        env = os.environ.copy()
        env.update(
            {
                "GH_TOKEN": "verify",
                "REPO": "owner/repo",
                "RUNNER_TEMP": runner_temp.as_posix(),
                "MOCK_BRANCHES_FILE": branches_file.as_posix(),
                "MOCK_OPEN_FILE": open_file.as_posix(),
                "MOCK_REFS_FILE": refs_file.as_posix(),
                "MOCK_DELETE_LOG": delete_log.as_posix(),
                "MOCK_CALL_LOG": call_log.as_posix(),
            }
        )

        run_bash(MOCK_GH + sweep_block, env)
        deleted = [line for line in delete_log.read_text(encoding="utf-8").splitlines() if line]
        expected = ["submission/issue-2", "maintainers/issue-4", "refresh/5"]
        if sorted(deleted) != sorted(expected):
            raise VerificationError(f"sweep deleted {deleted}, expected {expected}")
        print("ok scheduled sweep keeps open, recent, and non-bot branches")

        cases = [
            ("submission/issue-1", "owner/repo", ["submission/issue-1"]),
            ("refresh/123456", "owner/repo", ["refresh/123456"]),
            ("submission/issue-1", "fork/repo", []),
            ("feature/topic", "owner/repo", []),
            ("internal/submission-lock", "owner/repo", []),
        ]
        for branch, head_repo, want in cases:
            write_lines(delete_log, [])
            case_env = env.copy()
            case_env.update({"BRANCH": branch, "HEAD_REPO": head_repo})
            run_bash(MOCK_GH + closed_block, case_env)
            got = [line for line in delete_log.read_text(encoding="utf-8").splitlines() if line]
            if got != want:
                raise VerificationError(
                    f"closed PR {head_repo}:{branch} deleted {got}, expected {want}"
                )
        print("ok closed PR step deletes only same-repo bot branches")

    print("prune-branches workflow checks passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except VerificationError as ex:
        print(f"FAIL: {ex}", file=sys.stderr)
        raise SystemExit(1)
