"""Fail when private planning material appears in tracked or packaged artifacts."""

from __future__ import annotations

import argparse
import json
import subprocess
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ALLOWLIST_PATH = PROJECT_ROOT / "public-artifacts.json"
PRIVATE_NAMES = (
    "PORTFOLIO_TODO.md",
    "PROJECT_DESCRIPTION.md",
)
PUBLIC_NAMES = {"RELEASE_NOTES.md"}
PUBLIC_DOCUMENTS = {"README.md", "RELEASE_NOTES.md"}
PRIVATE_TEXT_MARKERS = (
    "PORTFOLIO_TODO.md",
    "PROJECT_DESCRIPTION.md",
    "/notes/",
    "/planning/",
    "/private/",
)
PRIVATE_PARTS = {"notes", "planning", "private", ".agent", ".gstack"}
PRIVATE_SUFFIXES = ("_TODO.md", "_NOTES.md", "_PLAN.md", "_PROGRESS.md", "_RESEARCH.md")


def is_private(path: str) -> bool:
    normalized = path.replace("\\", "/")
    name = PurePosixPath(normalized).name
    if name in PRIVATE_NAMES or (name.endswith(PRIVATE_SUFFIXES) and name not in PUBLIC_NAMES):
        return True
    return bool(PRIVATE_PARTS.intersection(PurePosixPath(normalized).parts))


def tracked_paths() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.splitlines()


def working_tree_paths() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        check=True,
        capture_output=True,
        text=True,
    )
    return sorted(set(result.stdout.splitlines()))


def allowlisted(path: str, entries: list[str]) -> bool:
    normalized = path.replace("\\", "/")
    return any(
        normalized == entry or (entry.endswith("/") and normalized.startswith(entry))
        for entry in entries
    )


def load_allowlist() -> list[str]:
    payload = json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))
    entries = payload.get("allowlist")
    if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
        raise ValueError("public-artifacts.json must contain a string allowlist")
    return entries


def public_document_findings(paths: list[str]) -> list[str]:
    findings: list[str] = []
    for path in paths:
        if PurePosixPath(path).name not in PUBLIC_DOCUMENTS:
            continue
        try:
            text = (PROJECT_ROOT / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for marker in PRIVATE_TEXT_MARKERS:
            if marker in text:
                findings.append(f"public-document: private marker {marker}: {path}")
    return findings


def history_paths() -> list[str]:
    result = subprocess.run(
        ["git", "log", "--all", "--format=", "--name-only"],
        check=True,
        capture_output=True,
        text=True,
    )
    return sorted({line for line in result.stdout.splitlines() if line})


def archive_paths(path: str) -> list[str]:
    if path.endswith(".whl") or path.endswith(".zip"):
        with zipfile.ZipFile(path) as archive:
            return archive.namelist()
    with tarfile.open(path) as archive:
        return archive.getnames()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", action="append", default=[])
    args = parser.parse_args()
    findings: list[str] = []
    allowlist = load_allowlist()
    working_paths = working_tree_paths()
    for path in working_paths:
        if not allowlisted(path, allowlist):
            findings.append(f"working-tree: not allowlisted: {path}")
    findings.extend(public_document_findings(working_paths))
    for label, paths in (
        ("tracked", tracked_paths()),
        ("history", history_paths()),
    ):
        findings.extend(f"{label}: {path}" for path in paths if is_private(path))
    for archive in args.archive:
        findings.extend(f"{archive}: {path}" for path in archive_paths(archive) if is_private(path))
    if findings:
        print("Private planning material found:")
        print("\n".join(findings))
        return 1
    print("Public artifact privacy check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
