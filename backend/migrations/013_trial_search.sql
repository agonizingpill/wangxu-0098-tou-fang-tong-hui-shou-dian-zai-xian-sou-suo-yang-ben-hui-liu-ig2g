-- 013: 试投搜索 —— 末位等概率抽签、咨询号幂等、样本抽中概率与权重

-- 试投标记与客户端咨询号（同一咨询号并发/重试只保留一次曝光）
ALTER TABLE drop_searches ADD COLUMN trial boolean NOT NULL DEFAULT false;
ALTER TABLE drop_searches ADD COLUMN inquiry_no text;
CREATE UNIQUE INDEX IF NOT EXISTS drop_searches_inquiry_no_key
    ON drop_searches(inquiry_no) WHERE inquiry_no IS NOT NULL;

-- 试投抽签产生新的 route_reason；试投仍走 primary 排序链路
ALTER TABLE drop_searches DROP CONSTRAINT IF EXISTS drop_searches_route_reason_check;
ALTER TABLE drop_searches ADD CONSTRAINT drop_searches_route_reason_check
    CHECK (route_reason IN ('cache_hit','cache_miss','policy_override','cache_failure','trial_draw'));
ALTER TABLE drop_searches DROP CONSTRAINT IF EXISTS drop_searches_check;
ALTER TABLE drop_searches ADD CONSTRAINT drop_searches_check
    CHECK ((route='primary') = (route_reason IN ('cache_hit','cache_miss','trial_draw')));

-- 抽签位曝光上冻结当时的抽中概率（其余席位为空）
ALTER TABLE drop_exposures ADD COLUMN draw_probability double precision;

-- 每次试投搜索至多一条抽签记录：候选池大小、当时概率与逆概率权重
CREATE TABLE IF NOT EXISTS drop_trial_draws (
    search_id bigint NOT NULL REFERENCES drop_searches(id) ON DELETE CASCADE,
    point_code text NOT NULL,
    revision_id bigint NOT NULL,
    rank smallint NOT NULL CHECK (rank BETWEEN 1 AND 10),
    pool_size smallint NOT NULL CHECK (pool_size >= 1),
    probability double precision NOT NULL CHECK (probability > 0 AND probability <= 1),
    weight double precision NOT NULL CHECK (weight >= 1),
    drawn_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (search_id),
    FOREIGN KEY (search_id,point_code,revision_id)
        REFERENCES drop_exposures(search_id,point_code,revision_id)
);

-- 样本任务可选：只收抽签位（默认仍兼容全量反馈样本）
ALTER TABLE sample_runs ADD COLUMN IF NOT EXISTS trial_only boolean NOT NULL DEFAULT false;

-- 样本行回写抽签概率与权重，供样本接口核对
ALTER TABLE drop_samples ADD COLUMN IF NOT EXISTS draw_probability double precision;
ALTER TABLE drop_samples ADD COLUMN IF NOT EXISTS weight double precision;
