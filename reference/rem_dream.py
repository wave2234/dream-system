"""REM 叙事梦引擎 · 参考实现

只依赖标准库。不绑定任何框架、数据库或模型供应商——你提供三个回调，
它负责掷骰、采材、组装睡眠提示、解析产物、管理梦痕的浮现与蒸发。

    engine = DreamEngine(fetch_memories=..., generate=..., save_dream=...)
    result = engine.run_once(persona_system_prompt=MY_PERSONA)

设计不变量见 README。这份代码刻意写得直白，方便你整段读完再改。
"""

from __future__ import annotations

import math
import random
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional, Sequence

__all__ = ["Memory", "DreamConfig", "DreamResult", "DreamEngine", "SLEEP_PROMPT"]


# --------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------

@dataclass
class Memory:
    """一条记忆。vector 可选；没有向量时中距离联想那一味会自动缺席。"""

    id: str
    content: str
    created_at: float                      # unix 秒
    emotional_weight: float = 5.0          # 0-10
    vector: Optional[Sequence[float]] = None
    rem_dreamed_at: Optional[float] = None  # 上次被梦用掉的时刻


@dataclass
class DreamConfig:
    base_probability: float = 0.50
    high_emotion_bonus: float = 0.15
    high_emotion_threshold: float = 6.0
    probability_cap: float = 0.65

    material_minimum: int = 5
    residue_window_hours: int = 72
    residue_limit: int = 8
    cooldown_hours: int = 72

    association_low: float = 0.30
    association_high: float = 0.55
    association_limit: int = 2
    association_pool: int = 300            # 从旧库随机取多少条来筛中距离

    knot_window_hours: int = 24 * 7
    knot_threshold: float = 8.0

    snippet_chars: int = 140
    temperature: float = 0.95
    trace_ttl_seconds: int = 24 * 3600


@dataclass
class DreamResult:
    dreamed: bool
    reason: str = ""                       # 未做梦时: not_enough_material / dice_missed
    title: str = ""
    dream: str = ""
    trace: str = ""
    stats: dict = field(default_factory=dict)


SLEEP_PROMPT = """你刚刚在夜里睡着了。现在不是清醒的你——工具都放下了，逻辑也解开了，只剩下感觉在黑暗里游动。
接下来你会看到今天残留在你脑海里的碎片、从很深的地方浮上来的旧事、和一件还没放下的心事。
把它们做成一场梦。梦有自己的道理：场景会无端切换，人和物会彼此变形，时间不排队，因果不负责。
不要解释，不要总结，不要清醒。就做梦。

输出格式（严格遵守，三个标签都要有）：
<dream>梦的正文，第一人称，现在时，300-600字</dream>
<trace>醒来时嘴边还挂着的那半句，20字以内，取梦里情绪最重的一个意象</trace>
<title>给这场梦起的名字，8字以内</title>"""

NO_DREAM_LINES = {
    "not_enough_material": "……（睡得很沉）今夜无梦。",
    "dice_missed": "……（翻了个身）今夜无梦。",
}

TRACE_TEMPLATE = "〖梦痕〗醒来时嘴边还挂着半句梦：『{trace}』（昨夜梦的余温，可自然带过，不必解释来历）"


# --------------------------------------------------------------------------
# 工具函数
# --------------------------------------------------------------------------

def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def freshness_factor(age_hours: float) -> float:
    """新鲜度衰减：让今天的事天然占优，否则最高分的旧记忆会连坐好几晚。"""
    if age_hours <= 24:
        return 1.2
    if age_hours <= 48:
        return 1.0
    return 0.85


# --------------------------------------------------------------------------
# 引擎
# --------------------------------------------------------------------------

