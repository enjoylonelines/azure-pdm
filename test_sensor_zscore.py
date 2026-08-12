"""
sensor z_score 계산이 올바른지 확인한다.

검증 항목:
  1. baseline mean/std로 z_score가 계산되는지
  2. sensor_csv가 없으면 z_score가 null로 유지되는지
  3. top_factors가 원본 그대로 보존되는지
  4. baseline_std == 0이면 z_score가 null인지
  5. mean_window가 없으면(창 행 없음) z_score가 null인지
"""

from __future__ import annotations

import csv
import math
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent / "scripts"))

from load_v3_result_artifacts import (
    _compute_sensor_baseline,
    _BASELINE_CACHE,
    result_artifact_to_evidence_package,
)


# ---------------------------------------------------------------------------
# 픽스처
# ---------------------------------------------------------------------------

COMPRESSOR_SENSORS = ["voltage_raw", "rotation_raw", "pressure_raw", "vibration_raw"]


def _make_sensor_csv(tmp_path: Path, rows: list[dict]) -> Path:
    """임시 compressor sensor CSV를 만들고 경로를 반환한다."""
    if not rows:
        raise ValueError("rows must not be empty")
    fieldnames = list(rows[0].keys())
    p = tmp_path / "compressor_sensor_observation.csv"
    with open(p, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
    return p


def _sensor_row(asset_id: str, observed_at: str, **vals) -> dict:
    defaults = {
        "asset_id": asset_id,
        "observed_at": observed_at,
        "voltage_raw": "220.0",
        "rotation_raw": "1500.0",
        "pressure_raw": "100.0",
        "vibration_raw": "5.0",
        "relative_vibration_z": None,
    }
    defaults.update({k: str(v) if v is not None else "" for k, v in vals.items()})
    return defaults


def _artifact(asset_id: str = "CMP-S01-L01-01", **kwargs) -> dict:
    base = {
        "artifact_id": "ART-TEST-Z01",
        "asset_id": asset_id,
        "asset_type": "compressor",
        "observed_at": "2026-01-10T12:00:00+09:00",
        "failure_probability": 0.5,
        "confidence": 0.4,
        "status_grade": "warning",
        "predicted_failure_type": "failure_risk",
        "prediction_horizon_hours": 24,
        "prediction_task": "binary_failure_within_horizon",
        "schema_version": "result-artifact-v1.0",
        "artifact_type": "predictive_maintenance_result",
        "provenance": {
            "dataset_version": "canonical-ai4i-physics-v3.1",
            "model_version": "independent-logreg-v3.1",
        },
        "top_factors": [
            {
                "rank": 1,
                "feature": "rotation_raw_6h_mean",
                "feature_value": -0.9,
                "signed_contribution": 1.0,
                "direction": "risk_up",
                "explanation_method": "linear_logit_contribution",
            }
        ],
    }
    base.update(kwargs)
    return base


# ---------------------------------------------------------------------------
# 기준선 계산 단위 테스트
# ---------------------------------------------------------------------------

def test_baseline_mean_std_computed(tmp_path):
    """전체 행에서 mean과 std가 정확히 계산되어야 한다."""
    _BASELINE_CACHE.clear()
    rows = [
        _sensor_row("A01", "2026-01-01T00:00:00+09:00", voltage_raw=100.0),
        _sensor_row("A01", "2026-01-01T01:00:00+09:00", voltage_raw=200.0),
        _sensor_row("A01", "2026-01-01T02:00:00+09:00", voltage_raw=300.0),
    ]
    csv_path = _make_sensor_csv(tmp_path, rows)
    baseline = _compute_sensor_baseline(csv_path, "compressor")

    expected_mean = (100 + 200 + 300) / 3  # 200.0
    expected_std = math.sqrt(((100-200)**2 + (200-200)**2 + (300-200)**2) / 3)  # ~81.65

    assert baseline["voltage_raw"]["baseline_mean"] == pytest.approx(expected_mean, rel=1e-5)
    assert baseline["voltage_raw"]["baseline_std"] == pytest.approx(expected_std, rel=1e-5)
    assert baseline["voltage_raw"]["baseline_n"] == 3
    assert "all_valid_rows" in baseline["voltage_raw"]["baseline_reference"]


def test_baseline_skips_invalid_values(tmp_path):
    """빈 문자열과 nan은 baseline 계산에서 제외된다."""
    _BASELINE_CACHE.clear()
    rows = [
        _sensor_row("A01", "2026-01-01T00:00:00+09:00", voltage_raw=100.0),
        _sensor_row("A01", "2026-01-01T01:00:00+09:00", voltage_raw=""),
        _sensor_row("A01", "2026-01-01T02:00:00+09:00", voltage_raw="nan"),
        _sensor_row("A01", "2026-01-01T03:00:00+09:00", voltage_raw=300.0),
    ]
    csv_path = _make_sensor_csv(tmp_path, rows)
    _BASELINE_CACHE.clear()
    baseline = _compute_sensor_baseline(csv_path, "compressor")

    assert baseline["voltage_raw"]["baseline_n"] == 2
    assert baseline["voltage_raw"]["baseline_mean"] == pytest.approx(200.0, rel=1e-5)


# ---------------------------------------------------------------------------
# z_score 계산 통합 테스트
# ---------------------------------------------------------------------------

def test_zscore_calculated_from_baseline(tmp_path):
    """mean_window와 baseline이 있으면 z_score가 계산되어야 한다."""
    _BASELINE_CACHE.clear()
    asset_id = "CMP-S01-L01-01"
    # 24h 창: 2026-01-09T12:00 ~ 2026-01-10T12:00
    window_rows = [
        _sensor_row(asset_id, "2026-01-10T10:00:00+09:00", voltage_raw=260.0),
        _sensor_row(asset_id, "2026-01-10T11:00:00+09:00", voltage_raw=260.0),
    ]
    # 전체 CSV에는 baseline용 행도 포함
    baseline_rows = [
        _sensor_row("OTHER", "2026-01-01T00:00:00+09:00", voltage_raw=100.0),
        _sensor_row("OTHER", "2026-01-01T01:00:00+09:00", voltage_raw=200.0),
        _sensor_row("OTHER", "2026-01-01T02:00:00+09:00", voltage_raw=300.0),
    ]
    csv_path = _make_sensor_csv(tmp_path, window_rows + baseline_rows)

    pkg = result_artifact_to_evidence_package(
        _artifact(asset_id),
        sensor_csv=csv_path,
    )

    voltage = pkg["sensor_evidence"]["sensors"]["voltage_raw"]
    assert voltage["mean_window"] == pytest.approx(260.0, rel=1e-3)
    assert voltage["z_score"] is not None

    # 수동 검증
    # baseline_mean = (260+260+100+200+300)/5 = 224
    # baseline_std = population std of [260,260,100,200,300]
    vals = [260.0, 260.0, 100.0, 200.0, 300.0]
    mean = sum(vals) / len(vals)
    std = math.sqrt(sum((v - mean) ** 2 for v in vals) / len(vals))
    expected_z = (260.0 - mean) / std
    assert voltage["z_score"] == pytest.approx(expected_z, rel=1e-3)


def test_zscore_basis_contains_baseline_fields(tmp_path):
    """basis에 baseline_mean, baseline_std, baseline_n, baseline_reference가 있어야 한다."""
    _BASELINE_CACHE.clear()
    asset_id = "CMP-S01-L01-01"
    rows = [
        _sensor_row(asset_id, "2026-01-10T10:00:00+09:00", voltage_raw=200.0),
        _sensor_row("OTHER", "2026-01-01T00:00:00+09:00", voltage_raw=100.0),
    ]
    csv_path = _make_sensor_csv(tmp_path, rows)

    pkg = result_artifact_to_evidence_package(_artifact(asset_id), sensor_csv=csv_path)
    basis = pkg["sensor_evidence"]["sensors"]["voltage_raw"]["basis"]

    assert "baseline_mean" in basis
    assert "baseline_std" in basis
    assert "baseline_n" in basis
    assert "baseline_reference" in basis
    assert basis["baseline_n"] == 2


def test_zscore_null_when_no_sensor_csv():
    """sensor_csv가 없으면 z_score는 null이어야 한다."""
    pkg = result_artifact_to_evidence_package(_artifact(), sensor_csv=None)
    # sensor_csv 없으면 sensors가 비어 있다
    sensors = pkg["sensor_evidence"].get("sensors", {})
    for s_data in sensors.values():
        assert s_data.get("z_score") is None


def test_zscore_null_when_baseline_std_zero(tmp_path):
    """baseline_std가 0이면 z_score는 null이어야 한다."""
    _BASELINE_CACHE.clear()
    asset_id = "CMP-S01-L01-01"
    # 모든 값이 같으면 std = 0
    rows = [
        _sensor_row(asset_id, "2026-01-10T10:00:00+09:00", voltage_raw=200.0),
        _sensor_row("OTHER", "2026-01-01T00:00:00+09:00", voltage_raw=200.0),
        _sensor_row("OTHER", "2026-01-01T01:00:00+09:00", voltage_raw=200.0),
    ]
    csv_path = _make_sensor_csv(tmp_path, rows)

    pkg = result_artifact_to_evidence_package(_artifact(asset_id), sensor_csv=csv_path)
    voltage = pkg["sensor_evidence"]["sensors"]["voltage_raw"]
    assert voltage["z_score"] is None


def test_zscore_null_when_no_window_rows(tmp_path):
    """창 내 행이 없으면 mean_window가 없으므로 z_score도 null이어야 한다."""
    _BASELINE_CACHE.clear()
    asset_id = "CMP-S01-L01-01"
    # 창(2026-01-09T12 ~ 2026-01-10T12) 밖의 행만 있음
    rows = [
        _sensor_row("OTHER", "2025-01-01T00:00:00+09:00", voltage_raw=200.0),
    ]
    csv_path = _make_sensor_csv(tmp_path, rows)

    pkg = result_artifact_to_evidence_package(_artifact(asset_id), sensor_csv=csv_path)
    voltage = pkg["sensor_evidence"]["sensors"]["voltage_raw"]
    assert voltage["mean_window"] is None
    assert voltage["z_score"] is None


# ---------------------------------------------------------------------------
# top_factors 원본 보존
# ---------------------------------------------------------------------------

def test_top_factors_preserved(tmp_path):
    """z_score 계산과 무관하게 top_factors는 원본 그대로 보존되어야 한다."""
    _BASELINE_CACHE.clear()
    asset_id = "CMP-S01-L01-01"
    rows = [_sensor_row(asset_id, "2026-01-10T10:00:00+09:00")]
    csv_path = _make_sensor_csv(tmp_path, rows)

    original_factors = [
        {"rank": 1, "feature": "rotation_raw_6h_mean", "feature_value": -0.9,
         "signed_contribution": 1.0, "direction": "risk_up",
         "explanation_method": "linear_logit_contribution"},
        {"rank": 2, "feature": "pressure_raw_6h_std", "feature_value": 0.5,
         "signed_contribution": -0.3, "direction": "risk_down",
         "explanation_method": "linear_logit_contribution"},
    ]
    art = _artifact(asset_id, top_factors=original_factors)
    pkg = result_artifact_to_evidence_package(art, sensor_csv=csv_path)

    assert pkg["top_factors"] == original_factors


# ---------------------------------------------------------------------------
# relative_vibration_z 유지
# ---------------------------------------------------------------------------

def test_relative_vibration_z_preserved(tmp_path):
    """z_score 추가 후에도 relative_vibration_z가 basis에 남아 있어야 한다."""
    _BASELINE_CACHE.clear()
    asset_id = "CMP-S01-L01-01"
    rows = [
        _sensor_row(asset_id, "2026-01-10T10:00:00+09:00",
                    vibration_raw=10.0, relative_vibration_z=1.23),
        _sensor_row("OTHER", "2026-01-01T00:00:00+09:00", vibration_raw=5.0),
    ]
    csv_path = _make_sensor_csv(tmp_path, rows)

    pkg = result_artifact_to_evidence_package(_artifact(asset_id), sensor_csv=csv_path)
    vib_basis = pkg["sensor_evidence"]["sensors"]["vibration_raw"]["basis"]
    assert vib_basis.get("relative_vibration_z") == pytest.approx(1.23, rel=1e-3)
