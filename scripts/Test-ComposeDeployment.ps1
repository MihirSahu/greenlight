[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$SourceRoot,
    [switch]$Gpu,
    [switch]$SkipBuild
)

$ErrorActionPreference = "Stop"
$repositoryRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$resolvedSourceRoot = [System.IO.Path]::GetFullPath($SourceRoot)
if (-not (Test-Path -LiteralPath $resolvedSourceRoot -PathType Container)) {
    throw "SOURCE_ROOT must be an existing directory."
}

$requiredSecrets = @(
    "postgres_password.txt",
    "database_url.txt",
    "workflow_service_token.txt",
    "openai_api_key.txt",
    "youtube_client_secret.txt",
    "youtube_encryption_key.txt"
)
foreach ($name in $requiredSecrets) {
    $path = Join-Path $repositoryRoot "secrets\$name"
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Missing deployment secret: $path"
    }
}

$env:SOURCE_ROOT = $resolvedSourceRoot
$composeArguments = @("compose", "--file", "compose.yaml")
if ($Gpu) {
    $composeArguments += @("--file", "compose.gpu.yaml")
}

Push-Location $repositoryRoot
try {
    & docker @composeArguments config --quiet
    if ($LASTEXITCODE -ne 0) { throw "Compose configuration validation failed." }
    if (-not $SkipBuild) {
        & docker @composeArguments build
        if ($LASTEXITCODE -ne 0) { throw "Image build failed." }
    }
    & docker @composeArguments up --detach --wait
    if ($LASTEXITCODE -ne 0) { throw "Compose services did not become healthy." }
    $webPort = if ([string]::IsNullOrWhiteSpace($env:WEB_PORT)) { "3000" } else { $env:WEB_PORT }
    $response = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$webPort/api/health"
    if ($response.StatusCode -ne 200) { throw "Web health endpoint was not ready." }
    & docker @composeArguments ps
    Write-Host "Compose smoke test passed. Services remain running for inspection."
}
finally {
    Pop-Location
}
