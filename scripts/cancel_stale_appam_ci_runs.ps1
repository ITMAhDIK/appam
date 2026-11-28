param(
    [string]$KeepHeadSha,
    [string]$Repository = "ITMAhDIK/appam",
    [string]$Branch = "feat/appam-platform-foundation"
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
    throw "GitHub CLI (gh) is required. Install it from https://cli.github.com/."
}

gh auth status --hostname github.com
if ($LASTEXITCODE -ne 0) {
    throw "Authenticate GitHub CLI with Actions write permission before continuing."
}

if ([string]::IsNullOrWhiteSpace($KeepHeadSha)) {
    $KeepHeadSha = gh pr view 1 --repo $Repository --json headRefOid --jq .headRefOid
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($KeepHeadSha)) {
        throw "Could not resolve the current head SHA of PR #1."
    }
}
if ($KeepHeadSha -notmatch '^[a-f0-9]{40} --repo $Repository --branch $Branch --status queued --limit 100 --json databaseId,headSha,workflowName
if ($LASTEXITCODE -ne 0) {
    throw "Could not list queued GitHub Actions runs."
}

$runs = @($json | ConvertFrom-Json)
$cancelled = 0
$preserved = 0

foreach ($run in $runs) {
    $keep = ($run.workflowName -eq "Appam CI" -and $run.headSha -eq $KeepHeadSha)

    if ($keep) {
        Write-Host "Keeping current Appam CI run $($run.databaseId) for $KeepHeadSha"
        $preserved++
        continue
    }

    Write-Host "Cancelling stale queued run $($run.databaseId) [$($run.workflowName)] at $($run.headSha)"
    gh run cancel $run.databaseId --repo $Repository
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to cancel queued run $($run.databaseId)."
    }
    $cancelled++
}

Write-Host "Finished. Cancelled $cancelled stale queued run(s); preserved $preserved current CI run(s)."
Write-Host "No commits, branches, deployments, or completed workflow runs were changed."
) {
    throw "KeepHeadSha must be a 40-character commit SHA."
}

$json = gh run list --repo $Repository --branch $Branch --status queued --limit 100 --json databaseId,headSha,workflowName
if ($LASTEXITCODE -ne 0) {
    throw "Could not list queued GitHub Actions runs."
}

$runs = @($json | ConvertFrom-Json)
$cancelled = 0
$preserved = 0

foreach ($run in $runs) {
    $keep = ($run.workflowName -eq "Appam CI" -and $run.headSha -eq $KeepHeadSha)

    if ($keep) {
        Write-Host "Keeping current Appam CI run $($run.databaseId) for $KeepHeadSha"
        $preserved++
        continue
    }

    Write-Host "Cancelling stale queued run $($run.databaseId) [$($run.workflowName)] at $($run.headSha)"
    gh run cancel $run.databaseId --repo $Repository
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to cancel queued run $($run.databaseId)."
    }
    $cancelled++
}

Write-Host "Finished. Cancelled $cancelled stale queued run(s); preserved $preserved current CI run(s)."
Write-Host "No commits, branches, deployments, or completed workflow runs were changed."
