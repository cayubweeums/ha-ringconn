"""Release helper writes the semantic-release version into manifest + package."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "prepare_release.py"


def test_prepare_release_writes_manifest_and_package_versions(tmp_path: Path) -> None:
    manifest = ROOT / "custom_components" / "ringconn" / "manifest.json"
    package = ROOT / "package.json"
    original_manifest = manifest.read_text(encoding="utf-8")
    original_package = package.read_text(encoding="utf-8") if package.is_file() else None
    try:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "9.8.7"],
            check=False,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
        assert json.loads(manifest.read_text(encoding="utf-8"))["version"] == "9.8.7"
        assert json.loads(package.read_text(encoding="utf-8"))["version"] == "9.8.7"
    finally:
        manifest.write_text(original_manifest, encoding="utf-8")
        if original_package is not None:
            package.write_text(original_package, encoding="utf-8")


def test_validate_workflow_gates_release_on_test_hassfest_hacs() -> None:
    text = (ROOT / ".github" / "workflows" / "validate.yml").read_text(encoding="utf-8")
    assert "name: Test" in text
    assert "hassfest" in text
    assert "hacs" in text
    assert "semantic-release" in text
    assert "needs: [hassfest, hacs, test]" in text
