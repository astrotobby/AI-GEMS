$ErrorActionPreference = "Stop"

# The scheduled task still launches this script from the owner's checkout, but the
# worker must never commit or push there. Campaign snapshots are published from a
# dedicated clone under the user profile.
$userCheckout = "C:\Users\chanz\AI-GEMS"
$profileRoot = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }
$publisherHome = Join-Path $profileRoot "AI-GEMS-whop-mcp"
$cloneDir = Join-Path $profileRoot "AI-GEMS-whop-publisher"
$stagingDir = Join-Path $publisherHome "staging"
$logDir = Join-Path $publisherHome "logs"
New-Item -ItemType Directory -Force -Path $logDir, $stagingDir | Out-Null
$log = Join-Path $logDir ("connector-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".log")
$stagedSnapshot = Join-Path $stagingDir "campaigns.json"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

function Write-Log([string]$Message) {
    $line = "[$(Get-Date -Format o)] $Message"
    $line | Add-Content $log
    Write-Output $line
}

function Find-Python {
    foreach ($name in @("python.exe", "python3.exe")) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($command) { return $command.Source }
    }
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) { return $py.Source }
    throw "Python is required to publish campaigns.json. Install Python 3 and retry."
}

function Invoke-Publisher {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$Helper,
        [Parameter(ValueFromRemainingArguments = $true)][string[]]$PublisherArgs
    )
    $pythonArgs = @()
    if ([System.IO.Path]::GetFileName($Python) -eq "py.exe") { $pythonArgs += "-3" }
    $pythonArgs += @($Helper, "--clone-dir", $cloneDir, "--user-checkout", $userCheckout) + $PublisherArgs
    $output = & $Python @pythonArgs 2>&1
    $output | ForEach-Object { Write-Log "$_" }
    if ($LASTEXITCODE -ne 0) {
        throw "publish_campaigns.py $($PublisherArgs -join ' ') failed with code $LASTEXITCODE"
    }
    return $output
}

$prompt = @"
You are the scheduled Whop MCP worker for this owner's clipping automation.
This working directory is a dedicated publisher clone of origin/main. Do not open,
modify, commit, or push the owner's checkout at C:\Users\chanz\AI-GEMS.
Read whop-clipper/CONNECTOR_TASK.md and execute the campaign refresh workflow now.
Use the authenticated official Whop MCP server configured as 'whop' in Codex. Do not use the
WHOP_TOKEN environment secret or direct Whop REST calls (the saved token returned 401).
Refresh the Kenya (KE) open campaign snapshot fully with pagination and write
whop-clipper/state/campaigns.json using the required schema {fetched_at, country, data}.
Do not run git commit, git push, git pull, or any other git write command. The runner
publishes only campaigns.json after you finish. If MCP auth or campaign refresh fails,
report REFRESH FAILED with the precise cause and last successful timestamp; never mark
work successful on a local-only change.
"@

try {
    Write-Log "Starting Whop MCP campaign publisher"
    Write-Log "Owner checkout is read-only for remote URL discovery: $userCheckout"
    Write-Log "Publisher clone: $cloneDir"

    # Prefer the Codex executable bundled with the signed-in desktop app. This keeps the
    # ChatGPT login and Whop OAuth credentials in the same CODEX_HOME and avoids npm downloads.
    $codexCandidate = Get-ChildItem -Path "$env:LOCALAPPDATA\OpenAI\Codex\bin\*\codex.exe" -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($codexCandidate) {
        $codexExe = $codexCandidate.FullName
    } else {
        $codexCommand = Get-Command codex.exe -ErrorAction Stop
        $codexExe = $codexCommand.Source
    }

    $codexVersion = (& $codexExe --version 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Could not start Codex CLI: $codexVersion" }
    Write-Log "Using $codexExe ($codexVersion)"

    # Fail closed if Whop OAuth is missing or expired. Never run a job through an unauthenticated
    # MCP server and never fall back to the rejected WHOP_TOKEN.
    $mcpStatus = (& $codexExe mcp list 2>&1 | Out-String)
    if ($LASTEXITCODE -ne 0 -or $mcpStatus -notmatch '(?m)^whop\s+https://mcp\.whop\.com/mcp.*OAuth') {
        $mcpStatus | Add-Content $log
        throw "Whop MCP OAuth is not authenticated for this Windows account. Run the bundled Codex CLI: codex mcp login whop"
    }

    $python = Find-Python
    Write-Log "Using Python $python"

    $helper = Join-Path $scriptDir "publish_campaigns.py"
    if (-not (Test-Path $helper)) {
        throw "publish_campaigns.py is missing next to this runner: $helper"
    }

    Invoke-Publisher -Python $python -Helper $helper -PublisherArgs @("ensure") | Out-Null
    $cloneHelper = Join-Path $cloneDir "whop-clipper\publish_campaigns.py"
    if (Test-Path $cloneHelper) {
        $helper = $cloneHelper
        Write-Log "Using publisher helper from origin/main: $helper"
    }

    $runStarted = [DateTime]::UtcNow
    $prompt | & $codexExe exec -c 'model_provider="openai"' -m gpt-6-luna --sandbox danger-full-access -C $cloneDir - 2>&1 |
        ForEach-Object {
            $text = "$_"
            Add-Content $log $text
            $text
        }
    if ($LASTEXITCODE -ne 0) { throw "Codex MCP task exited with code $LASTEXITCODE" }
    Write-Log "Codex MCP refresh finished"

    $cloneSnapshot = Join-Path $cloneDir "whop-clipper\state\campaigns.json"
    if (-not (Test-Path $cloneSnapshot)) {
        throw "REFRESH FAILED: Codex did not write $cloneSnapshot"
    }
    Copy-Item -Force $cloneSnapshot $stagedSnapshot
    Invoke-Publisher -Python $python -Helper $helper -PublisherArgs @("validate", "--snapshot", $stagedSnapshot) | Out-Null

    $snap = Get-Content -Raw $stagedSnapshot | ConvertFrom-Json
    $fetchedAt = [DateTime]::Parse($snap.fetched_at, $null, [System.Globalization.DateTimeStyles]::RoundtripKind).ToUniversalTime()
    if ($fetchedAt -lt $runStarted.AddMinutes(-5)) {
        throw "REFRESH FAILED: fetched_at $($snap.fetched_at) is older than this run; last good snapshot was not overwritten"
    }

    $publishOutput = Invoke-Publisher -Python $python -Helper $helper -PublisherArgs @("publish", "--snapshot", $stagedSnapshot)
    $publishedSha = @($publishOutput | ForEach-Object { "$_" } | Where-Object { $_ -match '^[0-9a-f]{7,40}$' } | Select-Object -Last 1)
    Write-Log "Published campaigns.json to origin/main at $publishedSha"
    Write-Log "MCP task completed."
} catch {
    Write-Log "TASK FAILED: $($_.Exception.Message)"
    exit 1
}

# Retain two weeks of connector logs.
Get-ChildItem $logDir -File | Where-Object LastWriteTime -lt (Get-Date).AddDays(-14) |
    Remove-Item -Force -ErrorAction SilentlyContinue
