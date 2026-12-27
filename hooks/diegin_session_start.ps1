$script:utf8NoBOM = [System.Text.UTF8Encoding]::new($false)

function Convert-SelfCheckOutput {
    param($Lines)
    $text = (@($Lines) -join "`n").Trim()
    if (-not $text) { return $null }
    $start = $text.IndexOf("{")
    $end = $text.LastIndexOf("}")
    if ($start -lt 0 -or $end -le $start) { return $null }
    try {
        return ($text.Substring($start, $end - $start + 1) | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Write-AtomicFile {
    param([string]$Path,[string]$Content)
    # [C2] 原子写：tmp+Replace(真实备份) 防读半截；失败兜底 Delete+Move；任何情况清理 tmp 防残留
    $tmp = $Path + ".tmp_" + [System.Guid]::NewGuid().ToString("N")
    $bak = $Path + ".bak"
    [System.IO.File]::WriteAllText($tmp, $Content, $script:utf8NoBOM)
    $ok = $false
    try {
        if ([System.IO.File]::Exists($Path)) {
            [System.IO.File]::Replace($tmp, $Path, $bak)
            if ([System.IO.File]::Exists($bak)) { [System.IO.File]::Delete($bak) }
        } else {
            [System.IO.File]::Move($tmp, $Path)
        }
        $ok = $true
    } catch {
        # 兜底：非原子但保证不失败不残留
        if ([System.IO.File]::Exists($Path)) { [System.IO.File]::Delete($Path) }
        [System.IO.File]::Move($tmp, $Path)
        $ok = $true
    }
    if ([System.IO.File]::Exists($tmp)) { [System.IO.File]::Delete($tmp) }
}

function Add-NoBOMLog {
    param([string]$Path,[string]$Message)
    $ts=Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"
    $d=Split-Path $Path -Parent
    if($d -and -not(Test-Path $d)){New-Item $d -Force|Out-Null}
    $mtx = New-Object System.Threading.Mutex($false, "Global\DieginLogMutex")
    $mtx.WaitOne(5000) | Out-Null
    try {
        # [PERF] append 追加写，不再整文件读改写
        # [PERF] 超 8MB 自动归档为 .1，防止单文件无限膨胀
        if(Test-Path $Path){
            $len=(Get-Item $Path).Length
            if($len -gt 8388608){
                $arc = $Path + ".1"
                if(Test-Path $arc){Remove-Item $arc -Force}
                Move-Item $Path $arc -Force
            }
        }
        # [v1.3.1 S3-07] 审计行前缀（trace 行 seq=- ，不分配全局 event_seq）。
        if ($Message -notmatch '\[round=') {
            $__rd = 0
            try {
                if (Get-Command Get-DgenRoundLazy -ErrorAction SilentlyContinue) { $__rd = Get-DgenRoundLazy } else {
                    $__smf = Join-Path (Split-Path (Split-Path $Path -Parent) -Parent) "state\self_mirror.json"
                    if (Test-Path $__smf) { $__rd = [int](([System.IO.File]::ReadAllText($__smf, $script:utf8NoBOM) | ConvertFrom-Json).round) }
                }
            } catch {}
            $Message = "[round=$__rd seq=-] " + $Message
        }
        [System.IO.File]::AppendAllText($Path,"$ts $Message`r`n",$script:utf8NoBOM)
    } finally {
        $mtx.ReleaseMutex()
    }
}

function Write-PhaseState {
    param([string]$Phase,[string]$Status,[hashtable]$Data=@{})
    $d=Split-Path $g_sf -Parent
    if(-not(Test-Path $d)){New-Item $d -Force|Out-Null}
    $s=$null
    if(Test-Path $g_sf){try{$r=[System.IO.File]::ReadAllText($g_sf,$script:utf8NoBOM);$s=$r|ConvertFrom-Json}catch{}}
    if(-not$s){$s=[PSCustomObject]@{session_id="";phases=[PSCustomObject]@{};last_update=""}}
    if(-not$s.phases){$s|Add-Member NoteProperty "phases" ([PSCustomObject]@{}) -Force}
    $o=[PSCustomObject]@{ts=(Get-Date -Format "o");status=$Status}
    $Data.Keys|ForEach-Object{$o|Add-Member NoteProperty $_ $Data[$_] -Force}
    $s.phases|Add-Member NoteProperty $Phase $o -Force
    $s.last_update=(Get-Date -Format "o")
    Write-AtomicFile -Path $g_sf -Content ($s|ConvertTo-Json -Depth 5)
}

$g_pr=Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$g_sf=Join-Path $g_pr "var\state\phase_state.json"
$auditLog=Join-Path $g_pr "var\logs\diegin_audit.log"
$time=Get-Date -Format "yyyy-MM-dd HH:mm:ss.fff"

$hookInput=$null
$sessionSource="unknown"
$hookSessionId=""
try {
    $raw=[System.IO.StreamReader]::new([System.Console]::OpenStandardInput()).ReadToEnd()
    if($raw){
        $hookInput=$raw|ConvertFrom-Json
        if($hookInput.source){$sessionSource=[string]$hookInput.source}
        if($hookInput.session_id){$hookSessionId=[string]$hookInput.session_id}
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] INPUT_PARSE_ERROR=$($_.Exception.Message)"
}

$pythonExe = Join-Path $g_pr "bin\.venv\Scripts\python.exe"
if (-not (Test-Path $pythonExe)) { $pythonExe = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" }
$enginePy=Join-Path $g_pr "engine\contract.py"
$engineOk=$false;$ruleCount=0
if(Test-Path $pythonExe){
    # [M1 契约通道 v1.0] SessionStart → 统一信封 → contract.py（session_start → health）
    $dgEnv = [ordered]@{ contract="1.0"; event="session_start"; ts=(Get-Date -Format "o"); context=@{ platform="codex"; hook="SessionStart"; source=$sessionSource; session_id=$hookSessionId } }
    $envJson = $dgEnv | ConvertTo-Json -Compress -Depth 5
    $result = $envJson | & $pythonExe $enginePy 2>&1
    try{
        $resp = $result | ConvertFrom-Json
        $engineOk = $true
        if ($resp.health) { $ruleCount = $resp.health.active_rules } else { $ruleCount = 0 }
    }catch{}
}

Write-PhaseState -Phase "session_start" -Status "passed" -Data @{engine_ok=$engineOk.ToString();source=$sessionSource;time=(Get-Date -Format "yyyy-MM-dd HH:mm:ss")}
Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] ACTIVE engine=$engineOk rules=$ruleCount source=$sessionSource"

# 写初始状态文件，确保 PreToolUse 通过
$initialStateFile = Join-Path $g_pr "var\state\dgen_last_reply.json"
$initialState = @{ts=(Get-Date -Format "o");decision="allow";reason="session_start_init";winning_rule="";matched_count=0}
$initialJson = $initialState | ConvertTo-Json -Compress
[System.IO.File]::WriteAllText($initialStateFile, $initialJson, $script:utf8NoBOM)
Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] STATE_FILE_WRITTEN"

# 重置 DGEN 标志：新对话全新开始，PreToolUse 自举 pending
$markerFile = Join-Path $g_pr "var\state\dgen_marker_pending.json"
if (Test-Path $markerFile) { Remove-Item $markerFile -Force }
Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] MARKER_RESET for_new_session"

# 引擎状态上下文
$ctxFile = Join-Path $g_pr "var\state\diegin_context.json"
$ts = Get-Date -Format "o"
if ($engineOk) { $t = $ruleCount; $h = "OK" } else { $t = 0; $h = "ERR" }
$ctxObj = New-Object PSObject -Property @{
    ts = $ts
    engine = New-Object PSObject -Property @{active_rules=$ruleCount;total_rules=$t;health=$h}
    check = New-Object PSObject -Property @{decision="allow";matched_count=0;winning_rule="";reason="session_start_init"}
    suggestions = @()
    status = "active"
}
try {
    $ctxJson = $ctxObj | ConvertTo-Json -Depth 5 -Compress
    [System.IO.File]::WriteAllText($ctxFile, $ctxJson, $script:utf8NoBOM)
} catch { }


# 会话图片清理：在模型请求前移除 image_url 等二进制内容（防止 keysync/DeepSeek 反序列化失败）
try {
    $imgClean = Join-Path $g_pr "hooks\diegin_session_image_clean.ps1"
    if (Test-Path $imgClean) { & $imgClean }
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] IMAGE-CLEAN done"
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] IMAGE-CLEAN error: $($_.Exception.Message)"
}


