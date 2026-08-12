import subprocess
import sys


def test_profile_pipeline_can_be_imported_before_workflow_registry() -> None:
    completed = subprocess.run(
        [sys.executable, "-c", "import backend.pipeline.profiles"],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
