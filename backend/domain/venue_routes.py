"""多馆候选单同批配花的 HTTP 接口。

- ``POST /venue-batches/plan``：只算不占，返回推荐预留与 Pareto 前沿；
- ``POST /venue-batches``：登记一个原批候选名单（幂等由批次主键与重试语义保证）；
- ``GET  /venue-batches/{code}``：查批次、候选单、落账方案与逐束归属；
- ``POST /venue-batches/{code}/reserve``：主管核准预留，原子占束；
  同批重试幂等返回原答复，不重复占花；
- ``POST /venue-batches/{code}/reallocate``：争束落空后按余花重配并以同批落账。

选优逻辑全部在 ``domain.venue_allocation``（纯标准库、可离线测试）；
本模块只负责契约与持久化，数据库硬约束见 ``migrations/030_venue_batch_allocation.sql``。
"""
from __future__ import annotations

import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from core.access import allow
from core.db import transaction
from core.errors import DomainError
from domain.venue_allocation import (
    THRESHOLD,
    VenueOrder,
    filter_eligible,
    residual_orders,
    solve_pool,
)

router = APIRouter(prefix="/venue-batches", tags=["Multi-venue batch allocation"])

Code = str


class VenueOrderInput(BaseModel):
    venue: str = Field(min_length=1, max_length=120)
    label: str = Field(default="", max_length=120)
    bundles: list[str] = Field(min_length=1, max_length=40)
    probability: float = Field(ge=0.0, le=1.0)


class BatchPlanInput(BaseModel):
    code: Code = Field(min_length=2, max_length=64)
    shift: Literal["am", "pm", "manual"] = "manual"
    threshold: float = Field(default=THRESHOLD, ge=0.0, le=1.0)
    orders: list[VenueOrderInput] = Field(min_length=1, max_length=40)


def to_orders(data: BatchPlanInput) -> tuple[VenueOrder, ...]:
    codes = [o.venue for o in data.orders]
    if len(set(codes)) != len(codes):
        raise DomainError(422, "Each venue appears at most once in a batch")
    return tuple(
        VenueOrder(
            venue=o.venue,
            bundles=tuple(o.bundles),
            probability=o.probability,
            label=o.label or o.venue,
        )
        for o in data.orders
    )


def roster_digest(data: BatchPlanInput) -> str:
    canonical = json.dumps(
        [o.model_dump() for o in data.orders], ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def plan_payload(data: BatchPlanInput) -> dict:
    orders = to_orders(data)
    return solve_pool(orders, data.threshold).to_report()


@router.post("/plan", status_code=200)
def plan(data: BatchPlanInput, _user=Depends(allow("admin", "operator"))):
    """把候选单放在一起配花：返回推荐方案、排除馆与 Pareto 前沿（不写库）。"""
    return {"batch": data.code, "shift": data.shift, **plan_payload(data)}


@router.post("", status_code=201)
def register_batch(data: BatchPlanInput, user=Depends(allow("admin", "operator"))):
    orders = to_orders(data)
    report = solve_pool(orders, data.threshold).to_report()
    with transaction() as conn:
        conn.execute(
            "INSERT INTO venue_batches(code, shift, threshold, phase, roster_digest, created_by) "
            "VALUES (%s,%s,%s,'planned',%s,%s) "
            "ON CONFLICT (code) DO UPDATE SET shift=EXCLUDED.shift, threshold=EXCLUDED.threshold",
            (data.code, data.shift, data.threshold, roster_digest(data), user["username"]),
        )
        for o in data.orders:
            conn.execute(
                "INSERT INTO venue_batch_orders(batch,venue,label,probability,bundles) "
                "VALUES (%s,%s,%s,%s,%s) "
                "ON CONFLICT (batch,venue) DO UPDATE SET label=EXCLUDED.label,"
                "probability=EXCLUDED.probability,bundles=EXCLUDED.bundles",
                (data.code, o.venue, o.label or o.venue, o.probability, o.bundles),
            )
    return {"batch": data.code, "roster_digest": roster_digest(data), "plan": report}


def _load_batch_orders(conn, code: str) -> tuple[dict, tuple[VenueOrder, ...]]:
    row = conn.execute("SELECT * FROM venue_batches WHERE code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Venue allocation batch missing")
    rows = conn.execute(
        "SELECT venue,label,probability,bundles FROM venue_batch_orders WHERE batch=%s ORDER BY venue",
        (code,),
    ).fetchall()
    orders = tuple(
        VenueOrder(
            venue=r["venue"],
            bundles=tuple(r["bundles"]),
            probability=float(r["probability"]),
            label=r["label"] or r["venue"],
        )
        for r in rows
    )
    return row, orders


def _stored_allocation(conn, code: str) -> dict | None:
    rows = conn.execute(
        "SELECT venue,probability,bundles,allocated_count,min_probability,mode "
        "FROM venue_batch_allocations WHERE batch=%s ORDER BY venue",
        (code,),
    ).fetchall()
    if not rows:
        return None
    mode = rows[0]["mode"]
    venues = [
        {
            "venue": r["venue"],
            "probability": float(r["probability"]),
            "bundles": list(r["bundles"]),
        }
        for r in rows
    ]
    return {
        "mode": mode,
        "allocated_count": rows[0]["allocated_count"],
        "min_probability": float(rows[0]["min_probability"]),
        "allocated_venues": venues,
        "reserved_bundles": sorted(b for r in rows for b in r["bundles"]),
    }


def _persist_allocation(conn, code: str, allocation, mode: str, actor: str) -> dict:
    for order in allocation.selected:
        conn.execute(
            "INSERT INTO venue_batch_allocations(batch,venue,probability,bundles,"
            "allocated_count,min_probability,mode) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (
                code,
                order.venue,
                float(order.probability),
                list(order.bundles),
                allocation.count,
                allocation.min_probability or 0.0,
                mode,
            ),
        )
        for bundle in order.bundles:
            # venue_bundle_claims.bundle 主键是“一束只归一家”的最终硬约束；
            # 并发下唯一冲突会由 errors.install 统一转成 409。
            conn.execute(
                "INSERT INTO venue_bundle_claims(bundle,batch,venue,mode) "
                "VALUES (%s,%s,%s,%s)",
                (bundle, code, order.venue, mode),
            )
    conn.execute(
        "UPDATE venue_batches SET phase=%s WHERE code=%s",
        ("reallocated" if mode == "residual" else "reserved", code),
    )
    return _stored_allocation(conn, code)  # type: ignore[return-value]


