"""
발표용 차트 1장 — 관찰 등급이 성립하는지.

곡선은 하나, 결론도 하나.

X 축은 **관찰 등급의 하한**이다. 알람 경계는 고정하고, 그 아래로 관찰 등급을
어디까지 넓힐지를 움직인다. Y 는 그 밴드의 누적 한계비용 —
"알람 대비 고장 1건 더 잡는 데 드는 점검 설비-일".

기준이 되는 알람 경계는 `--alarm-boundary` 로 고른다.

  0.75  현재 구현이 낼 수 있는 값. `STATUS_MAP` 이 critical 을 알람으로 옮긴다.
        **기본값이자 발표용.**
  0.90  손익 분석이 지시하는 값. 쓰려면 `failure_probability` 를 직접 임계
        처리해야 하고, 그러면 result_artifact.jsonl 100건에 p>=0.90 이 0건이라
        리포트 알람이 0대가 된다. 부록용.

기준점을 무엇으로 두느냐가 결론을 뒤집는다. 그래서 제목과 축에 기준점을 적는다.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.font_manager as fm  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

# ── 팔레트 (dataviz references/palette.md · light) ────────────────────────
SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_2 = "#52514e"
MUTED = "#898781"
GRID = "#e1e0d9"
AXIS = "#c3c2b7"
SERIES_1 = "#2a78d6"   # 곡선
WATCH_C = "#eb6834"    # 관찰 손익분기선
ALARM_C = "#d03b3b"    # 알람 손익분기선
BAND_OK = "#cde2fb"    # 성립 구간 음영
BLOCK = "#f0efec"      # 이미 알람인 구간

for p in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",):
    if Path(p).exists():
        fm.fontManager.addfont(p)
plt.rcParams["font.family"] = ["Noto Sans CJK JP", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

X_LO, X_HI = 0.40, 0.90   # 스펙 격자


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="out")
    ap.add_argument("--alarm-boundary", type=float, default=0.75)
    ap.add_argument("--suffix", default="")
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    alarm = args.alarm_boundary

    meta = json.loads((out_dir / "grade_remeasure_v3_1.json").read_text())
    A = meta["assumptions"]
    be = {int(k): v for k, v in A["breakeven_multiples"].items()}
    alarm_ratio = A["alarm_breakeven_ratio"]
    alarm_diff = A["alarm_breakeven_difference"]
    impl = A["model_status_cuts"]["critical"]
    is_impl = abs(alarm - impl) < 1e-9

    rows = [r for r in csv.DictReader(open(out_dir / "watch_band_breakeven_v3_1.csv"))
            if abs(float(r["alarm_threshold"]) - alarm) < 1e-9
            and X_LO - 1e-9 <= float(r["watch_lower_bound"]) <= X_HI]
    rows.sort(key=lambda r: -float(r["watch_lower_bound"]))
    xs = [float(r["watch_lower_bound"]) for r in rows]
    ys = [float(r["cumulative_marginal_cost_x"]) for r in rows]

    # 손익분기선 아래로 내려가는 구간 = 관찰이 성립하는 구간
    viable = {m: [x for x, y in zip(xs, ys) if y <= be[m]] for m in be}
    any_viable = any(viable[m] for m in be)

    fig, ax = plt.subplots(figsize=(12.2, 7.0), dpi=200)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    fig.subplots_adjust(left=0.085, right=0.985, top=0.775, bottom=0.175)
    LBL_X = 0.406

    # ── 알람이 이미 차지한 구간 ───────────────────────────────────────────
    ax.axvspan(alarm, X_HI + 0.02, color=BLOCK, lw=0, zorder=0)
    ax.axvline(alarm, color=MUTED, lw=1.4, zorder=1)
    ax.text((alarm + X_HI) / 2 + 0.01, 470,
            f"이미 알람 등급\n(경계 {alarm:.2f})", color=INK_2, fontsize=10.5,
            ha="center", va="center", linespacing=1.5, fontweight="bold")

    # ── 성립 구간 음영 ────────────────────────────────────────────────────
    if any_viable:
        widest = max((m for m in be if viable[m]), key=lambda m: len(viable[m]))
        ax.axvspan(min(viable[widest]), alarm, color=BAND_OK, alpha=0.5, lw=0, zorder=0)

    # ── 손익분기 가로선 ───────────────────────────────────────────────────
    dashes = {3: (1, 0), 5: (6, 3), 10: (2, 2)}
    for m in sorted(be, reverse=True):
        ax.axhline(be[m], color=WATCH_C, lw=1.7, dashes=dashes[m], zorder=2)
        ax.text(LBL_X, be[m] * 1.07, f"관찰 손익분기 · 조치 {m}분 = {be[m]:.1f}배",
                color=WATCH_C, fontsize=10, va="bottom", ha="right", zorder=5)
    for val, dash in ((alarm_ratio, (6, 3)), (alarm_diff, (2, 2))):
        ax.axhline(val, color=ALARM_C, lw=1.7, dashes=dash, zorder=2)
    ax.text(LBL_X, alarm_ratio * 1.12,
            f"알람 손익분기 {alarm_diff:.1f}~{alarm_ratio:.1f}배",
            color=ALARM_C, fontsize=10, va="bottom", ha="right", zorder=5)

    # ── 곡선 ──────────────────────────────────────────────────────────────
    ax.plot(xs, ys, color=SERIES_1, lw=2.2, marker="o", ms=6,
            mfc=SERIES_1, mec=SURFACE, mew=1.6, zorder=4)

    # ── 최저점 강조 ───────────────────────────────────────────────────────
    lo_i = min(range(len(ys)), key=lambda i: ys[i])
    lo_x, lo_y = xs[lo_i], ys[lo_i]
    ax.plot([lo_x], [lo_y], marker="o", ms=13, mfc="none", mec=SERIES_1,
            mew=2.4, zorder=6)

    if not any_viable:
        # 곡선 최저점과 가장 너그러운 손익분기선 사이의 거리를 그려 보인다
        gen = max(be, key=lambda m: be[m])
        ax.annotate("", xy=(lo_x, be[gen]), xytext=(lo_x, lo_y),
                    arrowprops=dict(arrowstyle="<->", color=INK_2, lw=1.5,
                                    shrinkA=8, shrinkB=3), zorder=6)
        ax.text(lo_x - 0.008, (lo_y * be[gen]) ** 0.5,
                f"{lo_y / be[gen]:.1f}배 모자란다", color=INK, fontsize=11,
                fontweight="bold", ha="left", va="center", zorder=7)
        ax.text(lo_x + 0.004, lo_y * 1.22,
                f"곡선 최저 {lo_y:.0f}배 (하한 {lo_x:.2f})",
                color=SERIES_1, fontsize=10.5, fontweight="bold",
                ha="right", va="bottom", zorder=6)

    verdict = (f"관찰 성립 구간 {min(viable[max((m for m in be if viable[m]), key=lambda m: len(viable[m]))]):.2f}–{alarm:.2f}"
               if any_viable else "관찰 성립 구간 없음")
    # 결론 상자는 비어 있는 곳에 둔다. 성립할 때와 아닐 때 곡선 위치가 달라서
    # 자리도 달라진다 — 불성립이면 곡선과 손익분기선 사이, 성립이면 그 아래.
    vc = SERIES_1 if any_viable else ALARM_C
    if any_viable:
        vx, vy, vha = (min(viable[widest]) + alarm) / 2, 17.0, "center"
    else:
        vx, vy, vha = 0.435, 172, "right"
    ax.text(vx, vy, verdict, fontsize=15, fontweight="bold",
            color=vc, ha=vha, va="center", zorder=7,
            bbox=dict(boxstyle="round,pad=0.5", fc=SURFACE, ec=vc, lw=1.6))

    # ── 축 ────────────────────────────────────────────────────────────────
    ax.set_yscale("log")
    ax.set_xlim(X_LO - 0.012, X_HI + 0.02)
    ax.set_ylim(6.2, 700)
    ax.invert_xaxis()
    ax.set_xticks([round(X_HI - 0.05 * i, 2) for i in range(11)])
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}배"))
    ax.set_xlabel("관찰 등급의 하한 (왼쪽 → 오른쪽 = 관찰 등급을 넓히는 방향)",
                  fontsize=10.5, color=INK_2)
    ax.set_ylabel("한계비용 (점검 설비-일 / 고장 1건, 로그)", fontsize=10.5, color=INK_2)
    ax.grid(True, which="major", color=GRID, lw=0.8, zorder=0)
    ax.grid(True, which="minor", color=GRID, lw=0.4, alpha=0.6, zorder=0)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(AXIS)
    ax.tick_params(colors=MUTED, labelsize=9.5)

    head = ("관찰 등급은 현재 구현에서 성립하지 않는다"
            if (is_impl and not any_viable) else
            f"관찰 등급 — 알람 경계 {alarm:.2f} 기준")
    fig.text(0.085, 0.955, head, fontsize=16, fontweight="bold",
             color=INK, ha="left", va="top")
    fig.text(
        0.085, 0.903,
        f"한계비용 = 알람 경계 {alarm:.2f} 대비 추가 점검 설비-일 ÷ 추가 포착 고장   ·   "
        f"canonical v3.1 · 68,208행 · 고장 76건 · 관측 28.71일\n"
        f"가정: 돌발 정비 {A['unplanned_maintenance_hours']}h · 계획 정비 "
        f"{A['planned_maintenance_hours']}h · 관찰 조치 검출률 "
        f"{A['watch_detection_rate']:.1f}(상한)   —   전부 가정값, 공개 데이터셋이라 현장 SOP 없음",
        fontsize=10, color=MUTED, ha="left", va="top", linespacing=1.5)

    if is_impl:
        foot = ("하한을 0.20까지 내려도 318배로 나아지지 않는다.\n"
                "참고 · 알람 경계를 0.90으로 올리면 0.75~0.90 구간이 관찰로 열려 25~76배가 되지만, "
                "result_artifact.jsonl 100건에 p≥0.90이 0건이라 리포트 알람이 0대가 된다.")
    else:
        foot = (f"참고 · 이 경계는 result_artifact.jsonl 100건에 p≥{alarm:.2f}가 0건이라 "
                f"리포트 알람이 0대가 된다.\n현재 구현이 낼 수 있는 경계는 {impl:.2f}이다.")
    fig.text(0.085, 0.012, foot, fontsize=9.5, color=INK_2, ha="left", va="bottom",
             linespacing=1.5)

    png = out_dir / f"watch_grade_viability_v3_1{args.suffix}.png"
    fig.savefig(png, facecolor=SURFACE)
    print(f"저장: {png}")
    print(f"  알람 경계 {alarm:.2f} · 곡선 최저 {min(ys):.1f}배 (하한 {xs[ys.index(min(ys))]:.2f})")
    print(f"  성립: {({m: (round(min(v), 2) if v else None) for m, v in viable.items()})}")


if __name__ == "__main__":
    main()
