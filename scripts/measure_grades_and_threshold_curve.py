"""
등급별 고장률 재측정 + 임계값 한계비용 곡선 산출.

새 평가 로직을 만들지 않는다. 1주차와 같은 정의를 그대로 쓰고,
등급 경계만 `load_v3_result_artifacts.STATUS_MAP` 에서 가져온다.
등급 경계를 이 파일에 다시 적지 않는 것이 요점이다 — 매핑이 바뀌면
이 스크립트는 고쳐도 되지만, 매핑 자체는 한 곳에만 있어야 한다.

──────────────────────────────────────────────────────────────────────────
정의 (policy.py 주석의 산출 방법과 동일)

  모집단   canonical/model_outputs/prediction_timeline.jsonl  전 행
  고장     canonical/dataset/maintenance_event.csv 중
           maintenance_type == "failure_recovery" 의 started_at
  창       (observed_at, observed_at + 24h]   — 끝 포함
  등급     timeline.status (모델 4단계) → STATUS_MAP → 화면 3단계
  evaluation_truth 는 사용하지 않는다.

두 가지 단위가 섞여 있으므로 구분한다.

  [1] 등급 표 · 혼동행렬 → **행 단위**
      한 행(설비 × 시각)이 고장 창 안에 있으면 positive.
      1주차 "전체 고장 중 포착"도 행 단위 비율이다.

  [2] 임계값 곡선 → **사건 단위 + 설비-일 단위**
      포착 = failure_recovery 76건 중, 그 설비의 started_at 직전 24h 안에
             p >= t 인 예측 행이 하나라도 있는 사건의 수.
      점검 = p >= t 인 행이 하나라도 있는 (설비, 날짜) 쌍의 수.
             하루당 환산은 관측 일수로 나눈다.
      한계비용 = Δ(총 점검 설비-일) / Δ(포착 고장 건수)
──────────────────────────────────────────────────────────────────────────
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent))   # 저장소 루트 — policy.py
sys.path.insert(0, str(_HERE))          # scripts/ — 어댑터 (패키지 아님)

import policy  # noqa: E402
from load_v3_result_artifacts import STATUS_MAP  # noqa: E402

WINDOW_HOURS = policy.OBSERVATION_WINDOW_HOURS  # 24
FAILURE_MAINTENANCE_TYPE = "failure_recovery"

# 화면 3단계 코드 → policy.py 의 한글 등급명
GRADE_LABEL = {"alarm": policy.ALARM, "watch": policy.WATCH, "normal": policy.NORMAL}
GRADE_ORDER = ["alarm", "watch", "normal"]

# 임계값 곡선 격자. 높은 값에서 낮은 값으로 — 임계를 푸는 방향이 한계비용의 방향이다.
THRESHOLDS = [round(0.90 - 0.05 * i, 2) for i in range(11)]  # 0.90 … 0.40

# ── 손익 가정 ─────────────────────────────────────────────────────────────
#
# 전부 **가정값**이다. Azure PdM·canonical v3.1 모두 공개 데이터셋이라
# 현장 SOP가 없다. 임의성은 민감도 분석으로 관리하고, 단일 값으로
# 결론을 세우지 않는다.
UNPLANNED_MAINTENANCE_HOURS = 5.42   # 돌발 정비 1건 (1주차 측정)
PLANNED_MAINTENANCE_HOURS = 0.5      # 계획 정비 1건 (1주차 측정)
SAVING_PER_EARLY_CATCH_H = UNPLANNED_MAINTENANCE_HOURS - PLANNED_MAINTENANCE_HOURS  # 4.92h

# 관찰 조치 = 순회 중 육안·청음 확인 수준. 세 값으로 민감도를 본다.
WATCH_ACTION_MINUTES = [3, 5, 10]

# 관찰 조치 1회가 임박 고장을 실제로 잡아낼 확률. 1.0 = 조치하면 반드시 발견.
# 관찰 등급에 가장 유리한 **상한** 가정이다. 이 값에서도 성립하지 않으면
# 어떤 검출률에서도 성립하지 않는다.
WATCH_DETECTION_RATE = 1.0

# 모델 4단계 status 의 failure_probability 절단점 (데이터셋이 정한 값, 실측).
# 우리가 고를 수 있는 등급 경계는 이 세 점뿐이다 — STATUS_MAP 은 이름을
# 옮길 뿐 절단점을 옮기지 못한다.
MODEL_STATUS_CUTS = {"critical": 0.75, "warning": 0.45, "attention": 0.20}


# ── 로드 ──────────────────────────────────────────────────────────────────

def load_timeline(v3_path: Path) -> list[dict]:
    fp = v3_path / "canonical" / "model_outputs" / "prediction_timeline.jsonl"
    rows = []
    with open(fp) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            rows.append({
                "asset_id": d["asset_id"],
                "asset_type": d["asset_type"],
                "observed_at": datetime.fromisoformat(d["observed_at"]),
                "p": float(d["failure_probability"]),
                "status": d["status"],
            })
    return rows


def load_failure_starts(v3_path: Path) -> dict[str, list[datetime]]:
    """설비별 failure_recovery 시작 시각. 정비 완료가 아니라 **시작**이 고장 시점이다."""
    fp = v3_path / "canonical" / "dataset" / "maintenance_event.csv"
    out: dict[str, list[datetime]] = defaultdict(list)
    with open(fp, newline="") as f:
        for row in csv.DictReader(f):
            if row.get("maintenance_type") != FAILURE_MAINTENANCE_TYPE:
                continue
            out[row["asset_id"]].append(datetime.fromisoformat(row["started_at"]))
    for a in out:
        out[a].sort()
    return dict(out)


# ── [1] 등급 표 · 혼동행렬 (행 단위) ──────────────────────────────────────

def label_rows(rows: list[dict], failures: dict[str, list[datetime]]) -> None:
    """각 행에 `positive` (창 안에 고장 시작이 있는가) 를 붙인다."""
    win = timedelta(hours=WINDOW_HOURS)
    for r in rows:
        starts = failures.get(r["asset_id"], ())
        t = r["observed_at"]
        r["positive"] = any(t < s <= t + win for s in starts)


def grade_table(rows: list[dict], asset_type: str | None = None) -> dict:
    sel = rows if asset_type is None else [r for r in rows if r["asset_type"] == asset_type]
    total = len(sel)
    pos_total = sum(1 for r in sel if r["positive"])

    per: dict[str, dict[str, int]] = {g: {"n": 0, "pos": 0} for g in GRADE_ORDER}
    for r in sel:
        g = STATUS_MAP.get(r["status"], "normal")
        per[g]["n"] += 1
        per[g]["pos"] += int(r["positive"])

    base = pos_total / total * 100 if total else 0.0
    out = {
        "asset_type": asset_type or "ALL",
        "total_rows": total,
        "failure_rows": pos_total,
        "base_rate_pct": base,
        "grades": {},
    }
    for g in GRADE_ORDER:
        n, p = per[g]["n"], per[g]["pos"]
        rate = p / n * 100 if n else 0.0
        out["grades"][g] = {
            "label": GRADE_LABEL[g],
            "n": n,
            "failure_rows": p,
            "no_failure_rows": n - p,
            "failure_rate_pct": rate,
            "capture_pct": p / pos_total * 100 if pos_total else 0.0,
            "lift_vs_base": rate / base if base else float("nan"),
        }
    return out


# ── [2] 임계값 곡선 (사건 단위 + 설비-일 단위) ────────────────────────────

def observation_days(rows: list[dict]) -> float:
    ts = [r["observed_at"] for r in rows]
    return (max(ts) - min(ts)).total_seconds() / 86400


def threshold_curve(
    rows: list[dict],
    failures: dict[str, list[datetime]],
    thresholds: list[float],
) -> list[dict]:
    win = timedelta(hours=WINDOW_HOURS)
    days = observation_days(rows)

    by_asset: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_asset[r["asset_id"]].append(r)

    # 사건별로 "직전 24h 안 예측 행들의 최대 확률". 한 번만 구해두면
    # 임계값 루프에서는 비교만 하면 된다.
    event_peak: list[float] = []
    for asset, starts in failures.items():
        arows = by_asset.get(asset, [])
        for s in starts:
            lo, hi = s - win, s
            peak = max((r["p"] for r in arows if lo <= r["observed_at"] < hi), default=-1.0)
            event_peak.append(peak)
    n_events = len(event_peak)

    # (설비, 날짜) 쌍별 최대 확률. 마찬가지로 한 번만.
    day_peak: dict[tuple[str, object], float] = {}
    for r in rows:
        k = (r["asset_id"], r["observed_at"].date())
        if r["p"] > day_peak.get(k, -1.0):
            day_peak[k] = r["p"]
    day_peaks = list(day_peak.values())

    out = []
    prev = None
    for t in thresholds:
        captured = sum(1 for p in event_peak if p >= t)
        inspect_asset_days = sum(1 for p in day_peaks if p >= t)
        per_day = inspect_asset_days / days

        marginal = None
        if prev is not None:
            d_cap = captured - prev["captured"]
            d_ins = inspect_asset_days - prev["inspect_asset_days"]
            marginal = (d_ins / d_cap) if d_cap > 0 else float("inf")

        row = {
            "threshold": t,
            "captured": captured,
            "failures_total": n_events,
            "capture_pct": captured / n_events * 100 if n_events else 0.0,
            "inspect_asset_days": inspect_asset_days,
            "inspect_per_day": per_day,
            "marginal_cost": marginal,
        }
        out.append(row)
        prev = row

    # 단계별 한계비용은 고장이 76건뿐이라 계단이 성기고 ∞ 칸이 생긴다
    # (점검은 느는데 새로 잡는 고장이 0건인 구간). 로그 축에 그릴 수도,
    # 가로선과 교점을 낼 수도 없다.
    #
    # 그래서 기준점 대비 **누적** 한계비용을 함께 낸다.
    #   "임계를 기준점에서 t 까지 풀면 고장 1건 더 잡는 데 점검 몇 회인가"
    # 이 값은 ∞ 가 없고 가로선과 교점이 정의된다. 결정에 쓰는 값은 이쪽이다.
    ref = out[0]
    for row in out:
        d_cap = row["captured"] - ref["captured"]
        d_ins = row["inspect_asset_days"] - ref["inspect_asset_days"]
        row["ref_threshold"] = ref["threshold"]
        row["cumulative_marginal_cost"] = (d_ins / d_cap) if d_cap > 0 else None
    return out


# ── [3] 관찰 밴드 손익분기 ────────────────────────────────────────────────

def breakeven_multiples(detection_rate: float = WATCH_DETECTION_RATE) -> dict[int, float]:
    """관찰 조치 시간(분) → 손익분기 배수 (설비-일 점검 몇 회까지가 남는가).

        절감 = 5.42h - 0.5h = 4.92h
        손익분기 = 절감 ÷ (조치 1회 시간 × 검출률)

    조치 시간이 길수록 허용 배수가 **낮아진다** — 비싼 조치일수록 정당화가 어렵다.
    """
    return {
        m: SAVING_PER_EARLY_CATCH_H / ((m / 60) * detection_rate)
        for m in WATCH_ACTION_MINUTES
    }


def watch_band_analysis(
    rows: list[dict],
    failures: dict[str, list[datetime]],
    alarm_threshold: float,
    lower_bounds: list[float],
) -> list[dict]:
    """관찰 밴드 [하한, 알람경계) 의 누적 한계비용.

    단계별 한계비용은 고장이 76건뿐이라 계단이 성기고 ∞ 구간이 섞인다.
    경계를 정할 때 쓸 값은 **알람 경계로부터의 누적** 한계비용이다.
    "관찰 등급을 여기까지 넓히면 알람 대비 점검 몇 회로 고장 몇 건을 더 잡는가."
    """
    win = timedelta(hours=WINDOW_HOURS)
    by_asset: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_asset[r["asset_id"]].append(r)

    event_peak = []
    for asset, starts in failures.items():
        ar = by_asset.get(asset, [])
        for s in starts:
            event_peak.append(
                max((r["p"] for r in ar if s - win <= r["observed_at"] < s), default=-1.0))

    day_peak: dict[tuple, float] = {}
    for r in rows:
        k = (r["asset_id"], r["observed_at"].date())
        day_peak[k] = max(day_peak.get(k, -1.0), r["p"])
    dp = list(day_peak.values())

    def cap(t): return sum(1 for p in event_peak if p >= t)
    def ins(t): return sum(1 for p in dp if p >= t)

    base_cap, base_ins = cap(alarm_threshold), ins(alarm_threshold)
    days = observation_days(rows)
    be = breakeven_multiples()

    out = []
    for t in lower_bounds:
        d_cap = cap(t) - base_cap
        d_ins = ins(t) - base_ins
        mc = (d_ins / d_cap) if d_cap > 0 else float("inf")
        out.append({
            "lower_bound": t,
            "extra_captured": d_cap,
            "extra_inspect_asset_days": d_ins,
            "cumulative_marginal_cost": mc,
            "inspect_per_day_total": ins(t) / days,
            # 이 밴드가 성립하려면 관찰 조치가 몇 분 안에 끝나야 하는가
            "max_action_minutes": (SAVING_PER_EARLY_CATCH_H / mc * 60) if mc not in (0, float("inf")) else 0.0,
            "viable": {m: (mc <= v) for m, v in be.items()},
        })
    return out


def two_grade_summary(rows: list[dict], boundary: float) -> dict:
    """2단계(알람/정상)로 줄였을 때의 행 단위 요약."""
    total = len(rows)
    pos = sum(1 for r in rows if r["positive"])
    a = [r for r in rows if r["p"] >= boundary]
    n = [r for r in rows if r["p"] < boundary]
    ap = sum(1 for r in a if r["positive"])
    np_ = pos - ap
    return {
        "boundary": boundary,
        "alarm": {"n": len(a), "failure_rows": ap, "no_failure_rows": len(a) - ap,
                  "failure_rate_pct": ap / len(a) * 100 if a else 0.0,
                  "capture_pct": ap / pos * 100 if pos else 0.0},
        "normal": {"n": len(n), "failure_rows": np_, "no_failure_rows": len(n) - np_,
                   "failure_rate_pct": np_ / len(n) * 100 if n else 0.0,
                   "capture_pct": np_ / pos * 100 if pos else 0.0},
        "base_rate_pct": pos / total * 100 if total else 0.0,
    }


# ── 출력 ──────────────────────────────────────────────────────────────────

def print_grade_table(t: dict) -> None:
    print(f"\n── 등급별 24시간 내 고장률 · {t['asset_type']} ──")
    print(f"  총 판정 건수 {t['total_rows']:,}행 · 고장 창 안 {t['failure_rows']:,}행 "
          f"· 기저율 {t['base_rate_pct']:.2f}%")
    print(f"  {'등급':<6}{'표본':>10}{'24h 내 고장률':>16}{'기저 대비':>12}{'전체 고장 중 포착':>20}")
    for g in GRADE_ORDER:
        d = t["grades"][g]
        print(f"  {d['label']:<6}{d['n']:>10,}{d['failure_rate_pct']:>15.2f}%"
              f"{d['lift_vs_base']:>11.1f}배{d['capture_pct']:>19.1f}%")

    print(f"\n── 3×2 혼동행렬 · {t['asset_type']} ──")
    print(f"  {'등급':<6}{'고장 O':>12}{'고장 X':>12}{'합계':>12}")
    for g in GRADE_ORDER:
        d = t["grades"][g]
        print(f"  {d['label']:<6}{d['failure_rows']:>12,}{d['no_failure_rows']:>12,}{d['n']:>12,}")
    print(f"  {'합계':<6}{t['failure_rows']:>12,}"
          f"{t['total_rows'] - t['failure_rows']:>12,}{t['total_rows']:>12,}")


def print_curve(curve: list[dict], days: float) -> None:
    print(f"\n── 임계값 곡선 (관측 {days:.2f}일) ──")
    print(f"  {'임계':>6}{'포착':>10}{'포착률':>10}{'점검 설비-일':>14}{'하루 점검':>12}{'한계비용':>12}")
    for r in curve:
        m = "—" if r["marginal_cost"] is None else (
            "∞" if r["marginal_cost"] == float("inf") else f"{r['marginal_cost']:.1f}배")
        print(f"  {r['threshold']:>6.2f}{r['captured']:>7}/{r['failures_total']:<3}"
              f"{r['capture_pct']:>9.1f}%{r['inspect_asset_days']:>14,}"
              f"{r['inspect_per_day']:>12.1f}{m:>12}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--v3-path", required=True)
    ap.add_argument("--out-dir", default="out")
    args = ap.parse_args()

    v3 = Path(args.v3_path)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = load_timeline(v3)
    failures = load_failure_starts(v3)
    label_rows(rows, failures)

    tables = [grade_table(rows)] + [
        grade_table(rows, at) for at in sorted({r["asset_type"] for r in rows})
    ]
    for t in tables:
        print_grade_table(t)

    days = observation_days(rows)
    curve = threshold_curve(rows, failures, THRESHOLDS)
    print_curve(curve, days)

    # ── 관찰 밴드 손익분기 ────────────────────────────────────────────────
    #
    # 두 알람 경계를 모두 낸다. 결론이 이 선택에 따라 뒤집히기 때문이다.
    #   0.75 — 현재 구현이 낼 수 있는 값 (STATUS_MAP 이 critical 을 알람으로 옮김)
    #   0.90 — 손익 분석이 지시하는 값. 쓰려면 failure_probability 를 직접
    #          임계 처리해야 하고, 그러면 result_artifact.jsonl 100건에
    #          p>=0.90 이 0건이라 리포트 알람이 0대가 된다.
    be = breakeven_multiples()
    alarm_impl = MODEL_STATUS_CUTS["critical"]
    band_by_alarm: dict[float, list[dict]] = {}

    for alarm_t in (alarm_impl, 0.90):
        lowers = [round(alarm_t - 0.05 * i, 2) for i in range(1, 15)]
        lowers = [t for t in lowers if t >= 0.20]
        band_by_alarm[alarm_t] = watch_band_analysis(rows, failures, alarm_t, lowers)

        tag = "현재 구현" if alarm_t == alarm_impl else "손익 분석이 지시하는 값"
        print(f"\n── 관찰 밴드 손익분기 · 알람 경계 {alarm_t:.2f} ({tag}) · 검출률 "
              f"{WATCH_DETECTION_RATE:.1f} ──")
        print("  손익분기: " + " / ".join(f"{m}분 {v:.1f}배" for m, v in be.items()))
        print(f"  {'관찰 하한':>8}{'추가 포착':>10}{'추가 점검':>12}{'누적 한계비용':>14}"
              f"{'성립 조치시간 상한':>18}{'3/5/10분 성립':>16}")
        for b in band_by_alarm[alarm_t]:
            mc = b["cumulative_marginal_cost"]
            mc_s = "∞" if mc == float("inf") else f"{mc:.1f}배"
            vs = " ".join("O" if b["viable"][m] else "X" for m in WATCH_ACTION_MINUTES)
            print(f"  {b['lower_bound']:>8.2f}{b['extra_captured']:>10}"
                  f"{b['extra_inspect_asset_days']:>12,}{mc_s:>14}"
                  f"{b['max_action_minutes']:>16.2f}분{vs:>16}")

    alarm_t = alarm_impl
    band = band_by_alarm[alarm_impl]

    print("\n── 2단계 축소 시 (알람/정상) ──")
    two = [two_grade_summary(rows, b) for b in (alarm_t, 0.90)]
    for t2 in two:
        a, n = t2["alarm"], t2["normal"]
        print(f"  경계 {t2['boundary']:.2f}: 알람 {a['n']:,}행 고장률 {a['failure_rate_pct']:.2f}% "
              f"(포착 {a['capture_pct']:.1f}%) · 정상 {n['n']:,}행 고장률 "
              f"{n['failure_rate_pct']:.2f}% (포착 {n['capture_pct']:.1f}%)")

    (out_dir / "grade_remeasure_v3_1.json").write_text(
        json.dumps({
            "observation_days": days,
            "tables": tables,
            "assumptions": {
                "unplanned_maintenance_hours": UNPLANNED_MAINTENANCE_HOURS,
                "planned_maintenance_hours": PLANNED_MAINTENANCE_HOURS,
                "saving_per_early_catch_hours": SAVING_PER_EARLY_CATCH_H,
                "watch_detection_rate": WATCH_DETECTION_RATE,
                "watch_action_minutes": WATCH_ACTION_MINUTES,
                "breakeven_multiples": be,
                "alarm_breakeven_ratio": UNPLANNED_MAINTENANCE_HOURS / PLANNED_MAINTENANCE_HOURS,
                "alarm_breakeven_difference": SAVING_PER_EARLY_CATCH_H / PLANNED_MAINTENANCE_HOURS,
                "model_status_cuts": MODEL_STATUS_CUTS,
            },
            "watch_band": band,
            "watch_band_by_alarm": {f"{k:.2f}": v for k, v in band_by_alarm.items()},
            "two_grade": two,
        }, indent=2, ensure_ascii=False, default=str))

    with open(out_dir / "watch_band_breakeven_v3_1.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["watch_lower_bound", "alarm_threshold", "extra_captured_failures",
                    "extra_inspect_asset_days", "cumulative_marginal_cost_x",
                    "inspect_per_day_total", "max_viable_action_minutes",
                    *[f"viable_{m}min" for m in WATCH_ACTION_MINUTES]])
        for a_t, bs in band_by_alarm.items():
            for b in bs:
                mc = b["cumulative_marginal_cost"]
                w.writerow([f"{b['lower_bound']:.2f}", f"{a_t:.2f}", b["extra_captured"],
                            b["extra_inspect_asset_days"],
                            "inf" if mc == float("inf") else f"{mc:.2f}",
                            f"{b['inspect_per_day_total']:.2f}",
                            f"{b['max_action_minutes']:.2f}",
                            *["yes" if b["viable"][m] else "no" for m in WATCH_ACTION_MINUTES]])
    print(f"저장: {out_dir/'watch_band_breakeven_v3_1.csv'}")

    with open(out_dir / "threshold_curve_v3_1.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["threshold", "captured_failures", "failures_total", "capture_pct",
                    "inspect_asset_days", "inspect_per_day", "marginal_cost_x",
                    "ref_threshold", "cumulative_marginal_cost_x"])
        for r in curve:
            m = "" if r["marginal_cost"] is None else (
                "inf" if r["marginal_cost"] == float("inf") else f"{r['marginal_cost']:.2f}")
            c = "" if r["cumulative_marginal_cost"] is None else f"{r['cumulative_marginal_cost']:.2f}"
            w.writerow([f"{r['threshold']:.2f}", r["captured"], r["failures_total"],
                        f"{r['capture_pct']:.2f}", r["inspect_asset_days"],
                        f"{r['inspect_per_day']:.2f}", m, f"{r['ref_threshold']:.2f}", c])

    print(f"\n저장: {out_dir/'grade_remeasure_v3_1.json'}")
    print(f"저장: {out_dir/'threshold_curve_v3_1.csv'}")


if __name__ == "__main__":
    main()
