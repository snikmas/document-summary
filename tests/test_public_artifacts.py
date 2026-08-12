import json
from pathlib import Path

from scripts.check_public_artifacts import allowlisted, load_allowlist


def test_public_artifact_allowlist_is_machine_readable_and_covers_public_roots() -> None:
    payload = json.loads(Path("public-artifacts.json").read_text(encoding="utf-8"))
    entries = load_allowlist()

    assert payload["version"] == 1
    assert allowlisted("README.md", entries)
    assert allowlisted("backend/main.py", entries)
    assert allowlisted("assets/07-invoice-reviewed.png", entries)
    assert not allowlisted("PORTFOLIO_TODO.md", entries)
    assert not allowlisted("notes/private.md", entries)
