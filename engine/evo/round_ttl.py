# -*- coding: utf-8 -*-
"""[ACC-OPS-122 2026-10-14] 轮次口径的 TTL/周期**纯函数**（唯一裁决点）。

ACC-OPS-092/109/110「全去时间化（零定时器）」之后仍有三处**月度/季度时间的任务**按**日历**触发，
与「零定时器 / 判定不读时钟」自相矛盾，且各有独立的坏法：
  1 去伪存真·**季度证伪**（`evo/main.py`）：按墙钟季度 `YYYY-Qn` 触发；「上次跑没跑过」记在
    `tracker._last_quarterly_falsification`（**进程内属性，从未持久化**）⇒ 每个新进程读数都是 `None`
    ⇒ **名义季度、实际每轮都在跑**，且每跑一次就对重复失效规则再降权一次。
  2 **cached 规则过期**（`evo/main.py`）：只读 `cached_max_age_days`；config 早已声明
    `cached_max_rounds` 却**从未被读过** ⇒ 死键 + 「声明轮次化、实现日历」（两条尺子）。
  3 **strike 过期清理**（`evo/main.py`）：读 `strike_ttl_days` —— 该键在 `config.toml` 中
    **根本不存在** ⇒ 恒用硬编默认 14 天（「读了却没声明」）。
本模块**只放纯函数**：不读时钟、不碰磁盘 ⇒ 判据可直接调用验证。
"""

QUARTER_ROUNDS_DEFAULT = 500      # 与 evidence_vault 内部窗 `r{_rnd-500}-{_rnd}` 同量级


def quarterly_due(rnd, last_round, window=QUARTER_ROUNDS_DEFAULT):
    """季度证伪是否**到期**（轮次口径）。**不可判 ⇒ 不跑**（`rnd<=0` 或 `window<=0`）。
    `last_round<=0` = 首见（状态丢失）⇒ 跑一次，跑完即落盘基线。"""
    try:
        rnd = int(rnd); last_round = int(last_round); window = int(window)
    except Exception:
        return False
    if rnd <= 0 or window <= 0:
        return False
    if last_round <= 0:
        return True
    return (rnd - last_round) >= window


def ttl_expired(rnd, ref_round, max_rounds):
    """轮次口径 TTL：`True` 已过期 / `False` 未过期 / `None` **不可判**（缺戳、缺窗、轮次回退）
    ⇒ 调用方**退化**到日历天，不得把「不可判」当「已过期」（误杀）或当「未过期」（永生）。"""
    try:
        rnd = int(rnd); ref_round = int(ref_round); max_rounds = int(max_rounds)
    except Exception:
        return None
    if rnd <= 0 or ref_round <= 0 or max_rounds <= 0 or rnd < ref_round:
        return None
    return (rnd - ref_round) >= max_rounds
