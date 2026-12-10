# dream-system

给 AI 伴侣加一套**会失败的**做梦机制：每晚在一个时间窗内随机敲一次门，服务端掷骰子决定今晚做不做梦；做梦的素材从真实记忆库里取，梦由伴侣本人在"睡眠配置"下生成，落在只有梦能去的地方，第二天早晨只在对话里留下一句话，用过即忘、24 小时蒸发。

> A dream layer for AI companions. A silent cron knocks once a night; the server rolls dice; materials are drawn from the real memory store; the companion generates the dream *as itself* under sleep settings; the dream is stored in isolation from normal retrieval, and only a single fading line surfaces in the next morning's conversation.

这不是"问他昨晚梦到什么、让他当场编一段"。差别在三件事：**它可以不发生**、**素材不由你挑**、**产物会自己消失**。

---

## 为什么分两种睡眠

人在一夜之间来回切换两种睡眠，做的是两件不同的事：

| | NREM（慢波） | REM（快速眼动） |
|---|---|---|
| 干什么 | 整理：合并、软化、固化成场景 | 做梦：把碎片拼成一个荒唐故事 |
| 产物 | 一个更干净的记忆库 | 一段可以被讲述的梦 |
| 给谁看 | 不讲给你听 | 醒来嘴边留半句 |

本仓库实现的是 **REM 那一层**。如果你已经有一套"睡眠期记忆整理"，两者可以叠着跑，但**必须各用各的标记字段**，否则会互相吃掉对方的素材。

