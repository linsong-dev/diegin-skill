# -*- coding: utf-8 -*-
import re, json, io, os, sys
try: sys.stdout.reconfigure(encoding="utf-8")
except Exception: pass

# [ACC-OPS-129 2026-10-18] 文件名与根不再写死：由真源清单决定（DGEN_DOC_MANIFEST 可覆盖）。
def _resolve_base():
    explicit = os.environ.get("SPEC_BASE") or os.environ.get("DGEN_DOC_ROOT")
    if explicit:
        return os.path.abspath(explicit)
    _eng = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine")
    if _eng not in sys.path:
        sys.path.insert(0, _eng)
    try:
        import doc_locator
        root, _source = doc_locator.resolve_root()
        if root:
            return root
    except Exception:
        pass
    raise RuntimeError("SPEC_BASE/DGEN_DOC_ROOT required when the document truth root cannot be derived")


BASE = _resolve_base()
_MAN = os.environ.get("DGEN_DOC_MANIFEST") or os.path.join(BASE, "真源清单.json")
_man = json.load(io.open(_MAN, encoding="utf-8"))
_KEYMAP = {"D": "diegin", "S": "shalou", "O": "manual"}
FILES = {k: _man["documents"][v]["file"] for k, v in _KEYMAP.items()}
import tempfile
OUT = os.environ.get("SPEC_OUT") or os.path.join(tempfile.gettempdir(), "dgen_spec")
os.makedirs(os.path.join(OUT, "spec"), exist_ok=True)
docs = {k: io.open(os.path.join(BASE,f), encoding="utf-8-sig").read().split("\n") for k,f in FILES.items()}
docs = {k:[l.rstrip("\r") for l in v] for k,v in docs.items()}

F=[]
def add(cid,lvl,msg,ev=None): F.append({"check":cid,"level":lvl,"msg":msg,"evidence":ev or []})
def ev(k,i): return {"doc":k,"line":i+1,"text":docs[k][i].strip()[:170]}
NEG = ("不得","拒绝加载","陷阱","历史版本","已废止","旧口径","不生效")

# C1 版本
for k in docs:
    m=re.search(r"v(\d+\.\d+\.\d+)",docs[k][0])
    rv=set(re.findall(r"v(\d+\.\d+\.\d+)"," ".join(l for l in docs[k] if re.match(r"^\|\s*v\d+\.\d+\.\d+",l))))
    ok = m and m.group(1) in rv
    add("C1.version","PASS" if ok else "FAIL",
        f"{k} 标题 {m.group(1) if m else '?'} 与变更记录{'一致' if ok else '不一致'}", [] if ok else [ev(k,0)])

# C2 同号异义（去括号后比对）
idre=re.compile(r"^\*\*(?:收口裁定\s*)?([AI]-\d{2})[\u3000\s]+(.+?)\*\*\s*$")
def norm(t): return re.sub(r"[（(][^）)]*[）)]","",t).strip()
defs={}
for k in docs:
    for i,l in enumerate(docs[k]):
        m=idre.match(l.strip())
        if m: defs.setdefault(m.group(1),[]).append((k,i,m.group(2).strip()))
clash=0
for tid,items in sorted(defs.items()):
    g={}
    for k,i,t in items: g.setdefault(norm(t),[]).append((k,i))
    if len(g)>1:
        clash+=1
        same=[x for x in items]
        add("C2.id_clash","FAIL",f"{tid} 同号异义：{len(g)} 种语义",[ev(k,i) for k,i,_ in same])
add("C2.id_clash","PASS" if clash==0 else "INFO",f"同号异义 {clash} 组",[])

# C3 附录连续性
sub=re.compile(r"^###\s+([A-D])\.(\d+)")
for k in docs:
    per={}
    for i,l in enumerate(docs[k]):
        m=sub.match(l.strip())
        if m: per.setdefault(m.group(1),[]).append((int(m.group(2)),i))
    for L,arr in sorted(per.items()):
        nums=sorted(n for n,_ in arr)
        gaps=[n for n in range(1,max(nums)+1) if n not in nums]
        add("C3.appendix_gap","FAIL" if gaps else "PASS",
            f"{k} 附录 {L} {'缺 '+str([f'{L}.{g}' for g in gaps]) if gaps else '连续 '+str(len(nums))+' 节'}",
            [ev(k,i) for n,i in arr[:2]] if gaps else [])

# C4 定义让渡
pats=[r"一律以沙漏[^。]{0,40}为准",r"统一收录于[^。]{0,12}沙漏",r"以沙漏[^。]{0,30}为准"]
h=[]
for p in pats:
    for i,l in enumerate(docs["D"]):
        if re.search(p,l) and not any(x in l for x in NEG):
            if not any(e["line"]==i+1 for e in h): h.append(ev("D",i))
add("C4.delegation","FAIL" if h else "PASS",f"迭进定义让渡 {len(h)} 处",h)

# C5 自我授权
sa=[]
for k in ("S","O"):
    for i,l in enumerate(docs[k]):
        if re.search(r"唯一(权威源|生效源|来源|视图)",l) and not any(x in l for x in NEG) and not re.search(r"(I-01|A-06|RV-0\d|唯一视图)",l): sa.append(ev(k,i))
add("C5.self_authority","WARN" if sa else "PASS",f"沙漏/手册自我授权 {len(sa)} 处",sa[:6])

