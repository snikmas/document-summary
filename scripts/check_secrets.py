"""Fail when tracked/public artifacts contain credentials or private keys."""

from __future__ import annotations

import argparse
import re
import subprocess
import tarfile
import zipfile
from pathlib import Path

PRIVATE_KEY = re.compile(r"-----BEGIN (?:RSA|OPENSSH|EC|DSA|PGP) PRIVATE KEY-----")
OPENROUTER_KEY = re.compile(r"sk-or-v1-[A-Za-z0-9]{20,}")
GENERIC_SECRET = re.compile(
    r"(?i)\b(?:[A-Za-z0-9_.-]*api[_-]?key|[A-Za-z0-9_.-]*secret[_-]?key|"
    r"[A-Za-z0-9_.-]*access[_-]?token|password)\s*[:=]\s*"
    r"[\"']?([A-Za-z0-9_./+=:-]{24,})"
)
SAFE_VALUES = {
    "replace_with_your_key",
    "replace-me",
    "replace_me",
    "changeme",
    "sk-or-offline-test",
    "sk-or-example-for-offline-test",
    "your-api-key",
    "your_api_key",
    "your_openrouter_api_key",
}


def _findings(label: str, text: str) -> list[str]:
    findings: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if PRIVATE_KEY.search(line) or OPENROUTER_KEY.search(line):
            findings.append(f"{label}:{number}: credential-like value")
            continue
        match = GENERIC_SECRET.search(line)
        if match and match.group(1).strip("\"'").lower() not in SAFE_VALUES:
            findings.append(f"{label}:{number}: credential-like assignment")
    return findings


def _tracked_paths() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        check=True,
        capture_output=True,
        text=True,
    )
    return [Path(path) for path in result.stdout.splitlines() if path]


def _archive_texts(path: Path) -> list[tuple[str, str]]:
    values: list[tuple[str, str]] = []
    if path.suffix in {".whl", ".zip"}:
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                try:
                    values.append((f"{path}:{name}", archive.read(name).decode("utf-8")))
                except (UnicodeDecodeError, KeyError):
                    continue
    else:
        with tarfile.open(path) as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                stream = archive.extractfile(member)
                if stream is None:
                    continue
                try:
                    values.append((f"{path}:{member.name}", stream.read().decode("utf-8")))
                except UnicodeDecodeError:
                    continue
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", action="append", default=[])
    args = parser.parse_args()
    findings: list[str] = []
    for path in _tracked_paths():
        try:
            findings.extend(_findings(str(path), path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            continue
    for archive_name in args.archive:
        for label, text in _archive_texts(Path(archive_name)):
            findings.extend(_findings(label, text))
    if findings:
        print("Credential-like values found:")
        print("\n".join(findings))
        return 1
    print("Secret scan passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