@router.get("/{code}")
def detail(code: str, _user=Depends(allow())):
    with transaction() as conn:
        batch, orders = _load_batch_orders(conn, code)
        stored = _stored_allocation(conn, code)
        claims = conn.execute(
            "SELECT bundle,batch,venue,mode FROM venue_bundle_claims WHERE batch=%s ORDER BY bundle",
            (code,),
        ).fetchall()
    return {
        "batch": batch,
        "orders": [
            {"venue": o.venue, "label": o.label, "probability": o.probability, "bundles": list(o.bundles)}
            for o in orders
        ],
        "allocation": stored,
        "claims": [dict(c) for c in claims],
    }


@router.post("/{code}/reserve", status_code=201)
def reserve(code: str, user=Depends(allow("admin"))):
    """主管核准：只预留 p>=.75 的最优整单方案；同批重试幂等。"""
    with transaction() as conn:
        batch, orders = _load_batch_orders(conn, code)
        existing = _stored_allocation(conn, code)
        if existing is not None:
            return {"batch": code, "replayed": True, "allocation": existing}
        result = solve_pool(orders, float(batch["threshold"]))
        if not result.recommended.selected:
            raise DomainError(409, "No venue order survives the 0.75 probability threshold")
        # 预检跨批争束，给出可读冲突；主键约束仍是并发兜底。
        wanted = set(result.recommended.bundles)
        clash = conn.execute(
            "SELECT bundle,batch FROM venue_bundle_claims WHERE bundle=ANY(%s)",
            (sorted(wanted),),
        ).fetchall()
        if clash:
            contested = sorted(r["bundle"] for r in clash)
            raise DomainError(
                409,
                f"Bundles already reserved by another batch: {', '.join(contested)}; "
                "use /venue-batches/{code}/reallocate to re-match on remaining flowers",
            )
        allocation = _persist_allocation(conn, code, result.recommended, "plan", user["username"])
        return {"batch": code, "replayed": False, "allocation": allocation,
                "excluded": [o.venue for o in result.excluded]}


@router.post("/{code}/reallocate", status_code=201)
def reallocate(code: str, user=Depends(allow("admin"))):
    """落空班按余花重配：已被任何批次占用的花束从整单中剔除后重新选优。"""
    with transaction() as conn:
        batch, orders = _load_batch_orders(conn, code)
        existing = _stored_allocation(conn, code)
        if existing is not None and existing["mode"] == "residual":
            return {"batch": code, "replayed": True, "allocation": existing}
        claimed = [r["bundle"] for r in conn.execute("SELECT bundle FROM venue_bundle_claims").fetchall()]
        remaining = residual_orders(orders, claimed)
        eligible, excluded_by_threshold = filter_eligible(remaining, float(batch["threshold"]))
        result = solve_pool(eligible, float(batch["threshold"]))
        if not result.recommended.selected:
            # 余花中已无完整候选单：把批次标记为 planned 并返回空方案，不占花。
            conn.execute("UPDATE venue_batches SET phase='planned' WHERE code=%s", (code,))
            return {"batch": code, "replayed": False, "mode": "residual",
                    "allocation": None, "message": "No whole order fits the remaining bundles"}
        allocation = _persist_allocation(conn, code, result.recommended, "residual", user["username"])
        return {"batch": code, "replayed": False, "mode": "residual", "allocation": allocation,
                "excluded_by_threshold": [o.venue for o in excluded_by_threshold]}
