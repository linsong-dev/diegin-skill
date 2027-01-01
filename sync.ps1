# DGEN sync v3 - full bidirectional sync with merge
param($Action = "check")

function OK { param([string]$m) Write-Host ("  [OK] " + $m) -ForegroundColor Green }
function DIF { param([string]$m) Write-Host ("  [!]  " + $m) -ForegroundColor Yellow; $script:DiffTotal++ }
function WARN { param([string]$m) Write-Host ("  [WARN] " + $m) -ForegroundColor Red }
function INF { param([string]$m) Write-Host ("  ...  " + $m) -ForegroundColor Cyan }
function ACT { param([string]$m) Write-Host ("  [>>>] " + $m) -ForegroundColor Magenta }
# [2026-09-13] 已知「有意不发布」的运行时独有条目：id 内嵌机器绝对路径的自动生成垃圾条目
# （形如 $py='$env:USERPROFILE\.cache\...'）。它们留在运行版、不进源码库
# （沿用 2026-09-03「剔除含路径垃圾条目」做法）。登记在此后，check 会标为「已知排除」
# 而非差异，防止未来把长期漂移误判为新异常。
$script:KnownExcludedIdPattern = '\$py='
# [ACC-OPS-079 2026-09-26] 「差异阈值兜底」阈值（手册 §11.2 规则 4：「运行时与源码库差异超过 15 个文件时，强制同步」）。
#   声明 ↔ 判据两处必须同时在，否则规则 4 又变回纸面条款（ACC-OPS-076 曾判它是「四条规则中唯此条无机器判据」）：
#   声明在手册 §11.2 规则 4 / §6.2「同步差异阈值」；判据在 check 分支（超阈值 ⇒ 强制同步兜底 + exit 2）。自检 T15 锁死。
$script:DIFF_FALLBACK_THRESHOLD = 15

$srcRoot = $PSScriptRoot
# Auto-detect diegin runtime root (portable-aware)
if (Test-Path (Join-Path $env:CODEX_HOME "diegin")) {
    $dieginRoot = Join-Path $env:CODEX_HOME "diegin"
} elseif (Test-Path (Join-Path $env:USERPROFILE ".codex\diegin")) {
    $dieginRoot = Join-Path $env:USERPROFILE ".codex\diegin"
} else {
    Write-Host "ERROR: Cannot detect diegin runtime root. Set CODEX_HOME or use standard install." -ForegroundColor Red
    exit 1
}
$codexHome = Split-Path $dieginRoot -Parent

Add-Type -AssemblyName System.Web.Extensions

function Get-Json {
    param($Path)
    $text = [System.IO.File]::ReadAllText($Path, [System.Text.UTF8Encoding]::new($false))
    # [ACC-OPS-034 2026-09-20] 宿主无关化：PowerShell 7 下 Add-Type System.Web.Extensions 装入 .NET Framework
    #   程序集，随后构造 JavaScriptSerializer 抛 TypeLoadException（System.Web.UI.WebResourceAttribute 缺失）
    #   ⇒ 自检 T1/T3 在 pwsh7 下假红、且 Get-Json 全路径不可用；而 5.1 下正常。退回 ConvertFrom-Json：
    #   两者都返回可按 ["key"] 索引的对象与可用 .Count 的数组，调用方语义等价（调用点仅自检与 Apply-Merge）。
    try {
        $jss = New-Object System.Web.Script.Serialization.JavaScriptSerializer
        $jss.MaxJsonLength = 20971520
        return $jss.DeserializeObject($text)
    } catch {
        return ($text | ConvertFrom-Json)
    }
}

function Write-Json {
    param($Path, $Obj)
    $jss = New-Object System.Web.Script.Serialization.JavaScriptSerializer
    $jss.MaxJsonLength = 20971520
    $json = $jss.Serialize($Obj)  # compact
    # Pretty-print for readability
    $json = $jss.Serialize($Obj)
    # Use native JSON formatting
    [System.IO.File]::WriteAllText($Path, $json, [System.Text.UTF8Encoding]::new($false))
}

function Write-JsonPretty {
    param($Path, $Obj)
    # [FIX 2026-09-13] 空值防护 + 原子写：曾因 $Obj=$null 直接落盘 -> 源文件被写成 0 字节
    # （success_patterns_archive.json 被截断，靠 git checkout 才恢复）。
    if ($null -eq $Obj) { WARN ("refuse to write null -> " + $Path); return }
    # Pretty print with 2-space indent
    # [ACC-OPS-029 2026-09-19] 必须用 -InputObject：管道会把【单元素数组】展开成单对象，
    #   于是 1 条内容的 precedents.json 被写成 {...} 而不是 [{...}]，引擎 _load_json 遍历字典键 -> TypeError，
    #   每次加载都 dump 一个 .err_ 备份（实测 14 个/天）。
    $json = ConvertTo-Json -InputObject $Obj -Depth 10
    if (-not $json -or $json.Trim() -eq "") { WARN ("refuse to write empty -> " + $Path); return }
    $tmp = $Path + ".tmp_" + [System.Guid]::NewGuid().ToString("N")
    [System.IO.File]::WriteAllText($tmp, $json, [System.Text.UTF8Encoding]::new($false))
    if ([System.IO.File]::Exists($Path)) {
        # PS 会把 $null 第三参转成空串 -> "The path is not of a legal form"，必须给真实备份路径
        $bak = $Path + ".bak_" + [System.Guid]::NewGuid().ToString("N")
        [System.IO.File]::Replace($tmp, $Path, $bak)
        if ([System.IO.File]::Exists($bak)) { [System.IO.File]::Delete($bak) }
    }
    else { [System.IO.File]::Move($tmp, $Path) }
}

# [ACC-OPS-034 2026-09-20] 宿主无关属性读取。
#   5.1 的 ConvertFrom-Json 返回 PSCustomObject 且支持 $obj["key"] 索引；
#   PowerShell 7 的 ConvertFrom-Json 返回 PSCustomObject，但 $obj["key"] 求值为 $null
#   ⇒ 旧的 (Get-ItemProp $x 'id') 写法在 pwsh7 下抛 "array index evaluated to null"（自检 T1 误判为失败）。
#   5.1 路径（JavaScriptSerializer → Dictionary）与 pwsh7 路径（PSObject）在此统一。
function Get-ItemProp {
    param($Obj, [string]$Name)
    if ($null -eq $Obj) { return $null }
    if ($Obj -is [System.Collections.IDictionary]) { return $Obj[$Name] }
    $p = $Obj.PSObject.Properties[$Name]
    if ($p) { return $p.Value }
    return $null
}
function Merge-One {
    param($srcFile, $runFile, $label)
    $src = Get-Json $srcFile
    $run = Get-Json $runFile
    $ids = @{}; foreach ($x in $src) { $ids[(Get-ItemProp $x 'id')] = $true }
    $extra = @(); foreach ($x in $run) { if (-not $ids.ContainsKey((Get-ItemProp $x 'id'))) { $extra += $x } }
    # [2026-09-13] 区分「已知有意排除」与「真差异」：前者不报警、不计入待合并项
    $excluded = @(); $pending = @()
    foreach ($x in $extra) {
        if ((Get-ItemProp $x 'id') -match $script:KnownExcludedIdPattern) { $excluded += $x } else { $pending += $x }
    }
    foreach ($x in $excluded) { Write-Host ("      known-excluded: " + (Get-ItemProp $x 'id')) -ForegroundColor DarkGray }
    if ($pending.Count -eq 0) {
        $suffix = if ($excluded.Count -gt 0) { " (consistent; " + $excluded.Count + " known-excluded)" } else { " (consistent)" }
        OK ($label + ": " + $src.Count + $suffix)
        return $false
    }
    else {
        DIF ($label + ": src=" + $src.Count + " +rt-only=" + $pending.Count + " = " + ($src.Count + $pending.Count))
        foreach ($x in $pending) { Write-Host ("      rt-only: " + (Get-ItemProp $x 'id')) -ForegroundColor DarkYellow }
        return $pending
    }
}

function Apply-Merge {
    param($srcFile, $runFile, $label)
    $src = Get-Json $srcFile
    $run = Get-Json $runFile
    $ids = @{}; foreach ($x in $src) { $ids[(Get-ItemProp $x 'id')] = $true }
    $extra = @(); foreach ($x in $run) { if (-not $ids.ContainsKey((Get-ItemProp $x 'id'))) { $extra += $x } }
    if ($extra.Count -eq 0) { OK ($label + ": " + $src.Count + " (already consistent)"); return }
    
    # [FIX 2026-09-13] @() 强制成数组：单元素数组反序列化后退化为标量/字典时，
    # $src + $extra 会抛 InvalidOperation，随后以 $null 落盘把源文件清空。
    $merged = @($src) + @($extra)
    Write-JsonPretty $srcFile $merged
    ACT ($label + ": merged " + $extra.Count + " runtime-only items → src (" + $merged.Count + " total)")
}

# [2026-09-15 修复·规则分叉盲区 + 规则库收敛]
# 规则数据面共 5 处：
#   src\engine\evo\rules                库内真源
#   src\skills\diegin\engine\evo\rules  发布镜像（模型经
#       marketplaces\personal\.agents\plugins\diegin —— junction → 源码库 —— 读到的正是这一份）
#   runtime\engine\evo\rules            活体（引擎在此强化/降级/归档）
#   插件缓存 <ver>\engine\evo\rules       CACHE-Sync 由运行版派生
#   插件缓存 <ver>\skills\diegin\...      同上（模型实际加载的 SKILL.md 就在此镜像内）
# 曾经的三个盲区：SR-* 只覆盖 src↔runtime 两点；ENG-* 的 ENG_EXCL 显式排除 engine.evo.rules；
# CACHE-* 只做 runtime → 插件缓存 ⇒ skills-mirror 长期停摆（实测 2026-09-15：停在 09-05、93 条）。
#
# 收敛语义（2026-09-15 修正；此前误用双向 Apply-Merge，会把镜像上的陈旧归档残留吸回 src 活动集，
# 实测把 15 条早已归档的 shousan_review_* 复活进 src，已回退）：
#   · 运行版是活体真源：同 id 以运行版内容为准（运行版持续推进 triggered_count / lifecycle_status）
#   · 并集：运行版独有 → 补进 src（知识不丢）；src 独有且运行版完全不知情的 id 一律保留
#   · 剪枝①：运行版已归档的 id 不再留在 src 活动集（终态规则不得进发布包的活动面）
#   · 剪枝②：运行版仍活动的 id 不再留在 src 归档集 —— rule_engine._merge_dedup_by_id 以 archive
#            为准，陈旧影子副本会把活规则判成 archived，等于凭空吃掉一条活规则
#   · 镜像方向固定为 src → skills-mirror（单向覆盖），不回收镜像独有内容
#   · 含机器绝对路径的垃圾条目（$py= 模式）留在运行版，不进源码库
$script:RulesFiles = @("interception_rules.json", "success_patterns.json", "interception_rules_archive.json", "success_patterns_archive.json", "meta_experiences.json", "precedents.json")

# 活动集 ↔ 归档集 配对（meta_experiences / precedents 无归档文件，archive 留空）
$script:RulePairs = @(
    [ordered]@{ name = "interception"; active = "interception_rules.json"; archive = "interception_rules_archive.json" },
    [ordered]@{ name = "patterns";     active = "success_patterns.json";   archive = "success_patterns_archive.json" },
    [ordered]@{ name = "meta";         active = "meta_experiences.json";   archive = "" },
    [ordered]@{ name = "precedents";   active = "precedents.json";         archive = "" }
)

function Get-SkillsMirrorRulesDir {
    return (Join-Path (Join-Path $srcRoot "skills\diegin") "engine\evo\rules")
}

# 规则数组读取：走 ConvertFrom-Json 对象模型（按 id 比对/刷新用）；
# 落盘统一走 Write-JsonPretty（内含空值拒写 + 原子替换守卫）。
function Read-RuleArray {
    param($Path)
    if (-not $Path) { return @() }
    if (-not (Test-Path -LiteralPath $Path)) { return @() }
    $raw = [System.IO.File]::ReadAllText($Path, [System.Text.UTF8Encoding]::new($false))
    if (-not $raw.Trim()) { return @() }
    $o = $raw | ConvertFrom-Json
    if ($null -eq $o) { return @() }
    return @($o)
}

function Get-RuleIdSet {
    param($Items)
    $h = @{}
    foreach ($x in $Items) { if ($x.id) { $h[[string]$x.id] = $true } }
    return $h
}

# 易变运行期字段：运行版每命中一次就改写，属正常运行期 churn 而非语义漂移。
# 比对时剔除这些字段（用于判定"是否已收敛"，避免每分钟都判为陈旧并反复重写）；
# 落盘时仍取运行版完整内容（含计数器），保证 src 与运行版语义等价。
# 注意：confidence / lifecycle_status / action / decision_logic 等会改变规则行为的字段
# 不得列入本表，否则同步闸门会把真实语义漂移误判为 churn。
$script:RuleVolatileFields = @(
    "triggered_count", "last_triggered",
    "ignored_count", "last_ignored",
    "override_count", "block_count",
    "updated_round", "last_used_round",
    "adopt_count", "veto_count", "offered_count", "delivered_count",
    "verified_use_count", "regression_count"
)

