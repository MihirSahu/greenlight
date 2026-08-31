[CmdletBinding()]
param(
    [string]$Destination = (Join-Path $PSScriptRoot "..\secrets")
)

$ErrorActionPreference = "Stop"
$resolvedDestination = [System.IO.Path]::GetFullPath($Destination)
$repositoryRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))

function Assert-NoReparsePoints([string]$Root, [string]$Path) {
    $relativePath = [System.IO.Path]::GetRelativePath($Root, $Path)
    $currentPath = $Root
    foreach ($component in $relativePath.Split(
            [System.IO.Path]::DirectorySeparatorChar,
            [System.StringSplitOptions]::RemoveEmptyEntries
        )) {
        $currentPath = Join-Path $currentPath $component
        if (-not (Test-Path -LiteralPath $currentPath)) {
            continue
        }
        $item = Get-Item -LiteralPath $currentPath -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "The secrets directory cannot contain symbolic links, junctions, or other reparse points: $currentPath"
        }
        if (-not $item.PSIsContainer) {
            throw "The secrets directory path contains a non-directory component: $currentPath"
        }
    }
}

$relativeDestination = [System.IO.Path]::GetRelativePath($repositoryRoot, $resolvedDestination)
if (
    [System.IO.Path]::IsPathRooted($relativeDestination) -or
    $relativeDestination -eq "." -or
    $relativeDestination -eq ".." -or
    $relativeDestination.StartsWith("..$([System.IO.Path]::DirectorySeparatorChar)")
) {
    throw "The secrets directory must remain inside the repository."
}

Assert-NoReparsePoints $repositoryRoot $resolvedDestination
New-Item -ItemType Directory -Force -Path $resolvedDestination | Out-Null
Assert-NoReparsePoints $repositoryRoot $resolvedDestination
$resolvedDestination = [System.IO.Path]::GetFullPath(
    (Resolve-Path -LiteralPath $resolvedDestination).ProviderPath
)
$verifiedRelativeDestination = [System.IO.Path]::GetRelativePath(
    $repositoryRoot,
    $resolvedDestination
)
if (
    [System.IO.Path]::IsPathRooted($verifiedRelativeDestination) -or
    $verifiedRelativeDestination -eq "." -or
    $verifiedRelativeDestination -eq ".." -or
    $verifiedRelativeDestination.StartsWith("..$([System.IO.Path]::DirectorySeparatorChar)")
) {
    throw "The resolved secrets directory must remain inside the repository."
}

$secretNames = @(
    "postgres_password.txt",
    "database_url.txt",
    "workflow_service_token.txt",
    "youtube_encryption_key.txt",
    "openai_api_key.txt",
    "youtube_client_secret.txt"
)
foreach ($name in $secretNames) {
    $existingPath = Join-Path $resolvedDestination $name
    if (Test-Path -LiteralPath $existingPath) {
        throw "Refusing to modify the secrets directory because $existingPath already exists."
    }
}

$currentIdentity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$currentUserSid = $currentIdentity.User
if ($null -eq $currentUserSid) {
    throw "Unable to resolve the current Windows user SID."
}
$systemSid = [System.Security.Principal.SecurityIdentifier]::new("S-1-5-18")
$administratorsSid = [System.Security.Principal.SecurityIdentifier]::new("S-1-5-32-544")
$allowedSids = @($currentUserSid, $systemSid, $administratorsSid)

function Set-ProtectedSecretAcl([string]$Path, [bool]$IsDirectory) {
    $security = if ($IsDirectory) {
        [System.Security.AccessControl.DirectorySecurity]::new()
    }
    else {
        [System.Security.AccessControl.FileSecurity]::new()
    }
    $security.SetAccessRuleProtection($true, $false)
    $security.SetOwner($currentUserSid)
    $inheritance = if ($IsDirectory) {
        [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor
        [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
    }
    else {
        [System.Security.AccessControl.InheritanceFlags]::None
    }
    foreach ($sid in $allowedSids) {
        $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
            $sid,
            [System.Security.AccessControl.FileSystemRights]::FullControl,
            $inheritance,
            [System.Security.AccessControl.PropagationFlags]::None,
            [System.Security.AccessControl.AccessControlType]::Allow
        )
        $security.AddAccessRule($rule) | Out-Null
    }
    Set-Acl -LiteralPath $Path -AclObject $security
}

Set-ProtectedSecretAcl $resolvedDestination $true

function New-RandomHex([int]$ByteCount) {
    $bytes = [byte[]]::new($ByteCount)
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
    return [Convert]::ToHexString($bytes).ToLowerInvariant()
}

function Write-NewSecret([string]$Name, [string]$Value) {
    $path = Join-Path $resolvedDestination $Name
    [System.IO.File]::WriteAllText($path, $Value, [System.Text.UTF8Encoding]::new($false))
    Set-ProtectedSecretAcl $path $false
}

$postgresPassword = New-RandomHex 24
$fernetBytes = [byte[]]::new(32)
[System.Security.Cryptography.RandomNumberGenerator]::Fill($fernetBytes)
$fernetKey = [Convert]::ToBase64String($fernetBytes).Replace("+", "-").Replace("/", "_")

Write-NewSecret "postgres_password.txt" $postgresPassword
Write-NewSecret "database_url.txt" "postgresql://greenlight:$postgresPassword@postgres:5432/greenlight"
Write-NewSecret "workflow_service_token.txt" (New-RandomHex 32)
Write-NewSecret "youtube_encryption_key.txt" $fernetKey
Write-NewSecret "openai_api_key.txt" ""
Write-NewSecret "youtube_client_secret.txt" ""

Write-Host "Deployment secret files created in $resolvedDestination"
Write-Host "Populate optional API credential files before enabling those integrations."
