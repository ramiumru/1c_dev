# db-verify-applied v1.0 — read-only check of an already applied partial load (Harness)
<#
.SYNOPSIS
    Проверка фактического состояния ИБ после прерванного safe_apply (только чтение).

.DESCRIPTION
    Вызывается из safe_apply.py --confirm-applied. Ничего не загружает и не обновляет:
      0. отказ до запуска платформы, если на этой машине есть процесс, в командной строке
         которого упомянута эта ИБ (1cv8, PowerShell-раннер прошлого этапа и т.п.);
      1. /DumpConfigToFiles -listFile <объекты>  — ОСНОВНАЯ конфигурация ИБ;
      2. /DumpDBCfg <файл.cf>                   — КОНФИГУРАЦИЯ БД ИБ;
      3. CREATEINFOBASE File=<временная> /UseTemplate <файл.cf> — временная файловая ИБ;
      4. /DumpConfigToFiles -listFile <объекты>  — из временной ИБ (= конфигурация БД).
    Файлы задачи из обеих выгрузок копируются в -EvidenceDir\main и -EvidenceDir\db,
    результат шагов — в -EvidenceDir\verify.json. Сравнение с исходниками выполняет
    safe_apply по этим копиям. Учётные данные в выводе и логах заменены на ***.
#>
[CmdletBinding()]
param(
    [string]$V8Path,
    [string]$InfoBasePath,
    [string]$InfoBaseServer,
    [string]$InfoBaseRef,
    [string]$UserName,
    [string]$UserNameEnv,
    [string]$PasswordEnv,
    [Parameter(Mandatory=$true)][string]$ConfigDir,
    [Parameter(Mandatory=$true)][string]$Files,
    [Parameter(Mandatory=$true)][string]$ObjectNames,
    [Parameter(Mandatory=$true)][string]$EvidenceDir,
    [string]$RepositoryPath,
    [string]$RepositoryUserEnv,
    [string]$RepositoryPasswordEnv
)

$OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# HARNESS_STAGE_PROTOCOL: 1
if ($env:HARNESS_STAGE_MARKER) { [System.IO.File]::WriteAllText($env:HARNESS_STAGE_MARKER, 'ack') }

function Protect-Secrets {
    param([string]$Text, [string[]]$Secrets)
    $forms = foreach ($secret in $Secrets) { if ($secret) { $secret; $secret.Replace('"', '""') } }
    if (-not $forms -or -not $Text) { return $Text }
    $patterns = $forms | Sort-Object -Property Length -Descending | ForEach-Object { [regex]::Escape($_) }
    return [regex]::Replace($Text, ($patterns -join '|'), '***')
}
function Q([string]$Value) { return '"' + $Value.Replace('"', '""') + '"' }
function Fail-BeforeLaunch([string]$Message, [int]$Code = 2) {
    Write-Host "Error: $Message" -ForegroundColor Red
    exit $Code
}

if (-not $V8Path) { Fail-BeforeLaunch 'specify -V8Path' }
if (Test-Path $V8Path -PathType Container) { $V8Path = Join-Path $V8Path '1cv8.exe' }
if (-not (Test-Path $V8Path)) { Fail-BeforeLaunch "1C executable not found at $V8Path" }
if ((Split-Path $V8Path -Leaf) -match '^ibcmd') { Fail-BeforeLaunch 'verification uses 1cv8 (DESIGNER); ibcmd is not supported' }
if (-not $InfoBasePath -and (-not $InfoBaseServer -or -not $InfoBaseRef)) { Fail-BeforeLaunch 'specify -InfoBasePath or -InfoBaseServer + -InfoBaseRef' }
if (-not (Test-Path $ConfigDir)) { Fail-BeforeLaunch "config directory not found: $ConfigDir" }

if ($UserNameEnv -and -not $UserName) {
    $UserName = [Environment]::GetEnvironmentVariable($UserNameEnv)
    if (-not $UserName) { Fail-BeforeLaunch "environment variable '$UserNameEnv' is not set or empty" }
}
$Password = $null
if ($PasswordEnv) {
    $Password = [Environment]::GetEnvironmentVariable($PasswordEnv)
    if (-not $Password) { Fail-BeforeLaunch "environment variable '$PasswordEnv' is not set or empty" }
}
$RepositoryUser = $null; $RepositoryPassword = $null
if ($RepositoryPath) {
    if (-not $RepositoryUserEnv) { Fail-BeforeLaunch '-RepositoryPath requires -RepositoryUserEnv' }
    $RepositoryUser = [Environment]::GetEnvironmentVariable($RepositoryUserEnv)
    if (-not $RepositoryUser) { Fail-BeforeLaunch "environment variable '$RepositoryUserEnv' is not set or empty" }
    if ($RepositoryPasswordEnv) {
        $RepositoryPassword = [Environment]::GetEnvironmentVariable($RepositoryPasswordEnv)
        if (-not $RepositoryPassword) { Fail-BeforeLaunch "environment variable '$RepositoryPasswordEnv' is not set or empty" }
    }
}
$secrets = @($Password, $UserName, $RepositoryUser, $RepositoryPassword)

