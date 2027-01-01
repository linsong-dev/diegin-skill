# -*- coding: utf-8 -*-
"""[v1.3.1 阶段3 / S3-03] 轮次命名空间统一。

问题（症状 S-11）：系统里同时存在 4 套互不相干的"轮次"：
  · 主命名空间            `var/state/self_mirror.json` 的 `round`（唯一权威）
  · 应急命名空间(legacy)  `var/state/emergency_track.json` 的 `round`（自增计数器，34626+）
  · 暂存命名空间(legacy)  `var/state/staging_round.json` 的 `round`（自增计数器，116+）
  · 自检命名空间(legacy)  `var/state/shalou_active_check.txt`（裸数字，24763+）

这四者数值不可比：任何跨命名空间的 `now - then` 都是错的（此前实际发生过）。
本模块给出**唯一口径**：
  · 主命名空间 = 权威；**新写入只允许主命名空间**（`assert_main_namespace`）。
  · 其余三套**保留为 legacy 自有计数器**（内部序号，仅供其自身模块使用），
    字段改名为 `<name>_legacy_<namespace>`，并被 `round_namespace_map.json` 登记；
    它们**不得**再当作 round_id 使用，也不参与跨模块比较。
  · 存量值不丢：旧字段名仍在文件里（改名后）、旧值写入 legacy 键；旧键读取保留
    一个版本周期（`read_legacy_round` 兼容回退），保证不误杀。

纪律：不猜测偏移。三套 legacy 计数器与主命名空间**没有已知的线性偏移**，
故 `offset_to_main` 一律留 `null`（不制造"看起来能比"的假换算）。
"""
from __future__ import annotations

import io
import json
import os
from typing import Any, Dict, Optional

_THIS = os.path.abspath(__file__)
RT = os.path.dirname(os.path.dirname(os.path.dirname(_THIS)))  # 占位，下面用 resolve_rt() 覆盖


# ── 根路径解析（显式三档，避免"源码库副本里读不到 var/state 而静默取 0"）──────
#   ① 环境变量 DGEN_ROOT（显式指定，最高优先）
#   ② 本文件位置推出的 diegin 根（运行版副本走这一档）
#   ③ 已声明的运行版根（**仅**在源码库副本/迁移脚本里作为兜底；不猜、不明示为可移植）
_AUTHORITY_PROBE = os.path.join("var", "state", "self_mirror.json")   # 主命名空间载体


def _declared_rt_fallback() -> str:
    """Resolve the declared runtime fallback at call time, not import time."""
    return os.environ.get("DGEN_RT_ROOT") or os.path.join(
        os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex"),
        "diegin",
    )


def resolve_rt() -> str:
    """解析 diegin 根。探测强度：① DGEN_ROOT ② 文件位置 ③ 已声明运行版根；
    命中判据 = 存在 `var/state/self_mirror.json`（**不是** 仅存在 var/state —— 源码库的
    var/state 只是 14 个文件的部分镜像，用它判会静默把源码库当运行版）。"""
    cand = []
    env = (os.environ.get("DGEN_ROOT") or "").strip()
    if env:
        cand.append(env)
    cand.append(os.path.dirname(os.path.dirname(os.path.dirname(_THIS))))
    cand.append(_declared_rt_fallback())
    for c in cand:
        try:
            if c and os.path.isfile(os.path.join(c, _AUTHORITY_PROBE)):
                return c
        except Exception:
            continue
    for c in cand:                      # 退化：至少要有 var/state
        try:
            if c and os.path.isdir(os.path.join(c, "var", "state")):
                return c
        except Exception:
            continue
    return cand[1]

STATE_DIR = os.path.join(RT, "var", "state")  # 见 resolve_rt()
RT = resolve_rt()
STATE_DIR = os.path.join(RT, "var", "state")
ROUND_MAP_PATH = os.path.join(STATE_DIR, "round_namespace_map.json")

MAIN_NAMESPACE = "main"
NS_EMERGENCY = "emergency"
NS_STAGING = "staging"
NS_SHALOU_CHECK = "shalou_check"
LEGACY_NAMESPACES = (NS_EMERGENCY, NS_STAGING, NS_SHALOU_CHECK)

# 旧字段名 → 新字段名（S3-03「旧字段重命名：<name>_legacy_<namespace>」）
LEGACY_KEYS: Dict[str, str] = {
    NS_EMERGENCY: "round_legacy_emergency",
    NS_STAGING: "round_legacy_staging",
    NS_SHALOU_CHECK: "round_legacy_shalou_check",
}
# 各 legacy 命名空间的载体文件（相对 var/state）
LEGACY_FILES: Dict[str, str] = {
    NS_EMERGENCY: "emergency_track.json",
    NS_STAGING: "staging_round.json",
    NS_SHALOU_CHECK: "shalou_active_check.txt",
}


def _read_json(path: str, default: Any = None) -> Any:
    try:
        with io.open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def state_dir() -> str:
    """Return the authoritative state directory for the current call."""
    return os.path.join(resolve_rt(), "var", "state")


def round_map_path() -> str:
    """Return the namespace registry path without freezing it at import."""
    return os.path.join(state_dir(), "round_namespace_map.json")