# C6 配置键
def tkeys(lines,a,b):
    r={};on=False
    for i,l in enumerate(lines):
        if re.search(a,l): on=True;continue
        if on and re.search(b,l): break
        if on:
            m=re.match(
                r"^\|\s*`?([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)`?\s*\|\s*"
                r"([^|]*?)\s*\|\s*([^|]*?)\s*\|", l)
            if m and m.group(2).strip() not in ("default","---"):
                r[m.group(1)]={"default":m.group(2).strip(),"range":m.group(3).strip(),"line":i+1}
    return r
K={}
for a in (r"^### 7\.2",r"^### 7\.3",r"^### 7\.4"):
    K.update(tkeys(docs["S"],a,r"^### 7\.5"))
Dt="\n".join(docs["D"]); Ot="\n".join(docs["O"])
missD=sorted(k for k in K if k not in Dt); missO=sorted(k for k in K if k not in Ot)
add("C6.key_in_D","FAIL" if missD else "PASS",
    f"沙漏定义 {len(K)} 键；迭进出现 {len(K)-len(missD)}，缺 {len(missD)}",[{"doc":"S","line":K[k]["line"],"text":k} for k in missD[:8]])
add("C6.key_in_O","WARN" if missO else "PASS",
    f"手册字面键名覆盖 {len(K)-len(missO)}/{len(K)}，缺 {len(missO)}（中文名不可机检）",[{"doc":"S","line":K[k]["line"],"text":k} for k in missO[:8]])

# C7 墙钟键（否定语境豁免）
tk=[]
for k in docs:
    for i,l in enumerate(docs[k]):
        if any(x in l for x in NEG): continue
        if re.search(r"`[A-Za-z_.]*(?:_days|_hours|_minutes|_seconds)`",l): tk.append(ev(k,i))
add("C7.time_keys","FAIL" if tk else "PASS",f"墙钟运行键 {len(tk)} 处（已豁免否定语境）",tk[:6])

# C8 字面阈值
lit=[];kp=re.compile(r"`[a-z][a-z0-9_]*\.[a-z0-9_.]+`")
for k in ("D","S","O"):
    for i,l in enumerate(docs[k]):
        s=l.strip()
        if not s or s.startswith("|") or "v1.3." in s or any(x in s for x in NEG): continue
        if any(x in s for x in ("0.75","0.85","4.8","16384")) and not kp.search(s): lit.append(ev(k,i))
add("C8.literal_threshold","WARN" if lit else "PASS",f"无键名伴随的阈值字面值 {len(lit)} 处（候选）",lit[:8])

# C9 跨文档逐字重复
def bl(k): return {re.sub(r"\s+"," ",l).strip():i for i,l in enumerate(docs[k]) if len(l.strip())>=60 and not l.strip().startswith("|")}
B={k:bl(k) for k in docs}; dups=[]
for a,b in (("D","S"),("D","O"),("S","O")):
    for t,i in B[a].items():
        if t in B[b]: dups.append({"doc":f"{a}~{b}","line":i+1,"text":t[:110]})
add("C9.verbatim_dup","WARN" if dups else "PASS",f"跨文档逐字重复段落 {len(dups)} 处",dups[:6])

# C10 悬空编号
alld=set(defs); dang=[]
for k in docs:
    for i,l in enumerate(docs[k]):
        for m in re.finditer(r"A-\d{2}",l):
            if m.group(0) not in alld and not any(x in l for x in NEG): dang.append(ev(k,i))
add("C10.dangling_id","FAIL" if dang else "PASS",f"悬空 A-xx 引用 {len(dang)} 处",dang[:6])

# C11 版本称谓一致性
name_bad=[]
ref=re.compile(r"沙漏[^》。]{0,40}修正版(?!二)")
for k in ("D","O"):
    for i,l in enumerate(docs[k]):
        if ref.search(l): name_bad.append(ev(k,i))
add("C11.title_ref","WARN" if name_bad else "PASS",f"他文称沙漏为『修正版』（应为修正版二）{len(name_bad)} 处",name_bad[:6])

states={};on=False
for i,l in enumerate(docs["S"]):
    if re.search(r"^### 4\.3",l): on=True;continue
    if on and re.match(r"^### ",l): break
    if on:
        m=re.match(r"^\|\s*(S\d{2})\s*\|",l)
        if m: states[m.group(1)]={"line":i+1,"text":l.strip()[:200]}

json.dump(K,io.open(OUT+r"\spec\config.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
json.dump({k:[{"doc":d,"line":i+1,"title":t} for d,i,t in v] for k,v in defs.items()},io.open(OUT+r"\spec\ids.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
json.dump(states,io.open(OUT+r"\spec\state.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
json.dump(F,io.open(OUT+r"\check_result.json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
io.open(OUT+r"\missing_in_D.txt","w",encoding="utf-8").write("\n".join(missD))

nf=sum(1 for f in F if f["level"]=="FAIL"); nw=sum(1 for f in F if f["level"]=="WARN")
np=sum(1 for f in F if f["level"]=="PASS")
for f in F:
    if f["level"] in ("FAIL","WARN"):
        print(f"[{f['level']}] {f['check']}: {f['msg']}")
        for e in f["evidence"][:4]: print(f"    {e['doc']}:{e['line']}  {e['text'][:88]}")
print(f"\nRESULT PASS={np} FAIL={nf} WARN={nw}")
print(f"config_keys={len(K)} states={len(states)} id_families={len(defs)}")