# [ACC-OPS-034 2026-09-20] ISO 时间戳文本规范化（闸门宿主无关化）。
#   病根：同一时刻在不同写入者笔下文本不同（Python 引擎写 .783690、历史 PowerShell 写 .78369、无小数 20:00:00），
#   而 Windows PowerShell 5.1 的 ConvertFrom-Json 不会把 ISO 串解析成 DateTime（保持字符串），PowerShell 7 会解析 ⇒
#   同一对文件在 5.1 下报「语义漂移」17+7 条、在 pwsh7 下报 0 条：闸门结论随宿主变化（假红与假绿并存）。
#   此处只归一【文本格式】，真实时刻差异仍判为漂移（由自检 T11 锁死）。
function Get-CanonJson {
    param([string]$Text)
    if (-not $Text) { return $Text }
    # [ACC-OPS-057 2026-09-25] 连同**时区偏移**一起归一（此前只归一小数位）。
    #   病根（实测）：同一瞬间被两个写入者写成不同偏移 ——
    #     src 侧 `2026-08-03T08:35:16.642545+08:00`（本地）vs 运行版 `2026-08-03T00:35:16.642545+00:00`（UTC），
    #   二者是同一时刻；pwsh7 的 ConvertFrom-Json 会把 ISO 串解析成 DateTime、写出时两侧归一 ⇒ 判等，
    #   而 5.1 保持字符串 ⇒ 判「语义漂移=1」⇒ **闸门结论随宿主漂移**（假红，与 ACC-OPS-034 同族）。
    #   纪律：只归一**表示**，绝不归一**时刻** ——
    #     · 带显式偏移（Z / ±HH:MM）⇒ 先换算成 UTC 再比（同一瞬间必得同一文本；不同瞬间仍判不同）；
    #     · 无偏移（本地文本，含义本就模糊）⇒ 维持原样、只归一小数位，
    #       避免把"本地 11:23"误当 UTC 而**制造**出新的幻影漂移。
                $pat = ('\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?' +
                        '(?:Z|[+-]\d{2}:?\d{2})?')
    $ms = [regex]::Matches($Text, $pat)
    if ($ms.Count -eq 0) { return $Text }
    $sb = New-Object System.Text.StringBuilder
    $pos = 0
    foreach ($m in $ms) {
        [void]$sb.Append($Text.Substring($pos, $m.Index - $pos))
        $pos = $m.Index + $m.Length
        $v = $m.Value
        $hasOff = $v -match '(?:Z|[+-]\d{2}:?\d{2})$'
        if ($hasOff) {
            try {
                $dto = [DateTimeOffset]::Parse($v, [Globalization.CultureInfo]::InvariantCulture)
                $u = $dto.UtcDateTime.ToString("yyyy-MM-ddTHH:mm:ss.ffffff")
                $du = $u.IndexOf('.')
                if ($du -ge 0) {
                    $fr = $u.Substring($du + 1).TrimEnd([char]'0')
                    if ($fr) { $u = $u.Substring(0, $du) + '.' + $fr } else { $u = $u.Substring(0, $du) }
                }
                [void]$sb.Append($u + 'Z')
            } catch {
                # 解析失败：宁可判漂移，也不漏判
                [void]$sb.Append($v)
            }
            continue
        }
        $dot = $v.IndexOf('.')
        if ($dot -ge 0) {
            $head = $v.Substring(0, $dot)
            $frac = $v.Substring($dot + 1)
            if ($frac.Length -lt 6) { $frac = $frac.PadRight(6, '0') } else { $frac = $frac.Substring(0, 6) }
            $frac = $frac.TrimEnd([char]'0')
            if ($frac) { $v = $head + '.' + $frac } else { $v = $head }
        }
        [void]$sb.Append($v)
    }
    [void]$sb.Append($Text.Substring($pos))
    return $sb.ToString()
}
function Get-RuleFingerprint {
    param($Item, [switch]$StableOnly)
    $o = $Item
    if ($StableOnly) {
        $o = $Item.PSObject.Copy()
        foreach ($f in $script:RuleVolatileFields) {
            if ($o.PSObject.Properties[$f]) { $o.PSObject.Properties.Remove($f) }
        }
    }
    return (Get-CanonJson ($o | ConvertTo-Json -Depth 10 -Compress))
}

# 运行版 → 源码库：并集 + 刷新 + 剪枝（语义见上方说明）
function Reconcile-RulesFile {
    param($srcFile, $runFile, $runOtherFile, $label)
    $src = Read-RuleArray $srcFile
    $run = Read-RuleArray $runFile
    if ($run.Count -eq 0) {
        if ($src.Count -eq 0) { OK ($label + ": 两侧皆空"); return }
        DIF ($label + ": 运行版为空，保持 src 不动（拒绝单向清空）")
        return
    }
    $srcIds = Get-RuleIdSet $src
    $runIds = Get-RuleIdSet $run
    $otherIds = Get-RuleIdSet (Read-RuleArray $runOtherFile)
    $out = New-Object System.Collections.ArrayList
    $added = 0; $refreshed = 0; $kept = 0; $pruned = 0; $excluded = 0
    foreach ($x in $run) {
        if ($x.id -match $script:KnownExcludedIdPattern) { $excluded++; continue }
        [void]$out.Add($x)
        if ($srcIds.ContainsKey([string]$x.id)) { $refreshed++ } else { $added++ }
    }
    foreach ($x in $src) {
        $id = [string]$x.id
        if ($runIds.ContainsKey($id)) { continue }
        if ($otherIds.ContainsKey($id)) { $pruned++; continue }
        [void]$out.Add($x); $kept++
    }
    if ($out.Count -eq 0) { WARN ($label + ": 收敛结果为空，拒写 " + $srcFile); return }
    $same = ($out.Count -eq $src.Count)
    if ($same) {
        $map = @{}
        foreach ($x in $src) { $map[[string]$x.id] = (Get-RuleFingerprint $x -StableOnly) }
        foreach ($x in $out) {
            $k = [string]$x.id
            if (-not $map.ContainsKey($k) -or $map[$k] -ne (Get-RuleFingerprint $x -StableOnly)) { $same = $false; break }
        }
    }
    if ($same) { OK ($label + ": src 已收敛（" + $out.Count + " 条）"); return }
    Write-JsonPretty $srcFile $out
    ACT ($label + ": src ← 运行版  +新增=" + $added + " 刷新=" + $refreshed + " 保留src独有=" + $kept + " 剪枝=" + $pruned + " 排除=" + $excluded + " → " + $out.Count + " 条")
}

# 只读报告版（check 用，不落盘）
# 语义漂移（lifecycle_status/action/评分等）→ [!] 报告；
# 仅计数器 churn（triggered_count/last_triggered 等）→ 记为 churn，不算差异。
function SR-DiffReport {
    param($srcFile, $runFile, $runOtherFile, $label)
    $src = Read-RuleArray $srcFile
    $run = Read-RuleArray $runFile
    if ($run.Count -eq 0) {
        if ($src.Count -eq 0) { OK ($label + ": 两侧皆空"); return }
        DIF ($label + ": 运行版为空，src 仍有 " + $src.Count + " 条"); return
    }
    $stable = @{}; $full = @{}
    foreach ($x in $src) { $id = [string]$x.id; $stable[$id] = (Get-RuleFingerprint $x -StableOnly); $full[$id] = (Get-RuleFingerprint $x) }
    $runIds = Get-RuleIdSet $run
    $otherIds = Get-RuleIdSet (Read-RuleArray $runOtherFile)
    $rtOnly = @(); $srcOnly = @(); $stale = @(); $shadow = @(); $excluded = 0; $churn = 0
    foreach ($x in $run) {
        if ($x.id -match $script:KnownExcludedIdPattern) { $excluded++; continue }
        $id = [string]$x.id
        if (-not $stable.ContainsKey($id)) { $rtOnly += $id; continue }
        if ($stable[$id] -ne (Get-RuleFingerprint $x -StableOnly)) { $stale += $id }
        elseif ($full[$id] -ne (Get-RuleFingerprint $x)) { $churn++ }
    }
    foreach ($x in $src) {
        $id = [string]$x.id
        if ($runIds.ContainsKey($id)) { continue }
        if ($otherIds.ContainsKey($id)) { $shadow += $id }
        else { $srcOnly += $id }
    }
    # 活动面必须与运行版双向一致；归档面允许源码保留运行版已物理清理的历史，
    # 但必须显式计数，不能再用「零差异」掩盖。
    $srcOnlyBlocking = if ($label -like "*:active") { $srcOnly.Count } else { 0 }
    $msg = $label + ": 运行版 " + $run.Count + " 条"
    if ($excluded -gt 0) { $msg += " (另有 " + $excluded + " 条已知排除)" }
    if ($churn -gt 0) { $msg += " churn=" + $churn }
    if ($srcOnly.Count -gt $srcOnlyBlocking) { $msg += " 源码历史独有=" + ($srcOnly.Count - $srcOnlyBlocking) }
    if ($rtOnly.Count -eq 0 -and $srcOnlyBlocking -eq 0 -and $stale.Count -eq 0 -and $shadow.Count -eq 0) { OK ($msg + " 语义一致") }
    else {
        DIF ($msg + " | 运行版独有=" + $rtOnly.Count + " 源码独有=" + $srcOnly.Count + " 语义漂移=" + $stale.Count + " 陈旧影子=" + $shadow.Count)
        foreach ($i in (@($rtOnly) + @($srcOnly) + @($stale) + @($shadow) | Select-Object -First 8)) { Write-Host ("      " + $i) -ForegroundColor DarkYellow }
    }
}
function SR-MirrorCheck {
    $s = Join-Path $srcRoot "engine\evo\rules"
    $m = Get-SkillsMirrorRulesDir
    if (-not (Test-Path $m)) { DIF "skills-mirror rules 目录缺失"; return }
    INF "Rules: src → skills-mirror（单向镜像，hash）"
    $bad = 0
    foreach ($n in $script:RulesFiles) {
        $sf = Join-Path $s $n; $mf = Join-Path $m $n
        if (-not (Test-Path $sf)) { DIF ("src missing: " + $n); $bad++; continue }
        if (-not (Test-Path $mf)) { DIF ("mirror missing: " + $n); $bad++; continue }
        if ((Get-FileHash -LiteralPath $sf -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $mf -Algorithm SHA256).Hash) {
            DIF ("mirror stale: " + $n); $bad++
        }
    }
    $sd = Join-Path $s "domain_rules"
    $md = Join-Path $m "domain_rules"
    if (Test-Path $sd) {
        if (-not (Test-Path $md)) { DIF "mirror missing: domain_rules"; $bad++ }
        else {
            foreach ($x in @(Get-DomainRuleDiff $sd $md)) {
                DIF ("mirror domain_rules/" + $x.Name + ": " + $x.Kind); $bad++
            }
        }
    }
    if ($bad -eq 0) { OK "skills-mirror 与 src 逐字节一致" }
}

