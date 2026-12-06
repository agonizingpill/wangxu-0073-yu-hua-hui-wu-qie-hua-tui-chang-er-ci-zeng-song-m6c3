"""多馆候选单同批配花：整单预留、一束一家、概率门槛与 Pareto 选优。

题面规则（与 ``domain/collection_desk.py`` 的 ``.75`` 预留门槛、
``domain/weibull_appearance.py`` 的条件可陈列概率、
``migrations/020_allocation_and_pickup.sql`` 的 ``reserved_bundles.bundle``
唯一约束保持同一语义）：

1. 每家场馆最多提交一单候选单；候选单是一个**整单**，要么整单预留，要么不配。
2. 每束物理花束最多归一家场馆（候选单之间的花束集合必须两两不相交）。
3. 撑到闭馆的预测概率 ``p < 0.75`` 的场馆直接排除（``p == 0.75`` 保留，
   与 ``collection_desk.reserve`` 的 ``probability < .75`` 判断一致）。
4. 目标有两头：获配场馆数 ``k`` 越多越好；获配馆中的最低概率 ``m`` 越高越好。
   选优按题面语序采用字典序：先最大化 ``k``，再在 ``k`` 最大的配法里最大化 ``m``。
   该最优点必在 Pareto 前沿上：任何“``k`` 与 ``m`` 两头都不吃亏且一头更好”的
   配法都不存在，否则当前配法应被淘汰。
5. 两班并发提交争同一束花时，预留提交在账本上原子占束；先提交者得，
   落空班按**余花**重跑同一配花器（整单仍须全部落在余花中）。
6. 同一原批编号的重试幂等：已落账的原批只返回原名单的答复，不重复占花。

核心选优与账本只用标准库，可离线单测；概率既可直接传入（模型已评分），
也可由 ``domain.venue_scenario`` 用仓库自带 Weibull 拟合算出。
"""
from __future__ import annotations

import argparse
import json
import threading
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

THRESHOLD = 0.75


class AllocationError(ValueError):
    """配花输入或状态不合法。"""


class BundleContention(AllocationError):
    """并发提交争抢已被占用的花束。"""

    def __init__(self, batch_id: str, contested: Sequence[str]):
        self.batch_id = batch_id
        self.contested = tuple(sorted(contested))
        super().__init__(
            f"批次 {batch_id} 与已预留花束冲突：{', '.join(self.contested)}"
        )


@dataclass(frozen=True)
class VenueOrder:
    """一家场馆的一张候选单（整单）。

    ``bundles`` 为该单要求的逐束代码（不是枝数任选）；``probability`` 为
    该单从最早视觉确认到场馆闭馆（承诺陈列终点）的条件可陈列概率。
    """

    venue: str
    bundles: tuple[str, ...]
    probability: float
    label: str = ""

    def __post_init__(self) -> None:
        if not self.venue:
            raise AllocationError("场馆代码不能为空")
        if not self.bundles:
            raise AllocationError(f"场馆 {self.venue} 的候选单至少包含一束花")
        if len(set(self.bundles)) != len(self.bundles):
            raise AllocationError(f"场馆 {self.venue} 的候选单内花束重复")
        if not 0.0 <= float(self.probability) <= 1.0:
            raise AllocationError(f"场馆 {self.venue} 的概率超出 [0,1]")

    @property
    def min_probability(self) -> float:
        return float(self.probability)


@dataclass(frozen=True)
class Allocation:
    """一套完整预留方案：被选场馆及其整单花束。"""

    selected: tuple[VenueOrder, ...]

    @property
    def count(self) -> int:
        return len(self.selected)

    @property
    def bundles(self) -> tuple[str, ...]:
        out: list[str] = []
        for order in self.selected:
            out.extend(order.bundles)
        return tuple(sorted(out))

    @property
    def probability_by_venue(self) -> dict[str, float]:
        return {o.venue: float(o.probability) for o in self.selected}

    @property
    def min_probability(self) -> float | None:
        if not self.selected:
            return None
        return min(float(o.probability) for o in self.selected)

    def objective(self) -> tuple[int, float]:
        """字典序目标键 ``(获配馆数, 最低概率)``，两者均越大越好。"""
        return (self.count, self.min_probability if self.min_probability is not None else -1.0)

    def to_report(self) -> dict[str, Any]:
        return {
            "allocated_venues": [
                {
                    "venue": o.venue,
                    "label": o.label or o.venue,
                    "probability": round(float(o.probability), 6),
                    "bundles": list(o.bundles),
                }
                for o in sorted(self.selected, key=lambda o: o.venue)
            ],
            "allocated_count": self.count,
            "min_probability": (
                round(self.min_probability, 6) if self.min_probability is not None else None
            ),
            "reserved_bundles": list(self.bundles),
        }


