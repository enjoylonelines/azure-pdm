"""v3 Evidence Package 샘플을 report_generator가 직접 소비하는지 확인한다."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))

from report_generator import generate_role_reports  # noqa: E402


def _v3_sample() -> dict:
    return json.loads((ROOT / "samples" / "evidence_package_v3_critical.json").read_text())


def test_v3_evidence_package_aliases_asset_and_timestamp():
    pkg = _v3_sample()
    report = generate_role_reports(pkg)

    assert report["machine_id"] == pkg["asset_id"]
    assert report["timestamp"] == pkg["observed_at"]


def test_v3_evidence_package_generates_role_blocks():
    report = generate_role_reports(_v3_sample())

    assert [b["type"] for b in report["manager"]]
    assert [b["type"] for b in report["engineer"]]
    assert "rotation_raw_6h_mean" in str(report)


def test_v3_missing_optional_context_becomes_evidence_gap():
    report = generate_role_reports(_v3_sample())
    text = str(report)

    assert "근거 부족" in text
    assert "not provided" in text