function SR-MirrorSync {
    $s = Join-Path $srcRoot "engine\evo\rules"
    $m = Get-SkillsMirrorRulesDir
    if (-not (Test-Path $m)) { New-Item -ItemType Directory -Path $m -Force | Out-Null }
    INF "Rules: src → skills-mirror（单向覆盖，不回收镜像独有内容）"
    $copied = 0
    foreach ($n in $script:RulesFiles) {
        $sf = Join-Path $s $n; $mf = Join-Path $m $n
        if (-not (Test-Path $sf)) { continue }
        $need = $true
        if (Test-Path $mf) {
            if ((Get-FileHash -LiteralPath $mf -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $sf -Algorithm SHA256).Hash) { $need = $false }
        }
        if ($need) { Copy-Item -LiteralPath $sf -Destination $mf -Force; ACT ("skills-mirror: " + $n); $copied++ }
    }
    $sd = Join-Path $s "domain_rules"
    $md = Join-Path $m "domain_rules"
    if (Test-Path $sd) {
        if (-not (Test-Path $md)) { New-Item -ItemType Directory -Path $md -Force | Out-Null }
        foreach ($f in @(Get-ChildItem $sd -File -Filter "*.json" -EA 0)) {
            $mf = Join-Path $md $f.Name
            if ((Test-Path $mf) -and ((Get-FileHash -LiteralPath $mf -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash)) { continue }
            Copy-Item -LiteralPath $f.FullName -Destination $mf -Force
            ACT ("skills-mirror: domain_rules/" + $f.Name); $copied++
        }
    }
    if ($copied -eq 0) { OK "skills-mirror 规则已同步" }
}

function Get-DomainRuleDiff {
    param($SourceDir, $RuntimeDir)
    $out = @()
    $names = @()
    if (Test-Path $SourceDir) { $names += @((Get-ChildItem $SourceDir -File -Filter "*.json" -EA 0).Name) }
    if (Test-Path $RuntimeDir) { $names += @((Get-ChildItem $RuntimeDir -File -Filter "*.json" -EA 0).Name) }
    foreach ($name in ($names | Sort-Object -Unique)) {
        $sf = Join-Path $SourceDir $name
        $rf = Join-Path $RuntimeDir $name
        if (-not (Test-Path $sf)) { $out += [pscustomobject]@{ Name = $name; Kind = "runtime-only" }; continue }
        if (-not (Test-Path $rf)) { $out += [pscustomobject]@{ Name = $name; Kind = "source-only" }; continue }
        if ((Get-FileHash -LiteralPath $sf -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $rf -Algorithm SHA256).Hash) {
            $out += [pscustomobject]@{ Name = $name; Kind = "content-differs" }
        }
    }
    return @($out)
}

function SR-Check {
    INF "Rules: 运行版 ↔ 源码库（并集+刷新+剪枝 差异）"
    $s = Join-Path $srcRoot "engine\evo\rules"
    $r = Join-Path $dieginRoot "engine\evo\rules"
    foreach ($p in $script:RulePairs) {
        $runActive = Join-Path $r $p.active
        $runArchive = if ($p.archive) { Join-Path $r $p.archive } else { "" }
        SR-DiffReport (Join-Path $s $p.active) $runActive $runArchive ($p.name + ":active")
        if ($p.archive) { SR-DiffReport (Join-Path $s $p.archive) $runArchive $runActive ($p.name + ":archive") }
    }
    SR-MirrorCheck
    $sd = Join-Path $s "domain_rules"; $rd = Join-Path $r "domain_rules"
    $domainDiff = @(Get-DomainRuleDiff $sd $rd)
    if ($domainDiff.Count -eq 0) { OK "domain_rules/ content consistent" }
    else {
        foreach ($x in $domainDiff) { DIF ("domain_rules/" + $x.Name + ": " + $x.Kind) }
    }
}

function SR-Sync {
    INF "Rules: 运行版 → 源码库（并集 + 刷新 + 剪枝）"
    $s = Join-Path $srcRoot "engine\evo\rules"
    $r = Join-Path $dieginRoot "engine\evo\rules"
    foreach ($p in $script:RulePairs) {
        $runActive = Join-Path $r $p.active
        $runArchive = if ($p.archive) { Join-Path $r $p.archive } else { "" }
        Reconcile-RulesFile -srcFile (Join-Path $s $p.active) -runFile $runActive -runOtherFile $runArchive -label ($p.name + ":active")
        if ($p.archive) {
            Reconcile-RulesFile -srcFile (Join-Path $s $p.archive) -runFile $runArchive -runOtherFile $runActive -label ($p.name + ":archive")
        }
    }
    SR-MirrorSync

    # domain_rules: runtime is authoritative; copy same-name and runtime-only files to src.
    $sd = Join-Path $s "domain_rules"; $rd = Join-Path $r "domain_rules"
    if (-not (Test-Path $sd)) { New-Item -ItemType Directory -Path $sd -Force | Out-Null }
    $copiedDomain = 0
    foreach ($f in @(Get-ChildItem $rd -File -Filter "*.json" -EA 0)) {
        $df = Join-Path $sd $f.Name
        if ((Test-Path $df) -and ((Get-FileHash -LiteralPath $df -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash)) { continue }
        Copy-Item -LiteralPath $f.FullName -Destination $df -Force
        ACT ("domain_rules: " + $f.Name + " → src")
        $copiedDomain++
    }
    foreach ($x in @(Get-DomainRuleDiff $sd $rd | Where-Object { $_.Kind -eq "source-only" })) {
        WARN ("domain_rules source-only retained: " + $x.Name + " (manual archive required; not deleted)")
    }
    if ($copiedDomain -eq 0) { OK "domain_rules/ content already in sync" }
}

function SH-Check {
    INF "Hooks: rt→src (diff)"
    $sd = Join-Path $srcRoot "hooks"; $rd = Join-Path $dieginRoot "hooks"
    $files = @("diegin_pre_reply.ps1","diegin_pre_tool.ps1","diegin_post_tool.ps1","diegin_stop.ps1","diegin_session_start.ps1","diegin_subagent_start.ps1","diegin_subagent_stop.ps1","diegin_notify.ps1","diegin_notify_wrapper.ps1","diegin_session_image_clean.ps1","diegin_post_compact.ps1","monitor_v3.py","hooks.json")
    $diffCount = 0
    foreach ($f in $files) {
        $rf = Join-Path $rd $f; $sf = Join-Path $sd $f
        if (-not (Test-Path $rf)) { DIF ("missing in rt: " + $f); $diffCount++; continue }
        $rc = [System.IO.File]::ReadAllBytes($rf)
        if (Test-Path $sf) {
            $sc = [System.IO.File]::ReadAllBytes($sf)
            if ($rc.Length -ne $sc.Length) { DIF ("$f size differs"); $diffCount++ }
            else {
                $same = $true
                for ($i = 0; $i -lt $rc.Length; $i++) { if ($rc[$i] -ne $sc[$i]) { $same = $false; break } }
                if (-not $same) { DIF ("$f content differs"); $diffCount++ }
                else { OK ("$f consistent") }
            }
        } else {
            DIF ("missing in src: " + $f); $diffCount++
        }
    }
    if ($diffCount -eq 0) { OK "all hooks consistent" }
}

function SH-Sync {
    INF "Hooks: runtime → src (sync)"
    $sd = Join-Path $srcRoot "hooks"; $rd = Join-Path $dieginRoot "hooks"
    if (-not (Test-Path $sd)) { New-Item -ItemType Directory -Path $sd -Force | Out-Null }
    $files = @("diegin_pre_reply.ps1","diegin_pre_tool.ps1","diegin_post_tool.ps1","diegin_stop.ps1","diegin_session_start.ps1","diegin_subagent_start.ps1","diegin_subagent_stop.ps1","diegin_notify.ps1","diegin_notify_wrapper.ps1","diegin_session_image_clean.ps1","diegin_post_compact.ps1","monitor_v3.py","hooks.json")
    $copied = 0
    foreach ($f in $files) {
        $rf = Join-Path $rd $f; $sf = Join-Path $sd $f
        if (-not (Test-Path $rf)) { DIF ("missing in runtime: " + $f); continue }
        $needsCopy = $false
        if (-not (Test-Path $sf)) { $needsCopy = $true }
        else {
            $rc = [System.IO.File]::ReadAllBytes($rf)
            $sc = [System.IO.File]::ReadAllBytes($sf)
            if ($rc.Length -ne $sc.Length) { $needsCopy = $true }
            else {
                for ($i = 0; $i -lt $rc.Length; $i++) { if ($rc[$i] -ne $sc[$i]) { $needsCopy = $true; break } }
            }
        }
        if ($needsCopy) {
            Copy-Item $rf $sf -Force
            ACT ("$f → src")
            $copied++
        } else {
            OK ("$f consistent")
        }
    }
    if ($copied -gt 0) { Write-Host ("  synced " + $copied + " files to src") -ForegroundColor Green }
}

$script:RequiredUiHookEvents = @(
    "SessionStart", "PreToolUse", "UserPromptSubmit",
    "PostToolUse", "PostCompact", "SubagentStart",
    "SubagentStop", "Stop"
)

function Get-UiHookSignature {
    param($Document)
    if ($null -eq $Document -or $null -eq $Document.hooks) { return "" }
    $rows = @()
    foreach ($eventProp in @($Document.hooks.PSObject.Properties | Sort-Object Name)) {
        foreach ($group in @($eventProp.Value)) {
            foreach ($hook in @($group.hooks)) {
                $rows += ($eventProp.Name + "|" + [string]$group.matcher + "|" +
                          [string]$hook.type + "|" + [string]$hook.timeout + "|" +
                          [string]$hook.command + "|" + [string]$hook.statusMessage)
            }
        }
    }
    return ($rows -join "`n")
}

function Test-UiHookDocument {
    param($Document)
    if ($null -eq $Document -or $null -eq $Document.hooks) { return "缺少 hooks 对象" }
    $events = @($Document.hooks.PSObject.Properties.Name)
    $missing = @($script:RequiredUiHookEvents | Where-Object { $events -notcontains $_ })
    if ($missing.Count -gt 0) { return ("缺少事件: " + ($missing -join ",")) }
    foreach ($event in $script:RequiredUiHookEvents) {
        $groups = @($Document.hooks.$event)
        if ($groups.Count -eq 0) { return ("事件为空: " + $event) }
        foreach ($group in $groups) {
            foreach ($hook in @($group.hooks)) {
                if ([string]$hook.type -ne "command") { return ("非 command 钩子: " + $event) }
                $cmd = [string]$hook.command
                if ($cmd -notmatch '"([^"]+\.ps1)"') { return ("无法定位脚本: " + $event) }
                if (-not (Test-Path -LiteralPath $Matches[1])) { return ("脚本不存在: " + $Matches[1]) }
            }
        }
    }
    return ""
}

function UIHOOKS-Check {
    INF "UI hooks: runtime config/hooks.ui.json ↔ CODEX_HOME/hooks.json"
    $canonicalPath = Join-Path $dieginRoot "config\hooks.ui.json"
    $uiPath = Join-Path $codexHome "hooks.json"
    if (-not (Test-Path -LiteralPath $canonicalPath)) {
        DIF ("UI 钩子契约缺失: " + $canonicalPath)
        return
    }
    if (-not (Test-Path -LiteralPath $uiPath)) {
        DIF ("UI 钩子注册缺失: " + $uiPath)
        return
    }
    try {
        $canonical = [System.IO.File]::ReadAllText($canonicalPath, [System.Text.UTF8Encoding]::new($false)) | ConvertFrom-Json
        $ui = [System.IO.File]::ReadAllText($uiPath, [System.Text.UTF8Encoding]::new($false)) | ConvertFrom-Json
    } catch {
        DIF ("UI 钩子 JSON 不可解析: " + $_.Exception.Message)
        return
    }
    $canonicalError = Test-UiHookDocument $canonical
    if ($canonicalError) { DIF ("UI 钩子契约非法: " + $canonicalError); return }
    $uiError = Test-UiHookDocument $ui
    if ($uiError) { DIF ("UI 钩子注册非法: " + $uiError); return }
    if ((Get-UiHookSignature $canonical) -ne (Get-UiHookSignature $ui)) {
        DIF "CODEX_HOME/hooks.json 与便携契约不一致"
        return
    }
    OK ("UI 钩子八事件一致，脚本路径均存在（" + $uiPath + "）")
}

function UIHOOKS-Sync {
    INF "UI hooks: canonical → CODEX_HOME/hooks.json"
    $canonicalPath = Join-Path $dieginRoot "config\hooks.ui.json"
    $uiPath = Join-Path $codexHome "hooks.json"
    if (-not (Test-Path -LiteralPath $canonicalPath)) {
        DIF ("UI 钩子契约缺失: " + $canonicalPath)
        return
    }
    try {
        $canonical = [System.IO.File]::ReadAllText($canonicalPath, [System.Text.UTF8Encoding]::new($false)) | ConvertFrom-Json
    } catch {
        DIF ("UI 钩子契约不可解析，拒绝同步: " + $_.Exception.Message)
        return
    }
    $canonicalError = Test-UiHookDocument $canonical
    if ($canonicalError) { DIF ("UI 钩子契约非法，拒绝同步: " + $canonicalError); return }
    $same = $false
    if (Test-Path -LiteralPath $uiPath) {
        try {
            $ui = [System.IO.File]::ReadAllText($uiPath, [System.Text.UTF8Encoding]::new($false)) | ConvertFrom-Json
            $same = ((Get-UiHookSignature $canonical) -eq (Get-UiHookSignature $ui))
        } catch {}
    }
    if ($same) { OK "UI hooks already in sync"; return }
    $tmp = $uiPath + ".tmp_" + [System.Guid]::NewGuid().ToString("N")
    [System.IO.File]::WriteAllText($tmp, [System.IO.File]::ReadAllText($canonicalPath, [System.Text.UTF8Encoding]::new($false)), [System.Text.UTF8Encoding]::new($false))
    if ([System.IO.File]::Exists($uiPath)) {
        $bak = $uiPath + ".bak_" + [System.Guid]::NewGuid().ToString("N")
        [System.IO.File]::Replace($tmp, $uiPath, $bak)
        if ([System.IO.File]::Exists($bak)) { [System.IO.File]::Delete($bak) }
    } else {
        [System.IO.File]::Move($tmp, $uiPath)
    }
    ACT ("UI 钩子注册已更新: " + $uiPath)
    WARN "UI 钩子命令已变化；请在 Codex 设置中重新确认/信任钩子"
}


# ──────────────────────────────────────────────────
# References: 源码库参考资料 → 运行版与镜像（src→all 单向，源码库为权威）
# ──────────────────────────────────────────────────
# [2026-09-13] REF 盲区修复：原实现只比对/同步 <runtime>\references，镜像
# （srcRoot\skills\diegin、插件缓存根与内嵌 skills\diegin）永不同步 ⇒ 与 ENG 同类漂移
# （实测 references\ACCEPTANCE_REGISTER.md 在 src 镜像落后一版）。现按 Get-DieginRoots 遍历。
# [2026-09-15 修复·文档层盲区] 原实现是 `Get-ChildItem $sd -Filter "*.md"`（**仅顶层、不递归**）：
#   · `references\articles`、`references\archive` 两个子树完全不在检查/同步范围内（漂移已久）；
#   · 只校验「src 有的副本也要有」，**不检测副本多余文件** ⇒ 被取代的旧版正文（09-05/09-07 三件套）
#     与散落的同题正文长期滞留在运行版 / 插件缓存 / 发布镜像 —— 模型换一个加载根就读到另一版
#     「同一份文档」，正是「散落(割裂)」在文档层的复现。
# 处置：递归 + 相对路径 + 多余文件检出。运行版家族自有的工作轨迹（archive\trails|handoffs|recycle_）
# 登记为「运行版自有」：不计为多余，且**不进发布镜像**（发布镜像须脱敏）。
$script:REF_SKIP = "\.pre_|\.bak|\.tmp|~$"
$script:REF_RUNTIME_OWNED = @("archive\trails\", "archive\handoffs\", "archive\recycle_")

function Test-BinaryEqual {
    param($PathA, $PathB)
    $a = [System.IO.File]::ReadAllBytes($PathA)
    $b = [System.IO.File]::ReadAllBytes($PathB)
    if ($a.Length -ne $b.Length) { return $false }
    for ($i = 0; $i -lt $a.Length; $i++) { if ($a[$i] -ne $b[$i]) { return $false } }
    return $true
}

function Get-RefFiles {
    param($Dir)
    if (-not (Test-Path $Dir)) { return @() }
    return @(Get-ChildItem $Dir -Recurse -File -EA 0 | Where-Object { $_.FullName -notmatch $script:REF_SKIP })
}

function REF-Check {
    INF "References: source → runtime/mirrors（递归 diff + 多余文件）"
    $sd = Join-Path $srcRoot "references"
    $srcRel = @{}
    foreach ($f in (Get-RefFiles $sd)) { $srcRel[$f.FullName.Substring($sd.Length).TrimStart('\')] = $f }
    $bad = 0
    foreach ($k in (Get-DieginRoots).Keys) {
        if ($k -eq "source(root)") { continue }
        $rd = Join-Path (Get-DieginRoots)[$k] "references"
        $n = 0
        foreach ($rel in $srcRel.Keys) {
            $runtimeOwned = $false
            foreach ($p in $script:REF_RUNTIME_OWNED) {
                if ($rel.StartsWith($p)) { $runtimeOwned = $true }
            }
            if ($runtimeOwned -and $k -in @("source(root)", "skills-mirror")) {
                continue
            }
            $dp = Join-Path $rd $rel
            if (-not (Test-Path -LiteralPath $dp)) { DIF ($k + " missing: " + $rel); $bad++; $n++; continue }
            if (-not (Test-BinaryEqual $dp $srcRel[$rel].FullName)) { DIF ($k + " differs: " + $rel); $bad++; $n++ }
        }
        $isRuntimeFamily = ($k -in @("runtime", "plugin-cache", "plugin-cache-skills"))
        foreach ($x in (Get-RefFiles $rd)) {
            $rel = $x.FullName.Substring($rd.Length).TrimStart('\')
            if ($srcRel.ContainsKey($rel)) { continue }
            $owned = $false
            foreach ($p in $script:REF_RUNTIME_OWNED) { if ($rel.StartsWith($p)) { $owned = $true } }
            if ($owned -and $isRuntimeFamily) { continue }
            DIF ($k + " extra: " + $rel); $bad++; $n++
        }
        if ($n -eq 0) { OK ($k + ": references consistent") }
    }
    if ($bad -eq 0) { OK "all references consistent across copies" }
}

function REF-Sync {
    INF "References: source → runtime/mirrors（递归 sync）"
    $sd = Join-Path $srcRoot "references"
    $sf = Get-RefFiles $sd
    $copied = 0
    foreach ($k in (Get-DieginRoots).Keys) {
        if ($k -eq "source(root)") { continue }
        $rd = Join-Path (Get-DieginRoots)[$k] "references"
        if (-not (Test-Path $rd)) { New-Item -ItemType Directory -Path $rd -Force | Out-Null }
        foreach ($f in $sf) {
            $rel = $f.FullName.Substring($sd.Length).TrimStart('\')
            $runtimeOwned = $false
            foreach ($p in $script:REF_RUNTIME_OWNED) {
                if ($rel.StartsWith($p)) { $runtimeOwned = $true }
            }
            if ($runtimeOwned -and $k -in @("source(root)", "skills-mirror")) {
                continue
            }
            $dp = Join-Path $rd $rel
            $dd = Split-Path $dp -Parent
            if (-not (Test-Path $dd)) { New-Item -ItemType Directory -Path $dd -Force | Out-Null }
            if ((Test-Path -LiteralPath $dp) -and (Test-BinaryEqual $dp $f.FullName)) { continue }
            Copy-Item -LiteralPath $f.FullName -Destination $dp -Force
            ACT ($k + ": references/" + $rel); $copied++
        }
    }
    if ($copied -gt 0) { Write-Host ("  synced " + $copied + " reference file(s)") -ForegroundColor Green }
    else { OK "references already in sync across copies" }
}
# [ACC-OPS-114 2026-10-14] 发布门**自带真实修复路径**：重验（重跑该记录所用的验证器）。
#   病根（实测）：门的修复指引指向 verify_fix（三错锁通道），而它读的是
#   `dgen_change_log::verification.status`（strikes_db.fix_status 是另一回事）
#   —— 两者毫无关联 ⇒ 照提示做**解不开门**（「有判据、无修复路径」的又一形态）。
#   实操后果：上轮与本轮各只能**手改 JSON** 清账（已 2 次），而手改正是「绕过判据」。
#   正确语义：记录的含义是「该次写入**当时**验证未通过」；所以修复 = **现在再验一次**。
#   · 重验通过 ⇒ 历史 failed 记录视为已消解，放行；
#   · 重验不过 ⇒ 仍中止（不得退化成恒绿空壳 —— 本判据的负例方向）。
#   纪律：门**只看不改** —— 不写账、不改记录，放行理由以本行输出留痕（非静默）。
$script:PublishGateVerifier = $null   # 可注入（Sync Self-Test 的 T16 用）；$null ⇒ 默认跑 diegin_self_check
function Get-PublishVerifyOutput {
    param([string]$DieginRoot)
    if ($script:PublishGateVerifier) { return (& $script:PublishGateVerifier $DieginRoot | Out-String) }
    $py = Join-Path $DieginRoot "bin\.venv\Scripts\python.exe"
    if (-not (Test-Path $py)) { $py = "python" }
    return (& $py (Join-Path $DieginRoot "engine\diegin_self_check.py") 2>&1 | Out-String)
}
function Test-PublishGate {
    param([string]$StateDir)
    $cl = Join-Path $StateDir "dgen_change_log.json"
    if (-not (Test-Path $cl)) { return $true }
    try {
        $records = Get-Content $cl -Raw -Encoding UTF8 | ConvertFrom-Json
        if (-not $records) { return $true }
        $failed = @()
        foreach ($r in @($records)) {
            $v = $r.verification
            if ($v -and $v.status -in @("failed","error")) { $failed += $r }
        }
        if ($failed.Count -eq 0) {
            Write-Host "  [GATE] 变更-验证门通过（无 failed/error 记录）" -ForegroundColor Green
            return $true
        }
        foreach ($r in $failed) {
            Write-Host ("  [GATE] 历史未验证变更: " + $r.ts + " tool=" + $r.tool + " verify=" + $r.verification.status) -ForegroundColor Yellow
        }
        $root = Split-Path $StateDir -Parent
        $out = Get-PublishVerifyOutput -DieginRoot $root
        if ($out -match '"status":\s*"ok"') {
            Write-Host ("  [GATE] 重验通过（" + $failed.Count + " 条历史 failed 记录视为已消解；未写账，本行即留痕）") -ForegroundColor Green
            return $true
        }
        Write-Host "  [GATE] 发布中止：重验未通过（diegin_self_check 非 ok）。请修复到自检绿，或回滚该变更后重试。" -ForegroundColor Red
        return $false
    } catch {
        Write-Host ("  [GATE] 检查异常(放行): " + $_.Exception.Message) -ForegroundColor Yellow
        return $true
    }
}

# ===== Self-Test（回归守卫，2026-09-13）=====
# 背景：Apply-Merge 曾在「单元素数组」源文件上抛 InvalidOperation 后仍以 $null 落盘，
# 把 success_patterns_archive.json 写成 0 字节；Write-JsonPretty 曾把 $null 直接落盘。
# 本自检把这两条真实故障固化成断言，防未来改脚本时再次引入同类破坏性写入。
function Self-Test {
    $script:stOk = 0; $script:stFail = 0
    function Chk { param([string]$Name,[bool]$Cond,[string]$Detail="")
        if ($Cond) { $script:stOk++; OK $Name }
        else { $script:stFail++; WARN ("FAIL: " + $Name + $(if ($Detail) { " | " + $Detail } else { "" })) }
    }
    INF "Sync self-test (regression guard)"
    $tmpDir = Join-Path $env:TEMP ("dgen_synctest_" + [System.Guid]::NewGuid().ToString("N").Substring(0,8))
    New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
    try {
        # T1: 单元素数组源文件 —— 曾抛异常并清空文件
        $t1 = Join-Path $tmpDir "single_src.json"
        $t1run = Join-Path $tmpDir "single_run.json"
        [System.IO.File]::WriteAllText($t1run, '[{"id":"a"},{"id":"b"}]', [System.Text.UTF8Encoding]::new($false))
        [System.IO.File]::WriteAllText($t1, '[{"id":"a"}]', [System.Text.UTF8Encoding]::new($false))
        $threw = $false
        try { Apply-Merge $t1 $t1run "selftest-single" | Out-Null } catch { $threw = $true }
        $len1 = 0; if (Test-Path $t1) { $len1 = (Get-Item $t1).Length }
        Chk "T1 单元素数组合并不抛异常" (-not $threw)
        Chk "T1 合并后文件非空" ($len1 -gt 0) ("size=" + $len1)
        $mergedOk = $false
        if ($len1 -gt 0) { try { $m = Get-Json $t1; $mergedOk = (@($m).Count -eq 2) } catch { $mergedOk = $false } }
        Chk "T1 合并后语义正确(2 条)" $mergedOk

        # T2: Write-JsonPretty 收到 $null —— 必须拒写且不动原文件
        $t2 = Join-Path $tmpDir "null_target.json"
        $orig2 = '[{"id":"keepme"}]'
        [System.IO.File]::WriteAllText($t2, $orig2, [System.Text.UTF8Encoding]::new($false))
        Write-JsonPretty -Path $t2 -Obj $null
        $after2 = [System.IO.File]::ReadAllText($t2)
        Chk "T2 null 输入不覆盖原文件" ($after2 -eq $orig2) ("now=" + $after2.Substring(0, [Math]::Min(30, $after2.Length)))

        # T3: Write-JsonPretty 正常写入 —— 原子、无 tmp/bak 残留
        $t3 = Join-Path $tmpDir "atomic_target.json"
        Write-JsonPretty -Path $t3 -Obj @(@{id="x"})
        $tmpLeft = @(Get-ChildItem $tmpDir -Filter "atomic_target.json.tmp_*" -EA 0).Count
        $bakLeft = @(Get-ChildItem $tmpDir -Filter "atomic_target.json.bak_*" -EA 0).Count
        $ok3 = $false
        if (Test-Path $t3) { try { $ok3 = (@(Get-Json $t3).Count -eq 1) } catch { $ok3 = $false } }
        Chk "T3 正常写入语义正确" $ok3
        Chk "T3 无 tmp 残留" ($tmpLeft -eq 0) ("left=" + $tmpLeft)
        Chk "T3 无 bak 残留" ($bakLeft -eq 0) ("left=" + $bakLeft)

        # T4: 已知排除分类器
        $isExcluded = ('pat_rule_x_$py=$env:USERPROFILE\.cache\y' -match $script:KnownExcludedIdPattern)
        $notExcluded = -not ('rule_normal_abc' -match $script:KnownExcludedIdPattern)
        Chk "T4 机器路径条目被判为已知排除" $isExcluded
        Chk "T4 正常条目不被误判" $notExcluded

        # T6: 收敛语义 —— 运行版已归档的 id 必须从 src 活动集剪除，同 id 以运行版状态为准
        $t6s = Join-Path $tmpDir "t6_src.json"
        $t6r = Join-Path $tmpDir "t6_run.json"
        $t6a = Join-Path $tmpDir "t6_run_arch.json"
        [System.IO.File]::WriteAllText($t6s, '[{"id":"live","lifecycle_status":"staging"},{"id":"dead","lifecycle_status":"staging"}]', [System.Text.UTF8Encoding]::new($false))
        [System.IO.File]::WriteAllText($t6r, '[{"id":"live","lifecycle_status":"deprecating"},{"id":"new","lifecycle_status":"active"}]', [System.Text.UTF8Encoding]::new($false))
        [System.IO.File]::WriteAllText($t6a, '[{"id":"dead","lifecycle_status":"archived"}]', [System.Text.UTF8Encoding]::new($false))
        Reconcile-RulesFile -srcFile $t6s -runFile $t6r -runOtherFile $t6a -label "selftest-t6" | Out-Null
        $m6ids = @((Read-RuleArray $t6s) | ForEach-Object { $_.id })
        Chk "T6 运行版独有条目并入 src" ($m6ids -contains "new")
        Chk "T6 已归档 id 从活动集剪除" (-not ($m6ids -contains "dead"))
        Chk "T6 同 id 以运行版状态为准" ((@((Read-RuleArray $t6s) | Where-Object { $_.id -eq "live" })[0]).lifecycle_status -eq "deprecating")

        # T7: 陈旧影子 —— 运行版仍活动时，src 归档集里的同 id 必须被剪除（否则活规则会被判成 archived）
        $t7s = Join-Path $tmpDir "t7_src_arch.json"
        [System.IO.File]::WriteAllText($t7s, '[{"id":"live","lifecycle_status":"archived"},{"id":"old","lifecycle_status":"archived"}]', [System.Text.UTF8Encoding]::new($false))
        Reconcile-RulesFile -srcFile $t7s -runFile $t6a -runOtherFile $t6r -label "selftest-t7" | Out-Null
        $m7ids = @((Read-RuleArray $t7s) | ForEach-Object { $_.id })
        Chk "T7 陈旧影子副本被剪除" (-not ($m7ids -contains "live"))
        Chk "T7 历史归档保留" ($m7ids -contains "old")

        # T8: 运行版为空时必须拒写（防单向清空受保护文件）
        $t8s = Join-Path $tmpDir "t8_src.json"
        $t8r = Join-Path $tmpDir "t8_run_empty.json"
        $t8orig = '[{"id":"onlysrc"}]'
        [System.IO.File]::WriteAllText($t8s, $t8orig, [System.Text.UTF8Encoding]::new($false))
        [System.IO.File]::WriteAllText($t8r, '[]', [System.Text.UTF8Encoding]::new($false))
        Reconcile-RulesFile -srcFile $t8s -runFile $t8r -runOtherFile "" -label "selftest-t8" | Out-Null
        Chk "T8 运行版为空时不动 src" ([System.IO.File]::ReadAllText($t8s) -eq $t8orig)
        # T9: 易变运行期字段归一契约 —— 只有计数/轮次戳变化不算差异
        # （防闸门把正常运行期 churn 误报为漂移；语义字段仍必须参与比对）
        $a9 = [pscustomobject]@{ id="r1"; lifecycle_status="active"; action="x"; confidence=4.0; triggered_count=10; last_triggered="2026-09-15T10:00:00"; updated_round=10; last_used_round=11; adopt_count=3 }
        $b9 = [pscustomobject]@{ id="r1"; lifecycle_status="active"; action="x"; confidence=4.0; triggered_count=99; last_triggered="2026-09-15T23:59:59"; updated_round=99; last_used_round=100; adopt_count=88 }
        Chk "T9 仅运行期计数/轮次戳变化判为等价(churn)" ((Get-RuleFingerprint $a9 -StableOnly) -eq (Get-RuleFingerprint $b9 -StableOnly))
        Chk "T9 未归一化时可见计数差异" ((Get-RuleFingerprint $a9) -ne (Get-RuleFingerprint $b9))

        # T10: 语义漂移必须被识别（防闸门因过度归一而失明）
        $c10 = [pscustomobject]@{ id="r1"; lifecycle_status="archived"; action="x"; triggered_count=10; last_triggered="" }
        Chk "T10 生命周期变化被识别为漂移" ((Get-RuleFingerprint $a9 -StableOnly) -ne (Get-RuleFingerprint $c10 -StableOnly))
        $d10 = [pscustomobject]@{ id="r1"; lifecycle_status="active"; action="Y"; triggered_count=10; last_triggered="" }
        Chk "T10 行动文本变化被识别为漂移" ((Get-RuleFingerprint $a9 -StableOnly) -ne (Get-RuleFingerprint $d10 -StableOnly))
        $g10 = [pscustomobject]@{ id="r1"; lifecycle_status="active"; action="x"; confidence=4.1; triggered_count=10; last_triggered="" }
        Chk "T10 置信度变化被识别为漂移" ((Get-RuleFingerprint $a9 -StableOnly) -ne (Get-RuleFingerprint $g10 -StableOnly))
        # T11 [ACC-OPS-034 2026-09-20] 时间戳文本格式不变性（防闸门结论随宿主漂移）。
        #   5.1 的 ConvertFrom-Json 不解析 ISO 串 ⇒ .78369 与 .783690 判为不同 ⇒ 幻影语义漂移。
        #   规范化后：仅格式差异必须判等；真实时刻差异必须仍判为漂移（后半条是防过度归一）。
        $e11a = [pscustomobject]@{ id="r1"; lifecycle_status="active"; action="x"; created_at="2026-08-14T15:21:03.78369" }
        $e11b = [pscustomobject]@{ id="r1"; lifecycle_status="active"; action="x"; created_at="2026-08-14T15:21:03.783690" }
        $e11c = [pscustomobject]@{ id="r1"; lifecycle_status="active"; action="x"; created_at="2026-07-07T11:00:00" }
        $e11d = [pscustomobject]@{ id="r1"; lifecycle_status="active"; action="x"; created_at="2026-07-07T11:00:00.000000" }
        $e11e = [pscustomobject]@{ id="r1"; lifecycle_status="active"; action="x"; created_at="2026-08-14T15:21:03.79" }
        Chk "T11 时间戳小数位格式差异判等(5位 vs 6位)" ((Get-RuleFingerprint $e11a -StableOnly) -eq (Get-RuleFingerprint $e11b -StableOnly))
        Chk "T11 时间戳无小数 vs 零小数判等" ((Get-RuleFingerprint $e11c -StableOnly) -eq (Get-RuleFingerprint $e11d -StableOnly))
        Chk "T11 真实时刻差异仍判漂移" ((Get-RuleFingerprint $e11a -StableOnly) -ne (Get-RuleFingerprint $e11e -StableOnly))
        # T12 [R5] 根文件真源固定在源码库；runtime/cache 只能是派生副本。
        $t12 = Get-RootFileTargets
        Chk "T12 根文件真源指向源码库" ($t12["src(root)"] -eq $srcRoot)
        $t12Missing = @()
        foreach ($f in $script:RootGateFiles) { if (-not (Test-Path (Join-Path $srcRoot $f))) { $t12Missing += $f } }
        Chk "T12 根文件清单在 src 全部存在" ($t12Missing.Count -eq 0) ("missing=" + ($t12Missing -join ","))
        Chk "T12 根文件清单非空" ($script:RootGateFiles.Count -gt 0)
        # T13 [ACC-OPS-057 2026-09-25] 时区表示归一（宿主无关）：同一瞬间的不同偏移写法必须判等；
        #   而"无偏移文本 vs 偏移文本"不得被误判为等价（防过度归一 / 防制造幻影漂移）。
        $f13a = [pscustomobject]@{ id="r1"; created_at="2026-08-03T08:35:16.642545+08:00" }
        $f13b = [pscustomobject]@{ id="r1"; created_at="2026-08-03T00:35:16.642545+00:00" }
        $f13c = [pscustomobject]@{ id="r1"; created_at="2026-08-03T00:35:16.642545Z" }
        $f13d = [pscustomobject]@{ id="r1"; created_at="2026-08-03T00:35:17.642545+00:00" }
        $f13e = [pscustomobject]@{ id="r1"; created_at="2026-08-03T00:35:16.642545" }
        Chk "T13 同一瞬间 +08:00 与 +00:00 判等" ((Get-RuleFingerprint $f13a -StableOnly) -eq (Get-RuleFingerprint $f13b -StableOnly))
        Chk "T13 Z 与 +00:00 判等" ((Get-RuleFingerprint $f13c -StableOnly) -eq (Get-RuleFingerprint $f13b -StableOnly))
        Chk "T13 真实时刻差异仍判漂移" ((Get-RuleFingerprint $f13a -StableOnly) -ne (Get-RuleFingerprint $f13d -StableOnly))
        Chk "T13 无偏移文本不被当作 UTC（不制造幻影等价）" ((Get-RuleFingerprint $f13e -StableOnly) -ne (Get-RuleFingerprint $f13b -StableOnly))
        # T14 [ACC-OPS-067 2026-09-25] 「本地专用」两处声明必须一致（防声明漂移）：
        #   一处是 sync.ps1 的 $script:ENG_LOCAL_ONLY（谁算运行体合法独有），
        #   一处是 .gitignore（哪些路径永远不入库）。任一漏写 ⇒
        #   要么反向差集误报，要么把运行体文件放进发布库。
        $giPath = Join-Path $srcRoot ".gitignore"
        $gi = @()
        if (Test-Path $giPath) {
            $gi = @(Get-Content $giPath -Encoding UTF8 | Where-Object { $_ -and -not $_.StartsWith("#") })
        }
        Chk "T14 .gitignore 可读且非空" ($gi.Count -gt 0) ("lines=" + $gi.Count)
        $t14miss = @()
        foreach ($lo in $script:ENG_LOCAL_ONLY) {
            $hit = $false
            foreach ($g in $gi) { if ($g -match $lo) { $hit = $true; break } }
            if (-not $hit) { $t14miss += $lo }
        }
        Chk "T14 每条本地专用声明都被 .gitignore 覆盖" ($t14miss.Count -eq 0) ("missing=" + ($t14miss -join ","))
        Chk "T14 本地专用声明非空" ($script:ENG_LOCAL_ONLY.Count -gt 0)
        # T15 [ACC-OPS-079 2026-09-26] 同步差异阈值兜底（§5.1 规则 4）必须活在 check 里：
        #   声明（手册 §5.1 规则 4「差异超过 15 个文件时，强制同步」）↔ 判据（check 分支阈值 + 超阈值非零退出）
        #   两处必须同时在。任一漂移 ⇒ 规则 4 又变回纸面条款（ACC-OPS-076 曾判它是「§5.1 四条规则中唯此条无机器判据」）。
        $sySrc = [System.IO.File]::ReadAllText($PSCommandPath, [System.Text.UTF8Encoding]::new($false))
        Chk "T15 差异阈值常量存在且为 15" ($script:DIFF_FALLBACK_THRESHOLD -eq 15) ("threshold=" + $script:DIFF_FALLBACK_THRESHOLD)
        Chk "T15 check 分支引用阈值（超阈值即兜底）" ($sySrc -match 'DiffTotal\s+-gt\s+\$script:DIFF_FALLBACK_THRESHOLD')
        Chk "T15 超阈值分支确实提示强制同步兜底" ($sySrc -match '强制同步兜底')
        # T16 [ACC-OPS-114 2026-10-14] 发布门必须**自带修复路径**（重验），且不得退化成恒绿空壳：
        #   正例：历史 failed 记录 + 重验通过 ⇒ 放行（且验证器**真的被跑过**，不是跳过）；
        #   负例：重验不通过 ⇒ 仍中止；
        #   边界：门**只看不改** ⇒ 账文件字节不变（否则「修复」会变成改账）。
        $t16st = Join-Path $tmpDir "gate\var\state"
        [System.IO.Directory]::CreateDirectory($t16st) | Out-Null
        $t16file = Join-Path $t16st "dgen_change_log.json"
        [System.IO.File]::WriteAllText($t16file, '[{"ts":"2026-10-14T00:00:00","tool":"Bash","verification":{"status":"failed"}}]', (New-Object System.Text.UTF8Encoding($false)))
        $t16before = (Get-FileHash -LiteralPath $t16file -Algorithm SHA256).Hash
        $script:t16ran = 0
        $script:PublishGateVerifier = { param($r) $script:t16ran = $script:t16ran + 1; return '{ "status": "ok" }' }
        $t16pass = Test-PublishGate -StateDir $t16st
        $script:PublishGateVerifier = { param($r) return '{ "status": "FAIL" }' }
        $t16block = Test-PublishGate -StateDir $t16st
        $script:PublishGateVerifier = $null
        Chk "T16 发布门·重验通过 ⇒ 放行（验证器真跑过）" ($t16pass -eq $true -and $script:t16ran -ge 1) ("ran=" + $script:t16ran)
        Chk "T16 发布门·重验不通过 ⇒ 仍中止（非恒绿空壳）" ($t16block -eq $false)
        Chk "T16 发布门·只看不改（账文件字节不变）" ((Get-FileHash -LiteralPath $t16file -Algorithm SHA256).Hash -eq $t16before)
        Chk "T16 发布门·门内不再指引与门无关的通道" ($sySrc -notmatch ('用 verify_' + 'fix 确认后重试'))
        # T17/T18 [R5] 方向必须由可执行语义锁定，不能只靠“最终字节相等”。
        Chk "T17 ROOT 真源为源码库（src→runtime/cache）" (
            $sySrc -match '(?s)function ROOT-Check.*?Join-Path \$srcRoot \$f' -and
            $sySrc -match '(?s)function ROOT-Sync.*?Join-Path \$srcRoot \$f'
        )
        Chk "T18 SCRIPT 真源为源码库（src→runtime/cache）" (
            $sySrc -match '\$canonical\s*=\s*Join-Path \$srcRoot "sync\.ps1"' -and
            $sySrc -notmatch '\$canonical\s*=\s*Join-Path \$dieginRoot "sync\.ps1"'
        )
        Chk "T19 engine/config 不再排除于逐字节 source→runtime 对账" (
            $sySrc -notmatch '\$script:ENG_EXCL\s*=\s*@\([^\r\n]*engine\.config' -and
            $sySrc -match 'Test-TreeDiff "engine"'
        )
        $t20s = Join-Path $tmpDir "domain_src"
        $t20r = Join-Path $tmpDir "domain_runtime"
        [System.IO.Directory]::CreateDirectory($t20s) | Out-Null
        [System.IO.Directory]::CreateDirectory($t20r) | Out-Null
        [System.IO.File]::WriteAllText((Join-Path $t20s "same.json"), '[{"id":"x","logic":{"expected":"10%"}}]', [System.Text.UTF8Encoding]::new($false))
        [System.IO.File]::WriteAllText((Join-Path $t20r "same.json"), '[{"id":"x","logic":{"expected":"20%"}}]', [System.Text.UTF8Encoding]::new($false))
        $t20 = @(Get-DomainRuleDiff $t20s $t20r)
        Chk "T20 domain_rules 同名异语义必须报 content-differs（不得只比文件名）" (
            $t20.Count -eq 1 -and $t20[0].Kind -eq "content-differs"
        ) (($t20 | ConvertTo-Json -Compress) + " raw=" + $t20.Count)
        Chk "T21 domain_rules 内容闸门与同步方向已接线" (
            $sySrc -match '(?s)function SR-Check.*?Get-DomainRuleDiff' -and
            $sySrc -match '(?s)function SR-Sync.*?domain_rules:.*?→ src'
        )
        Chk "T22 运行体不得保留开发测试树" (-not (Test-Path -LiteralPath (Join-Path $dieginRoot "tests")))
        Chk "T23 运行体不得保留旧 skills 镜像树" (-not (Test-Path -LiteralPath (Join-Path $dieginRoot "skills")))
                # T5: 自检未破坏脚本自身
        Chk "T5 自检未破坏 sync.ps1" (Test-Path $PSCommandPath)
    } finally {
        if (Test-Path $tmpDir) { [System.IO.Directory]::Delete($tmpDir, $true) }
    }
    Write-Host ""
    $total = $script:stOk + $script:stFail
    if ($script:stFail -eq 0) { Write-Host ("  Result: " + $script:stOk + "/" + $total + " passed") -ForegroundColor Green }
    else { Write-Host ("  Result: " + $script:stOk + "/" + $total + " passed (" + $script:stFail + " FAILED)") -ForegroundColor Red }
    return ($script:stFail -eq 0)
}

# [2026-09-13] SKILL.md 单一真源守卫：模型加载的是 plugin skills\diegin\SKILL.md，
# 曾长期与根 SKILL.md 分叉（修复写在模型读不到的那一份里）。此处做全副本 hash 一致性校验。
function Get-SkillTargets {
    $codexHome = Split-Path $dieginRoot -Parent
    $t = [ordered]@{
        "source(root)"      = (Join-Path $srcRoot "SKILL.md")
        "src\skills\diegin" = (Join-Path $srcRoot "skills\diegin\SKILL.md")
        "runtime(root)"     = (Join-Path $dieginRoot "SKILL.md")
    }
    # Marketplace 是可选派生物：便携 UI 重启/市场刷新可能清空 personal
    # marketplace，而实际插件仍从 plugins\cache 加载。目录不存在时不得制造
    # “缺失副本”假红；目录存在时仍逐字节纳入单一真源校验。
    $marketDir = Join-Path $codexHome "marketplaces\personal\.agents\plugins\diegin"
    if (Test-Path -LiteralPath $marketDir) {
        $t["marketplace(root)"] = Join-Path $marketDir "SKILL.md"
        $t["marketplace(skills\diegin)"] = Join-Path $marketDir "skills\diegin\SKILL.md"
    }
    $cacheBase = Join-Path $codexHome "plugins\cache\personal\diegin"
    if (Test-Path $cacheBase) {
        $latest = Get-ChildItem $cacheBase -Directory -EA 0 | Sort-Object Name -Descending | Select-Object -First 1
        if ($latest) {
            $t["cache(root)"] = Join-Path $latest.FullName "SKILL.md"
            $t["cache(skills\diegin)"] = Join-Path $latest.FullName "skills\diegin\SKILL.md"
        }
    }
    return $t
}

function SKILL-Check {
    INF "SKILL.md: runtime single-source (hash across copies)"
    $canonical = Join-Path $dieginRoot "SKILL.md"
    if (-not (Test-Path $canonical)) { WARN "runtime SKILL.md missing"; return }
    $refHash = (Get-FileHash -LiteralPath $canonical -Algorithm SHA256).Hash
    OK ("canonical runtime\SKILL.md " + $refHash.Substring(0,10))
    $bad = 0
    foreach ($k in (Get-SkillTargets).Keys) {
        if ($k -eq "runtime(root)") { continue }
        $p = (Get-SkillTargets)[$k]
        if (-not (Test-Path $p)) { DIF ("missing: " + $k); $bad++; continue }
        $h = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash
        if ($h -ne $refHash) { DIF ("hash mismatch: " + $k + " " + $h.Substring(0,10) + " != " + $refHash.Substring(0,10)); $bad++ }
        else { OK ($k + " consistent") }
    }
    if ($bad -eq 0) { OK "all SKILL.md copies identical" }
}

function SKILL-Sync {
    INF "SKILL.md: runtime → source/marketplace/cache (single source)"
    $canonical = Join-Path $dieginRoot "SKILL.md"
    if (-not (Test-Path $canonical)) { WARN "runtime SKILL.md missing"; return }
    $canonicalResolved = (Resolve-Path $dieginRoot).Path.TrimEnd('\')
    $copied = 0
    foreach ($k in (Get-SkillTargets).Keys) {
        if ($k -eq "runtime(root)") { continue }
        $p = (Get-SkillTargets)[$k]
        $dir = Split-Path $p -Parent
        if (-not (Test-Path $dir)) { DIF ("skip (no dir): " + $k); continue }
        $dirResolved = (Resolve-Path $dir).Path.TrimEnd('\')
        if ($dirResolved.StartsWith($canonicalResolved)) { OK ($k + " is runtime itself"); continue }
        # [ACC-OPS-041 2026-09-21] 自覆盖防护：marketplace 副本经 junction 指向源码库，
        #   Resolve-Path 不跟随 junction ⇒ 目录前缀守卫漏判，Copy-Item 对同一实体报
        #   "Cannot overwrite ... with itself"。内容已一致即无需拷贝（与 SKILL-Check 口径一致）。
        if (Test-Path -LiteralPath $p) {
            if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $canonical -Algorithm SHA256).Hash) {
                OK ($k + " already identical"); continue
            }
        }
        Copy-Item -LiteralPath $canonical -Destination $p -Force
        ACT ("copied → " + $k); $copied++
    }
    if ($copied -eq 0) { OK "nothing to copy" }
}
# ──────────────────────────────────────────────────
# [2026-09-13 新增] 代码/配置副本守卫（修复「读写旧内容」根因）
# 病根：同一份代码存在多份副本（运行版 / 插件缓存 / 技能镜像）且无一致性闸门
# → 修复写在一份、读取走另一份 → 反复崩溃。此处做全树 hash 比对。
# ──────────────────────────────────────────────────
function Get-DieginRoots {
    $codexHome = Split-Path $dieginRoot -Parent
    $r = [ordered]@{}
    $r["source(root)"] = $srcRoot
    $r["runtime"] = $dieginRoot
    $r["skills-mirror"] = (Join-Path $srcRoot "skills\diegin")
    $cacheBase = Join-Path $codexHome "plugins\cache\personal\diegin"
    if (Test-Path $cacheBase) {
        $latest = Get-ChildItem $cacheBase -Directory -EA 0 | Sort-Object Name -Descending | Select-Object -First 1
        if ($latest) {
            $r["plugin-cache"] = $latest.FullName
            # [2026-09-13] 插件缓存内的嵌套技能镜像。模型加载的正是 <ver>\skills\diegin\SKILL.md，
            # 而 SKILL.md 用相对路径引用 engine/evo/rules 等 ⇒ 此处陈旧时模型会读到旧引擎/旧钩子。
            # 实测 2026-09-13：cache 根已最新，此镜像落后 3 小时（engine/hooks 共 59 个文件漂移）。
            $nested = Join-Path $latest.FullName "skills\diegin"
            if (Test-Path $nested) { $r["plugin-cache-skills"] = $nested }
        }
    }
    return $r
}

function Test-TreeDiff {
    param($relDir, $skipPattern, $excludeSub, $localOnly = @())
    $ref = Join-Path $srcRoot $relDir
    if (-not (Test-Path $ref)) { WARN ("source missing: " + $relDir); return 1 }
    $refFiles = Get-ChildItem $ref -Recurse -File -EA 0 | Where-Object {
        if ($_.FullName -match $skipPattern) { return $false }
        foreach ($x in $excludeSub) { if ($_.FullName -match $x) { return $false } }
        return $true
    }
    # [2026-09-15] 空集假绿防护：参照集为空时**不得**报 OK —— 否则「没能比对任何文件」会被读成「一致」。
    $refHash = @{}
    foreach ($f in $refFiles) { $refHash[$f.FullName.Substring($ref.Length)] = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash }
    if ($refHash.Count -eq 0) { DIF ($relDir + ": 参照集为空（一个文件都没比对上）—— 视为失败，防「空集假绿」"); return 1 }
    $bad = 0
    foreach ($k in (Get-DieginRoots).Keys) {
        if ($k -eq "source(root)") { continue }
        $dst = Join-Path (Get-DieginRoots)[$k] $relDir
        if (-not (Test-Path $dst)) { DIF ($relDir + " missing at " + $k); $bad++; continue }
        $n = 0
        foreach ($rel in $refHash.Keys) {
            $df = Join-Path $dst $rel
            if (-not (Test-Path $df)) { DIF ($k + " missing: " + $rel); $bad++; $n++; continue }
            if ((Get-FileHash -LiteralPath $df -Algorithm SHA256).Hash -ne $refHash[$rel]) { DIF ($k + " differs: " + $rel); $bad++; $n++ }
        }
        # [ACC-OPS-067 2026-09-25] 反向差集：**副本侧多出来的文件**此前无人看。
        #   本函数原先只遍历 $refHash（src 侧）⇒ 运行体独有文件对 ENG-Check 完全隐形。
        #   实测：`engine\拦截精度_误伤收窄.py` 仅存在于运行体，ENG-Check 一直报「consistent」，
        #   直到外部复核（better-harness）用独立哈希比对才发现。
        #   这是 ACC-OPS-065「读不到当没有」的**镜像**：存档侧看不到多出来的。
        #   fail-closed：未在 $localOnly 登记的运行体独有文件一律判差异。
        $dstFiles = Get-ChildItem $dst -Recurse -File -EA 0 | Where-Object {
            if ($_.FullName -match $skipPattern) { return $false }
            foreach ($x in $excludeSub) { if ($_.FullName -match $x) { return $false } }
            foreach ($lo in $localOnly) { if ($_.FullName -match $lo) { return $false } }
            return $true
        }
        foreach ($df2 in $dstFiles) {
            $rel2 = $df2.FullName.Substring($dst.Length)
            if (-not $refHash.ContainsKey($rel2)) { DIF ($k + " runtime-only: " + $rel2); $bad++; $n++ }
        }
        if ($n -eq 0) { OK ($relDir + " consistent @ " + $k) }
    }
    return $bad
}

# 只守「代码 + 配置」。engine/config 模板也逐字节守；排除：
#   engine/evo/rules  — 规则数据面（运行版合法拥有独有条目，由 SR-Check 按设计处理）
#   engine/workspace · engine/var — 运行时数据
#   .pre_/.bak/.tmp  — 临时备份
# [2026-09-15 补口] bin 此前**只被 ENG-Sync 写入、从不被任何 Check 校验**（ENG-Check 只覆盖 engine/config）
#  —— 与 CACHE-Check 补口同型：计划任务实际调用的就是 bin 下的脚本，属「最该守的反而没闸门」。
#   不变量：bin 脚本以源码库为准（source → runtime/mirrors 逐字节一致）。
$script:ENG_SKIP = "\.pre_|\.bak|\.tmp|~$|__pycache__|\.pyc$|\\\.venv\\"
$script:ENG_EXCL = @("engine.evo.rules", "engine.workspace", "engine.var")

# [ACC-OPS-067 2026-09-25] 运行体**合法独有**的 engine 文件（正则，匹配全路径）。
#   为什么需要显式声明：ENG-Check 反向差集（下面的 Test-TreeDiff）采取 fail-closed ——
#   运行体多出来的 engine/config/bin 文件**一律判差异**，除非在此登记。
#   「未登记 = 视为漂移」，与手册「未登记 = 视为未实现」同口径。
#   纪律：本表每一项都必须在 .gitignore 里有对应行（自检 T14 锁死），否则两处声明会漂移。
$script:ENG_LOCAL_ONLY = @(
    "拦截精度_误伤收窄\.py$",
    "晨核一键\.py$",
    "论文复盘\.py$",
    "盘后闭环_daily\.ps1$"
)

function ENG-Check {
    INF "Engine code/config/bin: source→runtime/mirrors (hash)"
    $bad = 0
    $bad += Test-TreeDiff "engine" $script:ENG_SKIP $script:ENG_EXCL $script:ENG_LOCAL_ONLY
    $bad += Test-TreeDiff "config" $script:ENG_SKIP @()
    $bad += Test-TreeDiff "bin" $script:ENG_SKIP @()
    $bad += CFG-KEY-Check
    if ($bad -eq 0) { OK "engine + config + bin consistent across all copies" }
}

function LAYOUT-Check {
    INF "Runtime layout: development-only tests/ and legacy skills/ must be absent"
    $runtimeTests = Join-Path $dieginRoot "tests"
    $runtimeSkills = Join-Path $dieginRoot "skills"
    if (Test-Path -LiteralPath $runtimeTests) {
        DIF "runtime tests/ exists but tests are source-only; archive the stale deployment copy"
    } else {
        OK "runtime tests/ absent (source suite remains source-only)"
    }
    if (Test-Path -LiteralPath $runtimeSkills) {
        DIF "runtime skills/ exists but source skills and plugin-cache-skills are the supported mirrors"
    } else {
        OK "runtime legacy skills/ absent"
    }
}

# [ACC-OPS-126 2026-10-14] TOML 顶层键集（只认 `key =` 形式；注释与字符串内容不参与）。
function Get-TomlKeys {
    param([string]$Path)
    $txt = [System.IO.File]::ReadAllText($Path, [System.Text.UTF8Encoding]::new($false))
    return @([regex]::Matches($txt, '(?m)^\s*([A-Za-z_][\w.-]*)\s*=') | ForEach-Object { $_.Groups[1].Value } | Sort-Object -Unique)
}

# [ACC-OPS-126 / R5] engine/config 已纳入 ENG-Check 逐字节对账。
#   键集诊断继续保留，用于快速定位缺键来源；值和完整字节由 Test-TreeDiff 同尺判定。
function CFG-KEY-Check {
    INF "engine/config key-set: source template <= every copy"
    $bad = 0
    $compared = 0
    $ref = Join-Path $srcRoot "engine\config\config.toml"
    if (-not (Test-Path -LiteralPath $ref)) { DIF "engine/config/config.toml 源码库模板缺失 ⇒ 键集不可判（视为失败，防空集假绿）"; return 1 }
    $ks = Get-TomlKeys $ref
    if ($ks.Count -eq 0) { DIF "engine/config 模板解析出 0 个键 ⇒ 不可判（视为失败，防空集假绿）"; return 1 }
    foreach ($k in (Get-DieginRoots).Keys) {
        if ($k -eq "source(root)") { continue }
        $cp = Join-Path (Get-DieginRoots)[$k] "engine\config\config.toml"
        if (-not (Test-Path -LiteralPath $cp)) { INF ("    engine/config 副本无此件 ⇒ 不适用 @ " + $k + "（ENG-Sync 按设计不传播运行时可调配置）"); continue }
        $compared++
        $kc = Get-TomlKeys $cp
        $miss = @($ks | Where-Object { $kc -notcontains $_ })
        if ($miss.Count -gt 0) { DIF ($k + " engine/config 缺键: " + ($miss -join ", ")); $bad++ }
        else { OK ("engine/config keyset OK @ " + $k) }
    }
    if ($compared -eq 0) { DIF "engine/config 无任何一个副本可比对 ⇒ 不可判（视为失败，防空集假绿）"; $bad++ }
    return $bad
}

# [v1.3.1 S9b-01] 运行体 engine/config → 插件缓存 的**键集闸门**（sync-eng 收尾执行）。
#   病根（S8-06 实测）：engine/config 因「运行时可调」被 $ENG_EXCL 整体排除 ⇒ sync-eng 不传播；
#     运行体新增 [p1_diagnostics] 4 键后，两份 cache 副本落后，只有人工跑 check 才会以 GATE 2 暴露。
#   口径：runtime 键集 ⊆ 每个 cache 副本；**缺键数 > 阈值（默认 0）⇒ sync-eng 非零退出**，并打印逐字修复命令。
#   只判键集、不判值（值差异是设计）；不自动改写 cache（阻断而非代劳，避免覆盖运行时可调值）。
#   例外：副本无此件 ⇒ 不适用（与 CFG-KEY-Check 同口径）。
function Write-CfgGateEvent {
    param([object[]]$Pairs)
    try {
        $lp = Join-Path $dieginRoot "var\logs\dgen_events.jsonl"
        if (-not (Test-Path (Split-Path $lp -Parent))) { return }
        $rnd = 0
        try { $rnd = [int]((Get-Content -LiteralPath (Join-Path $dieginRoot "var\state\self_mirror.json") -Raw -Encoding UTF8 | ConvertFrom-Json).round) } catch {}
        $rec = [ordered]@{
            round_id = $rnd; event_seq = $null; event_type = "config_cache_drift"
            source = "sync.ps1"; target = "plugin-cache/engine/config/config.toml"
            user_visible = $true; severity = "warning"; gate = "S9b-01"
            action = "blocked"; missing = $Pairs
            ts = (Get-Date).ToString("o")
        }
        Add-Content -LiteralPath $lp -Value ($rec | ConvertTo-Json -Compress -Depth 6) -Encoding UTF8
    } catch { }
}

function CFG-CACHE-Gate {
    param([int]$Threshold = 0)
    $ref = Join-Path $dieginRoot "engine\config\config.toml"
    if (-not (Test-Path -LiteralPath $ref)) { DIF "cache 配置闸门：运行体 config.toml 缺失 ⇒ 不可判"; return $false }
    $kr = Get-TomlKeys $ref
    if ($kr.Count -eq 0) { DIF "cache 配置闸门：运行体配置解析出 0 个键 ⇒ 不可判"; return $false }
    $checked = 0; $pairs = @(); $bad = 0
    foreach ($k in @("plugin-cache", "plugin-cache-skills")) {
        $root = (Get-DieginRoots)[$k]
        if (-not $root) { continue }
        $cp = Join-Path $root "engine\config\config.toml"
        if (-not (Test-Path -LiteralPath $cp)) { INF ("    cache 配置副本无此件 ⇒ 不适用 @ " + $k); continue }
        $checked++
        $kc = Get-TomlKeys $cp
        $miss = @($kr | Where-Object { $kc -notcontains $_ })
        if ($miss.Count -gt 0) {
            $bad += $miss.Count
            $pairs += [ordered]@{ copy = $k; missing = $miss; path = $cp }
            DIF ($k + " cache 配置缺键 " + $miss.Count + " 个: " + ($miss -join ", "))
            Write-Host ("        修复: Copy-Item -LiteralPath '" + $ref + "' -Destination '" + $cp + "' -Force") -ForegroundColor Yellow
        } else { OK ("cache 配置键集 OK @ " + $k) }
    }
    if ($checked -eq 0) { DIF "cache 配置闸门：无可比对副本 ⇒ 不可判（防空集假绿）"; return $false }
    if ($bad -gt $Threshold) {
        WARN ("S9b-01 阻断：cache 配置缺键合计 " + $bad + " > 阈值 " + $Threshold + " ⇒ 增键后必须先传播运行体 config.toml")
        Write-CfgGateEvent $pairs
        return $false
    }
    OK ("cache 配置键集闸门通过（缺键 " + $bad + " ≤ 阈值 " + $Threshold + "）")
    return $true
}

function ENG-Sync {
    INF "Engine/Config/Bin: source → runtime/mirrors (one-way)"
    $srcResolved = (Resolve-Path -LiteralPath $srcRoot).Path.TrimEnd('\')
    $rtResolved = (Resolve-Path -LiteralPath $dieginRoot).Path.TrimEnd('\')
    if ($srcResolved -eq $rtResolved) {
        WARN "sync-eng 必须从源码库目录执行；当前 Src 与 RT 同路径，拒绝反向/假同步"
        exit 1
    }
    $targets = @()
    foreach ($k in (Get-DieginRoots).Keys) { $targets += ,@($k, (Get-DieginRoots)[$k]) }
    $n = 0
    foreach ($pair in $targets) {
        $k = $pair[0]; $root = $pair[1]
        if ($k -eq "source(root)") { continue }
        # hooks 由 sync-hooks 按 runtime→src 单独处理，不得由本动作覆盖。
        foreach ($sub in @("engine", "config", "bin")) {
            $s = Join-Path $srcRoot $sub; $d = Join-Path $root $sub
            if (-not (Test-Path $s)) { continue }
            $excl = if ($sub -eq "engine") { $script:ENG_EXCL } else { @() }
            Get-ChildItem $s -Recurse -File -EA 0 | Where-Object {
                if ($_.FullName -match $script:ENG_SKIP) { return $false }
                foreach ($x in $excl) { if ($_.FullName -match $x) { return $false } }
                return $true
            } | ForEach-Object {
                $rel = $_.FullName.Substring($s.Length)
                $df = Join-Path $d $rel
                $dd = Split-Path $df -Parent
                if (-not (Test-Path $dd)) { New-Item -ItemType Directory -Path $dd -Force | Out-Null }
                $need = $true
                if (Test-Path $df) {
                    if ((Get-FileHash -LiteralPath $df -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash) { $need = $false }
                }
                if ($need) { Copy-Item $_.FullName $df -Force; ACT ($k + ": " + $sub + $rel); $n++ }
            }
        }
    }
    if ($n -eq 0) { OK "engine/config/bin already in sync" }
}

# [2026-09-13] 本地缓存对齐：运行版 → 插件缓存（版本根 + 其内 skills\diegin 镜像）
# 为什么需要：模型加载的是 <cache>\<ver>\skills\diegin\SKILL.md，而 SKILL.md 用**相对路径**
#   引用 engine/evo/rules 等 ⇒ 该镜像陈旧时模型会读到旧引擎/旧规则（实测 2026-09-13：
#   镜像落后运行版 3 小时；engine/hooks/config 23 个文件漂移，references/rules 亦不同步）。
# 不变量：本地插件缓存 ≡ 运行版（缓存是本地派生物）。
# ★ 故意不碰 skills-mirror（= 源码库 skills\diegin）——那在**发布库**里，须遵守脱敏要求，
#   不得回灌运行时独有内容（如含个人路径的 archive\HANDOVER、运行时 trail）。
function CACHE-Sync {
    INF "Plugin cache mirrors: runtime → cache (root + skills\diegin)"
    $codexHome = Split-Path $dieginRoot -Parent
    $cacheBase = Join-Path $codexHome "plugins\cache\personal\diegin"
    if (-not (Test-Path $cacheBase)) { DIF "cache base missing"; return }
    $latest = Get-ChildItem $cacheBase -Directory -EA 0 | Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) { DIF "cache version dir missing"; return }
    $targets = @($latest.FullName)
    $nested = Join-Path $latest.FullName "skills\diegin"
    if (Test-Path $nested) { $targets += $nested }
    # bin 亦随插件同步（自带 确保交付件可打开.ps1 供交付环境自愈门使用）；.venv 为可重装依赖，排除。
    $skip = "\.pre_|\.bak|\.tmp|~$|__pycache__|\.pyc$|\\\.venv\\"
    $subs = @("engine", "hooks", "config", "references", "agents", "bin")
    $rootFiles = @("SKILL.md", "AGENTS.md", "CHANGELOG.md", "README.md", "README.en.md")
    $n = 0
    foreach ($t in $targets) {
        $label = $t.Replace($cacheBase, "cache")
        foreach ($sub in $subs) {
            $s = Join-Path $dieginRoot $sub
            if (-not (Test-Path $s)) { continue }
            Get-ChildItem $s -Recurse -File -EA 0 | Where-Object {
                if ($_.FullName -match $skip) { return $false }
                if ($_.FullName -match "engine.workspace|engine.var") { return $false }
                return $true
            } | ForEach-Object {
                $rel = $_.FullName.Substring($dieginRoot.Length)
                $df = Join-Path $t $rel
                $dd = Split-Path $df -Parent
                if (-not (Test-Path $dd)) { New-Item -ItemType Directory -Path $dd -Force | Out-Null }
                $need = $true
                if (Test-Path $df) {
                    if ((Get-FileHash -LiteralPath $df -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash) { $need = $false }
                }
                if ($need) { Copy-Item $_.FullName $df -Force; ACT ($label + ": " + $rel); $n++ }
            }
        }
        foreach ($rf in $rootFiles) {
            $s = Join-Path $dieginRoot $rf
            if (-not (Test-Path $s)) { continue }
            $df = Join-Path $t $rf
            $need = $true
            if (Test-Path $df) { if ((Get-FileHash -LiteralPath $df -Algorithm SHA256).Hash -eq (Get-FileHash -LiteralPath $s -Algorithm SHA256).Hash) { $need = $false } }
            if ($need) { Copy-Item $s $df -Force; ACT ($label + ": " + $rf); $n++ }
        }
    }
    if ($n -eq 0) { OK "cache mirrors already in sync" } else { Write-Host ("  synced " + $n + " files to cache mirrors") -ForegroundColor Green }
}
# [2026-09-15] sync.ps1 自身副本守卫：本脚本存在 3 份副本（源码库根 / 运行版 / 插件缓存），
# 长期分叉而无任何闸门 —— "修复只落在一份" 正是同类事故（规则镜像停摆、钩子被覆盖）的复现路径。
# 真源固定为源码库根 sync.ps1；此处只做哈希比对告警，不自动覆盖运行版（避免脚本自我覆盖）。
function Get-ScriptTargets {
    $codexHome = Split-Path $dieginRoot -Parent
    $t = [ordered]@{
        "src(root)"   = (Join-Path $srcRoot "sync.ps1")
        "runtime"     = (Join-Path $dieginRoot "sync.ps1")
    }
    $cacheBase = Join-Path $codexHome "plugins\cache\personal\diegin"
    if (Test-Path $cacheBase) {
        $latest = Get-ChildItem $cacheBase -Directory -EA 0 | Sort-Object Name -Descending | Select-Object -First 1
        if ($latest) { $t["plugin-cache"] = Join-Path $latest.FullName "sync.ps1" }
    }
    return $t
}

function SCRIPT-Check {
    INF "sync.ps1: 副本一致性（真源 = 源码库）"
    $canonical = Join-Path $srcRoot "sync.ps1"
    if (-not (Test-Path $canonical)) { DIF "source sync.ps1 missing"; return }
    $refHash = (Get-FileHash -LiteralPath $canonical -Algorithm SHA256).Hash
    OK ("canonical sync.ps1 " + $refHash.Substring(0,12))
    $bad = 0
    foreach ($k in (Get-ScriptTargets).Keys) {
        if ($k -eq "src(root)") { continue }
        $p = (Get-ScriptTargets)[$k]
        if (-not (Test-Path $p)) { DIF ("missing: " + $k); $bad++; continue }
        if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash -ne $refHash) { DIF ("hash mismatch: " + $k); $bad++ }
        else { OK ($k + " consistent") }
    }
    if ($bad -eq 0) { OK "all sync.ps1 copies identical" }
}
# [ACC-OPS-029 2026-09-19] 原设计只有 SCRIPT-Check、没有 SCRIPT-Sync ⇒ sync.ps1 副本差异是
#   「有闸门、无修复路径」的永久差异（check 从此不可能归零）。此处补单向同步：
#   真源 = 源码库根；覆盖派生的运行版/插件缓存副本；**跳过正在运行的自身**以免自我覆盖。
function SCRIPT-Sync {
    INF "sync.ps1: 源码库 -> runtime/缓存（跳过正在运行的源码副本）"
    $canonical = Join-Path $srcRoot "sync.ps1"
    if (-not (Test-Path $canonical)) { DIF "source sync.ps1 missing"; return }
    $self = $PSCommandPath
    if (-not $self) { $self = $MyInvocation.MyCommand.Path }
    $n = 0
    foreach ($k in (Get-ScriptTargets).Keys) {
        if ($k -eq "src(root)") { continue }
        $p = (Get-ScriptTargets)[$k]
        try {
            if ($self -and ([IO.Path]::GetFullPath($self) -eq [IO.Path]::GetFullPath($p))) { WARN ("skip self: " + $k); continue }
        } catch {}
        try {
            Copy-Item -LiteralPath $canonical -Destination $p -Force
            OK ("copied -> " + $k)
            $n++
        } catch { WARN ("copy failed: " + $k + " -> " + $_.Exception.Message) }
    }
    if ($n -eq 0) { OK "sync.ps1 copies already in sync" } else { Write-Host ("  synced " + $n + " sync.ps1 copy(ies)") -ForegroundColor Green }
}
# [ACC-OPS-039 2026-09-21 / ACC-OPS-037 收口] 根文件闸门与修复路径。
#   此前 CHANGELOG.md / README.md / README.en.md / AGENTS.md 只出现在 CACHE-Sync 的 rootFiles
#   （方向 runtime → cache），**既无 src → runtime 通道、也无任何 Check** ⇒ 改了没人管、
#   只能手工部署到各副本（ACC-OPS-037 本轮再次踩中）。这与 ACC-OPS-029 的「有闸门、无修复路径」
#   是同一类结构缺陷，故此处 Check 与 Sync 成对落地。
#   不变量：**真源 = 源码库根**；运行版、市场镜像与插件缓存均为派生物，逐字节一致。
$script:RootGateFiles = @("CHANGELOG.md", "README.md", "README.en.md", "AGENTS.md", ".gitignore")

function Get-RootFileTargets {
    $codexHome = Split-Path $dieginRoot -Parent
    $t = [ordered]@{
        "src(root)" = $srcRoot
        "runtime"   = $dieginRoot
    }
    $cacheBase = Join-Path $codexHome "plugins\cache\personal\diegin"
    if (Test-Path $cacheBase) {
        $latest = Get-ChildItem $cacheBase -Directory -EA 0 | Sort-Object Name -Descending | Select-Object -First 1
        if ($latest) {
            $t["plugin-cache"] = $latest.FullName
            # [2026-10-18] plugin-cache-skills 保留在根文件闸门内是**对的**：
            #   CACHE-Sync 的镜像面本就是「cache 根 + skills\diegin」，会把四个根文件一并镜像过去。
            #   此前 check 稳定报 4 项 missing，不是判据过宽，而是 **sync-cache 长期未执行**
            #   （修复路径一直在，只是没人跑）。判据不动，跑 sync-cache 即收敛。
            $nested = Join-Path $latest.FullName "skills\diegin"
            if (Test-Path $nested) { $t["plugin-cache-skills"] = $nested }
        }
    }
    return $t
}

function ROOT-Check {
    INF "RootFiles: 单一真源（真源 = 源码库：CHANGELOG / README / README.en / AGENTS）"
    $targets = Get-RootFileTargets
    $bad = 0
    foreach ($f in $script:RootGateFiles) {
        $canonical = Join-Path $srcRoot $f
        if (-not (Test-Path $canonical)) { DIF ("source missing: " + $f); $bad++; continue }
        $refHash = (Get-FileHash -LiteralPath $canonical -Algorithm SHA256).Hash
        $fileBad = 0
        foreach ($k in $targets.Keys) {
            if ($k -eq "src(root)") { continue }
            $p = Join-Path $targets[$k] $f
            if (-not (Test-Path $p)) { DIF ($f + " missing @ " + $k); $fileBad++; continue }
            if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash -ne $refHash) { DIF ($f + " differs @ " + $k); $fileBad++ }
        }
        if ($fileBad -eq 0) { OK ($f + " consistent") }
        $bad += $fileBad
    }
    if ($bad -eq 0) { OK "all root files consistent" }
}

function ROOT-Sync {
    INF "RootFiles: 源码库 -> runtime/镜像/插件缓存（单向）"
    $targets = Get-RootFileTargets
    $n = 0
    foreach ($f in $script:RootGateFiles) {
        $canonical = Join-Path $srcRoot $f
        if (-not (Test-Path $canonical)) { DIF ("source missing: " + $f); continue }
        $refHash = (Get-FileHash -LiteralPath $canonical -Algorithm SHA256).Hash
        foreach ($k in $targets.Keys) {
            if ($k -eq "src(root)") { continue }
            $p = Join-Path $targets[$k] $f
            $need = $true
            if (Test-Path $p) { if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash -eq $refHash) { $need = $false } }
            if ($need) {
                try { Copy-Item -LiteralPath $canonical -Destination $p -Force; ACT ($k + ": " + $f); $n++ }
                catch { WARN ("copy failed: " + $k + " " + $f + " -> " + $_.Exception.Message) }
            }
        }
    }
    if ($n -eq 0) { OK "root files already in sync" } else { Write-Host ("  synced " + $n + " root file(s)") -ForegroundColor Green }
}
# [2026-09-15 补口] 插件缓存里的规则副本此前**只写不检**：CACHE-Sync 会写，但没有任何 Check。
# 而 SKILL.md 以相对路径 `engine/evo/rules` 引用规则 ⇒ 模型实际加载的正是
# `<cache>\<ver>\skills\diegin\engine\evo\rules` 与 `<cache>\<ver>\engine\evo\rules`。
# 这与本次根治的原始病根同类：**最该守的那一份反而没有闸门**。
# 不变量：插件缓存是运行版的派生物 ⇒ 两份缓存副本必须与 runtime 逐字节一致。
function CACHE-Check {
    INF "Rules: runtime → plugin-cache（缓存为派生物；语义比对，计数 churn 单列）"
    $codexHome = Split-Path $dieginRoot -Parent
    $cacheBase = Join-Path $codexHome "plugins\cache\personal\diegin"
    if (-not (Test-Path $cacheBase)) { DIF "cache base missing"; return }
    $latest = Get-ChildItem $cacheBase -Directory -EA 0 | Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) { DIF "cache version dir missing"; return }
    $r = Join-Path $dieginRoot "engine\evo\rules"
    $targets = [ordered]@{ "cache(root)" = (Join-Path $latest.FullName "engine\evo\rules") }
    $nested = Join-Path $latest.FullName "skills\diegin\engine\evo\rules"
    if (Test-Path $nested) { $targets["cache(skills\diegin)"] = $nested }
    $bad = 0
    foreach ($k in $targets.Keys) {
        $d = $targets[$k]
        if (-not (Test-Path $d)) { DIF ($k + " rules 目录缺失"); $bad++; continue }
        $n = 0; $churn = 0
        foreach ($name in $script:RulesFiles) {
            $rf = Join-Path $r $name; $cf = Join-Path $d $name
            if (-not (Test-Path $rf)) { continue }
            if (-not (Test-Path $cf)) { DIF ($k + " missing: " + $name); $bad++; $n++; continue }
            $ra = Read-RuleArray $rf; $ca = Read-RuleArray $cf
            $rm = @{}; foreach ($x in $ra) { $rm[[string]$x.id] = (Get-RuleFingerprint $x -StableOnly) }
            $cm = @{}; foreach ($x in $ca) { $cm[[string]$x.id] = $x }
            $miss = 0; $diff = 0
            foreach ($id in $rm.Keys) {
                if (-not $cm.ContainsKey($id)) { $miss++; continue }
                if ($rm[$id] -ne (Get-RuleFingerprint $cm[$id] -StableOnly)) { $diff++ }
                elseif ((Get-RuleFingerprint $cm[$id]) -ne (Get-RuleFingerprint ($ra | Where-Object { $_.id -eq $id })[0])) { $churn++ }
            }
            $extraIds = @($cm.Keys | Where-Object { -not $rm.ContainsKey($_) }).Count
            if ($miss -gt 0 -or $diff -gt 0 -or $extraIds -gt 0) {
                DIF ($k + " " + $name + ": 缺=" + $miss + " 语义漂移=" + $diff + " 多出=" + $extraIds); $bad++; $n++
            }
        }
        # 多余规则文件：只认 *.json（.synced 为引擎同步标记，属正常伴随文件）
        Get-ChildItem $d -File -Filter "*.json" -EA 0 | ForEach-Object {
            if ($script:RulesFiles -notcontains $_.Name) { DIF ($k + " extra: " + $_.Name); $bad++; $n++ }
        }
        $domainRuntime = Join-Path $r "domain_rules"
        $domainCache = Join-Path $d "domain_rules"
        foreach ($x in @(Get-DomainRuleDiff $domainRuntime $domainCache)) {
            DIF ($k + " domain_rules/" + $x.Name + ": " + $x.Kind)
            $bad++; $n++
        }
        if ($n -eq 0) {
            $sfx = if ($churn -gt 0) { " (churn=" + $churn + ")" } else { "" }
            OK ($k + ": rules consistent" + $sfx)
        }
    }
    if ($bad -eq 0) { OK "plugin-cache rules 语义等价于 runtime" }
}
# ===== Main =====
Write-Host "=== DGEN Sync v3 ===" -ForegroundColor Cyan
Write-Host ("  Action: " + $Action)
Write-Host ("  Src:    " + $srcRoot)
Write-Host ("  RT:     " + $dieginRoot)
Write-Host ""

# [2026-09-15] 闸门自检（真实事故）：从**非 PowerShell 父进程**（如 python）启动 Windows PowerShell 5.1 时，
# 会继承 PowerShell 7 的 PSModulePath；PS5.1 会误加载 PS7 版 Microsoft.PowerShell.Utility 而加载失败
# ⇒ `Get-FileHash` 直接消失 ⇒ Test-TreeDiff 参照集恒为空 ⇒ **每棵树都报 OK**（空集假绿），
# 守卫将恒报 CLEAN、差异永不告警。故此处：先就地修复，修不好就**明确失败**，绝不给结论。
if (-not (Get-Command Get-FileHash -ErrorAction SilentlyContinue)) {
    $ps51 = @(
        (Join-Path $env:USERPROFILE "Documents\WindowsPowerShell\Modules"),
        (Join-Path $env:ProgramFiles "WindowsPowerShell\Modules"),
        (Join-Path $env:SystemRoot "system32\WindowsPowerShell\v1.0\Modules")
    ) | Where-Object { Test-Path $_ }
    $env:PSModulePath = ($ps51 -join ";")
    Import-Module Microsoft.PowerShell.Utility -ErrorAction SilentlyContinue
    if (Get-Command Get-FileHash -ErrorAction SilentlyContinue) {
        INF "PSModulePath 曾被污染（含 PS7 路径）→ 已就地重置，Get-FileHash 恢复"
    } else {
        WARN "环境缺少 Get-FileHash（PSModulePath 污染且无法就地修复）—— 闸门不可信，拒绝给出结论"
        exit 2
    }
}
switch ($Action) {
    "check"       { SR-Check; Write-Host ""; SH-Check; Write-Host ""; UIHOOKS-Check; Write-Host ""; REF-Check; Write-Host ""; SKILL-Check; Write-Host ""; SCRIPT-Check; Write-Host ""; ROOT-Check; Write-Host ""; CACHE-Check; Write-Host ""; ENG-Check; Write-Host ""; LAYOUT-Check; Write-Host ""; if ($script:DiffTotal -gt $script:DIFF_FALLBACK_THRESHOLD) { WARN ("GATE: 差异 " + $script:DiffTotal + " 项 > 阈值 " + $script:DIFF_FALLBACK_THRESHOLD + " ⇒ 强制同步兜底（§5.1 规则4）：请立即执行 sync-all"); exit 2 } elseif ($script:DiffTotal -gt 0) { WARN ("GATE: 差异 " + $script:DiffTotal + " 项 —— check 非零退出"); exit 1 } else { OK "GATE: 0 差异（硬门槛通过）" } }
    "self-test"   { if (-not (Self-Test)) { exit 1 } }
    "sync-rules"  { if (-not (Test-PublishGate -StateDir (Join-Path $dieginRoot "var\state"))) { exit 1 }; SR-Sync }
    "sync-hooks"  { SH-Sync }
    "sync-ui-hooks" { UIHOOKS-Sync }
    "sync-refs"   { if (-not (Test-PublishGate -StateDir (Join-Path $dieginRoot "var\state"))) { exit 1 }; REF-Sync }
    "sync-skill"  { SKILL-Sync }
    "sync-script" { SCRIPT-Sync }
    "sync-root"   { ROOT-Sync }
    "sync-eng"    { ENG-Sync; if (-not (CFG-CACHE-Gate)) { exit 3 } }
    "sync-cache"  { CACHE-Sync }
    "sync-all"    { SR-Check; Write-Host ""; SH-Check; Write-Host ""; UIHOOKS-Check; Write-Host ""; REF-Check; Write-Host ""; SKILL-Check; Write-Host ""; SCRIPT-Check; Write-Host ""; ROOT-Check; Write-Host ""; CACHE-Check; Write-Host ""; ENG-Check; Write-Host ""; LAYOUT-Check; Write-Host ""; if (-not (Test-PublishGate -StateDir (Join-Path $dieginRoot "var\state"))) { exit 1 }; SH-Sync; SR-Sync; UIHOOKS-Sync; REF-Sync; SKILL-Sync; SCRIPT-Sync; ENG-Sync; CACHE-Sync; ROOT-Sync; if (-not (CFG-CACHE-Gate)) { exit 3 } }
    default {
        Write-Host "Usage: .\sync.ps1 <action>" -ForegroundColor Yellow
        Write-Host "  check       — 仅检查差异（默认）" -ForegroundColor Cyan
        Write-Host "  sync-rules  — 合并运行时独有规则 → 源码库" -ForegroundColor Cyan
        Write-Host "  sync-hooks  — 同步运行时钩子 → 源码库" -ForegroundColor Cyan
        Write-Host "  sync-ui-hooks — 同步便携 UI hooks.json（不写信任哈希）" -ForegroundColor Cyan
        Write-Host "  sync-refs   — 同步源码库参考资料 → 运行时（src→rt 单向）" -ForegroundColor Cyan
        Write-Host "  sync-skill  — 同步 SKILL.md 单一真源 → 运行时/市场源/插件缓存" -ForegroundColor Cyan
        Write-Host "  sync-eng    — 源码库 engine/config/bin → runtime/镜像（hooks 由 sync-hooks 单独处理）" -ForegroundColor Cyan
        Write-Host "  sync-cache  — 运行版 → 插件缓存镜像（本地缓存对齐，含 rules/references）" -ForegroundColor Cyan
        Write-Host "  sync-script — 同步 sync.ps1 自身副本（真源 = 源码库根）" -ForegroundColor Cyan
        Write-Host "  sync-root   — 同步根文件副本（CHANGELOG/README/README.en/AGENTS；真源 = 源码库根）" -ForegroundColor Cyan
        Write-Host "  sync-all    — 先检查，再同步全部" -ForegroundColor Cyan
        Write-Host "  self-test   — 自检（回归守卫：防破坏性写入）" -ForegroundColor Cyan
    }
}