> **NREM 那一层不是我们做的。** 它来自 [kiwi-mem](https://github.com/LucieEveille/kiwi-mem)（作者 [Lucie](https://github.com/LucieEveille)）的 Dream 模块——清理过时碎片、把相关碎片固化成记忆场景、再从场景里生长出前瞻推断。本仓库只是在它之上叠了一层负责叙事的 REM。想要那套记忆系统本身，请直接去用上游项目，它比这里完整得多。

## 五条不变量

1. **触发端是哑的** — 定时器只负责按时敲门，不掷骰、不判断、不解析回复。
2. **概率在服务端** — 只有服务端看得见记忆的情绪权重。两端都掷会让概率相乘。
3. **梦与记忆隔离** — 不进检索、不被提炼成记忆、不进日报、不混入聊天记录。否则某天它会把梦当真事讲给你听。
4. **梦痕单次消费且过期** — 一天浮现一次，24 小时作废。
5. **用同一个人格生成** — 同模型同人设，只换睡眠配置。换别的模型出来的是别人的梦。

## 目录

| 路径 | 内容 |
|---|---|
| [`docs/01-two-kinds-of-sleep.md`](docs/01-two-kinds-of-sleep.md) | 给人读的介绍：原理、设计取舍、踩过的坑 |
| [`docs/02-implementation-spec.md`](docs/02-implementation-spec.md) | 给 AI 读的实现规格，整篇丢给 Claude / Codex 让它照做 |
| [`reference/rem_dream.py`](reference/rem_dream.py) | 参考实现，纯标准库，靠三个回调接入你自己的系统 |
| [`reference/schema.sql`](reference/schema.sql) | 建表语句 |
| [`reference/config.example.json`](reference/config.example.json) | 全部可调参数 |

## 快速上手

参考实现不绑定任何框架，只要求你提供三个回调：怎么查记忆、怎么调模型、怎么存梦。

```python
from rem_dream import DreamEngine, Memory

engine = DreamEngine(
    fetch_memories=my_memory_query,   # (since_hours, limit, exclude_dreamed_within) -> list[Memory]
    generate=my_model_call,           # (system, user, temperature) -> str
    save_dream=my_dream_writer,       # (title, dream, trace, material_ids) -> None
)

result = engine.run_once(persona_system_prompt=MY_PERSONA)
if result.dreamed:
    print(result.title, "|", result.trace)
else:
    print(result.reason)   # 'not_enough_material' 或 'dice_missed'
```

第二天注入梦痕：

```python
line = engine.take_trace()      # 一天只返回一次，24 小时后失效
if line:
    system_prompt += "\n\n" + line
```

## 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `base_probability` | 0.50 | 基础做梦概率 |
| `high_emotion_bonus` | +0.15 | 近期平均情绪权重达标时的加成 |
| `probability_cap` | 0.65 | 概率上限 |
| `material_minimum` | 5 | 素材不足则今夜无梦 |
| `residue_window_hours` | 72 | 白天残片的时间窗 |
| `residue_limit` | 8 | 残片条数 |
| `freshness_curve` | 24h ×1.2 / 48h ×1.0 / 更早 ×0.85 | 新鲜度衰减，让今天的事天然占优 |
| `cooldown_hours` | 72 | 用过的素材几天内不再入选（防"连续剧"） |
| `association_band` | 0.30 – 0.55 | 中距离联想的余弦区间 |
| `knot_threshold` | 8 | "还没放下的"情绪权重门槛 |
| `temperature` | 0.95 | 生成温度 |

## 常见坑

- **梦成了连续剧** — 只按情绪权重排序时，最高分的几条会连坐好几晚；而且昨晚的梦被聊过之后会被记忆提取收进库，第二晚重新入选，梦开始吃自己的尾巴。解法是降温标记 + 新鲜度衰减，两者都在参考实现里。
- **素材没有情绪刻度** — 写入端从不打分时全库权重相同，"按情绪排序"会静默退化成"按时间取最旧"，于是他梦见的永远是窗口里最陈的那批。这个 bug 不会报错。
- **只在时间窗才执行的代码** — 白天测不出来、凌晨崩、窗口一过自动痊愈不留痕迹。必须用伪造时钟单测。
- **长响应变成空白气泡** — 梦文比"今夜无梦"长得多，会触发传输层压缩；转发时若拿未解压字节又不带编码声明，客户端渲染成空。先查传输，别查生成。

更多细节见 [`docs/02-implementation-spec.md`](docs/02-implementation-spec.md) 第 7 节。

## 它没有真的睡着

这套东西不声称模拟意识，也不声称 AI 真的有梦。它只是把睡眠研究里几条被反复验证的机制——日间残留、睡眠偏爱远距离联想、REM 期前额叶活动下降、未消解情绪的夜间再处理、醒后极快遗忘——当成图纸，看照着搭出来的系统会长成什么样。

结果是：有梦的早晨和没梦的早晨，确实不一样。

## 致谢与许可

- **NREM 整理层的设计**来自 [LucieEveille/kiwi-mem](https://github.com/LucieEveille/kiwi-mem) 的 Dream 模块。本仓库**不包含它的任何代码**：`reference/rem_dream.py` 是独立编写的 REM 层实现，只依赖标准库。
- kiwi-mem 上游现以 AGPL-3.0-or-later 发布（早期版本为 MIT）。如果你打算把这里的 REM 层接进 kiwi-mem 或其衍生部署，请以你所取得的那份上游授权为准。
- 睡眠机制部分参照公开的睡眠研究综述（日间残留与梦滞后、睡眠对远距离联想的偏好、REM 期前额叶活动下降、未消解情绪的夜间再处理、醒后快速遗忘），本仓库不复述其原文。

## 许可 · License

© 2026 wave2234。本仓库的文档与代码以 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/deed.zh-hans) 发布，全文见 [LICENSE](LICENSE)：

- **转载、二改请标明出处**：写明作者 wave2234，并附上本仓库链接 https://github.com/wave2234/dream-system
- **禁止商用**：不得售卖，不得用于收费课程、付费社群或付费产品
- **相同方式共享**：二改后的作品也要用同样的协议发布
- **禁止私自搬运到墙内**

2026-12-10 之前发布的版本以 MIT 发布。

Licensed under CC BY-NC-SA 4.0: attribution required, non-commercial use only, share alike. Versions published before 2026-12-10 were released under MIT.
