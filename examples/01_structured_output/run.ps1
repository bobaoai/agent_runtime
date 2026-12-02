<#
.SYNOPSIS
样例 01：纯结构化输出（structured_output，无工具调用）。
演示：注册 TaskDefinition JSON -> 真实原生 CLI 执行 -> 检查 --view output -> 验证 --request-id 幂等复用。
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
    $WorkDir = Join-Path ([System.IO.Path]::GetTempPath()) ("agent_runtime_ex01_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
}
$Root = Join-Path $WorkDir "host"
$SelectionPath = Join-Path $WorkDir "selection.json"
$RecordPath = Join-Path $WorkDir "run_record.json"
New-Item -ItemType Directory -Path $Root -Force | Out-Null

Write-Host "[1/4] 注册任务定义到 $Root ..."
agent-runtime-registry register `
    --root $Root `
    --bundle (Join-Path $SampleDir "task.json") `
    --selection-out $SelectionPath | Out-Null
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-registry failed with exit code $LASTEXITCODE" }

$RequestId = "ex01_" + [guid]::NewGuid().ToString("N").Substring(0, 12)
$RunArgs = @(
    "--root", $Root,
    "--selection", $SelectionPath,
    "--input", (Join-Path $SampleDir "input.json"),
    "--transport", $Transport,
    "--model", $Model,
    "--effort", $Effort,
    "--request-id", $RequestId,
    "--record-out", $RecordPath,
    "--progress"
)
if ($CliPath) { $RunArgs += @("--cli-path", $CliPath) }

Write-Host "[2/4] 调用真实原生 CLI ($Transport / $Model / $Effort) ..."
$RunJson = agent-runtime-test-run @RunArgs
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-test-run failed with exit code $LASTEXITCODE" }
$RunObj = $RunJson | ConvertFrom-Json
Write-Host "    run_id=$($RunObj.run_id) status=$($RunObj.status) output_tokens=$($RunObj.usage.output_tokens)"

Write-Host "[3/4] 用 agent-runtime-inspect --view output 查看结构化输出 ..."
agent-runtime-inspect --record $RecordPath --view output
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-inspect failed with exit code $LASTEXITCODE" }

Write-Host "[4/4] 使用相同 --request-id 验证幂等复用（不会重调模型） ..."
$ReplayArgs = $RunArgs | Where-Object { $_ -ne $RecordPath -and $_ -ne "--record-out" }
$ReplayJson = agent-runtime-test-run @ReplayArgs
if ($LASTEXITCODE -ne 0) { throw "request_id replay failed with exit code $LASTEXITCODE" }
$ReplayObj = $ReplayJson | ConvertFrom-Json
if ($ReplayObj.run_id -ne $RunObj.run_id) { throw "request_id 复用未返回同一 run_id" }
Write-Host "    幂等复核通过：复用 run_id=$($ReplayObj.run_id)，产物目录：$WorkDir"
