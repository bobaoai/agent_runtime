<#
.SYNOPSIS
样例 03：业务项目代码修复 + 声明交付物快照（--deliverable）+ 调用方标签（--context-tag）。
演示：复制项目模板到临时目录 -> 修改代码 -> 停止后快照 -> 业务校验 -> 本地 --list 查询。
#>
param(
    [ValidateSet("claude_cli", "codex_cli")]
    [string]$Transport = "claude_cli",
    [string]$Model = "claude-sonnet-5-5",
    [string]$Effort = "low",
    [string]$CliPath = "",
    [string]$WorkDir = "",
    [switch]$Archive
)

$ErrorActionPreference = "Stop"
$SampleDir = $PSScriptRoot
if (-not $WorkDir) {
    $WorkDir = Join-Path ([System.IO.Path]::GetTempPath()) ("agent_runtime_ex03_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
}
$Root = Join-Path $WorkDir "host"
$Project = Join-Path $WorkDir "project"
if ($Archive) {
    $ConfigPath = Join-Path $Root ".runtime/config.json"
    if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf) -or
        -not (Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json).run_archive) {
        throw "-Archive requires run_archive in <WorkDir>/host/.runtime/config.json. Prepare that binding first, then pass -WorkDir (see docs/runbook.md section 3.3)."
    }
}
New-Item -ItemType Directory -Path $Root -Force | Out-Null
Copy-Item -Path (Join-Path $SampleDir "project_template") -Destination $Project -Recurse

Write-Host "[1/4] 注册 code_change 任务 ..."
agent-runtime-registry register --root $Root --bundle (Join-Path $SampleDir "task.json") | Out-Null
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-registry failed with exit code $LASTEXITCODE" }

$RunArgs = @(
    "--root", $Root,
    "--task", "example_fix_weighted_avg",
    "--version", "v1",
    "--input", (Join-Path $SampleDir "input.json"),
    "--project-directory", $Project,
    "--deliverable", "out/change_summary.md",
    "--deliverable", "calc.py",
    "--context-tag", "project=demo_calc",
    "--context-tag", "ticket=DEMO-03",
    "--transport", $Transport,
    "--model", $Model,
    "--effort", $Effort,
    "--progress"
)
if ($CliPath) { $RunArgs += @("--cli-path", $CliPath) }
if ($Archive) { $RunArgs += "--archive" }

Write-Host "[2/4] 执行真实原生 CLI ($Transport / $Model) 并采集声明交付物 ..."
$OutJson = agent-runtime-test-run @RunArgs
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-test-run failed with exit code $LASTEXITCODE" }
$Envelope = $OutJson | ConvertFrom-Json
$Record = if ($Archive) { $Envelope.run } else { $Envelope }
Write-Host "    run_id=$($Record.run_id) status=$($Record.status) sample_result=$($Record.output.sample_result)"
$Record.deliverables | ForEach-Object {
    Write-Host "    deliverable: $($_.declared_path) -> status=$($_.status) size=$($_.size_bytes) sha256=$($_.sha256)"
}

Write-Host "[3/4] 校验修复后的 calc.py 可执行 ..."
python -c "import sys; sys.path.insert(0, sys.argv[1]); from calc import weighted_average; r = weighted_average([(10, 1), (20, 3)]); assert abs(r - 17.5) < 1e-9, r; print('calc.py verified:', r)" $Project
if ($LASTEXITCODE -ne 0) { throw "calc.py business validation failed with exit code $LASTEXITCODE" }

Write-Host "[4/4] 用 agent-runtime-inspect --list 查看本地运行列表 ..."
agent-runtime-inspect --list --root $Root --task example_fix_weighted_avg --limit 5
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-inspect failed with exit code $LASTEXITCODE" }
Write-Host "完成，临时目录：$WorkDir"
