"""Guards for the two deterministic CI failures that reddened main.

Run 51679347120: hacs/action brands validation failed because the repository
provided no brand asset. Run 51679666651: the Semantic Release job failed with
"Input required and not supplied: token" because secrets.SEMANTIC_RELEASE_TOKEN
was unset and the checkout token input had no fallback. Both were fixed on main
(6bcd830, e7edeeb); these tests keep the fixes from regressing.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_brand_icon_present_for_hacs_validation() -> None:
    icon = ROOT / "custom_components" / "ringconn" / "brand" / "icon.png"
    assert icon.exists(), "HACS brands validation fails without brand/icon.png"
    assert icon.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_release_job_token_input_has_fallback() -> None:
    workflow = (ROOT / ".github" / "workflows" / "validate.yml").read_text()
    assert (
        "secrets.SEMANTIC_RELEASE_TOKEN || github.token" in workflow
    ), "empty token input reddens the Semantic Release job"