# 迭进引擎自检（防复发 P4）：每次会话启动验证 Shalou 可加载/双存储一致/无恒真规则/关键规则/无图片残留
try {
    $selfCheck = Join-Path $g_pr "engine\diegin_self_check.py"
    if (Test-Path $selfCheck) {
        $pyExe = Join-Path $g_pr "bin\.venv\Scripts\python.exe"
        if (-not (Test-Path $pyExe)) { $pyExe = "$env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" }
        if (Test-Path $pyExe) {
            $scOut = & $pyExe $selfCheck 2>&1
            $scExit = $LASTEXITCODE
            $scStatus = "unknown"
            # 多行 JSON 必须整体解析；自检偶尔会先输出 warning，再输出 JSON。
            # 提取首个 "{" 到末个 "}"，既保留完整文档，又不受端口噪声干扰。
            $scJson = Convert-SelfCheckOutput $scOut
            if ($scJson -and $scJson.status) { $scStatus = [string]$scJson.status }
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] SELF-CHECK status=$scStatus exit=$scExit"
            if ($scJson.baseline_regressions) {
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] BASELINE regression_count=$($scJson.baseline_regressions.Count)"
            }
            if ($scStatus -ne "ok") {
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] SELF-CHECK WARN: $($scOut -join ' ' | Select-Object -First 1)"
            }
        } else {
            Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] SELF-CHECK skip (no python)"
        }
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] SELF-CHECK error: $($_.Exception.Message)"
}


