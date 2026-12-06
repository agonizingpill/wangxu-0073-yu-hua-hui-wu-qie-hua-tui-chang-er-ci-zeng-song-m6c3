"""本任务的具体候选单场景：同一批 LOT-SUN 余花、多家场馆、两班并发。

概率不是手填的：每家馆的“撑到闭馆”终点映射为承诺陈列终点，最早视觉确认
统一为 2026-12-01 12:00 UTC（退场 11:00 后一小时），训练样本与拟合调用
完全沿用 ``domain/seed.py`` 的 18 条观察（6 条右删失）和
``domain/weibull_appearance.remaining`` 的两参数 Weibull 条件生存公式。

题面没有另附候选表，这里按仓库 README 的世界把“同批余花”落成 8 束逐束标记
花束与两班候选名单；``venue_allocation.solve_pool`` 本身接受任意原始名单
JSON，更换名单无需改算法。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from domain import weibull_appearance as wb
from domain.venue_allocation import (
    THRESHOLD,
    VenueOrder,
    simulate_two_shifts,
    solve_pool,
)

# 与 backend/domain/seed.py 中 seed() 插入的 SUN-H-01..18 完全一致：
# 小时序列与右删失下标 {2,6,10,13,16,17}（六个观察终止时仍可陈列）。
TRIAL_HOURS = (14, 17, 20, 23, 24, 26, 28, 30, 32, 35, 36, 38, 41, 42, 44, 46, 48, 50)
CENSORED_INDEX = {2, 6, 10, 13, 16, 17}
TRIAL_ROWS = [
    {
        "ref": f"SUN-H-{i + 1:02}",
        "duration_hours": hour,
        "lost_display": i not in CENSORED_INDEX,
    }
    for i, hour in enumerate(TRIAL_HOURS)
]

LOT_CODE = "LOT-SUN"
LOT_VENUE = "Conference Sun Hall（松台 Sun Hall）"
CLEARED_AT = datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc)
ASSESSED_AT = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
START_HOURS = (ASSESSED_AT - CLEARED_AT).total_seconds() / 3600.0  # 1.0


def hours_after_clearance(moment: datetime) -> float:
    return (moment - CLEARED_AT).total_seconds() / 3600.0


def forecast_probability(closing_at: datetime) -> tuple[float, dict[str, float]]:
    """用仓库同一 Weibull 估计求 12:00 确认 -> 闭馆终点的条件可陈列概率。"""
    end_hours = hours_after_clearance(closing_at)
    shape, scale, probability, censored, digest = wb.remaining(
        TRIAL_ROWS, START_HOURS, end_hours
    )
    return probability, {
        "shape": shape,
        "scale_hours": scale,
        "start_hours": START_HOURS,
        "end_hours": end_hours,
        "censored_count": censored,
        "trial_count": len(TRIAL_ROWS),
        "training_digest": digest,
    }


@dataclass(frozen=True)
class BundleSpec:
    code: str
    stems: int
    note: str


# 同批 LOT-SUN（扶郎花 / 低温存放）逐束标记的 8 束可陈列花束；
# FL-01（10 枝）与 FL-02（6 枝）即 README 剧本中 12:00 分别确认外观的两束。
BUNDLES: tuple[BundleSpec, ...] = (
    BundleSpec("FL-01", 10, "README 剧本的 10 枝束，12:00 确认外观"),
    BundleSpec("FL-02", 6, "README 剧本的 6 枝束，12:00 确认外观"),
    BundleSpec("FL-03", 8, "同批逐束标记，12:00 确认外观"),
    BundleSpec("FL-04", 9, "同批逐束标记，12:00 确认外观"),
    BundleSpec("FL-05", 7, "同批逐束标记，12:00 确认外观"),
    BundleSpec("FL-06", 11, "同批逐束标记，12:00 确认外观"),
    BundleSpec("FL-07", 5, "同批逐束标记，12:00 确认外观"),
    BundleSpec("FL-08", 12, "同批逐束标记，12:00 确认外观"),
)

# 早班（主管汇总的候选单原批 BATCH-AM）：7 家场馆。
# 闭馆时刻按 UTC 给出；概率由 Weibull 实算，F/G 两家落在 .75 以下。
AM_ROSTER_SPEC: tuple[dict[str, Any], ...] = (
    {
        "venue": "VEN-SHELTER",
        "label": "社区前厅 SHELTER-REC",
        "closing_at": "2026-12-01T19:00:00+00:00",
        "bundles": ("FL-01", "FL-02"),
    },
    {
        "venue": "VEN-READING",
        "label": "松台阅读廊",
        "closing_at": "2026-12-01T22:00:00+00:00",
        "bundles": ("FL-01", "FL-03"),
    },
    {
        "venue": "VEN-CLINIC",
        "label": "松台社区卫生站",
        "closing_at": "2026-12-02T03:00:00+00:00",
        "bundles": ("FL-03", "FL-04"),
    },
    {
        "venue": "VEN-NIGHTREAD",
        "label": "松台夜读室",
        "closing_at": "2026-12-02T08:00:00+00:00",
        "bundles": ("FL-02", "FL-05"),
    },
    {
        "venue": "VEN-SENIOR",
        "label": "松台长者茶座",
        "closing_at": "2026-12-02T14:00:00+00:00",
        "bundles": ("FL-04", "FL-05", "FL-06"),
    },
    {
        "venue": "VEN-DUTY",
        "label": "松台夜班值班室",
        "closing_at": "2026-12-02T15:00:00+00:00",
        "bundles": ("FL-06", "FL-07"),
    },
    {
        "venue": "VEN-ARTS",
        "label": "松台艺术工坊",
        "closing_at": "2026-12-02T19:00:00+00:00",
        "bundles": ("FL-07", "FL-08"),
    },
)

# 晚班（BATCH-PM）同时提交的另一组候选单，与早班争用 FL-02/FL-03 等束。
PM_ROSTER_SPEC: tuple[dict[str, Any], ...] = (
    {
        "venue": "VEN-PM-LOBBY",
        "label": "晚班前厅补展台",
        "closing_at": "2026-12-01T23:00:00+00:00",
        "bundles": ("FL-02", "FL-08"),
    },
    {
        "venue": "VEN-PM-READ",
        "label": "晚班阅览角",
        "closing_at": "2026-12-02T03:00:00+00:00",
        "bundles": ("FL-03", "FL-05"),
    },
    {
        "venue": "VEN-PM-KIDS",
        "label": "松台亲子角",
        "closing_at": "2026-12-02T08:00:00+00:00",
        "bundles": ("FL-05", "FL-07"),
    },
    {
        "venue": "VEN-PM-TEA",
        "label": "晚班茶座",
        "closing_at": "2026-12-02T14:00:00+00:00",
        "bundles": ("FL-06", "FL-07"),
    },
    {
        "venue": "VEN-PM-GATE",
        "label": "晚班门岗",
        "closing_at": "2026-12-02T15:00:00+00:00",
        "bundles": ("FL-01",),
    },
)

AM_BATCH_ID = "BATCH-AM-20261201"
PM_BATCH_ID = "BATCH-PM-20261201"


def build_orders(spec: Sequence[dict[str, Any]]) -> tuple[VenueOrder, ...]:
    orders: list[VenueOrder] = []
    forecasts: list[dict[str, Any]] = []
    for row in spec:
        closing = datetime.fromisoformat(row["closing_at"])
        probability, model = forecast_probability(closing)
        orders.append(
            VenueOrder(
                venue=row["venue"],
                bundles=tuple(row["bundles"]),
                probability=probability,
                label=row.get("label", row["venue"]),
            )
        )
        forecasts.append(
            {
                "venue": row["venue"],
                "label": row.get("label", row["venue"]),
                "closing_at": row["closing_at"],
                "probability": round(probability, 6),
                **{k: (round(v, 6) if isinstance(v, float) else v) for k, v in model.items() if k != "training_digest"},
                "training_digest": model["training_digest"],
            }
        )
    return tuple(orders)


def build_scenario_report() -> dict[str, Any]:
    am_orders = build_orders(AM_ROSTER_SPEC)
    pm_orders = build_orders(PM_ROSTER_SPEC)
    am_result = solve_pool(am_orders, THRESHOLD)
    pm_result = solve_pool(pm_orders, THRESHOLD)
    race = simulate_two_shifts(
        AM_BATCH_ID, am_orders, PM_BATCH_ID, pm_orders, threshold=THRESHOLD
    )
    _, model0 = forecast_probability(datetime.fromisoformat(AM_ROSTER_SPEC[0]["closing_at"]))
    return {
        "title": "同批余花 · 多馆候选单配花结果",
        "generated_for_date": "2026-12-06",
        "lot": {
            "code": LOT_CODE,
            "venue": LOT_VENUE,
            "variety": "gerbera",
            "keeping": "cool",
            "cleared_at": CLEARED_AT.isoformat(),
            "assessed_at": ASSESSED_AT.isoformat(),
            "start_hours": START_HOURS,
        },
        "weibull_model": {
            "shape": round(model0["shape"], 6),
            "scale_hours": round(model0["scale_hours"], 6),
            "censored_count": model0["censored_count"],
            "trial_count": model0["trial_count"],
            "training_digest": model0["training_digest"],
            "formula": "p = exp(-((c/scale)^shape - (a/scale)^shape))，a=最早视觉确认相对退场小时，c=闭馆终点相对退场小时",
        },
        "threshold": THRESHOLD,
        "bundles": [asdict(b) for b in BUNDLES],
        "forecasts_am": [
            {
                "venue": o.venue,
                "label": o.label,
                "probability": round(o.probability, 6),
                "bundles": list(o.bundles),
            }
            for o in am_orders
        ],
        "forecasts_pm": [
            {
                "venue": o.venue,
                "label": o.label,
                "probability": round(o.probability, 6),
                "bundles": list(o.bundles),
            }
            for o in pm_orders
        ],
        "am_pool": am_result.to_report(),
        "pm_pool": pm_result.to_report(),
        "two_shift_race": race,
    }


def render_markdown(report: dict[str, Any]) -> str:
    am = report["am_pool"]["recommended"]
    lines: list[str] = []
    lines.append("# 余花同批配花 · 预留结果")
    lines.append("")
    lines.append(
        f"模型：仓库自带 18 条 gerbera/cool 样本 Weibull（6 条右删失），"
        f"shape={report['weibull_model']['shape']:.4f}、"
        f"scale={report['weibull_model']['scale_hours']:.4f} h；"
        f"概率门槛 p ≥ {report['threshold']}（低于即排除）。"
    )
    lines.append("")
    lines.append("## 一、原批候选单合并配花（主管汇总名单 BATCH-AM）")
    lines.append("")
    lines.append("| 场馆 | 概率（撑到闭馆） | 预留整单花束 |")
    lines.append("| --- | --- | --- |")
    for v in am["allocated_venues"]:
        lines.append(
            f"| {v['label']}（`{v['venue']}`） | {v['probability']:.4f} | "
            f"{', '.join('`' + b + '`' for b in v['bundles'])} |"
        )
    lines.append("")
    lines.append(
        f"**获配馆数：{am['allocated_count']}；获配馆最低概率：{am['min_probability']:.4f}。**"
    )
    lines.append("")
    lines.append("被门槛排除的场馆：")
    for e in report["am_pool"]["excluded_venues"]:
        lines.append(f"- {e['label']}（`{e['venue']}`）p={e['probability']:.4f} < 0.75，排除")
    lines.append("")
    lines.append("Pareto 前沿（数量 vs 最低概率，均为非支配配法）：")
    for f in report["am_pool"]["pareto_frontier"]:
        lines.append(
            f"- {f['count']} 馆、最低 p={f['min_probability']:.4f}："
            f"{', '.join(f['venues'])}"
        )
    lines.append("")
    race = report["two_shift_race"]["shifts"]
    lines.append("## 二、两班并发争束与余花重配")
    lines.append("")
    amr = race["am"]
    pmr = race["pm"]
    am_venues = "、".join(f"`{v}`" for v in amr["retry"]["granted_venues"])
    pm_venues = "、".join(f"`{v}`" for v in pmr["retry"]["granted_venues"])
    lines.append(
        f"- 早班 `{AM_BATCH_ID}` 先原子落账，原方案获配：{am_venues}。"
    )
    lines.append(
        f"- 晚班 `{PM_BATCH_ID}` 原最优方案与早班争抢 "
        f"{', '.join('`' + b + '`' for b in pmr['contested_bundles'])}；"
        f"整批原子失败、不占花，随即按余花重配。"
    )
    if pmr["residual_replan"]:
        rv = pmr["residual_replan"]["recommended"]
        lines.append(
            "- 晚班余花重配结果："
            + (
                ", ".join(
                    f"{v['label']}（`{v['venue']}`, p={v['probability']:.4f}）"
                    for v in rv["allocated_venues"]
                )
                if rv["allocated_venues"]
                else "余花中已无任何整单可满足，晚班本轮落空"
            )
            + "。"
        )
    lines.append("")
    lines.append("最终花束归属（一束一家）：")
    for bundle, owner in sorted(report["two_shift_race"]["final_claims"].items()):
        lines.append(f"- `{bundle}` → `{owner}`")
    lines.append(
        "未被预留：" + ", ".join(f"`{b}`" for b in report["two_shift_race"]["unclaimed_bundles"])
    )
    lines.append("")
    lines.append("## 三、原批重试幂等")
    lines.append("")
    lines.append(
        f"- 早班重试：replayed={amr['retry']['replayed']}，"
        f"答复仍为 {am_venues}，占花不变。"
    )
    lines.append(
        f"- 晚班重试原批：replayed={pmr['retry']['replayed']}，"
        f"同一记录返回 {pm_venues}，"
        f"未按最初冲突方案重复占花（same_record={pmr['retry']['same_record_as_first']}）。"
    )
    lines.append("")
    lines.append(
        "算法与离线测试：`backend/domain/venue_allocation.py`、"
        "`backend/tests/test_venue_allocation.py`；"
        "更换候选名单可用 `python -m domain.venue_allocation --roster roster.json`。"
    )
    return "\n".join(lines) + "\n"


def main() -> int:
    report = build_scenario_report()
    out_dir = Path(__file__).resolve().parents[2]
    (out_dir / "venue_allocation_result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (out_dir / "ALLOCATION_RESULT.md").write_text(render_markdown(report), encoding="utf-8")
    print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
