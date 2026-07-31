-- REM 叙事梦 · 建表
-- 关键点：梦独立成表，绝不与正常对话/记忆同表；降温标记单独开列，
-- 若你已有另一套"睡眠期记忆固化"的梦，务必不要复用它的标记列。

CREATE TABLE IF NOT EXISTS rem_dreams (
    id          SERIAL PRIMARY KEY,
    title       TEXT DEFAULT '',
    dream       TEXT NOT NULL,
    trace       TEXT DEFAULT '',
    model       TEXT DEFAULT '',
    created_at  TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rem_dreams_created_at ON rem_dreams (created_at DESC);

-- 降温标记：被梦用掉的素材打上时间戳，冷却期内不再入选，专治"梦成了连续剧"
ALTER TABLE memories ADD COLUMN IF NOT EXISTS rem_dreamed_at TIMESTAMPTZ;

-- 梦痕（可选持久化；不建此表则梦痕是进程易失的）
CREATE TABLE IF NOT EXISTS rem_dream_trace (
    id            SMALLINT PRIMARY KEY DEFAULT 1,
    trace         TEXT NOT NULL,
    created_at    TIMESTAMPTZ DEFAULT now(),
    consumed_day  DATE
);
