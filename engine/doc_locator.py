# -*- coding: utf-8 -*-
"""[ACC-OPS-129 2026-10-18] 真源定位器 —— 位置派生 + 内容清单 + 版本谱系（唯一实现）

为什么有本模块（实测病根）：
  · 校验器把真源根写成绝对路径，换机/换盘/真源搬家即静默失效（或 rc=2 长期不可判）；
  · 真源内容会不断迭代，若字节数/哈希写进代码，每次改文档都要改代码；
  · 两套同名 v1.3.4 曾并存（v1.3.1 实施版 / Codex_便携版\迭进沙漏\真源），
    校验器可在任意一套上"自证绿灯" ⇒ 双真源无告警。

三层口径：
  L1 根：DGEN_DOC_ROOT（显式） → 由 DGEN_HOME 上两级派生（…\\Codex_便携版\\.codex\\diegin → …\\Codex_便携版\\迭进沙漏\\真源）
        派生失败 ⇒ 不可判（返回 None），**不猜、不回落历史目录**。
  L2 内容：真源根内 `真源清单.json`（无 BOM）登记 file/version/bytes/sha256；本模块只做比对。
  L3 版本：清单声明当前版本；根下多版本并存 ⇒ FAIL（旧版须移入 归档/）；
        版本谱系（history + lineage）必须连续；跨大版本/跳版必须登记 kind="jump" 与裁定人。
  L4 跨根：active_roots 中同一逻辑文档异哈希 ⇒ FAIL；retired_roots 仅 WARN（回收排期见清单 note，纯运维建议）。
  L5 形状：清单本身按 engine/doc_manifest_schema.json 校验（缺键 / 多键 / 类型 / schema 版本不符）；
        活清单留在真源根=唯一真值，schema 与模板只在 git 仓内守形状（ACC-OPS-130）。

返回结构（dict）：
  {"ok": bool, "root": str|None, "source": "env"|"derived"|None,
   "manifest": dict, "docs": {key: {"path","version","bytes","sha256","meta"}},
   "issues": [str], "warns": [str]}
"""
import io
import json
import os
import re

MANIFEST_NAME = "真源清单.json"
HISTORY_NAME = "真源位置历史.jsonl"
SCHEMA_NAME = "doc_manifest_schema.json"
TEMPLATE_NAME = "doc_manifest_template.json"
ARCHIVE_DIR = "归档"
VER_RE = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
VER_ANY = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def _vtuple(s):
    m = VER_ANY.search(str(s or ""))
    return tuple(int(x) for x in m.groups()) if m else None


def _home():
    h = os.environ.get("DGEN_HOME")
    if h:
        return os.path.abspath(h)
    codex_home = os.environ.get("CODEX_HOME")
    if codex_home:
        return os.path.join(os.path.abspath(codex_home), "diegin")
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(here)


def derive_root(home=None):
    """DGEN_HOME 上两级 + 迭进沙漏\\真源。无法派生返回 None。"""
    h = os.path.abspath(home or _home())
    base = os.path.dirname(os.path.dirname(h))
    if not base or base == h:
        return None
    return os.path.join(base, "迭进沙漏", "真源")


def resolve_root():
    env = os.environ.get("DGEN_DOC_ROOT")
    if env:
        return os.path.abspath(env), "env"
    d = derive_root()
    if d is None or not os.path.isdir(d):
        return None, None
    return d, "derived"


def schema_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), SCHEMA_NAME)


def template_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), TEMPLATE_NAME)


def load_schema(path=None):
    with io.open(path or schema_path(), "r", encoding="utf-8") as fh:
        return json.load(fh)


# [ACC-OPS-130 2026-10-18] 最小形状校验器（够用即可，不引第三方 jsonschema）：
#   病根：清单在 git 仓外、无版本管理；若整份搬进仓内又会造出第二份真值。
#   口径：仓内只留 schema + 模板 + 判据；缺键/多键/类型漂移一律判红（fail-closed）。
_TYPE_OK = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "boolean": lambda v: isinstance(v, bool),
}