@dataclass
class PoolResult:
    """一个候选池的配花结果。"""

    threshold: float
    eligible: tuple[VenueOrder, ...]
    excluded: tuple[VenueOrder, ...]
    recommended: Allocation
    # 与推荐同目标键的全部最优配法（确定性测试/审计用）
    best_alternatives: tuple[Allocation, ...]
    # Pareto 前沿上每个非支配目标点的代表配法（按 (k,m) 降序）
    frontier: tuple[Allocation, ...]

    def to_report(self) -> dict[str, Any]:
        return {
            "threshold": self.threshold,
            "excluded_venues": [
                {
                    "venue": o.venue,
                    "label": o.label or o.venue,
                    "probability": round(float(o.probability), 6),
                    "reason": f"probability < {self.threshold}",
                }
                for o in self.excluded
            ],
            "eligible_venues": [o.venue for o in self.eligible],
            "recommended": self.recommended.to_report(),
            "pareto_frontier": [
                {
                    "count": a.count,
                    "min_probability": round(a.min_probability, 6) if a.min_probability is not None else None,
                    "venues": [o.venue for o in a.selected],
                }
                for a in self.frontier
            ],
            "best_alternatives": [
                [o.venue for o in a.selected] for a in self.best_alternatives
            ],
        }


def passes_threshold(order: VenueOrder, threshold: float = THRESHOLD) -> bool:
    # 与 collection_desk.reserve 相同：严格低于 .75 才拒绝。
    return float(order.probability) >= threshold


def filter_eligible(
    orders: Sequence[VenueOrder], threshold: float = THRESHOLD
) -> tuple[tuple[VenueOrder, ...], tuple[VenueOrder, ...]]:
    eligible = tuple(o for o in orders if passes_threshold(o, threshold))
    excluded = tuple(o for o in orders if not passes_threshold(o, threshold))
    return eligible, excluded


def _bundle_masks(orders: Sequence[VenueOrder]) -> tuple[list[int], dict[str, int]]:
    index: dict[str, int] = {}
    for order in orders:
        for bundle in order.bundles:
            if bundle not in index:
                index[bundle] = len(index)
    masks: list[int] = []
    for order in orders:
        mask = 0
        for bundle in order.bundles:
            mask |= 1 << index[bundle]
        masks.append(mask)
    return masks, index


def enumerate_allocations(orders: Sequence[VenueOrder]) -> list[Allocation]:
    """精确枚举所有花束互不相交的场馆子集（整单选择）。

    题面为小规模候选名单（“几家场馆”），位掩码 DFS 给出可证明的全量结果，
    便于核对 Pareto 前沿与平局；复杂度 O(2^n · n)。
    """
    orders = tuple(orders)
    if not orders:
        return [Allocation(())]
    masks, _ = _bundle_masks(orders)
    found: list[Allocation] = []
    chosen: list[int] = []

    def dfs(i: int, used_mask: int) -> None:
        if i == len(orders):
            if chosen:
                found.append(Allocation(tuple(orders[j] for j in chosen)))
            return
        # 不选第 i 家
        dfs(i + 1, used_mask)
        # 选第 i 家：其整单花束必须与已选无交集
        if masks[i] & used_mask == 0:
            chosen.append(i)
            dfs(i + 1, used_mask | masks[i])
            chosen.pop()

    dfs(0, 0)
    return found


def dominates(better: Allocation, worse: Allocation) -> bool:
    """Pareto 支配：数量与最低概率两头都不亏，且至少一头更好。"""
    bk, bm = better.objective()
    wk, wm = worse.objective()
    if bm < 0 or wm < 0:  # 空配法不参与支配比较
        return False
    return bk >= wk and bm >= wm and (bk > wk or bm > wm)


def pareto_frontier(allocations: Iterable[Allocation]) -> list[Allocation]:
    """返回非支配配法；同一目标 (k,m) 只保留一个确定性代表。"""
    allocations = [a for a in allocations if a.count > 0]
    # 先按目标降序、再按确定性平局键排序，保证代表唯一且稳定。
    allocations.sort(
        key=lambda a: (
            a.count,
            a.min_probability if a.min_probability is not None else -1.0,
            sum(o.probability for o in a.selected),
            tuple(sorted(o.venue for o in a.selected)),
        ),
        reverse=True,
    )
    frontier: list[Allocation] = []
    seen_objectives: set[tuple[int, float]] = set()
    for alloc in allocations:
        obj = alloc.objective()
        if obj in seen_objectives:
            continue
        if any(dominates(f, alloc) for f in frontier):
            continue
        frontier.append(alloc)
        seen_objectives.add(obj)
    # 报告顺序：数量优先、最低概率次之。
    frontier.sort(
        key=lambda a: (a.count, a.min_probability if a.min_probability is not None else -1.0),
        reverse=True,
    )
    return frontier