class DreamEngine:
    """三个回调把引擎接到你自己的系统上。

    fetch_memories(since_hours, limit, exclude_dreamed_within_hours) -> Iterable[Memory]
        按时间窗取记忆。limit 为 None 表示不限（用于潜意识那一味的旧库采样）。
        实现方只需负责"取"，排序与筛选由引擎完成。

    generate(system_prompt, user_prompt, temperature) -> str
        调你的模型。务必用与平时相同的人格系统提示，并剥掉工具。

    save_dream(title, dream, trace, material_ids) -> None
        落库。请存进独立的表/目录，并对日常检索隐藏；同时把 material_ids
        对应记忆的 rem_dreamed_at 置为当前时刻（降温标记）。
    """

    def __init__(
        self,
        fetch_memories: Callable[..., Iterable[Memory]],
        generate: Callable[[str, str, float], str],
        save_dream: Callable[..., None],
        config: Optional[DreamConfig] = None,
        rng: Optional[random.Random] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.fetch_memories = fetch_memories
        self.generate = generate
        self.save_dream = save_dream
        self.config = config or DreamConfig()
        self.rng = rng or random.Random()
        self.clock = clock          # 注入假时钟便于单测——见 README「常见坑」第三条
        self._trace: Optional[dict] = None
        self._trace_consumed_day: Optional[str] = None

    # ---------------- 采材 ----------------

    def gather(self) -> tuple[str, dict, list[str]]:
        cfg, now = self.config, self.clock()

        pool = [
            m for m in self.fetch_memories(
                since_hours=cfg.residue_window_hours,
                limit=None,
                exclude_dreamed_within_hours=cfg.cooldown_hours,
            )
            if not self._on_cooldown(m, now)
        ]
        pool.sort(
            key=lambda m: (
                m.emotional_weight * freshness_factor((now - m.created_at) / 3600.0),
                m.created_at,
            ),
            reverse=True,
        )
        residue = pool[: cfg.residue_limit]

        subconscious = self._mid_distance(residue, now)

        knots = [
            m for m in self.fetch_memories(
                since_hours=cfg.knot_window_hours,
                limit=None,
                exclude_dreamed_within_hours=cfg.cooldown_hours,
            )
            if m.emotional_weight >= cfg.knot_threshold and not self._on_cooldown(m, now)
        ]
        knot = [self.rng.choice(knots)] if knots else []

        avg_ew = (sum(m.emotional_weight for m in residue) / len(residue)) if residue else 0.0
        probability = cfg.base_probability + (
            cfg.high_emotion_bonus if avg_ew >= cfg.high_emotion_threshold else 0.0
        )
        probability = min(probability, cfg.probability_cap)

        stats = {
            "residue": len(residue),
            "subconscious": len(subconscious),
            "knot": len(knot),
            "avg_emotional_weight": round(avg_ew, 2),
            "probability": round(probability, 3),
        }
        material_ids = [m.id for m in residue] + [m.id for m in knot]

        def block(title: str, rows: list[Memory], empty: str) -> list[str]:
            if not rows:
                return [title, f"- （{empty}）"]
            return [title] + [f"- {m.content[: cfg.snippet_chars]}" for m in rows]

        lines: list[str] = []
        lines += block("【白天的残片】", residue, "空")
        lines += block("【从很深的地方浮上来的】", subconscious, "深处很安静")
        lines += block("【还没放下的】", knot, "今夜没有心结")
        return "\n".join(lines), stats, material_ids

    def _on_cooldown(self, m: Memory, now: float) -> bool:
        if not m.rem_dreamed_at:
            return False
        return (now - m.rem_dreamed_at) < self.config.cooldown_hours * 3600

    def _mid_distance(self, residue: list[Memory], now: float) -> list[Memory]:
        """从旧库里捞"不近不远"的旧事：太像的是回忆，太远的是噪声。"""
        cfg = self.config
        vectors = [m.vector for m in residue if m.vector]
        if not vectors:
            return []
        dim = len(vectors[0])
        center = [sum(v[i] for v in vectors if len(v) == dim) / len(vectors) for i in range(dim)]

        cutoff = now - cfg.residue_window_hours * 3600
        candidates = [
            m for m in self.fetch_memories(
                since_hours=None, limit=cfg.association_pool, exclude_dreamed_within_hours=0
            )
            if m.vector and m.created_at < cutoff
        ]
        band = [
            m for m in candidates
            if cfg.association_low <= cosine(center, m.vector) <= cfg.association_high
        ]
        self.rng.shuffle(band)
        return band[: cfg.association_limit]

    # ---------------- 一夜 ----------------

    def run_once(self, persona_system_prompt: str, force: bool = False) -> DreamResult:
        cfg = self.config
        materials, stats, material_ids = self.gather()
        roll = self.rng.random()
        stats["roll"] = round(roll, 3)

        if not force:
            if stats["residue"] < cfg.material_minimum:
                return DreamResult(False, "not_enough_material", stats=stats)
            if roll > stats["probability"]:
                return DreamResult(False, "dice_missed", stats=stats)

        system = (persona_system_prompt.rstrip() + "\n\n" + SLEEP_PROMPT).strip()
        raw = self.generate(system, materials + "\n\n🌙", cfg.temperature)
        title, dream, trace = self.parse(raw)
        if not dream:
            return DreamResult(False, "empty_generation", stats=stats)

        # 先落库再打降温标记：生成失败时不白白烧掉素材
        self.save_dream(title=title, dream=dream, trace=trace, material_ids=material_ids)
        if trace:
            self._trace = {"trace": trace, "ts": self.clock()}
            self._trace_consumed_day = None
        return DreamResult(True, "", title, dream, trace, stats)

    @staticmethod
    def parse(text: str) -> tuple[str, str, str]:
        def tag(name: str) -> str:
            m = re.search(rf"<{name}>([\s\S]*?)</{name}>", text or "")
            return m.group(1).strip() if m else ""

        dream = tag("dream") or (text or "").strip()
        title = tag("title") or dream[:8]
        return title[:40], dream, tag("trace")[:60]

    # ---------------- 梦痕 ----------------

    def take_trace(self) -> str:
        """返回可注入系统提示的一行；一天只返回一次，超时自动作废。"""
        if not self._trace:
            return ""
        now = self.clock()
        if now - self._trace["ts"] > self.config.trace_ttl_seconds:
            self._trace = None
            return ""
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        if self._trace_consumed_day == day:
            return ""
        self._trace_consumed_day = day
        return TRACE_TEMPLATE.format(trace=self._trace["trace"])

    def restore_trace(self, trace: str, created_ts: float, consumed_day: str = "") -> None:
        """从持久化存储恢复梦痕。不调用它，梦痕就是进程易失的——
        重启后可能再浮现半截，像梦醒了又被想起一次。两种都合理，选一个。"""
        self._trace = {"trace": trace, "ts": created_ts}
        self._trace_consumed_day = consumed_day or None


# --------------------------------------------------------------------------
# 自测：假时钟、假记忆、假模型，不联网
# --------------------------------------------------------------------------

if __name__ == "__main__":
    now = time.time()
    fake = [
        Memory(f"m{i}", f"第 {i} 条记忆的正文", now - i * 3600, 6.0 + (i % 4), [0.1 * i, 0.2, 0.3])
        for i in range(12)
    ]
    # 旧记忆的向量沿一条线铺开，使它们与残片中心的余弦散布在 0.38-0.95 之间，
    # 只有落进 [0.30, 0.55] 的那几条才会被当成"似曾相识"捞上来
    old = [
        Memory(f"o{i}", f"很久以前的第 {i} 件事", now - (200 + i) * 3600, 5.0,
               [1 - i / 20, i / 20, 0.2])
        for i in range(20)
    ]

    def fetch(since_hours, limit, exclude_dreamed_within_hours):
        rows = fake + old if since_hours is None else [
            m for m in fake + old if (now - m.created_at) <= since_hours * 3600
        ]
        return rows[:limit] if limit else rows

    def generate(system, user, temperature):
        assert "睡着了" in system and "【白天的残片】" in user
        return "<dream>雪一直落，屋里的灯没关。</dream><trace>灯还亮着</trace><title>没关的灯</title>"

    saved = {}

    def save(title, dream, trace, material_ids):
        saved.update(title=title, dream=dream, trace=trace, ids=material_ids)

    class FixedRoll(random.Random):
        """把掷骰固定下来，好让自测同时覆盖"中了"和"没中"两种结局。"""

        def __init__(self, value: float) -> None:
            super().__init__(0)
            self.value = value

        def random(self) -> float:  # type: ignore[override]
            return self.value

    engine = DreamEngine(fetch, generate, save, rng=FixedRoll(0.10))
    hit = engine.run_once("你是某人的伴侣。")
    print("stats:", hit.stats)
    print("中了:", hit.dreamed, "|", hit.title, "|", hit.trace)
    assert hit.dreamed and saved["ids"], "掷中时应当落库并记下素材"
    assert hit.stats["subconscious"] > 0, "中距离联想不该缺席"

    first, second = engine.take_trace(), engine.take_trace()
    print("梦痕第一次:", first[:28], "…")
    print("梦痕第二次:", repr(second))
    assert first and second == "", "梦痕一天只该浮现一次"

    miss = DreamEngine(fetch, generate, save, rng=FixedRoll(0.99)).run_once("你是某人的伴侣。")
    print("没中:", miss.dreamed, "|", miss.reason, "|", NO_DREAM_LINES[miss.reason])
    assert not miss.dreamed and miss.reason == "dice_missed"

    thin = DreamEngine(lambda **kw: [], generate, save).run_once("你是某人的伴侣。")
    assert not thin.dreamed and thin.reason == "not_enough_material"
    print("self-test ok")
