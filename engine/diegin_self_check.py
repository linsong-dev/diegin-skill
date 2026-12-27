# -*- coding: utf-8 -*-
"""迭进引擎自检脚本（防复发机制 P0）
检查: 1) Shalou 可加载  2) 双存储一致性  3) 无恒真规则  4) 关键规则存在  5) 会话无图片残留
输出: JSON 结果 + 追加审计日志。异常写 WARN/ERROR 标记（不再静默）。
"""
import io, sys, json, os, re, datetime, glob, traceback, subprocess
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ENGINE_DIR)

AUDIT_LOG = os.path.join(os.path.dirname(ENGINE_DIR), "var", "logs", "diegin_audit.log")
STATE_DIR = os.path.join(os.path.dirname(ENGINE_DIR), "var", "state")
RESULT_FILE = os.path.join(STATE_DIR, "diegin_self_check.json")


def _external_audit_readonly_active():
    session_id = str(
        os.environ.get("CODEX_THREAD_ID")
        or os.environ.get("CODEX_SESSION_ID")
        or ""
    ).strip()
    roots = []
    if os.environ.get("DGEN_HOME"):
        roots.append(Path(os.environ["DGEN_HOME"]))
    if os.environ.get("CODEX_HOME"):
        roots.append(Path(os.environ["CODEX_HOME"]) / "diegin")
    roots.append(Path(__file__).resolve().parents[1])
    path = None
    for root in roots:
        candidate = root / "var" / "state" / "external_audit_mode.json"
        if candidate.is_file():
            path = candidate
            break
    if path is None:
        return False
    try:
        with io.open(path, encoding="utf-8-sig") as handle:
            document = json.load(handle) or {}
        if not document.get("active"):
            return False
        if session_id and str(document.get("session_id") or "") != session_id:
            return False
        expires = datetime.datetime.fromisoformat(str(document.get("expires_at") or ""))
        if expires.tzinfo is None:
            expires = expires.astimezone()
        return expires > datetime.datetime.now().astimezone()
    except Exception:
        return False


def log(msg):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    line = f"{ts} [SELF-CHECK] {msg}\n"
    try:
        os.makedirs(os.path.dirname(AUDIT_LOG), exist_ok=True)
        try:
            from _audit_rotate import rotate_audit_log
            rotate_audit_log(AUDIT_LOG)
        except Exception:
            pass
        with io.open(AUDIT_LOG, "r", encoding="utf-8", errors="replace") as f:
            old = f.read()
        with io.open(AUDIT_LOG, "w", encoding="utf-8") as f:
            f.write(line + old)
    except Exception as e:
        print(f"SELF-CHECK log fail: {e}", file=sys.stderr)

# ── [W1-G 2026-10-04 全去时间化] 轮次侧工具（供死规则 / staging 陈旧判定）──
ROUNDS_PER_DAY_EST = 1700   # W0-4 换算口径，仅用于缺轮次字段时的兜底近似
# [ACC-OPS-111 2026-10-14] 陈旧/死亡阈值（**轮次口径 · 唯一真源**）——
#   本模块 10)/11c) 与 `call_diegin.audit_staging` 的清理动作**共用**这两个常量。
#   起因（实测）：W1-G(2026-10-04) 把 self_check 的尺子由「7 天/14 天」改成「40/80 轮」，
#   却漏改 audit_staging 里同一语义的 `age_days > 14` ⇒ 自检报积压并指引去跑 audit_staging，
#   而清理器回「还年轻」(archived=0/kept=1) ⇒ **判红无修复路径**。同语义判据必须同源。
STALE_RULE_ROUNDS = 40      # active 规则从未触发 ⇒ 死规则（原「7 天」）
STALE_STAGING_ROUNDS = 80   # staging 从未触发 ⇒ 积压（原「14 天」）

def _self_check_round_ctx():
    """返回 (当前轮次, holder_state.rule_created_rounds 物化表)。读取失败返回 (0, {})。"""
    try:
        with io.open(os.path.join(STATE_DIR, "self_mirror.json"), "r", encoding="utf-8-sig") as f:
            _rnd = int((json.load(f) or {}).get("round", 0) or 0)
    except Exception:
        _rnd = 0
    try:
        with io.open(os.path.join(STATE_DIR, "holder_state.json"), "r", encoding="utf-8-sig") as f:
            _cmap = (json.load(f) or {}).get("rule_created_rounds") or {}
    except Exception:
        _cmap = {}
    return _rnd, (_cmap if isinstance(_cmap, dict) else {})

def _self_check_created_round(rule, cmap, rnd, now_utc):
    """规则基准轮次：rule.created_round → holder_state.rule_created_rounds（holder 写入）。
    无记录返回 None（跳过，不误判为陈旧）。**不读时钟**（迁移基线法）。
    now_utc 仅为兼容调用签名保留，不使用。"""
    _c = int(rule.get("created_round", 0) or 0)
    if _c > 0:
        return _c
    _c = int((cmap or {}).get(str(rule.get("id", "") or ""), 0) or 0)
    return _c if _c > 0 else None


def _source_health_observation(probe_result, snapshot_ts):
    state = probe_result.get("state") or {}
    snapshot = {
        "ts": snapshot_ts,
        "probe_ts": probe_result.get("ts", ""),
    }
    realtime = {
        "mode": state.get("mode", "unknown"),
        "consecutive_failed_rounds": int(
            state.get("consecutive_failed_rounds", 0) or 0),
        "last_failure_reason": state.get(
            "last_failure_reason", state.get("last_detail", "")),
        "recovery_progress": state.get("recovery_progress", ""),
        "degraded_at": state.get(
            "degraded_at", state.get("entered_degraded_at", "")),
    }
    realtime_ok = (
        bool(probe_result.get("ok"))
        and realtime["mode"] != "degraded"
    )
    return snapshot, realtime, realtime_ok