def _tie_key(alloc: Allocation) -> tuple[Any, ...]:
    # 目标键最大化；同 (k,m) 时合计概率高者优先，再以场馆代码字典序兜底。
    return (
        alloc.count,
        alloc.min_probability if alloc.min_probability is not None else -1.0,
        round(sum(o.probability for o in alloc.selected), 12),
        tuple(sorted(o.venue for o in alloc.selected)),
    )


def select_recommended(allocations: Sequence[Allocation]) -> tuple[Allocation, tuple[Allocation, ...]]:
    non_empty = [a for a in allocations if a.count > 0]
    if not non_empty:
        empty = Allocation(())
        return empty, ()
    best = max(non_empty, key=_tie_key)
    best_obj = best.objective()
    best_tie = _tie_key(best)
    alternatives = tuple(
        sorted(
            (a for a in non_empty if a.objective() == best_obj and _tie_key(a)[:3] == best_tie[:3]),
            key=lambda a: tuple(sorted(o.venue for o in a.selected)),
        )
    )
    return best, alternatives


def solve_pool(
    orders: Sequence[VenueOrder], threshold: float = THRESHOLD
) -> PoolResult:
    """对一个候选池执行完整规则，返回推荐预留与 Pareto 前沿。"""
    eligible, excluded = filter_eligible(orders, threshold)
    allocations = enumerate_allocations(eligible)
    recommended, alternatives = select_recommended(allocations)
    frontier = tuple(pareto_frontier(allocations))
    return PoolResult(
        threshold=threshold,
        eligible=eligible,
        excluded=excluded,
        recommended=recommended,
        best_alternatives=alternatives,
        frontier=frontier,
    )


def residual_orders(
    orders: Sequence[VenueOrder], claimed_bundles: Iterable[str]
) -> tuple[VenueOrder, ...]:
    """落空班按余花重配：整单的每一束都仍未被占用才保留。"""
    claimed = set(claimed_bundles)
    return tuple(o for o in orders if set(o.bundles).isdisjoint(claimed))


@dataclass
class CommitRecord:
    batch_id: str
    allocation: Allocation
    reallocated: bool = False
    note: str = ""

    def to_report(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "reallocated": self.reallocated,
            "note": self.note,
            "allocation": self.allocation.to_report(),
        }


class BundleLedger:
    """花束预留账本：一束只归一批；同批重试幂等。

    对应数据库里 ``reserved_bundles.bundle`` 主键与
    ``donation_reservations`` 的唯一约束，这里用锁+字典给出等价的
    进程内原子语义，便于离线演练两班并发。
    """

    def __init__(self) -> None:
        self._claims: dict[str, str] = {}
        self._committed: dict[str, CommitRecord] = {}
        self._lock = threading.RLock()

    @property
    def claimed_bundles(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._claims))

    def owner_of(self, bundle: str) -> str | None:
        with self._lock:
            return self._claims.get(bundle)

    def committed(self, batch_id: str) -> CommitRecord | None:
        with self._lock:
            return self._committed.get(batch_id)

    def commit(
        self,
        batch_id: str,
        allocation: Allocation,
        *,
        reallocated: bool = False,
        note: str = "",
    ) -> tuple[CommitRecord, bool]:
        """原子提交一批预留。

        - 同一 ``batch_id`` 已落账：幂等返回原记录（``replayed=True``），
          传入的新方案不会再占花——即“原批重试不重复占花，照原名单答复”。
        - 任一花束已被别的批次占用：整批不占任何花，抛 ``BundleContention``。
        """
        with self._lock:
            existing = self._committed.get(batch_id)
            if existing is not None:
                return existing, True
            conflict = [b for b in allocation.bundles if b in self._claims]
            if conflict:
                raise BundleContention(batch_id, conflict)
            for bundle in allocation.bundles:
                self._claims[bundle] = batch_id
            record = CommitRecord(
                batch_id=batch_id,
                allocation=allocation,
                reallocated=reallocated,
                note=note,
            )
            self._committed[batch_id] = record
            return record, False

    def commit_or_reallocate(
        self,
        batch_id: str,
        orders: Sequence[VenueOrder],
        threshold: float = THRESHOLD,
    ) -> tuple[CommitRecord, bool, PoolResult | None]:
        """提交原批最优方案；若争束落空，则按余花重配并以同批编号落账。

        返回 ``(记录, 是否幂等重放, 余花重配结果或 None)``。
        """
        with self._lock:
            existing = self._committed.get(batch_id)
            if existing is not None:
                return existing, True, None
            plan = solve_pool(orders, threshold)
            try:
                record, _ = self.commit(batch_id, plan.recommended)
                return record, False, None
            except BundleContention:
                remaining = residual_orders(orders, self._claims.keys())
                residual = solve_pool(remaining, threshold)
                record, _ = self.commit(
                    batch_id,
                    residual.recommended,
                    reallocated=True,
                    note="原批提交与已预留花束冲突，已按余花重新配花",
                )
                return record, False, residual