def main_round() -> int:
    """主命名空间轮次（唯一权威：self_mirror.json 的 round）。读不到返回 0。"""
    d = _read_json(os.path.join(state_dir(), "self_mirror.json"), {}) or {}
    try:
        return int(d.get("round") or 0)
    except Exception:
        return 0


# ── legacy 计数器读写（改名 + 兼容回退）────────────────────────────────
def read_legacy_round(path: str, namespace: str, default: int = 0) -> int:
    """读 legacy 计数器：优先新键 `<name>_legacy_<ns>`，回退旧键 `round`（一个版本周期）。"""
    key = LEGACY_KEYS.get(namespace, "round_legacy_" + namespace)
    if path.endswith(".txt"):
        try:
            with io.open(path, encoding="utf-8-sig") as f:
                return int((f.read() or "0").strip() or 0)
        except Exception:
            return int(default)
    d = _read_json(path, {}) or {}
    for k in (key, "round"):        # 新键优先；旧键兼容
        try:
            if d.get(k) is not None:
                return int(d.get(k))
        except Exception:
            continue
    return int(default)


def write_legacy_round(path: str, namespace: str, value: int, extra: Optional[Dict] = None) -> int:
    """写 legacy 计数器：只写新键 + 命名空间标记（旧键 `round` 一次性迁走，不再写）。"""
    key = LEGACY_KEYS.get(namespace, "round_legacy_" + namespace)
    if path.endswith(".txt"):
        tmp = path + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as f:
            f.write(str(int(value)))
        os.replace(tmp, path)
        register_namespace(namespace, value)
        return int(value)
    d = _read_json(path, {}) or {}
    if "round" in d and key not in d:       # 迁移：旧键值转存到 legacy 键，旧键删除
        try:
            d[key] = int(d.get("round") or 0)
        except Exception:
            d[key] = 0
        d.pop("round", None)
    d[key] = int(value)
    d.setdefault("round_namespace", "legacy_" + namespace)
    d["round_namespace_note"] = ("legacy 自有计数器：仅供 '%s' 模块内部使用，"
                                 "禁止作为 round_id 或参与跨模块轮次比较（S3-03）" % namespace)
    if extra:
        for k, v in extra.items():
            d[k] = v
    _write_json(path, d)
    register_namespace(namespace, value)
    return int(value)


def bump_legacy_round(path: str, namespace: str, step: int = 1) -> int:
    return write_legacy_round(path, namespace, read_legacy_round(path, namespace) + int(step))


# ── 登记表 ────────────────────────────────────────────────────────────
def load_round_map() -> Dict[str, Any]:
    m = _read_json(round_map_path())
    if isinstance(m, dict) and m.get("namespaces"):
        return m
    return {"schema_version": "1.0", "kind": "round_namespace_map",
            "main_namespace": MAIN_NAMESPACE,
            "namespaces": {MAIN_NAMESPACE: {"round": main_round(), "authoritative": True}},
            "_source": "fallback_builtin"}


def register_namespace(namespace: str, value: int, source: Optional[str] = None) -> Dict[str, Any]:
    """把某命名空间的当前值登记进 round_namespace_map.json（`last_value` 永远是"最后观测值"）。"""
    m = load_round_map()
    m.setdefault("namespaces", {})
    ent = m["namespaces"].get(namespace) or {}
    ent.update({"round": ent.get("round"), "last_value": int(value),
                "offset_to_main": ent.get("offset_to_main", None),
                "authoritative": (namespace == MAIN_NAMESPACE),
                "legacy": namespace != MAIN_NAMESPACE and namespace != MAIN_NAMESPACE})
    if source:
        ent["carrier"] = source
    m["namespaces"][namespace] = ent
    m["updated_at"] = __import__("datetime").datetime.now().isoformat()
    _write_json(round_map_path(), m)
    return m


def snapshot_main() -> Dict[str, Any]:
    m = load_round_map()
    m.setdefault("namespaces", {})
    ent = m["namespaces"].get(MAIN_NAMESPACE) or {}
    ent.update({"round": main_round(), "last_value": main_round(), "offset_to_main": 0,
                "authoritative": True, "legacy": False,
                "carrier": "var/state/self_mirror.json#round"})
    m["namespaces"][MAIN_NAMESPACE] = ent
    m["updated_at"] = __import__("datetime").datetime.now().isoformat()
    _write_json(round_map_path(), m)
    return m


def assert_main_namespace(round_id: Any) -> Dict[str, Any]:
    """S3-03 守卫：给定轮次若等于任一 legacy 命名空间的观测值 ⇒ 拒绝（那是旧号）。"""
    try:
        rid = int(round_id)
    except Exception:
        return {"ok": False, "reason": "round_id 非整数", "round_id": round_id}
    m = load_round_map()
    for name, ent in (m.get("namespaces") or {}).items():
        if name == MAIN_NAMESPACE or not isinstance(ent, dict):
            continue
        for k in ("last_value", "round"):
            try:
                if ent.get(k) is not None and int(ent[k]) == rid:
                    return {"ok": False, "reason": "非主命名空间轮次 (%s)" % name,
                            "round_id": rid, "namespace": name}
            except Exception:
                continue
    mr = main_round()
    if mr and abs(rid - mr) > 5:
        return {"ok": False, "reason": "与主命名空间(%d)相差 >5 轮" % mr, "round_id": rid}
    return {"ok": True, "round_id": rid, "main_round": mr}
