-- 多馆候选单同批配花：候选批次、整单、推荐方案与逐束占账。
-- 业务选优（数量优先 + 最低概率最大化 + Pareto 剔除）在
-- backend/domain/venue_allocation.py；本表只固化题面的硬约束：
--   * 每馆在一个批次里最多一单（PRIMARY KEY(batch, venue)）；
--   * 整单预留：allocation 行保存该馆完整 bundles；
--   * 一束只归一家：venue_bundle_claims.bundle 主键跨批次唯一；
--   * 原批重试幂等：venue_batches.code 主键 + 已落账方案直接返回。

CREATE TABLE venue_batches (
    code text PRIMARY KEY,
    shift text NOT NULL DEFAULT 'manual' CHECK (shift IN ('am', 'pm', 'manual')),
    threshold double precision NOT NULL DEFAULT 0.75 CHECK (threshold BETWEEN 0 AND 1),
    phase text NOT NULL DEFAULT 'planned'
        CHECK (phase IN ('planned', 'reserved', 'reallocated')),
    roster_digest text NOT NULL CHECK (length(roster_digest) = 64),
    created_by text NOT NULL REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE venue_batch_orders (
    batch text NOT NULL REFERENCES venue_batches(code) ON DELETE CASCADE,
    venue text NOT NULL,
    label text NOT NULL DEFAULT '',
    probability double precision NOT NULL CHECK (probability BETWEEN 0 AND 1),
    closing_at timestamptz,
    bundles text[] NOT NULL CHECK (array_length(bundles, 1) >= 1),
    PRIMARY KEY (batch, venue)
);

CREATE TABLE venue_batch_allocations (
    batch text NOT NULL REFERENCES venue_batches(code) ON DELETE CASCADE,
    venue text NOT NULL,
    probability double precision NOT NULL CHECK (probability >= 0.75),
    bundles text[] NOT NULL CHECK (array_length(bundles, 1) >= 1),
    allocated_count integer NOT NULL CHECK (allocated_count >= 0),
    min_probability double precision NOT NULL CHECK (min_probability >= 0.75),
    mode text NOT NULL CHECK (mode IN ('plan', 'residual')),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (batch, venue)
);

CREATE TABLE venue_bundle_claims (
    bundle text PRIMARY KEY,
    batch text NOT NULL REFERENCES venue_batches(code),
    venue text NOT NULL,
    mode text NOT NULL CHECK (mode IN ('plan', 'residual')),
    claimed_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX venue_bundle_claims_batch_idx ON venue_bundle_claims(batch);