def _check_shape(value, spec, where, out):
    t = spec.get("type")
    if t and not _TYPE_OK.get(t, lambda v: True)(value):
        out.append("%s 类型应为 %s（实际 %s）" % (where, t, type(value).__name__))
        return
    if isinstance(value, str):
        pat = spec.get("pattern")
        if pat and not re.match(pat, value):
            out.append("%s 格式不符：%s" % (where, value[:40]))
    if isinstance(value, int) and not isinstance(value, bool):
        mn = spec.get("minimum")
        if mn is not None and value < mn:
            out.append("%s 应 ≥ %s（实际 %s）" % (where, mn, value))
    if isinstance(value, list):
        mn = spec.get("minItems")
        if mn is not None and len(value) < mn:
            out.append("%s 至少 %d 项（实际 %d）" % (where, mn, len(value)))
        item = spec.get("items")
        if item:
            for i, el in enumerate(value):
                _check_shape(el, item, "%s[%d]" % (where, i), out)
    if isinstance(value, dict):
        for req in spec.get("required") or []:
            if req not in value:
                out.append("%s 缺必填键「%s」" % (where, req))
        props = spec.get("properties") or {}
        if spec.get("additionalProperties") is False:
            for k in value:
                if k not in props:
                    out.append("%s 含未登记键「%s」（模板/清单口径漂移）" % (where, k))
        for k, sub in props.items():
            if k in value:
                _check_shape(value[k], sub, "%s.%s" % (where, k), out)


def validate_manifest(man, schema=None):
    """按 schema 校验清单形状。返回 issues 列表（空 = 通过；schema 不可读 ⇒ 也返回 issue=不可判）。"""
    try:
        sch = schema if schema is not None else load_schema()
    except Exception as e:
        return ["真源清单口径文件不可读（%s）⇒ 形状不可判" % str(e)[:80]]
    out = []
    want = sch.get("schema_version")
    if want is not None and man.get("schema") != want:
        out.append("清单 schema=%s 与口径文件 schema_version=%s 不符"
                   % (man.get("schema"), want))
    _check_shape(man, sch.get("manifest") or {}, "清单", out)
    dspec = sch.get("document") or {}
    for key, meta in (man.get("documents") or {}).items():
        _check_shape(meta, dspec, "清单.documents.%s" % key, out)
    for i, e in enumerate(man.get("lineage") or []):
        _check_shape(e, sch.get("lineage_entry") or {}, "清单.lineage[%d]" % i, out)
    for i, e in enumerate(man.get("retired_roots") or []):
        _check_shape(e, sch.get("retired_root") or {}, "清单.retired_roots[%d]" % i, out)
    keys = set((man.get("documents") or {}).keys())
    for i, e in enumerate(man.get("lineage") or []):
        if isinstance(e, dict) and isinstance(e.get("doc"), str) and e["doc"] and e["doc"] not in keys:
            out.append("清单.lineage[%d].doc=「%s」未在 documents 登记" % (i, e["doc"]))
    return out