def simulate_two_shifts(
    am_batch_id: str,
    am_orders: Sequence[VenueOrder],
    pm_batch_id: str,
    pm_orders: Sequence[VenueOrder],
    *,
    threshold: float = THRESHOLD,
) -> dict[str, Any]:
    """确定性演练两班同时提交后的完整处理链。

    两个班次先各自在同一花池上独立求最优（视为“同时提交”时各自的申报方案），
    再按提交序号（早班先提交）原子落账；晚班遇争束后按余花重配。
    最后对两个原批各做一次重试，验证幂等。
    """
    ledger = BundleLedger()
    am_plan = solve_pool(am_orders, threshold)
    pm_plan = solve_pool(pm_orders, threshold)

    am_record, am_replayed = ledger.commit(am_batch_id, am_plan.recommended)

    pm_contention: list[str] = []
    pm_residual_report: dict[str, Any] | None = None
    pm_record: CommitRecord
    pm_replayed: bool
    try:
        pm_record, pm_replayed = ledger.commit(pm_batch_id, pm_plan.recommended)
    except BundleContention as exc:
        pm_contention = list(exc.contested)
        remaining = residual_orders(pm_orders, ledger.claimed_bundles)
        pm_residual = solve_pool(remaining, threshold)
        pm_residual_report = pm_residual.to_report()
        pm_record, pm_replayed = ledger.commit(
            pm_batch_id,
            pm_residual.recommended,
            reallocated=True,
            note="晚班原批争束落空，按余花重新配花",
        )

    # 原批重试：同一批次编号再次提交（含晚班最初的完整原方案）。
    am_retry_record, am_retry_replayed = ledger.commit(am_batch_id, am_plan.recommended)
    pm_retry_record, pm_retry_replayed = ledger.commit(pm_batch_id, pm_plan.recommended)

    return {
        "threshold": threshold,
        "shifts": {
            "am": {
                "batch_id": am_batch_id,
                "original_plan": am_plan.to_report(),
                "committed": am_record.to_report(),
                "first_commit_replayed": am_replayed,
                "retry": {
                    "replayed": am_retry_replayed,
                    "granted_venues": [o.venue for o in am_retry_record.allocation.selected],
                    "bundles": list(am_retry_record.allocation.bundles),
                },
            },
            "pm": {
                "batch_id": pm_batch_id,
                "original_plan": pm_plan.to_report(),
                "contested_bundles": pm_contention,
                "residual_replan": pm_residual_report,
                "committed": pm_record.to_report(),
                "first_commit_replayed": pm_replayed,
                "retry": {
                    "replayed": pm_retry_replayed,
                    "granted_venues": [o.venue for o in pm_retry_record.allocation.selected],
                    "bundles": list(pm_retry_record.allocation.bundles),
                    "same_record_as_first": pm_retry_record is pm_record,
                },
            },
        },
        "final_claims": {b: owner for b, owner in sorted(ledger._claims.items())},
        "claimed_bundles": ledger.claimed_bundles,
        "unclaimed_bundles": sorted(
            {b for o in list(am_orders) + list(pm_orders) for b in o.bundles}
            - set(ledger.claimed_bundles)
        ),
    }


def orders_from_json(data: dict[str, Any]) -> list[VenueOrder]:
    orders = data.get("orders", data if isinstance(data, list) else [])
    out: list[VenueOrder] = []
    for row in orders:
        out.append(
            VenueOrder(
                venue=str(row["venue"]),
                bundles=tuple(row["bundles"]),
                probability=float(row["probability"]),
                label=str(row.get("label", "")),
            )
        )
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="多馆余花候选单配花")
    parser.add_argument("--roster", help="候选名单 JSON（含 orders[].venue/bundles/probability）")
    parser.add_argument("--threshold", type=float, default=THRESHOLD)
    parser.add_argument("--out", help="结果 JSON 输出路径；缺省打印到标准输出")
    args = parser.parse_args(argv)

    if args.roster:
        with open(args.roster, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        orders = orders_from_json(data)
        threshold = float(data.get("threshold", args.threshold))
        result = solve_pool(orders, threshold)
        payload = result.to_report()
    else:
        # 无名单时运行仓库内置的余花场景（概率由 Weibull 模型实算）。
        from domain.venue_scenario import build_scenario_report

        payload = build_scenario_report()

    text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
