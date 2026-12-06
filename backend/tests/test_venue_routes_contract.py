"""HTTP 契约层的离线测试：请求模型 -> 纯选优报告 -> 路由注册。

数据库写路径需要 PostgreSQL，不在此离线套件内；其 SQL 约束见
migrations/030_venue_batch_allocation.sql，选优与账本语义由
test_venue_allocation.py 完整覆盖。
"""
from __future__ import annotations

from domain.venue_routes import BatchPlanInput, plan_payload, roster_digest


def _payload():
    return BatchPlanInput(
        code="BATCH-TEST",
        shift="am",
        threshold=0.75,
        orders=[
            {"venue": "V-A", "label": "甲馆", "bundles": ["b1", "b2"], "probability": 0.99},
            {"venue": "V-B", "label": "乙馆", "bundles": ["b1", "b3"], "probability": 0.95},
            {"venue": "V-C", "label": "丙馆", "bundles": ["b3", "b4"], "probability": 0.90},
            {"venue": "V-LOW", "label": "低概率馆", "bundles": ["b9"], "probability": 0.71},
        ],
    )


def test_plan_payload_matches_engine_and_excludes_below_threshold():
    report = plan_payload(_payload())
    assert [v["venue"] for v in report["recommended"]["allocated_venues"]] == ["V-A", "V-C"]
    assert report["recommended"]["min_probability"] == 0.9
    assert [e["venue"] for e in report["excluded_venues"]] == ["V-LOW"]


def test_roster_digest_stable_and_hex64():
    data = _payload()
    assert len(roster_digest(data)) == 64
    assert roster_digest(data) == roster_digest(_payload())


def test_duplicate_venue_rejected_by_contract():
    import pytest

    from core.errors import DomainError
    from domain.venue_routes import to_orders

    # 模型层接受名单列表；“每馆最多一单”由 to_orders 的 422 校验兜底。
    data = BatchPlanInput(
        code="B-DUP",
        orders=[
            {"venue": "DUP", "bundles": ["b1"], "probability": 0.9},
            {"venue": "DUP", "bundles": ["b2"], "probability": 0.9},
        ],
    )
    with pytest.raises(DomainError):
        to_orders(data)


def test_app_registers_venue_routes():
    import main

    paths = {route.path for route in main.app.routes}
    assert "/venue-batches/plan" in paths
    assert "/venue-batches/{code}/reserve" in paths
    assert "/venue-batches/{code}/reallocate" in paths
    assert "/venue-batches/{code}" in paths
