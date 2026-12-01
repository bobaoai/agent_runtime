<#
.SYNOPSIS
样例 02：材料审查（file_review）。
演示：从 module_registration.json (v4) 注册 -> 传入只读材料 -> 进度条 -> 检查 files 与 tools 视图。
#>
param(
    [ValidateSet("claude_cli", "codex_cli", "antigravity_cli")]
    [string]$Transport = "claude_cli",
    [string]$Model = "claude-sonnet-5-5",
    [string]$Effort = "low",
    [string]$CliPath = "",
    [string]$WorkDir = ""
)

$ErrorActionPreference = "Stop"
$SampleDir = $PSScriptRoot
if (-not $WorkDir) {
    $WorkDir = Join-Path ([System.IO.Path]::GetTempPath()) ("agent_runtime_ex02_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
}
$Root = Join-Path $WorkDir "host"
$SelectionPath = Join-Path $WorkDir "selection.json"
$RecordPath = Join-Path $WorkDir "run_record.json"
New-Item -ItemType Directory -Path $Root -Force | Out-Null

Write-Host "[1/4] 从 module_registration.json 注册 file_review 任务 ..."
agent-runtime-registry register-module `
    --root $Root `
    --source (Join-Path $SampleDir "module") `
    --version v1 `
    --preset file_review `
    --selection-out $SelectionPath | Out-Null
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-registry failed with exit code $LASTEXITCODE" }

$RunArgs = @(
    "--root", $Root,
    "--selection", $SelectionPath,
    "--input", (Join-Path $SampleDir "input.json"),
    "--material-root", (Join-Path $SampleDir "materials"),
    "--all-materials",
    "--transport", $Transport,
    "--model", $Model,
    "--effort", $Effort,
    "--record-out", $RecordPath,
    "--progress"
)
if ($CliPath) { $RunArgs += @("--cli-path", $CliPath) }

Write-Host "[2/4] 执行真实原生 CLI 材料审查 ($Transport / $Model) ..."
$RunJson = agent-runtime-test-run @RunArgs
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-test-run failed with exit code $LASTEXITCODE" }
$RunObj = $RunJson | ConvertFrom-Json
Write-Host "    run_id=$($RunObj.run_id) status=$($RunObj.status) verdict=$($RunObj.output.verdict)"

Write-Host "[3/4] 查看 Attempt 工作区文件清单（--view files） ..."
agent-runtime-inspect --record $RecordPath --view files
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-inspect files failed with exit code $LASTEXITCODE" }

Write-Host "[4/4] 查看原生工具调用摘要（--view tools） ..."
agent-runtime-inspect --record $RecordPath --view tools
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-inspect tools failed with exit code $LASTEXITCODE" }
Write-Host "完成，临时目录：$WorkDir"