def _sha(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def _stem(pattern_file):
    """把登记文件名切成「前缀」：... 开发文档 v1.3.4.txt → ... 开发文档"""
    return VER_RE.split(pattern_file)[0].rstrip(" .·-")


def _versions_in_root(root, prefix):
    out = []
    try:
        names = os.listdir(root)
    except OSError:
        return out
    for n in names:
        if not n.lower().endswith(".txt"):
            continue
        if not n.startswith(prefix):
            continue
        t = _vtuple(n[len(prefix):])
        if t:
            out.append((t, n))
    return sorted(out)


def locate(root=None):
    issues, warns = [], []
    if root:
        root, source = os.path.abspath(root), "explicit"
    else:
        root, source = resolve_root()
    if not root:
        return {"ok": False, "root": None, "source": None, "manifest": {}, "docs": {},
                "issues": ["真源根不可判：DGEN_DOC_ROOT 未设且无法由 DGEN_HOME 派生"], "warns": []}

    mpath = os.path.join(root, MANIFEST_NAME)
    if not os.path.isfile(mpath):
        return {"ok": False, "root": root, "source": source, "manifest": {}, "docs": {},
                "issues": ["真源清单缺失（内容未登记 ⇒ 不可判）: %s" % mpath], "warns": []}
    try:
        with io.open(mpath, "r", encoding="utf-8") as fh:
            man = json.load(fh)
    except Exception as e:
        return {"ok": False, "root": root, "source": source, "manifest": {}, "docs": {},
                "issues": ["真源清单不可解析: %s" % str(e)[:120]], "warns": []}

    issues.extend(validate_manifest(man))

    docs = {}
    for key, meta in (man.get("documents") or {}).items():
        name = meta.get("file") or ""
        path = os.path.join(root, name)
        if not name or not os.path.isfile(path):
            issues.append("文档缺失（清单登记 %s）: %s" % (key, name or "?"))
            continue
        b = os.path.getsize(path)
        if meta.get("bytes") is not None and int(meta["bytes"]) != b:
            issues.append("%s 字节数不符：清单 %s / 实际 %d ⇒ 文档已改但清单未更新"
                          % (key, meta.get("bytes"), b))
        sha = _sha(path)
        if str(meta.get("sha256", "")).upper() != sha:
            issues.append("%s 哈希不符：清单 %s / 实际 %s ⇒ 文档已改但清单未更新"
                          % (key, str(meta.get("sha256", ""))[:16], sha[:16]))
        docs[key] = {"path": path, "version": meta.get("version"), "bytes": b,
                     "sha256": sha, "meta": meta}

        # L3-a 同根多版本并存
        vs = _versions_in_root(root, _stem(name))
        if len(vs) > 1:
            issues.append("%s 同根存在 %d 个版本（%s）⇒ 旧版须移入 %s\\"
                          % (key, len(vs), ", ".join("v%d.%d.%d" % v for v, _ in vs), ARCHIVE_DIR))
        cur = _vtuple(meta.get("version"))
        if vs and cur and max(v for v, _ in vs) > cur:
            issues.append("%s 根下标称版本高于清单当前版本（回退未登记）" % key)

        # L3-b 版本谱系：history 相邻版本必须各有 lineage 记录；跳版须 kind=jump
        hist = [_vtuple(x) for x in (meta.get("history") or [])]
        hist = [h for h in hist if h]
        lin = man.get("lineage") or []
        for a, b2 in zip(hist, hist[1:]):
            hit = [e for e in lin if e.get("doc") == key
                   and _vtuple(e.get("from")) == a and _vtuple(e.get("to")) == b2]
            if not hit:
                issues.append("%s 版本谱系断档：v%s → v%s 无 lineage 登记"
                              % (key, "%d.%d.%d" % a, "%d.%d.%d" % b2))
            elif b2[1] != a[1] or b2[0] != a[0]:
                if not any(e.get("kind") == "jump" for e in hit):
                    issues.append("%s 跨版本跳变 v%s → v%s 未标记 kind=jump"
                                  % (key, "%d.%d.%d" % a, "%d.%d.%d" % b2))
        if hist and cur and hist[-1] != cur:
            issues.append("%s 清单当前版本 v%s 与 history 末项 v%s 不一致"
                          % (key, "%d.%d.%d" % cur, "%d.%d.%d" % hist[-1]))

    # L4 跨根
    for r in (man.get("active_roots") or []):
        rp = r if os.path.isabs(r) else os.path.join(root, r)
        if os.path.abspath(rp) == os.path.abspath(root):
            continue
        for key, meta in (man.get("documents") or {}).items():
            p = os.path.join(rp, meta.get("file") or "")
            if os.path.isfile(p):
                if _sha(p) != (docs.get(key) or {}).get("sha256"):
                    issues.append("%s 在生效根 %s 存在异哈希副本（双真源）" % (key, rp))
    for r in (man.get("retired_roots") or []):
        rp = r.get("root") if isinstance(r, dict) else r
        if not rp or not os.path.isdir(rp):
            continue
        for key, meta in (man.get("documents") or {}).items():
            vs = _versions_in_root(rp, _stem(meta.get("file") or ""))
            p = vs[-1][1] if vs else (meta.get("file") or "")
            p = os.path.join(rp, p)
            if os.path.isfile(p) and _sha(p) != (docs.get(key) or {}).get("sha256"):
                warns.append("%s 在已退役根仍有异内容副本（仅取证，不得引用）: %s" % (key, p))

    return {"ok": not issues, "root": root, "source": source, "manifest": man,
            "docs": docs, "issues": issues, "warns": warns}


def doc_path(key, root=None):
    r = locate(root)
    d = (r.get("docs") or {}).get(key)
    return d["path"] if d else None


if __name__ == "__main__":
    r = locate()
    print("root=%s source=%s ok=%s" % (r["root"], r["source"], r["ok"]))
    print("schema=%s template=%s" % (schema_path(), template_path()))
    for k, v in (r.get("docs") or {}).items():
        print("  %s v%s  %d B  %s" % (k, v["version"], v["bytes"], v["sha256"][:16]))
    for i in r["issues"]:
        print("  [FAIL] " + i)
    for w in r["warns"]:
        print("  [WARN] " + w)