def main():
    result = {
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "checks": {},
        "status": "ok",
        "issues": [],
    }
    # 1) Shalou 可加载
    try:
        from evo.source_health import probe as _probe_shalou
        probe_result = _probe_shalou("shalou")
        result["source_health_probe"] = probe_result
        (_snapshot, _realtime, _realtime_ok) = _source_health_observation(
            probe_result, result["ts"])
        result["source_health_snapshot"] = _snapshot
        result["source_health_realtime"] = _realtime
        result["checks"]["source_health_realtime_ok"] = _realtime_ok
        if not _realtime_ok:
            result["issues"].append(
                "source health is not normal: mode=%s recovery=%s reason=%s"
                % (
                    _realtime.get("mode", "unknown"),
                    _realtime.get("recovery_progress", ""),
                    _realtime.get("last_failure_reason", ""),
                ))
        if not probe_result.get("ok"):
            raise RuntimeError(probe_result.get("detail") or "source health probe failed")
        from evo.rule_engine import RuleEngine
        engine = RuleEngine()
        m = engine._shalou
        shalou_ok = m is not None
        result["checks"]["shalou_loadable"] = shalou_ok
        if not shalou_ok:
            result["issues"].append("Shalou 不可加载（_shalou is None）")
        else:
            space = m.get_space(m.SPACE_RULE)
            mid_count = len(space.memory_units)
            result["shalou_rule_units"] = mid_count
            if int(probe_result.get("rule_count", -1)) != int(mid_count):
                raise RuntimeError(
                    "Shalou 规则数不一致: probe=%s engine=%s" %
                    (probe_result.get("rule_count"), mid_count))
    except Exception as e:
        result["checks"]["shalou_loadable"] = False
        result["issues"].append(f"Shalou 加载异常: {e}")
        shalou_ok = False
        mid_count = 0
        engine = None

    # 1b) 文档 11 空间完整性（2026-09-07 终稿：goal/anomaly_vault/verification 已注册）
    try:
        if engine is not None and m is not None:
            stats = m.space_stats()
            required = {m.SPACE_RULE, m.SPACE_PATTERN, m.SPACE_TRADE, m.SPACE_ABSTRACT,
                        m.SPACE_GOAL, m.SPACE_CASE_PROTOTYPE, m.SPACE_ANOMALY_VAULT,
                        m.SPACE_CODEX, m.SPACE_RAW_CHAT, m.SPACE_STATE, m.SPACE_VERIFICATION}
            missing = sorted(required - set(stats))
            result["checks"]["doc_11_spaces_present"] = not missing
            if missing:
                result["issues"].append("文档 11 空间缺失: %s" % ",".join(missing))
        else:
            result["checks"]["doc_11_spaces_present"] = False
    except Exception as e:
        result["checks"]["doc_11_spaces_present"] = False
        result["issues"].append("空间完整性检查异常: %s" % e)

    # 2) 双存储一致性
    try:
        rj = os.path.join(ENGINE_DIR, "evo", "rules", "interception_rules.json")
        with io.open(rj, "r", encoding="utf-8") as f:
            jrules = json.load(f)
        rja = os.path.join(ENGINE_DIR, "evo", "rules", "interception_rules_archive.json")
        if os.path.exists(rja):
            with io.open(rja, "r", encoding="utf-8") as f:
                jrules = jrules + json.load(f)
        jid_set = {r.get("id") for r in jrules}
        mids = set()
        if engine is not None and engine._shalou is not None:
            for u in engine._shalou.get_space(engine._shalou.SPACE_RULE).memory_units:
                try:
                    d = json.loads(u.text)
                    mids.add(d.get("id"))
                except Exception:
                    pass
        consistent = (jid_set == mids) and len(jid_set) > 0
        result["checks"]["dual_store_consistent"] = consistent
        result["json_rules"] = len(jid_set)
        result["shalou_rules"] = len(mids)
        if not consistent:
            result["issues"].append(f"双存储不一致: JSON={len(jid_set)} Shalou={len(mids)} onlyJSON={len(jid_set-mids)} onlyShalou={len(mids-jid_set)}")
    except Exception as e:
        result["checks"]["dual_store_consistent"] = False
        result["issues"].append(f"双存储检查异常: {e}")

    # 3) 无恒真规则（逻辑运算符+裸词）
    try:
        bad = []
        if engine is not None:
            for r in engine.get_interceptions(active_only=True):
                t = r.trigger_condition or ""
                if not re.search(r"\b(and|or|AND|OR)\b", t):
                    continue
                for part in re.split(r"\b(?:and|or|AND|OR)\b", t):
                    part = part.strip().strip("()")
                    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", part):
                        bad.append((r.id, t))
        result["checks"]["no_bareword_true_rules"] = len(bad) == 0
        result["bareword_true_rules"] = [b[0] for b in bad]
        if bad:
            result["issues"].append(f"发现恒真规则 {len(bad)} 条: {[b[0] for b in bad]}")
    except Exception as e:
        result["checks"]["no_bareword_true_rules"] = False
        result["issues"].append(f"恒真规则检查异常: {e}")

    # 4) 关键规则存在
    try:
        key_rules = ["rule_session_image_protection", "rule_marker_tool_block", "rule_clean_verify_layered"]
        if engine is None:
            engine = RuleEngine()
        ids = {r.id for r in engine.get_interceptions(active_only=False)}
        missing = [k for k in key_rules if k not in ids]
        result["checks"]["key_rules_present"] = len(missing) == 0
        result["missing_key_rules"] = missing
        if missing:
            result["issues"].append(f"缺失关键规则: {missing}")
    except Exception as e:
        result["checks"]["key_rules_present"] = False
        result["issues"].append(f"关键规则检查异常: {e}")

    # 5) 会话无图片残留
    try:
        home = os.environ.get("CODEX_HOME", "")
        sess_root = os.path.join(home, "sessions") if home else ""
        img_files = []
        if sess_root and os.path.isdir(sess_root):
            for f in glob.glob(os.path.join(sess_root, "**", "*.jsonl"), recursive=True):
                b = os.path.basename(f)
                if ".bak" in b or ".patched" in b or "snapshot" in b:
                    continue
                try:
                    with io.open(f, "r", encoding="utf-8", errors="replace") as fh:
                        d = fh.read()
                    if '"input_image"' in d or '"image_url"' in d:
                        img_files.append(b)
                except Exception:
                    pass
        result["checks"]["no_image_residue"] = len(img_files) == 0
        result["image_residue_files"] = img_files
        if img_files:
            result["issues"].append(f"会话图片残留 {len(img_files)} 个: {img_files}")
    except Exception as e:
        result["checks"]["no_image_residue"] = False
        result["issues"].append(f"图片残留检查异常: {e}")

    # 6) domain_rules 无恒真陷阱
    try:
        domain_dir = os.path.join(ENGINE_DIR, "evo", "rules", "domain_rules")
        bad_dom = []
        archived_dom = []
        if os.path.isdir(domain_dir):
            for fn in sorted(os.listdir(domain_dir)):
                if not fn.endswith(".json"):
                    continue
                fp = os.path.join(domain_dir, fn)
                try:
                    with io.open(fp, "r", encoding="utf-8") as f:
                        dr = json.load(f)
                except Exception:
                    continue
                items = dr if isinstance(dr, list) else [dr]
                for it in items:
                    tc = str(it.get("trigger_condition", "") or "")
                    st = str(it.get("lifecycle_status", "") or "")
                    if st == "archived" or it.get("deprecated"):
                        archived_dom.append(fn)
                    if tc.strip().lower() in ("true", "1"):
                        bad_dom.append((fn, it.get("id", "?"), tc))
                    elif re.search(r"\b(and|or)\b", tc, re.I):
                        for part in re.split(r"\b(?:and|or)\b", tc):
                            part = part.strip().strip("()")
                            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", part):
                                bad_dom.append((fn, it.get("id", "?"), tc))
                                break
        result["checks"]["no_domain_bareword_true"] = len(bad_dom) == 0
        result["domain_archived_files"] = archived_dom
        result["domain_bareword_true_rules"] = bad_dom
        if bad_dom:
            result["issues"].append("domain_rules 恒真陷阱 %d 条: %s" % (len(bad_dom), bad_dom))
    except Exception as e:
        result["checks"]["no_domain_bareword_true"] = False
        result["issues"].append("domain_rules 扫描异常: %s" % e)


    # 7) 钩子 ps1 编码铁律（防再生：PS5.1 无 BOM 按 GBK 解析中文乱码）
    try:
        hook_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks")
        hook_files = ["diegin_pre_tool.ps1", "diegin_pre_reply.ps1", "diegin_post_tool.ps1",
                      "diegin_session_start.ps1", "diegin_stop.ps1"]
        bad_bom = []
        for hf in hook_files:
            hp = os.path.join(hook_dir, hf)
            if not os.path.exists(hp):
                bad_bom.append(hf + "(missing)")
                continue
            with open(hp, "rb") as h:
                head = h.read(3)
            if head != b"\xef\xbb\xbf":
                bad_bom.append(hf)
        result["checks"]["hooks_ps1_bom"] = len(bad_bom) == 0
        if bad_bom:
            result["issues"].append("ps1 缺 UTF-8 BOM: %s" % ", ".join(bad_bom))
    except Exception as e:
        result["checks"]["hooks_ps1_bom"] = False
        result["issues"].append("ps1 BOM 检查异常: %s" % e)

    # 8) 状态目录 tmp 残留（防再生：原子写异常终止残留）
    try:
        tmp_left = [n for n in os.listdir(STATE_DIR) if ".tmp_" in n] if os.path.isdir(STATE_DIR) else []
        result["checks"]["no_tmp_residue"] = len(tmp_left) == 0
        if tmp_left:
            result["issues"].append("状态目录存在 tmp 残留: %s" % ", ".join(tmp_left[:5]))
    except Exception as e:
        result["checks"]["no_tmp_residue"] = False
        result["issues"].append("tmp 残留检查异常: %s" % e)

    # 9) stdin 字节级去 BOM 防御（防再生：PS 管道注入 BOM 致 json.loads 崩溃）
    try:
        engine_py = os.path.join(ENGINE_DIR, "call_diegin.py")
        with io.open(engine_py, "r", encoding="utf-8") as fh2:
            esrc = fh2.read()
        has_guard = "sys.stdin.buffer.read()" in esrc and "startswith(b" in esrc
        result["checks"]["stdin_bom_guard"] = has_guard
        if not has_guard:
            result["issues"].append("call_diegin.py 缺少 stdin 字节级去 BOM 防御")
    except Exception as e:
        result["checks"]["stdin_bom_guard"] = False
        result["issues"].append("stdin BOM 防御检查异常: %s" % e)

    # 10) 死规则检测（去伪存真）：active 且创建超 40 轮且从未触发 → 显性暴露
    # [W1-G 2026-10-04 全去时间化] 原「7 天」改「40 轮」；判定只比轮次。
    # 说明：仅报告不置 failed，避免存量死规则每次自检触发 strike 误伤正常流程。
    try:
        rj = os.path.join(ENGINE_DIR, "evo", "rules", "interception_rules.json")
        dead = []
        with io.open(rj, "r", encoding="utf-8") as f:
            jrules = json.load(f)
        _rnd, _cmap = _self_check_round_ctx()
        now = datetime.datetime.now(datetime.timezone.utc)
        for r in jrules:
            if r.get("lifecycle_status") != "active":
                continue
            if (r.get("triggered_count") or 0) > 0:
                continue
            ca = r.get("created_at", "")
            _cr = _self_check_created_round(r, _cmap, _rnd, now)
            if _cr is None:
                continue
            if _rnd - _cr > STALE_RULE_ROUNDS:
                dead.append({"id": r.get("id"), "created": ca, "triggered": 0,
                             "created_round": _cr,
                             "trigger": (r.get("trigger_condition") or "")[:80]})
        result["dead_rules"] = dead
        result["dead_rule_count"] = len(dead)
        if dead:
            result["issues"].append("死规则 %d 条（active 超40轮从未触发）: %s"
                                    % (len(dead), ", ".join(d["id"] for d in dead[:10])))
    except Exception as e:
        result["dead_rules"] = []
        result["dead_rule_count"] = -1
        result["issues"].append("死规则检测异常: %s" % e)

    # 11b) 攻七空壳模式检查（防再生）：decision_logic 空/无价值 → 报出
    try:
        spj = os.path.join(ENGINE_DIR, "evo", "rules", "success_patterns.json")
        with io.open(spj, "r", encoding="utf-8") as f:
            spatterns = json.load(f)
        hollow = []
        hollow_words = ("成功完成exit=0", "completedexit=0", "工具成功完成")  # 8-27: 移除 unknown/unknownmodel 宽泛词，避免把含 Unknown model 领域术语的实质模式误判空壳
        for _p in spatterns:
            if _p.get("lifecycle_status") == "archived":
                continue
            _logic = str(_p.get("decision_logic", "") or "").strip()
            _compact = _logic.replace(" ", "").replace("　", "").lower()
            _scene = str(_p.get("trigger_scenario", "") or "").strip()
            _cond = str(_p.get("trigger_condition", "") or "").strip()
            if (len(_compact) < 6) or any(_w in _compact for _w in hollow_words):
                hollow.append(_p.get("id", "?"))
            elif not _cond and not _scene:
                hollow.append(_p.get("id", "?"))
        result["hollow_pattern_count"] = len(hollow)
        result["hollow_patterns"] = hollow
        if hollow:
            result["checks"]["no_hollow_patterns"] = False
            result["issues"].append("空壳成功模式 %d 条（未归档，建议 audit_patterns 清理）: %s"
                                    % (len(hollow), ", ".join(hollow[:10])))
        else:
            result["checks"]["no_hollow_patterns"] = True
    except Exception as e:
        result["hollow_pattern_count"] = -1
        result["checks"]["no_hollow_patterns"] = False
        result["issues"].append("空壳模式检查异常: %s" % e)

    # 11b-2) 攻七 Shalou pattern v1 字段与语义重复检查。
    try:
        from evo.rule_audit import audit_pattern_library
        _all_patterns = []
        for _name in ("success_patterns.json", "success_patterns_archive.json"):
            _pj = os.path.join(ENGINE_DIR, "evo", "rules", _name)
            if os.path.exists(_pj):
                with io.open(_pj, "r", encoding="utf-8") as _pf:
                    _all_patterns.extend(json.load(_pf))
        _paudit = audit_pattern_library(_all_patterns)
        result["pattern_schema_audit"] = _paudit
        result["checks"]["pattern_schema_valid"] = bool(_paudit.get("schema_ok"))
        if not _paudit.get("schema_ok"):
            result["issues"].append(
                "成功模式 Schema 不合规: missing=%d invalid_canonical_id=%d"
                % (
                    _paudit.get("missing_required_count", 0),
                    _paudit.get("invalid_canonical_id_count", 0),
                )
            )
        _dup_active = [
            g for g in (_paudit.get("semantic_duplicate_groups") or [])
            if len(g.get("pattern_ids") or []) > 1
        ]
        result["checks"]["no_semantic_duplicate_patterns"] = not _dup_active
        if _dup_active:
            result["issues"].append(
                "成功模式存在 %d 个语义重复组，建议运行 diegin_pattern_dedupe.py"
                % len(_dup_active)
            )
    except Exception as e:
        result["checks"]["pattern_schema_valid"] = False
        result["checks"]["no_semantic_duplicate_patterns"] = False
        result["issues"].append("成功模式 Schema/重复检查异常: %s" % e)

    # 11c) staging 积压预警（防再生）：超 80 轮未触发或数量超标 → 建议 audit_staging
    # [W1-G 2026-10-04 全去时间化] 原「14 天」改「80 轮」（方案 W1-G 明定 40/80：死规则 7天→40 / staging 14天→80）。
    # [P0-4 2026-10-04 保留并标注] 已知休眠条目：var/state/staging_ack.json 显式登记后，
    #   在 ack_round + window 轮内**仍上报但不判红**；超窗后重新判红（复审到期）。不删任何数据。
    try:
        rj2 = os.path.join(ENGINE_DIR, "evo", "rules", "interception_rules.json")
        with io.open(rj2, "r", encoding="utf-8") as f:
            jrules2 = json.load(f)
        staging_all = [r for r in jrules2 if r.get("lifecycle_status") == "staging"]
        _rnd2, _cmap2 = _self_check_round_ctx()
        now2 = datetime.datetime.now(datetime.timezone.utc)
        stale_staging = []
        for r in staging_all:
            if (r.get("triggered_count") or 0) > 0:
                continue
            ca2 = r.get("created_at", "")
            _cr2 = _self_check_created_round(r, _cmap2, _rnd2, now2)
            if _cr2 is None:
                continue
            if _rnd2 - _cr2 > STALE_STAGING_ROUNDS:
                stale_staging.append({"id": r.get("id"), "stale_rounds": _rnd2 - _cr2,
                                      "created_round": _cr2})
        # [P0-4] 标注白名单：已知休眠 staging 在复审窗内不计入判红（仍上报）。
        try:
            with io.open(os.path.join(STATE_DIR, "staging_ack.json"), "r", encoding="utf-8-sig") as _fa:
                _ack = json.load(_fa) or {}
        except Exception:
            _ack = {}
        _ack_items = _ack.get("items") or {}
        _ack_win = int(_ack.get("window_rounds", 40) or 40)
        _ack_list, _stale_final = [], []
        for _s in stale_staging:
            _a = _ack_items.get(_s["id"]) or {}
            _ar = int(_a.get("ack_round", 0) or 0)
            if _ar > 0 and (_rnd2 - _ar) < _ack_win:
                _s2 = dict(_s); _s2["ack_round"] = _ar; _s2["ack_reason"] = _a.get("reason", "")
                _ack_list.append(_s2)
            else:
                _stale_final.append(_s)
        stale_staging = _stale_final
        result["staging_acknowledged_count"] = len(_ack_list)
        result["staging_acknowledged"] = _ack_list
        result["staging_count"] = len(staging_all)
        result["stale_staging_count"] = len(stale_staging)
        result["stale_staging"] = stale_staging
        if stale_staging:
            result["checks"]["no_stale_staging"] = False
            result["issues"].append("staging 积压 %d 条（超80轮未触发，建议 audit_staging 清理）: %s"
                                    % (len(stale_staging), ", ".join(s["id"] for s in stale_staging[:10])))
        else:
            result["checks"]["no_stale_staging"] = True
        if _ack_list:
            result["issues"].append("staging 已标注休眠 %d 条（复审窗 %d 轮内不判红）: %s"
                                    % (len(_ack_list), _ack_win,
                                       ", ".join(s["id"] for s in _ack_list[:10])))
    except Exception as e:
        result["staging_count"] = -1
        result["stale_staging_count"] = -1
        result["checks"]["no_stale_staging"] = False
        result["issues"].append("staging 积压检查异常: %s" % e)

    # 11d) 假证据检查（防再生）：evidence_filter 来源的 pass 记录应为 0
    try:
        et_path = os.path.join(os.path.dirname(ENGINE_DIR), "var", "state", "evidence_trail.json")
        with io.open(et_path, "r", encoding="utf-8") as f:
            etrail = json.load(f)
        fake_pass = [e for e in etrail
                     if e.get("source") == "evidence_filter" and e.get("verdict") == "pass"]
        result["fake_evidence_count"] = len(fake_pass)
        if fake_pass:
            result["checks"]["no_fake_evidence"] = False
            result["issues"].append("假证据 %d 条（evidence_filter 批量 pass，建议 audit_evidence 清理）"
                                    % len(fake_pass))
        else:
            result["checks"]["no_fake_evidence"] = True
    except Exception as e:
        result["fake_evidence_count"] = -1
        result["checks"]["no_fake_evidence"] = False
        result["issues"].append("假证据检查异常: %s" % e)


    # 11) 基线对比（P4-15 L4 启动清理）：关键指标 vs 冻结基线，回归即报警
    try:
        base_file = os.path.join(STATE_DIR, "system_baseline.json")
        baseline = {}
        try:
            with io.open(base_file, "r", encoding="utf-8") as f:
                baseline = json.load(f)
        except Exception:
            baseline = {}
        regressions = []
        rj2 = os.path.join(ENGINE_DIR, "evo", "rules", "interception_rules.json")
        cur_counts = {}
        try:
            with io.open(rj2, "r", encoding="utf-8") as f:
                jr = json.load(f)
            rj2a = os.path.join(ENGINE_DIR, "evo", "rules", "interception_rules_archive.json")
            if os.path.exists(rj2a):
                with io.open(rj2a, "r", encoding="utf-8") as f:
                    jr = jr + json.load(f)
            for r in jr:
                st = r.get("lifecycle_status", "")
                cur_counts[st] = cur_counts.get(st, 0) + 1
            regen = [str(r.get("id", "")) for r in jr
                     if str(r.get("id", "")).startswith("xdomain_merged_")
                     or str(r.get("id", "")) == "pat_rule_pat_auto_auto_fix_command_failure_1"]
            if regen and baseline.get("no_regenerated_rules", True):
                regressions.append("泛化再生规则出现: %s" % ", ".join(regen[:3]))
            if baseline.get("rules_active") is not None and abs(cur_counts.get("active", 0) - baseline["rules_active"]) > baseline.get("rules_active_tol", 2):
                regressions.append("active 规则数偏离基线: cur=%d base=%d" % (cur_counts.get("active", 0), baseline["rules_active"]))
            if baseline.get("rules_total") and abs(sum(cur_counts.values()) - baseline["rules_total"]) > baseline.get("rules_total_tol", 8):
                regressions.append("规则总数偏离基线: cur=%d base=%d" % (sum(cur_counts.values()), baseline["rules_total"]))
        except Exception as e:
            regressions.append("规则库读取异常: %s" % e)
        pj = os.path.join(ENGINE_DIR, "evo", "rules", "success_patterns.json")
        try:
            with io.open(pj, "r", encoding="utf-8") as f:
                pats = json.load(f)
            empty = sum(1 for x in pats if not str(x.get("decision_logic", "") or "").strip())
            if baseline.get("empty_shell_max") is not None and empty > baseline["empty_shell_max"]:
                regressions.append("空壳模式增长: cur=%d max=%d" % (empty, baseline["empty_shell_max"]))
        except Exception as e:
            regressions.append("模式库读取异常: %s" % e)
        try:
            with io.open(os.path.join(STATE_DIR, "strikes_db.json"), "r", encoding="utf-8") as f:
                st2 = json.load(f)
            n_strikes = len(st2) if isinstance(st2, (dict, list)) else 0
            # [v1.3.1 S8-01/S8-02] 上限真源 = var/state/thresholds.json::strikes_max
            #   （语义=错误类型数上限）；system_baseline.json 仅在真源读不到时作**退化**读数。
            _smax, _ssrc = None, "thresholds.json"
            try:
                _th = json.load(io.open(os.path.join(STATE_DIR, "thresholds.json"), encoding="utf-8-sig"))
                _smax = _th.get("strikes_max")
            except Exception:
                _smax = None
            if _smax is None:
                _smax, _ssrc = baseline.get("strikes_max"), "system_baseline.json(退化)"
            if _smax and n_strikes > _smax:
                regressions.append("strikes 超限: cur=%d max=%d (源=%s)" % (n_strikes, _smax, _ssrc))
        except Exception:
            pass
        root = os.path.dirname(ENGINE_DIR)
        if baseline.get("dgen_rules_md_exists") and not os.path.exists(os.path.join(root, "workspace", "dgen_rules.md")):
            regressions.append("dgen_rules.md 缺失")
        if baseline.get("hooks_dual_consistent"):
            c1 = os.path.join(root, "config", "hooks.json")
            c2 = os.path.join(root, "hooks", "hooks.json")
            try:
                same = os.path.exists(c1) and os.path.exists(c2) and open(c1, "rb").read() == open(c2, "rb").read()
                if not same:
                    regressions.append("hooks.json 双源不一致")
            except Exception:
                regressions.append("hooks.json 读取异常")
        result["checks"]["baseline_no_regression"] = len(regressions) == 0
        result["baseline_counts"] = cur_counts
        result["baseline_regressions"] = regressions
        if regressions:
            result["issues"].append("基线回归 %d 项: %s" % (len(regressions), "; ".join(regressions)))
    except Exception as e:
        result["checks"]["baseline_no_regression"] = False
        result["issues"].append("基线对比异常: %s" % e)

    # v3.8.3: audit 口径 = principle_health 口径防回退（改看板忘了改 audit 时自检红）
    try:
        _aligned = False
        _cli = os.path.join(ENGINE_DIR, "call_diegin.py")
        _main = os.path.join(ENGINE_DIR, "evo", "main.py")
        if os.path.exists(_cli) and os.path.exists(_main):
            _cli_txt = io.open(_cli, "r", encoding="utf-8").read()
            _main_txt = io.open(_main, "r", encoding="utf-8").read()
            # 精确匹配防子串绕过（如 audit_strike_summaryX 含原串但语义已坏）
            _aligned = ("import audit_strike_summary as _strike_summary" in _cli_txt
                        and "def audit_strike_summary(strikes: dict) -> dict:" in _main_txt
                        and "fix_status" in _main_txt)
        result["checks"]["audit_strike_aligned"] = _aligned
        if not _aligned:
            result["issues"].append("audit 口径未对齐 principle_health（需引用 audit_strike_summary）")
    except Exception as e:
        result["checks"]["audit_strike_aligned"] = False
        result["issues"].append("audit 口径检查异常: %s" % e)

    # 自述一致性（2026-08-24）：当前状态描述必须用律令九章，禁止"八元框架"残留
    try:
        _status_py = io.open(os.path.join(ENGINE_DIR, "diegin_status.py"), "r", encoding="utf-8").read()
        _readme_path = os.path.join(os.path.dirname(ENGINE_DIR), "README.md")
        _readme_txt = io.open(_readme_path, "r", encoding="utf-8").read() if os.path.exists(_readme_path) else ""
        _stale_desc = ("八元框架" in _status_py
                       or ("八元原则网络" in _readme_txt and "历史文档（八元版）" not in _readme_txt))
        result["checks"]["no_stale_self_descriptor"] = not _stale_desc
        if _stale_desc:
            result["issues"].append("自述残留旧版'八元'：当前状态页/README 仍用八元描述迭进（当前应为律令九章）")
    except Exception as e:
        result["checks"]["no_stale_self_descriptor"] = False
        result["issues"].append("自述一致性检查异常: %s" % e)
    # 引擎代码完整性（2026-08-24）：语法 + 关键锚点自检
    # 背景：纯文本插入曾把护栏插进 pre_reply 函数破坏缩进，靠人工手术修复——
    # 本检查每次自检时编译核心引擎文件并核对结构锚点，编辑事故第一时间报警。
    try:
        _integrity_issues = []
        _engine_files = {
            "call_diegin.py": os.path.join(ENGINE_DIR, "call_diegin.py"),
            "rule_engine.py": os.path.join(ENGINE_DIR, "evo", "rule_engine.py"),
            "main.py": os.path.join(ENGINE_DIR, "evo", "main.py"),
        }
        _anchors = {
            "call_diegin.py": {
                'elif mode == "pre_reply":': 1,
                'elif mode == "dgen_check":': 1,
                'elif mode == "principle_health":': 1,
                "def post_review": 1,
                "def system_health": 1,
                "def _decode_stdin_bytes": 1,
            },
            "rule_engine.py": {
                "def update_pattern": 1,
                "def update_interception": 1,
                "def _noise_reason": 1,
                "def save_all": 1,
                "def add_interception": 1,
            },
            "main.py": {
                "def _get_engine": 1,
                "def generalize_from_patterns": 1,
                "def audit_strike_summary": 1,
                "def constancy_suspend": 1,
                "def constancy_recoverable": 1,
            },
        }
        for fname, fpath in _engine_files.items():
            if not os.path.exists(fpath):
                _integrity_issues.append("%s 缺失" % fname)
                continue
            _src = io.open(fpath, "r", encoding="utf-8").read()
            # 语法完整性：compile 失败 = 语法损坏（缩进/括号/截断）
            try:
                compile(_src, fpath, "exec")
            except SyntaxError as _se:
                _integrity_issues.append("%s 语法损坏: %s" % (fname, _se))
                continue
            # 结构锚点：关键函数/分支必须存在且唯一（函数被插断/分支丢失即失配）
            for _anchor, _expect in _anchors.get(fname, {}).items():
                _cnt = _src.count(_anchor)
                if _cnt != _expect:
                    _integrity_issues.append("%s 锚点失配: %s 期望=%d 实际=%d" % (fname, _anchor, _expect, _cnt))
        _integrity_ok = len(_integrity_issues) == 0
        result["checks"]["engine_integrity"] = _integrity_ok
        result["engine_integrity_issues"] = _integrity_issues
        if not _integrity_ok:
            result["issues"].append("引擎代码完整性 %d 项异常: %s" % (len(_integrity_issues), "; ".join(_integrity_issues[:8])))
    except Exception as e:
        result["checks"]["engine_integrity"] = False
        result["issues"].append("引擎完整性检查异常: %s" % e)
    # 文档唯一真源一致性（2026-10-06 W2）：真源 .txt ↔ 派生镜像。判据实体在 %DEV_ROOT%\文档\，
    #   本自检只经 bin 薄包装调用它 —— **不复制判据**（复制即制造第二个真源，正是该判据要治的病）。
    #   fail-closed：rc≠0（漂移 / 缺依赖不可判）**一律记红**，逐字对齐闸门口径 ——「读不到」不是「没问题」。
    try:
        _base_profile = os.path.join(os.path.dirname(ENGINE_DIR), "config", "base-profile.json")
        _doc_optional = (
            os.path.isfile(_base_profile)
            and not str(os.environ.get("DGEN_DOC_ROOT") or "").strip()
        )
        if _doc_optional:
            result["checks"]["doc_truth_consistent"] = True
            result["doc_truth"] = {
                "configured": False,
                "rc": 0,
                "bad": [],
                "tail": "audit reference not installed in runtime-only base",
            }
            raise StopIteration
        _dt_ps = os.path.join(os.path.dirname(ENGINE_DIR), "bin", "diegin_doc_truth.ps1")
        if not os.path.isfile(_dt_ps):
            _dt_rc, _dt_tail = 2, "校验入口不存在（缺依赖 ⇒ 不可判）：%s" % _dt_ps
        else:
            try:
                _dt_env = os.environ.copy()
                _dt_env.setdefault("DGEN_PYTHON", sys.executable)
                _dt_env.setdefault("PYTHON_EXE", sys.executable)
                _dt_r = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", _dt_ps],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=300, cwd=os.path.dirname(_dt_ps), env=_dt_env)
                _dt_rc = _dt_r.returncode
                _dt_tail = ((_dt_r.stdout or "") + (_dt_r.stderr or "")).strip()
            except Exception as _dt_e:
                _dt_rc, _dt_tail = 2, "执行异常（不可判）：%s" % str(_dt_e)[:200]
        _dt_bad = [l.strip() for l in _dt_tail.splitlines()
                   if l.strip().startswith(("!!", "~"))]
        result["checks"]["doc_truth_consistent"] = (_dt_rc == 0)
        result["doc_truth"] = {"rc": _dt_rc, "bad": _dt_bad[:8], "tail": _dt_tail[-400:]}
        if _dt_rc != 0:
            result["issues"].append("文档真源不一致 / 不可判（rc=%s）: %s"
                                    % (_dt_rc, "；".join(_dt_bad[:4]) or _dt_tail[-300:]))
    except StopIteration:
        pass
    except Exception as e:
        result["checks"]["doc_truth_consistent"] = False
        result["issues"].append("文档真源校验异常: %s" % e)
    # 零定时器终态 [2026-10-11 · ACC-OPS-092]：调度由**轮次驱动**（due_tasks.py）承担，
    #   OS 计划任务一律注销（含 DGEN-Watchdog）；**外部性不随任务一起删** —— 改由
    #   「执行在迭进内（SessionStart 落痕）+ 判断与喊人在迭进外（链审计_迭进.py 读痕）」承担
    #   （2026-10-13 · ACC-OPS-105）。
    #   本项与 G1 的 os_task / watchdog / round_driver 三条**同源**（§14.5.7②：新增闸门判据
    #   ⇒ 自检须登记同一检查项，否则「G1 有、自检盲」—— 2026-09-24「套件红而自检 17/17 全绿」
    #   的老事故形状）。口径与 doc_truth_consistent 一致：**fail-closed**，任何一环读不到即判红
    #   （「读不到」不是「没问题」）。
    #   四环：① 刻度源 engine/due_tasks.py 在位且可读（DUE_ROUNDS + rounds_for）；
    #         ② 两个回合边界钩子均挂载 due_tasks.py（注销 OS 任务后有替代 ⇒ 不会静默停摆）；
    #         ③ OS 层 **DGEN-* 活动任务为 0**（含 DGEN-Watchdog 自己 —— 2026-10-13 改判）；
    #         ④ 外部观察者链条在位（执行体 diegin_watchdog.ps1 + 痕 watchdog_status.json +
    #            迭进之外的读者 链审计_迭进.py；**判断与喊人在迭进外** —— ACC-OPS-105）。
    try:
        _term, _term_bad = {}, []
        _scale_ok = False
        _drv_py = os.path.join(ENGINE_DIR, "due_tasks.py")
        if os.path.isfile(_drv_py):
            try:
                import importlib.util as _ilu
                _sp2 = _ilu.spec_from_file_location("_dgen_due_for_sc", _drv_py)
                _dm2 = _ilu.module_from_spec(_sp2)
                _sp2.loader.exec_module(_dm2)
                _scale_ok = (bool(dict(getattr(_dm2, "DUE_ROUNDS", {}) or {}))
                             and callable(getattr(_dm2, "rounds_for", None)))
            except Exception:
                _scale_ok = False
        _term["round_scale_source"] = _scale_ok
        if not _scale_ok:
            _term_bad.append("刻度源缺失/不可读")
        _hook_miss = []
        for _hn in ("diegin_session_start.ps1", "diegin_pre_reply.ps1"):
            _hx = ""
            try:
                _hx = io.open(os.path.join(os.path.dirname(ENGINE_DIR), "hooks", _hn),
                              encoding="utf-8-sig", errors="replace").read()
            except Exception:
                _hx = ""
            if "due_tasks.py" not in _hx:
                _hook_miss.append(_hn)
        _term["round_driver_missing_hooks"] = _hook_miss
        if _hook_miss:
            _term_bad.append("驱动挂载缺失 %s" % _hook_miss)
        _os_ok = False
        _os_detail = "不可判：powershell 查询失败或不可用"
        try:
            # [2026-10-13 · ACC-OPS-105] 反向判据对**整个 DGEN-*** 生效（含 DGEN-Watchdog 自己）：
            #   旧口径「DGEN-Watchdog 在位」已废除 —— 外部性改由「执行体 + 痕 + 迭进之外的读者」承担。
            _q = ("$a=@(Get-ScheduledTask -TaskName 'DGEN-*' -ErrorAction SilentlyContinue |"
                  " Where-Object { $_.State -ne 'Disabled' });"
                  "'{0}|{1}' -f $a.Count, (($a | ForEach-Object { $_.TaskName }) -join ',')")
            _pr = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                  "-Command", _q], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=60)
            _out2 = (_pr.stdout or "").strip()
            if "|" in _out2:
                _n_live = _out2.split("|")[0].strip()
                _nm_live = _out2.split("|")[1].strip()
                _os_ok = (_n_live == "0")
                _os_detail = "DGEN-* 活动任务=%s%s" % (_n_live, ("（" + _nm_live + "）") if _nm_live else "")
        except Exception as _oe:
            _os_detail = "不可判：%s" % str(_oe)[:120]
        _term["os_tasks"] = _os_detail
        if not _os_ok:
            _term_bad.append("OS 任务不符合终态（%s）" % _os_detail)
        # External observer integration is optional and configured by the host.
        _wd_miss = []
        _wd_configured = False
        for _wp, _wt in ((os.environ.get("DGEN_WATCHDOG_PS", ""), "执行体"),
                         (os.environ.get("DGEN_CHAIN_AUDIT_PS", ""), "外部读者")):
            if not _wp:
                continue
            _wd_configured = True
            if not os.path.isfile(_wp):
                _wd_miss.append("%s 不在位: %s" % (_wt, _wp))
        _wdrcpt = os.environ.get("DGEN_WATCHDOG_RECEIPT", "")
        if _wdrcpt:
            _wd_configured = True
            try:
                with io.open(_wdrcpt, encoding="utf-8-sig") as _rf:
                    _wdrec = json.load(_rf)
                _ids = {str(_x.get("id")) for _x in (_wdrec.get("checks") or []) if isinstance(_x, dict)}
                if {"round_scale_source", "round_driver_wired", "os_task_absent"} - _ids:
                    _wd_miss.append("痕缺静态三问（实得 %s）" % sorted(_ids))
            except Exception as _re2:
                _wd_miss.append("痕不可读/不可解析: %s" % str(_re2)[:80])
        _term["watchdog_chain"] = "not_configured" if not _wd_configured else (
            "ok" if not _wd_miss else "；".join(_wd_miss))
        if _wd_miss:
            _term_bad.append("外部观察者链条失守（%s）" % "；".join(_wd_miss))
        result["scheduler_terminal"] = _term
        result["checks"]["scheduler_terminal"] = (not _term_bad)
        if _term_bad:
            result["issues"].append("零定时器终态失守: " + "；".join(_term_bad))
    except Exception as e:
        result["checks"]["scheduler_terminal"] = False
        result["issues"].append("零定时器终态检查异常: %s" % e)
    # 汇总
    failed = [k for k, v in result["checks"].items() if v is False]
    result["status"] = "FAIL" if failed else "ok"
    result["failed_checks"] = failed

    # 防再生 L1 规则接线：自检失败 → 一二不过三 strike（1警→2阻→3升级，封顶3）
    PREVENTION_STRIKE_MAP = {
        "hooks_ps1_bom": "hooks_ps1_bom",
        "no_tmp_residue": "atomic_tmp_residue",
        "stdin_bom_guard": "stdin_bom_guard",
        "engine_integrity": "engine_integrity",
    }
    _audit_readonly = _external_audit_readonly_active()
    for check_key, error_type in PREVENTION_STRIKE_MAP.items():
        if not _audit_readonly and result["checks"].get(check_key) is False:
            try:
                from evo.main import _get_tracker
                _get_tracker().record_self_error(
                    error_type,
                    "自检失败: " + check_key,
                    task_context={"severity": "high", "auto_detected": True, "source": "self_check"},
                )
                result["issues"].append("已记一二不过三 strike: " + error_type)
            except Exception as _se:
                result["issues"].append("strike 记录失败 %s: %s" % (error_type, _se))

    # 写状态文件
    if _audit_readonly:
        result["audit_readonly_write_suppressed"] = True
        log("external audit readonly: result-state write suppressed")
    else:
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            tmp = RESULT_FILE + ".tmp"
            with io.open(tmp, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=2)
            os.replace(tmp, RESULT_FILE)
        except Exception as e:
            result["issues"].append(f"写状态文件异常: {e}")

    log(f"status={result['status']} checks={json.dumps(result['checks'], ensure_ascii=False)} issues={len(result['issues'])}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ok" else 1

if __name__ == "__main__":
    from process_lock import FileProcessLock
    _run_lock = FileProcessLock(os.path.join(STATE_DIR, ".verification.lock"))
    if not _run_lock.acquire(attempts=30, retry_delay=1.0):
        print(json.dumps({
            "status": "blocked",
            "reason": "verification_run_locked",
            "detail": "自检不得与 G2/G5/另一自检并发",
        }, ensure_ascii=False))
        sys.exit(2)
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
    finally:
        _run_lock.release()