# [防再生] 启动自愈：清理原子写遗留的 tmp 残留（Write-AtomicFile 异常终止时可能残留）
$tmpFiles = @(Get-ChildItem -Path (Join-Path $g_pr "var\state") -Filter "*.tmp_*" -ErrorAction SilentlyContinue)
if ($tmpFiles.Count -gt 0) {
    foreach ($tf in $tmpFiles) {
        try { [System.IO.File]::Delete($tf.FullName) } catch {}
    }
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] TMP-CLEANUP removed=$($tmpFiles.Count)"
} else {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] TMP-CLEANUP none"
}

# [2026-09-14 开工主动自愈] 上次记下的交付目录 ⇒ 会话启动即核对并修联接，在用户点链接之前就恢复。
#   依据：本故障已四度复发，每次都是「联接被改指到别的目录」；靠人记得跑脚本 = 迟早再犯。
try {
    $linkStateFile = Join-Path $g_pr "var\state\deliver_link.json"
    if (Test-Path -LiteralPath $linkStateFile) {
        $st = [System.IO.File]::ReadAllText($linkStateFile, $script:utf8NoBOM) | ConvertFrom-Json
        $dDir = [string]$st.delivery_dir
        $wRoot = [string]$st.workspace_root
        $healScript = Join-Path $g_pr "bin\确保交付件可打开.ps1"
        if ($dDir -and $wRoot -and (Test-Path -LiteralPath $dDir) -and (Test-Path -LiteralPath $wRoot) -and (Test-Path -LiteralPath $healScript)) {
            $lk = Join-Path $wRoot "outputs"
            $needFix = $false
            if (-not (Test-Path -LiteralPath $lk)) { $needFix = $true }
            else {
                $it = Get-Item -LiteralPath $lk -Force
                if ($it.LinkType) {
                    $tg = @($it.Target)[0]
                    if (-not $tg -or -not (Test-Path -LiteralPath $tg)) { $needFix = $true }
                    elseif ((Get-Item -LiteralPath $tg -Force).FullName -ne (Get-Item -LiteralPath $dDir -Force).FullName) { $needFix = $true }
                }
            }
            if ($needFix) {
                $probe = Get-ChildItem -LiteralPath $dDir -Filter *.md -EA 0 | Sort-Object LastWriteTime -Descending | Select-Object -First 1
                $probePath = ""
                if ($probe) { $probePath = $probe.FullName }
                $ho = & powershell -NoProfile -ExecutionPolicy Bypass -File $healScript -DeliveryDir $dDir -WorkspaceRoot $wRoot -ProbeFile $probePath 2>&1
                $hoTxt = (($ho | Out-String) -replace '\r?\n', ' / ').Trim()
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] LINK-HEAL fix exit=$LASTEXITCODE out=$hoTxt"
            } else {
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] LINK-HEAL ok noop"
            }
        }
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] LINK-HEAL error $($_.Exception.Message)"
}
# [2026-09-14 开工自愈 · 补口] 上面只修「上次记录的工作区根」。但**无项目新对话**的 cwd 是
#   projectlessWorkspaceRoot 下的随机目录（本机 = %DEV_ROOT%\临时文件\codex-sessions\<日期>\<随机>），
#   与记录里的 workspace_root 不同 ⇒ 该 cwd 下没有 outputs ⇒ 交接件里的 [名](outputs/x.md) 一律点不开。
#   这一个口子不补，"UI 里打不开 MD" 就会在每次新开对话时复发。
#   处置：当前 cwd 也自愈一次（缺联接/指错/断链 → 重指到记录里的交付目录）。
#   拒止（交给 确保交付件可打开.ps1 判）：cwd 落 TEMP 内 exit 3；cwd 即交付目录（自引用）exit 0；
#   cwd 下是**真实目录**而非联接 → 不触碰。幂等：已是正确联接则 noop。
try {
    $stPath2 = Join-Path $g_pr "var\state\deliver_link.json"
    if (Test-Path -LiteralPath $stPath2) {
        $st2 = [System.IO.File]::ReadAllText($stPath2, $script:utf8NoBOM) | ConvertFrom-Json
        $d2 = [string]$st2.delivery_dir
        $hs2 = Join-Path $g_pr "bin\确保交付件可打开.ps1"
        $cwd2 = (Get-Location).Path
        if ($d2 -and (Test-Path -LiteralPath $d2) -and (Test-Path -LiteralPath $hs2)) {
            $lk2 = Join-Path $cwd2 "outputs"
            $need2 = $false
            if (-not (Test-Path -LiteralPath $lk2)) { $need2 = $true }
            else {
                $it2 = Get-Item -LiteralPath $lk2 -Force
                if ($it2.LinkType) {
                    $tg2 = @($it2.Target)[0]
                    if (-not $tg2 -or -not (Test-Path -LiteralPath $tg2)) { $need2 = $true }
                    elseif ((Get-Item -LiteralPath $tg2 -Force).FullName -ne (Get-Item -LiteralPath $d2 -Force).FullName) { $need2 = $true }
                }
            }
            if ($need2) {
                $pr2 = Get-ChildItem -LiteralPath $d2 -Filter *.md -EA 0 | Sort-Object LastWriteTime -Descending | Select-Object -First 1
                $pp2 = ""
                if ($pr2) { $pp2 = $pr2.FullName }
                $ho2 = & powershell -NoProfile -ExecutionPolicy Bypass -File $hs2 -DeliveryDir $d2 -WorkspaceRoot $cwd2 -ProbeFile $pp2 2>&1
                $t2 = (($ho2 | Out-String) -replace '\r?\n', ' / ').Trim()
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] LINK-HEAL-CWD cwd=$cwd2 exit=$LASTEXITCODE out=$t2"
            } else {
                Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] LINK-HEAL-CWD ok noop cwd=$cwd2"
            }
        }
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] LINK-HEAL-CWD error $($_.Exception.Message)"
}

