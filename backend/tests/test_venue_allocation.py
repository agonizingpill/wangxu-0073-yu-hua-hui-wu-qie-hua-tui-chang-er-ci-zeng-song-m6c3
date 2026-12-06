"""多馆候选单配花规则的离线测试：无需 PostgreSQL/Redis。

覆盖：.75 门槛边界、整单与一束一家、数量优先+最低概率的字典序选优、
Pareto 支配/前沿、与暴力枚举一致、账本并发原子占束、争束后余花重配、
原批重试幂等，以及仓库 Weibull 模型驱动的本任务具体结果。
"""
from __future__ import annotations

import itertools
import json
import threading

import pytest

from domain import venue_allocation as va
from domain.venue_allocation import (
    BundleContention,
    BundleLedger,
    VenueOrder,
    enumerate_allocations,
    simulate_two_shifts,
    solve_pool,
)
from domain import venue_scenario as vs


def order(venue: str, bundles, probability: float, label: str = "") -> VenueOrder:
    return VenueOrder(venue=venue, bundles=tuple(bundles), probability=probability, label=label or venue)


# ---------------------------------------------------------------------------
# 门槛
# ---------------------------------------------------------------------------

def test_threshold_boundary_matches_reserve_rule():
    assert va.passes_threshold(order("OK", ["b1"], 0.75)) is True
    assert va.passes_threshold(order("JUST-BELOW", ["b1"], 0.7499999)) is False
    result = solve_pool([order("EDGE", ["b1"], 0.75), order("LOW", ["b2"], 0.74)])
    assert [o.venue for o in result.eligible] == ["EDGE"]
    assert [o.venue for o in result.excluded] == ["LOW"]


# ---------------------------------------------------------------------------
# 经典 C5 冲突环：最大可配馆数=2，最优最低概率组合为 A+C
# ---------------------------------------------------------------------------

def c5_roster():
    # 冲突图是五环 A-B-C-E-D-A（相邻馆共用一束）
    return [
        order("A", ["b1", "b2"], 0.99),
        order("B", ["b1", "b3"], 0.95),
        order("C", ["b3", "b4"], 0.90),
        order("D", ["b2", "b5"], 0.80),
        order("E", ["b4", "b5", "b6"], 0.76),
        order("F-LOW", ["b6", "b7"], 0.70),  # 门槛外
    ]


def test_c5_recommended_is_max_count_then_max_min():
    result = solve_pool(c5_roster())
    assert {o.venue for o in result.recommended.selected} == {"A", "C"}
    assert result.recommended.count == 2
    assert result.recommended.min_probability == pytest.approx(0.90)
    # 被门槛排除的 F 不参与
    assert [o.venue for o in result.excluded] == ["F-LOW"]


def test_pareto_frontier_contains_tradeoff_points():
    result = solve_pool(c5_roster())
    objectives = {(a.count, round(a.min_probability, 6)) for a in result.frontier}
    # 数量优先选出的 (2, .90)，以及高最低概率的单馆前沿点 (1, .99)
    assert (2, 0.9) in objectives
    assert (1, 0.99) in objectives
    # 前沿中任何两点互不支配
    for x, y in itertools.combinations(result.frontier, 2):
        assert not va.dominates(x, y) and not va.dominates(y, x)


def test_count_has_priority_over_higher_min():
    # C5 中单馆 A 的最低概率 .99 高于推荐双馆 AC 的 .90，
    # 但题面首要目标是“更多场馆”，故推荐仍是两馆 AC（且 AC 非支配）。
    result = solve_pool(c5_roster())
    assert result.recommended.count == 2
    assert all(a.count <= 2 for a in enumerate_allocations(result.eligible))


# ---------------------------------------------------------------------------
# 整单、唯一束、与暴力枚举一致
# ---------------------------------------------------------------------------

def test_whole_orders_and_unique_bundle_ownership():
    result = solve_pool(c5_roster())
    granted = result.recommended
    claimed = list(granted.bundles)
    assert len(claimed) == len(set(claimed))  # 一束只归一家
    # 每馆都拿到完整候选单
    for o in granted.selected:
        assert set(o.bundles) <= set(claimed)


