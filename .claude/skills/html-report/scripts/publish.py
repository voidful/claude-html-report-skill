#!/usr/bin/env python3
"""Publish a generated HTML report.

By default, update the public index, commit this report, and push.
For a local preview, use --draft. It requires no Git repository.

Usage:
    publish.py <html-file> --draft
    publish.py <html-file> "<title>" ["<description>"] [--manifest-only | --no-push]

<html-file> may be absolute, or relative to the repo root, or relative to CWD.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
CONFIG_PATH = SKILL_DIR / "config.json"


def main() -> int:
    args = _parse_args()
    cfg = _load_config()
    repo_path = _resolve_repo_path(cfg, require_git=not args.draft)
    html_path = _resolve_html_path(args.html_file, repo_path, local=args.draft)
    if args.draft:
        if args.title is not None:
            print("The HTML title is unchanged. Draft previews ignore index metadata.", file=sys.stderr)
        print(f"Local draft {html_path}")
        return 0

    directory = (repo_path / (cfg.get("reports_dir") or "reports")).resolve()
    if repo_path not in directory.parents or html_path.parent != directory:
        sys.exit(f"Place the report directly inside the configured reports directory at {directory}")
    manifest = directory / "manifest.json"
    if manifest.is_symlink():
        sys.exit("Cannot update a linked manifest. Use a regular manifest.json file.")
    rel = html_path.relative_to(repo_path)
    paths = [rel.as_posix(), manifest.relative_to(repo_path).as_posix()]
    _update_manifest(manifest, html_path.name, args.title, _date_from_filename(html_path.name), args.description)
    if args.manifest_only:
        print(f"Updated local index {manifest}")
        return 0

    # Restrict both staging and committing. A normal commit would still
    # include unrelated changes that were already in the index.
    try:
        _git(repo_path, ["add", "--", *paths])
        status = _git(repo_path, ["diff", "--cached", "--quiet", "--", *paths], check=False)
        if status.returncode == 0:
            print("No changes to the report or index. Nothing pushed.")
            return 0
        if status.returncode != 1:
            return status.returncode
        _git(repo_path, ["commit", "--only", "-m", f"report: {args.title}", "--", *paths])
    except subprocess.CalledProcessError:
        print("Commit failed. Review the report and index in git status.", file=sys.stderr)
        return 1
    if args.no_push:
        print(f"Committed locally {html_path}")
        return 0
    try:
        _git(repo_path, ["push"])
    except subprocess.CalledProcessError:
        print("Push failed. The local commit remains available for review and retry.", file=sys.stderr)
        return 1
    base_url = (cfg.get("base_url") or "").rstrip("/") or _derive_base_url(repo_path)
    if base_url:
        print(f"{base_url}/{quote(rel.as_posix())}")
    else:
        print(f"Pushed {rel}. Set base_url in {CONFIG_PATH} for a Pages link.")
    return 0


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("html_file", help="path to the generated HTML file")
    p.add_argument("title", nargs="?", help="required index title except for --draft")
    p.add_argument("description", nargs="?", default="", help="one-line summary")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--no-push", action="store_true", help="commit but do not push")
    mode.add_argument("--draft", action="store_true", help="print the local path without changing the index or Git")
    mode.add_argument("--manifest-only", action="store_true", help="update the local public index without committing")
    args = p.parse_args()
    if not args.draft and not (args.title or "").strip():
        p.error("an index title is required unless you use --draft")
    return args


def _load_config() -> dict:
    if not CONFIG_PATH.exists():
        sys.exit(f"ERROR: missing config file at {CONFIG_PATH}")
    try:
        return json.loads(CONFIG_PATH.read_text())
    except json.JSONDecodeError as e:
        sys.exit(f"ERROR: invalid JSON in {CONFIG_PATH}: {e}")


def _resolve_repo_path(cfg: dict, require_git: bool = True) -> Path:
    raw = (cfg.get("local_repo_path") or "").strip()
    if raw:
        repo = Path(os.path.expanduser(raw)).resolve()
    else:
        # Auto-detect: this script lives at <repo>/.claude/skills/html-report/scripts/publish.py.
        # SCRIPT_DIR.parents[0..3] = scripts, html-report, skills, .claude. parents[3] = <repo>.
        repo = SCRIPT_DIR.resolve().parents[3]
    if require_git and not (repo / ".git").exists():
        sys.exit(
            f"ERROR: {repo} is not a git repository. "
            f"Set local_repo_path in {CONFIG_PATH} to the clone of your reports repo."
        )
    return repo


def _resolve_html_path(arg: str, repo_path: Path, local: bool = False) -> Path:
    p = Path(arg)
    if not p.is_absolute():
        # Try repo-relative first, then CWD-relative.
        cand = (repo_path / p).resolve()
        if cand.exists():
            p = cand
        else:
            p = (Path.cwd() / p).resolve()
    else:
        p = p.resolve()
    if not p.is_file() or p.suffix.lower() not in {".htm", ".html"}:
        sys.exit(f"Expected an existing HTML file at {arg}")
    if local:
        return p
    if not str(p).startswith(str(repo_path) + os.sep) and p != repo_path:
        sys.exit(f"ERROR: {p} is outside the repo at {repo_path}")
    return p


def _date_from_filename(filename: str) -> str:
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", filename)
    return m.group(1) if m else date.today().isoformat()


def _update_manifest(path: Path, filename: str, title: str, report_date: str, description: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            items = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            sys.exit(f"Invalid JSON in {path}. Fix the existing index before publishing.")
        if not isinstance(items, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("file"), str) for item in items
        ):
            sys.exit(f"Invalid manifest at {path}. Expected an array of entries with file names.")
    else:
        items = []
    items = [it for it in items if isinstance(it, dict) and it.get("file") != filename]
    items.insert(0, {
        "file": filename,
        "title": title,
        "date": report_date,
        "description": description,
    })
    path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")


def _derive_base_url(repo_path: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo_path), "config", "--get", "remote.origin.url"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
    except subprocess.CalledProcessError:
        return ""
    m = re.search(r"github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$", out)
    if not m:
        return ""
    owner, repo = m.group(1), m.group(2)
    return f"https://{owner}.github.io/{repo}"


def _git(repo_path: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "--literal-pathspecs", "-C", str(repo_path), *args], check=check)


if __name__ == "__main__":
    sys.exit(main())