# ---- [P0-2 2026-10-04 全去时间化 · G1 入口固化] 轮次驱动的到期 JOB 惰性执行 ----
# 触发点 SessionStart（本钩子）与 UserPromptSubmit（diegin_pre_reply.ps1）；Stop 不再调用。
# 会话开始已由 contract.py session_start → mirror_tick 推进 1 轮，此处随即到期检查。
# 预算 15s 由 due_tasks 内部 subprocess 超时兜底，为 30s 钩子超时留出余量。
try {
    $duePy = Join-Path $g_pr "engine\due_tasks.py"
    if ((Test-Path $duePy) -and (Test-Path $pythonExe)) {
        $dueOut = & $pythonExe $duePy SessionStart 15 2>&1
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] SCHED $([string]$dueOut -replace "\r?\n", " | ")"
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] SCHED_ERROR $_"
}
# ---- [2026-10-13 · ACC-OPS-105] 外部观察者「静态三问」（执行在迭进内 · 判断在迭进外）----
# 分工：本步只**采集静态事实并落痕**（零时钟）；**停摆判断与喊人**在迭进之外 ——
#   A host-configured external observer may consume this trace and apply its own liveness criteria.
# 为什么只在会话起点跑：判据只需「每个会话至少一届」 —— 任何新会话都会被读者的外部尺看见，
#   而健康的迭进必然在会话起点刷新痕；per-turn 反复跑只是白白多付一次进程启动（实测 ≈2.2s）。
# 同轮去重仍由脚本自身完成（同 round 已有痕即跳过），本处可重复调用而无副作用。
try {
    $wdPs = $env:DGEN_WATCHDOG_PS
    if (-not $wdPs) {
        $devRoot = $env:DGEN_DEV_ROOT
        if (-not $devRoot) { $devRoot = $env:DEV_ROOT }
        if (-not $devRoot -and $env:CODEX_HOME) {
            $devRoot = Join-Path (Split-Path (Split-Path $env:CODEX_HOME -Parent) -Parent) '开发'
        }
        if ($devRoot) { $wdPs = Join-Path $devRoot 'TOOL\diegin_watchdog.ps1' }
    }
    if (Test-Path -LiteralPath $wdPs) {
        $wdOut = & powershell -NoProfile -ExecutionPolicy Bypass -File $wdPs -Quiet 2>&1
        Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] WATCHDOG rc=$LASTEXITCODE $([string]$wdOut -replace "\r?\n", " | ")"
    }
} catch {
    Add-NoBOMLog -Path $auditLog -Message "$time [HOOK:SessionStart] WATCHDOG_ERROR $_"
}

# Optional host integrations belong to the user layer and are not shipped by the base package.
exit 0