@pytest.mark.parametrize("seed", [1, 2, 3, 42])
def test_solver_matches_bruteforce(seed):
    import random

    rng = random.Random(seed)
    bundle_pool = [f"x{i}" for i in range(rng.randint(3, 7))]
    roster = []
    for vi in range(rng.randint(1, 8)):
        k = rng.randint(1, 3)
        bundles = tuple(rng.sample(bundle_pool, min(k, len(bundle_pool))))
        p = rng.choice([0.6, 0.74, 0.75, 0.82, 0.9, 0.97, 1.0])
        roster.append(order(f"V{vi}", bundles, p))

    result = solve_pool(roster)
    eligible, _ = va.filter_eligible(roster)

    if not eligible:
        assert result.recommended.count == 0
        return

    best_key = None
    best_venues = None
    n = len(eligible)
    for mask in range(1, 1 << n):
        chosen = [eligible[i] for i in range(n) if mask >> i & 1]
        used: set[str] = set()
        ok = True
        for o in chosen:
            if used & set(o.bundles):
                ok = False
                break
            used.update(o.bundles)
        if not ok:
            continue
        key = (len(chosen), min(o.probability for o in chosen))
        if best_key is None or key > best_key:
            best_key = key
            best_venues = {o.venue for o in chosen}

    assert result.recommended.objective() == (best_key[0], pytest.approx(best_key[1]))
    assert {o.venue for o in result.recommended.selected} == best_venues


def test_duplicate_bundle_inside_order_rejected():
    with pytest.raises(va.AllocationError):
        VenueOrder(venue="BAD", bundles=("b1", "b1"), probability=0.9)


# ---------------------------------------------------------------------------
# 账本：并发、争束、幂等
# ---------------------------------------------------------------------------

def test_ledger_commit_is_atomic_and_idempotent():
    ledger = BundleLedger()
    plan_a = solve_pool([order("A", ["b1", "b2"], 0.9)]).recommended
    rec1, replayed1 = ledger.commit("BATCH-A", plan_a)
    assert replayed1 is False
    assert ledger.claimed_bundles == ("b1", "b2")

    # 同批重试：返回同一记录，不重复占花
    rec_again, replayed2 = ledger.commit("BATCH-A", plan_a)
    assert replayed2 is True
    assert rec_again is rec1
    assert ledger.claimed_bundles == ("b1", "b2")

    # 他批争用 b2：整批失败且不留下任何占用
    plan_b = va.Allocation((order("B", ["b2", "b3"], 0.8),))
    with pytest.raises(BundleContention) as exc:
        ledger.commit("BATCH-B", plan_b)
    assert exc.value.contested == ("b2",)
    assert ledger.committed("BATCH-B") is None
    assert ledger.owner_of("b3") is None
    assert ledger.owner_of("b2") == "BATCH-A"


def test_commit_or_reallocate_on_residual():
    ledger = BundleLedger()
    # 早班先占 {b1,b2}
    am = va.Allocation((order("AM", ["b1", "b2"], 0.95),))
    ledger.commit("AM", am)
    # 晚班名单：原最优想用 {b2,b3}（冲突），余花里只剩 {b3,b4} 的馆可配
    pm_roster = [
        order("PM-X", ["b2", "b3"], 0.95),   # 触及已占 b2，重配时剔除
        order("PM-Y", ["b3", "b4"], 0.88),   # 整单在余花中，获配
        order("PM-Z", ["b4"], 0.76),         # 与 Y 争 b4，概率更低被淘汰
    ]
    rec, replayed, residual = ledger.commit_or_reallocate("PM", pm_roster)
    assert replayed is False
    assert rec.reallocated is True
    assert [o.venue for o in rec.allocation.selected] == ["PM-Y"]
    assert rec.allocation.bundles == ("b3", "b4")
    assert ledger.claimed_bundles == ("b1", "b2", "b3", "b4")

    # 原批重试：幂等返回余花重配记录，不再按原方案占 b2
    rec2, replayed2, _ = ledger.commit_or_reallocate("PM", pm_roster)
    assert replayed2 is True
    assert rec2 is rec
    assert ledger.claimed_bundles == ("b1", "b2", "b3", "b4")


def test_threaded_concurrent_commit_each_bundle_once():
    ledger = BundleLedger()
    barrier = threading.Barrier(8)
    outcomes: list[bool] = []
    errors: list[BundleContention] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        barrier.wait()
        plan = va.Allocation((order(f"T{i}", ["shared-1", "shared-2"], 0.9),))
        try:
            _, replayed = ledger.commit(f"T-{i}", plan)
            with lock:
                outcomes.append(replayed)
        except BundleContention as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 恰好一个批次落账成功，其余 7 个争束失败；每束只有一个 owner
    assert len(outcomes) == 1
    assert len(errors) == 7
    assert ledger.claimed_bundles == ("shared-1", "shared-2")
    owners = [ledger.owner_of(b) for b in ("shared-1", "shared-2")]
    assert owners[0] == owners[1]


# ---------------------------------------------------------------------------
# 两班端到端演练（题面最后两句）
# ---------------------------------------------------------------------------

