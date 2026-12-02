<#
.SYNOPSIS
样例 04：原生项目（--native-project）+ 显式声明 MCP 连接（mcp_data）。
演示：准备无明文密钥的 MCP 配置 -> setup --mcp 导入 -> 执行真实 CLI 并核对 --view tools 中的 MCP 调用。
依赖：当前 Python 环境需安装可选依赖 cli_tools（mcp）。
#>
param(
    [ValidateSet("claude_cli", "codex_cli")]
    [string]$Transport = "claude_cli",
    [string]$Model = "claude-sonnet-5-5",
    [string]$Effort = "low",
    [string]$CliPath = "",
    [string]$WorkDir = ""
)

$ErrorActionPreference = "Stop"
$SampleDir = $PSScriptRoot
if (-not $WorkDir) {
    $WorkDir = Join-Path ([System.IO.Path]::GetTempPath()) ("agent_runtime_ex04_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
}
$Root = Join-Path $WorkDir "host"
$Project = Join-Path $WorkDir "project"
New-Item -ItemType Directory -Path $Root -Force | Out-Null
Copy-Item -Path (Join-Path $SampleDir "project_template") -Destination $Project -Recurse

$PythonOutput = python -c "import sys; print(sys.executable)"
if ($LASTEXITCODE -ne 0) { throw "Python discovery failed with exit code $LASTEXITCODE" }
$PythonExe = $PythonOutput.Trim()
$ServerScript = Join-Path $Project "mini_mcp_server.py"
$McpConfigPath = Join-Path $WorkDir "mcp_config.json"

$McpDoc = @{
    mcp_servers = @{
        claude_cli = @{
            demo_catalog = @{
                config = @{
                    type = "stdio"
                    command = $PythonExe
                    args = @($ServerScript)
                }
                environment_keys = @("DEMO_CATALOG_ENV")
            }
        }
        codex_cli = @{
            demo_catalog = @{
                config = @{
                    command = $PythonExe
                    args = @($ServerScript)
                    env_vars = @("DEMO_CATALOG_ENV")
                    default_tools_approval_mode = "approve"
                }
                environment_keys = @("DEMO_CATALOG_ENV")
            }
        }
    }
}
$McpDoc | ConvertTo-Json -Depth 10 | Set-Content -Path $McpConfigPath -Encoding UTF8

$ProviderArg = if ($Transport -eq "claude_cli") { "claude" } else { "codex" }
$SetupArgs = @("--root", $Root, "--provider", $ProviderArg, "--mcp", "demo_catalog", "--mcp-config", $McpConfigPath)
if ($CliPath) {
    $Flag = if ($Transport -eq "claude_cli") { "--claude-path" } else { "--codex-path" }
    $SetupArgs += @($Flag, $CliPath)
}

Write-Host "[1/4] 用 agent-runtime-setup 导入 demo_catalog MCP 连接 ..."
agent-runtime-setup @SetupArgs | Out-Null
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-setup failed with exit code $LASTEXITCODE" }

Write-Host "[2/4] 注册 mcp_data 任务 ..."
agent-runtime-registry register --root $Root --bundle (Join-Path $SampleDir "task.json") | Out-Null
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-registry failed with exit code $LASTEXITCODE" }

$env:DEMO_CATALOG_ENV = "example_run"
$RecordPath = Join-Path $WorkDir "run_record.json"
$RunArgs = @(
    "--root", $Root,
    "--task", "example_mcp_catalog_check",
    "--version", "v1",
    "--input", (Join-Path $SampleDir "input.json"),
    "--project-directory", $Project,
    "--native-project",
    "--deliverable", "out/mcp_report.txt",
    "--context-tag", "example=04_mcp_native_project",
    "--transport", $Transport,
    "--model", $Model,
    "--effort", $Effort,
    "--record-out", $RecordPath,
    "--progress"
)
if ($CliPath) { $RunArgs += @("--cli-path", $CliPath) }

Write-Host "[3/4] 调用真实原生 CLI ($Transport / $Model) 执行原生项目 MCP 任务 ..."
$RunJson = agent-runtime-test-run @RunArgs
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-test-run failed with exit code $LASTEXITCODE" }
$RunObj = $RunJson | ConvertFrom-Json
Write-Host "    run_id=$($RunObj.run_id) dataset_code=$($RunObj.output.dataset_code) owner=$($RunObj.output.owner)"

Write-Host "[4/4] 检查 --view tools 中的 MCP 调用摘要 ..."
agent-runtime-inspect --record $RecordPath --view tools
if ($LASTEXITCODE -ne 0) { throw "agent-runtime-inspect failed with exit code $LASTEXITCODE" }
Write-Host "完成，临时目录：$WorkDir"