$fileList = @($Files -split ',' | ForEach-Object { $_.Trim().Replace('\', '/') } | Where-Object { $_ })
$objectList = @($ObjectNames -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
if ($fileList.Count -eq 0 -or $objectList.Count -eq 0) { Fail-BeforeLaunch 'empty -Files or -ObjectNames' }

# --- 0. the previous process must be gone (this machine) ---
function Get-ProcessTable {
    if (Get-Command Get-CimInstance -ErrorAction SilentlyContinue) {
        try {
            return @(Get-CimInstance Win32_Process -ErrorAction Stop | ForEach-Object {
                [pscustomobject]@{ Id = [int]$_.ProcessId; Parent = [int]$_.ParentProcessId; Name = $_.Name; CommandLine = $_.CommandLine } })
        } catch { }
    }
    return @(Get-Process | ForEach-Object {
        $parent = 0; try { if ($_.Parent) { $parent = $_.Parent.Id } } catch { }
        [pscustomobject]@{ Id = $_.Id; Parent = $parent; Name = $_.ProcessName; CommandLine = $_.CommandLine } })
}
$table = Get-ProcessTable
if (-not $table -or -not ($table | Where-Object { $_.CommandLine })) {
    Fail-BeforeLaunch 'process command lines are not readable on this machine: cannot prove the previous process has finished' 5
}
$ancestors = @{}
$cursor = $PID
for ($i = 0; $i -lt 32 -and $cursor; $i++) {
    $ancestors[$cursor] = $true
    $row = $table | Where-Object { $_.Id -eq $cursor } | Select-Object -First 1
    if (-not $row -or -not $row.Parent -or $ancestors.ContainsKey($row.Parent)) { break }
    $cursor = $row.Parent
}
$needles = @()
if ($InfoBasePath) { $needles += $InfoBasePath.TrimEnd('\', '/') }
else { $needles += "$InfoBaseServer/$InfoBaseRef", "$InfoBaseServer\$InfoBaseRef" }
$live = @($table | Where-Object {
    $line = $_.CommandLine
    $line -and -not $ancestors.ContainsKey($_.Id) -and ($needles | Where-Object {
        $line.Replace('\', '/').IndexOf($_.Replace('\', '/'), [StringComparison]::OrdinalIgnoreCase) -ge 0 })
})
# A 1C process whose command line cannot be read (another user, elevated, protected) may be
# working with this infobase: that is not proof of absence — refuse.
$unreadable = @($table | Where-Object {
    -not $_.CommandLine -and -not $ancestors.ContainsKey($_.Id) -and
    ([string]$_.Name) -match '^(1cv8|1cv8c|1cv8s|1cv8st|ibcmd)(\.exe)?$'
})
if ($unreadable.Count -gt 0) {
    foreach ($p in $unreadable) { Write-Host "  process $($p.Id) $($p.Name): command line is not readable" -ForegroundColor Red }
    Fail-BeforeLaunch 'a 1C process with an unreadable command line may refer to this infobase: confirmation refused; nothing was started' 5
}
if ($live.Count -gt 0) {
    foreach ($p in $live) { Write-Host "  live process $($p.Id) $($p.Name) refers to this infobase" -ForegroundColor Red }
    Fail-BeforeLaunch 'a process that refers to this infobase is still running: wait for it or check it; nothing was started' 5
}
Write-Host "Process check: no process on this machine refers to the infobase"

# --- work area ---
$work = Join-Path $env:TEMP "db_verify_applied_$(Get-Random)"
New-Item -ItemType Directory -Path $work -Force | Out-Null
New-Item -ItemType Directory -Path $EvidenceDir -Force | Out-Null
$objectsFile = Join-Path $work 'objects.txt'
[System.IO.File]::WriteAllLines($objectsFile, $objectList, (New-Object System.Text.UTF8Encoding($true)))
$steps = @()
$repoFailure = 'Соединение с хранилищем конфигурации не установлено|Ошибка соединения с хранилищем конфигурации|Не удалось подключиться к хранилищу|Ошибка работы с хранилищем конфигурации'

function Invoke-Step([string]$Name, [string[]]$Arguments, [string[]]$Shown, [bool]$NeedsDumpResult = $true) {
    $out = Join-Path $work "$Name.out.txt"; $res = Join-Path $work "$Name.result.txt"
    $Arguments += '/Out', (Q $out), '/DisableStartupDialogs'
    $Shown += '/Out', (Q $out), '/DisableStartupDialogs'
    if ($NeedsDumpResult) { $Arguments += '/DumpResult', (Q $res); $Shown += '/DumpResult', (Q $res) }
    Write-Host "Running ($Name): 1cv8 $(Protect-Secrets ($Shown -join ' ') $secrets)"
    $p = Start-Process -FilePath $V8Path -ArgumentList $Arguments -NoNewWindow -Wait -PassThru
    $log = $null
    if (Test-Path $out) { try { $log = [System.IO.File]::ReadAllText($out) } catch { } }
    if ($log) { [System.IO.File]::WriteAllText((Join-Path $EvidenceDir "$Name.out.txt"), (Protect-Secrets $log $secrets), (New-Object System.Text.UTF8Encoding($false))) }
    $dump = $null
    if (Test-Path $res) { try { $t = [System.IO.File]::ReadAllText($res).Trim(); if ($t -match '^-?\d+') { $dump = [int]$Matches[0] } } catch { } }
    $ok = ($p.ExitCode -eq 0) -and (-not $NeedsDumpResult -or $dump -eq 0) -and -not ($log -and $log -match $repoFailure)
    $script:steps += [pscustomobject]@{ step = $Name; exit = $p.ExitCode; dump_result = $dump; ok = $ok }
    if (-not $ok) { Write-Host "[error] step $Name not confirmed (exit $($p.ExitCode), /DumpResult $dump)" -ForegroundColor Red }
    return $ok
}

function Connection([bool]$Masked) {
    $a = @('DESIGNER')
    if ($InfoBaseServer -and $InfoBaseRef) { $a += '/S', (Q "$InfoBaseServer/$InfoBaseRef") } else { $a += '/F', (Q $InfoBasePath) }
    if ($UserName) { $a += $(if ($Masked) { '/N"***"' } else { '/N' + (Q $UserName) }) }
    if ($Password) { $a += $(if ($Masked) { '/P"***"' } else { '/P' + (Q $Password) }) }
    if ($RepositoryPath) {
        $a += '/ConfigurationRepositoryF', (Q $RepositoryPath)
        $a += $(if ($Masked) { '/ConfigurationRepositoryN"***"' } else { '/ConfigurationRepositoryN' + (Q $RepositoryUser) })
        if ($RepositoryPassword) { $a += $(if ($Masked) { '/ConfigurationRepositoryP"***"' } else { '/ConfigurationRepositoryP' + (Q $RepositoryPassword) }) }
    }
    return $a
}

$exitCode = 1
try {
    # Harness stage protocol: the platform is launched now (read-only operations only)
    if ($env:HARNESS_STAGE_MARKER) { [System.IO.File]::WriteAllText($env:HARNESS_STAGE_MARKER, 'platform-started') }
    $mainDir = Join-Path $work 'main'; $dbDir = Join-Path $work 'db'
    $cf = Join-Path $work 'dbcfg.cf'; $tempIb = Join-Path $work 'verify-ib'
    $tail = @('-listFile', (Q $objectsFile), '-Format', 'Hierarchical')
    $ok = Invoke-Step 'dump-main' ((Connection $false) + @('/DumpConfigToFiles', (Q $mainDir)) + $tail) ((Connection $true) + @('/DumpConfigToFiles', (Q $mainDir)) + $tail)
    if ($ok) { $ok = Invoke-Step 'dump-dbcfg' ((Connection $false) + @('/DumpDBCfg', (Q $cf))) ((Connection $true) + @('/DumpDBCfg', (Q $cf))) }
    if ($ok -and -not (Test-Path $cf)) { Write-Host '[error] /DumpDBCfg wrote no file' -ForegroundColor Red; $ok = $false }
    if ($ok) {
        $create = @('CREATEINFOBASE', "File=$(Q $tempIb)", '/UseTemplate', (Q $cf))
        $ok = Invoke-Step 'create-temp' $create $create $false
        if ($ok -and -not (Test-Path (Join-Path $tempIb '1Cv8.1CD'))) { Write-Host '[error] temporary infobase was not created' -ForegroundColor Red; $ok = $false }
    }
    if ($ok) {
        $dumpDb = @('DESIGNER', '/F', (Q $tempIb), '/DumpConfigToFiles', (Q $dbDir)) + $tail
        $ok = Invoke-Step 'dump-db' $dumpDb $dumpDb
    }
    foreach ($kind in 'main', 'db') {
        $from = if ($kind -eq 'main') { $mainDir } else { $dbDir }
        foreach ($rel in $fileList) {
            $src = Join-Path $from $rel
            if (Test-Path $src -PathType Leaf) {
                $dst = Join-Path (Join-Path $EvidenceDir $kind) $rel
                New-Item -ItemType Directory -Path (Split-Path $dst -Parent) -Force | Out-Null
                Copy-Item -LiteralPath $src -Destination $dst -Force
            }
        }
    }
    if ($ok) { $exitCode = 0 }
} finally {
    $report = [ordered]@{ steps = $steps; files = $fileList; objects = $objectList; completed = ($exitCode -eq 0) }
    [System.IO.File]::WriteAllText((Join-Path $EvidenceDir 'verify.json'), ($report | ConvertTo-Json -Depth 4), (New-Object System.Text.UTF8Encoding($false)))
    Remove-Item -Path $work -Recurse -Force -ErrorAction SilentlyContinue
}
if ($exitCode -eq 0) { Write-Host 'Platform steps completed; file comparison is done by safe_apply' -ForegroundColor Green }
exit $exitCode