def test_simulate_two_shifts_invariants_and_result():
    report = simulate_two_shifts(
        vs.AM_BATCH_ID, vs.build_orders(vs.AM_ROSTER_SPEC),
        vs.PM_BATCH_ID, vs.build_orders(vs.PM_ROSTER_SPEC),
    )
    claims = report["final_claims"]
    # 每束至多一个批次（字典键即花束，值为归属批次）
    assert len(claims) == len(report["claimed_bundles"])
    assert set(claims.values()) <= {vs.AM_BATCH_ID, vs.PM_BATCH_ID}
    # 早班原批结果：SHELTER + CLINIC
    am_venues = report["shifts"]["am"]["committed"]["allocation"]["allocated_venues"]
    assert {v["venue"] for v in am_venues} == {"VEN-SHELTER", "VEN-CLINIC"}
    # 晚班原方案争 FL-02/FL-03，余花重配到 VEN-PM-KIDS
    pm = report["shifts"]["pm"]
    assert set(pm["contested_bundles"]) == {"FL-02", "FL-03"}
    pm_venues = pm["committed"]["allocation"]["allocated_venues"]
    assert [v["venue"] for v in pm_venues] == ["VEN-PM-KIDS"]
    assert pm["retry"]["replayed"] is True
    assert pm["retry"]["same_record_as_first"] is True
    assert report["shifts"]["am"]["retry"]["replayed"] is True
    # 终态占束不重叠
    assert claims["FL-01"] == vs.AM_BATCH_ID
    assert claims["FL-04"] == vs.AM_BATCH_ID
    assert claims["FL-05"] == vs.PM_BATCH_ID
    assert claims["FL-07"] == vs.PM_BATCH_ID


def test_identical_roster_second_shift_gets_empty_residual():
    # 字面情形：两班提交完全相同的原名单；先到者拿最优 {A,C} 占 FL-01..04，
    # 后到者按余花重配时没有任何整单仍完整 -> 落空，但重试幂等。
    orders = vs.build_orders(vs.AM_ROSTER_SPEC)
    report = simulate_two_shifts("SHIFT-1", orders, "SHIFT-2", orders)
    pm = report["shifts"]["pm"]
    assert pm["contested_bundles"]  # 必有争抢
    assert pm["committed"]["allocation"]["allocated_count"] == 0
    assert pm["retry"]["replayed"] is True


# ---------------------------------------------------------------------------
# Weibull 模型与本任务具体概率锚点
# ---------------------------------------------------------------------------

def test_weibull_canonical_window_matches_project_estimator():
    p, model = vs.forecast_probability(
        __import__("datetime").datetime(2026, 12, 1, 19, 0, tzinfo=__import__("datetime").timezone.utc)
    )
    assert model["trial_count"] == 18
    assert model["censored_count"] == 6
    assert model["shape"] == pytest.approx(3.0508, abs=1e-3)
    assert model["scale_hours"] == pytest.approx(41.3009, abs=1e-2)
    # README 剧本：12:00 确认 -> 19:00 陈列终点（相对 11:00 退场为 1h->8h）
    assert p == pytest.approx(0.993348, abs=1e-4)
    assert p >= 0.75


def test_scenario_report_pinned_answer_and_excluded():
    report = vs.build_scenario_report()
    am = report["am_pool"]
    assert [v["venue"] for v in am["recommended"]["allocated_venues"]] == [
        "VEN-CLINIC",
        "VEN-SHELTER",
    ]
    probs = {v["venue"]: v["probability"] for v in am["recommended"]["allocated_venues"]}
    assert probs["VEN-SHELTER"] == pytest.approx(0.993348, abs=1e-3)
    assert probs["VEN-CLINIC"] == pytest.approx(0.9461, abs=2e-3)
    excluded = {e["venue"]: e["probability"] for e in am["excluded_venues"]}
    assert excluded["VEN-DUTY"] < 0.75 and excluded["VEN-DUTY"] == pytest.approx(0.7368, abs=2e-3)
    assert excluded["VEN-ARTS"] == pytest.approx(0.6318, abs=2e-3)
    # 生成的 Markdown 报告包含答案与幂等结论
    md = vs.render_markdown(report)
    assert "VEN-SHELTER" in md and "0.9933" in md and "幂等" in md


# ---------------------------------------------------------------------------
# CLI 读取任意原始名单 JSON
# ---------------------------------------------------------------------------

def test_cli_roster_json(tmp_path, capsys):
    roster = tmp_path / "roster.json"
    roster.write_text(
        '{"threshold": 0.75, "orders": ['
        '{"venue":"X1","label":"馆一","bundles":["a","b"],"probability":0.91},'
        '{"venue":"X2","label":"馆二","bundles":["b","c"],"probability":0.88},'
        '{"venue":"X3","label":"馆三","bundles":["d"],"probability":0.7}'
        ']}',
        encoding="utf-8",
    )
    rc = va.main(["--roster", str(roster)])
    out = capsys.readouterr().out
    assert rc == 0
    parsed = json.loads(out)
    assert [v["venue"] for v in parsed["recommended"]["allocated_venues"]] == ["X1"]
    assert [e["venue"] for e in parsed["excluded_venues"]] == ["X3"]
