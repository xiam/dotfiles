<#
.SYNOPSIS
Install tracked native Windows dotfiles without admin privileges or symlinks.

.DESCRIPTION
Installs pre-rendered native Windows configs (_vimrc, vimfiles, .gitconfig,
.ssh\config, PowerShell profile) into DotfilesHome (default: $env:USERPROFILE)
strictly offline, preserving unmanaged conflicts. Pass -FetchPlugins to fetch
pinned Vim plugins from plugins.json with standard-user Git for Windows.
#>
[CmdletBinding()]
param(
    [string]$DotfilesHome = $(if ($env:DOTFILES_HOME) { $env:DOTFILES_HOME } elseif ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }),
    [switch]$RefreshSeeded,
    [switch]$FetchPlugins,
    [switch]$SkipPlugins,
    [string]$PluginsManifest,
    [switch]$AllowLocalPluginUrls
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$IsWindowsHost = ($env:OS -eq 'Windows_NT') -or ($PSVersionTable.PSVersion.Major -ge 6 -and $IsWindows)
$NullDevice = if ($IsWindowsHost) { 'NUL' } else { '/dev/null' }
$DefaultUserHome = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }
$IsAlternateHome = $PSBoundParameters.ContainsKey('DotfilesHome') -or [bool]$env:DOTFILES_HOME

$Root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$HomePath = [System.IO.Path]::GetFullPath($DotfilesHome)
if (-not (Test-Path -LiteralPath $HomePath -PathType Container)) {
    New-Item -ItemType Directory -Path $HomePath -Force | Out-Null
}

function Join-SubPath {
    param(
        [Parameter(Mandatory)][string]$Base,
        [Parameter(Mandatory)][string[]]$Parts
    )
    $result = $Base
    foreach ($part in $Parts) {
        $result = Join-Path $result $part
    }
    return $result
}

$StateDir = Join-SubPath -Base $HomePath -Parts @('.local', 'share', 'dotfiles')
$PluginCacheDir = Join-Path $StateDir 'plugins'
$ManagedStateFile = Join-Path $StateDir 'windows-managed.json'

$AllowedCoreKeys = @(
    'repositoryformatversion',
    'filemode',
    'bare',
    'logallrefupdates',
    'ignorecase',
    'precomposeunicode',
    'symlinks'
)

function Test-ReparsePoint {
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $false
    }
    $item = Get-Item -LiteralPath $Path -Force
    return [bool]($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)
}

function Test-ReparseAncestor {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][string]$BaseHome,
        [switch]$IncludePath
    )
    $current = if ($IncludePath) { $Path } else { Split-Path -Parent $Path }
    $normalizedHome = $BaseHome.TrimEnd('\', '/')
    while ($current -and ($current.TrimEnd('\', '/') -ine $normalizedHome)) {
        if (Test-ReparsePoint -Path $current) {
            return $true
        }
        $parent = Split-Path -Parent $current
        if ($parent -eq $current) { break }
        $current = $parent
    }
    return $false
}

function Get-FileSha256 {
    param([Parameter(Mandatory)][string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-TreeFileManifest {
    param(
        [Parameter(Mandatory)][string]$RootDir,
        [string[]]$ExcludeNames = @()
    )
    $entries = [ordered]@{}
    $baseNormalized = (Resolve-Path -LiteralPath $RootDir).Path.TrimEnd('\', '/')
    $items = @(Get-ChildItem -LiteralPath $RootDir -Recurse -Force | Sort-Object FullName)
    foreach ($item in $items) {
        $rel = $item.FullName.Substring($baseNormalized.Length).TrimStart('\', '/').Replace('\', '/')
        $topName = ($rel -split '/')[0]
        if ($ExcludeNames -contains $topName -or $ExcludeNames -contains $rel) {
            continue
        }
        if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            return $null
        }
        if ($item.PSIsContainer) {
            $entries[$rel] = '<dir>'
        } else {
            $entries[$rel] = Get-FileSha256 -Path $item.FullName
        }
    }
    return $entries
}

function Test-CleanInstalledPluginTree {
    param(
        [Parameter(Mandatory)][string]$DestinationDir
    )
    $manifestFile = Join-Path $DestinationDir '.dotfiles-plugin-manifest.json'
    if ((Test-ReparsePoint -Path $manifestFile) -or -not (Test-Path -LiteralPath $manifestFile -PathType Leaf)) {
        return $null
    }
    try {
        $recorded = Get-Content -LiteralPath $manifestFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if (-not $recorded.PSObject.Properties['commit'] -or -not $recorded.PSObject.Properties['files']) {
            return $null
        }
        $commit = [string]$recorded.commit
        if ($commit -notmatch '^[0-9a-f]{40}$' -or $null -eq $recorded.files) {
            return $null
        }
        $expected = @{}
        foreach ($prop in $recorded.files.PSObject.Properties) {
            $expected[$prop.Name] = [string]$prop.Value
        }
    } catch {
        return $null
    }
    $actual = Get-TreeFileManifest -RootDir $DestinationDir -ExcludeNames @('.dotfiles-plugin-manifest.json')
    if ($null -eq $actual) {
        return $null
    }
    if ($actual.Count -ne $expected.Count) {
        return $null
    }
    foreach ($key in $expected.Keys) {
        if (-not $actual.Contains($key) -or $actual[$key] -ne $expected[$key]) {
            return $null
        }
    }
    return $commit
}

function Invoke-IsolatedGit {
    param(
        [Parameter(Mandatory)][string[]]$Arguments,
        [string]$IndexFile
    )
    $saved = @{}
    foreach ($entry in Get-ChildItem Env:) {
        if ($entry.Name -like 'GIT_*') {
            $saved[$entry.Name] = $entry.Value
            Remove-Item -Path "Env:$($entry.Name)"
        }
    }
    try {
        $env:GIT_CONFIG_NOSYSTEM = '1'
        $env:GIT_CONFIG_SYSTEM = $NullDevice
        $env:GIT_CONFIG_GLOBAL = $NullDevice
        $env:GIT_TEMPLATE_DIR = ''
        $env:GIT_NO_REPLACE_OBJECTS = '1'
        if ($IndexFile) {
            $env:GIT_INDEX_FILE = $IndexFile
        }
        $output = & git @Arguments 2>&1
        return [pscustomobject]@{
            ExitCode = $LASTEXITCODE
            Output   = ($output | Out-String)
        }
    } finally {
        foreach ($entry in Get-ChildItem Env:) {
            if ($entry.Name -like 'GIT_*') {
                Remove-Item -Path "Env:$($entry.Name)"
            }
        }
        foreach ($key in $saved.Keys) {
            Set-Item -Path "Env:$key" -Value $saved[$key]
        }
    }
}

function Test-VerifiedPlugin {
    param(
        [Parameter(Mandatory)][string]$SourceDir,
        [Parameter(Mandatory)][string]$Commit
    )
    if ($Commit -notmatch '^[0-9a-f]{40}$') { return $false }
    if ((Test-ReparsePoint -Path $SourceDir) -or -not (Test-Path -LiteralPath $SourceDir -PathType Container)) {
        return $false
    }
    $gitDir = Join-Path $SourceDir '.git'
    $gitConfig = Join-Path $gitDir 'config'
    if ((Test-ReparsePoint -Path $gitDir) -or -not (Test-Path -LiteralPath $gitDir -PathType Container)) {
        return $false
    }
    if ((Test-ReparsePoint -Path $gitConfig) -or -not (Test-Path -LiteralPath $gitConfig -PathType Leaf)) {
        return $false
    }

    # Validate .git/config strictly before invoking git.
    $section = $null
    $seenSections = New-Object System.Collections.Generic.HashSet[string]
    $coreValues = @{}
    foreach ($rawLine in Get-Content -LiteralPath $gitConfig -Encoding UTF8) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith('#') -or $line.StartsWith(';')) { continue }
        if ($line -match '^\[([^\]]+)\]$') {
            $section = $Matches[1].Trim()
            if ($section -ne 'core') { return $false }
            [void]$seenSections.Add($section)
            continue
        }
        if ($section -ne 'core') { return $false }
        if ($line -notmatch '^([a-zA-Z0-9_-]+)\s*=\s*(.+)$') { return $false }
        $key = $Matches[1].ToLowerInvariant()
        $val = $Matches[2].Trim().ToLowerInvariant()
        if ($AllowedCoreKeys -notcontains $key) { return $false }
        $coreValues[$key] = $val
    }
    if ($seenSections.Count -ne 1 -or -not $seenSections.Contains('core')) { return $false }
    if ($coreValues['repositoryformatversion'] -ne '0' -or $coreValues['bare'] -ne 'false') { return $false }
    foreach ($key in $coreValues.Keys) {
        if ($key -ne 'repositoryformatversion' -and ($coreValues[$key] -notin @('true', 'false'))) {
            return $false
        }
    }

    $head = Invoke-IsolatedGit -Arguments @('-C', $SourceDir, 'rev-parse', 'HEAD')
    if ($head.ExitCode -ne 0 -or $head.Output.Trim() -ne $Commit) { return $false }

    $tempIndexDir = Join-Path ([System.IO.Path]::GetTempPath()) ("dotfiles-plugin-index-" + [System.Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $tempIndexDir -Force | Out-Null
    try {
        $indexFile = Join-Path $tempIndexDir 'index'
        $readTree = Invoke-IsolatedGit -Arguments @('-C', $SourceDir, 'read-tree', $Commit) -IndexFile $indexFile
        if ($readTree.ExitCode -ne 0) { return $false }
        $status = Invoke-IsolatedGit -Arguments @('-C', $SourceDir, 'status', '--porcelain', '--untracked-files=all', '--ignored') -IndexFile $indexFile
        return ($status.ExitCode -eq 0 -and -not $status.Output.Trim())
    } finally {
        Remove-Item -LiteralPath $tempIndexDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Get-PluginManifest {
    $manifestPath = if ($PluginsManifest) { $PluginsManifest } else { Join-Path $Root 'plugins.json' }
    $raw = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $result = [ordered]@{}
    foreach ($prop in ($raw.PSObject.Properties | Sort-Object Name)) {
        $name = $prop.Name
        $commit = [string]$prop.Value.commit
        $url = [string]$prop.Value.url
        if ($name -notmatch '^[a-zA-Z0-9_.-]+$' -or $commit -notmatch '^[0-9a-f]{40}$') {
            throw "Invalid plugin manifest entry: $name"
        }
        $isHttpsGitHub = $url.StartsWith('https://github.com/') -and $url.EndsWith('.git')
        $isLocal = $AllowLocalPluginUrls -and ($url.StartsWith('file://') -or [System.IO.Path]::IsPathRooted($url))
        if (-not ($isHttpsGitHub -or $isLocal)) {
            throw "Plugin upstream must be an HTTPS GitHub repository: $name"
        }
        $result[$name] = @{ commit = $commit; url = $url }
    }
    return $result
}

function Install-ManagedFile {
    param(
        [Parameter(Mandatory)][string]$SourcePath,
        [Parameter(Mandatory)][string]$DestinationPath,
        [Parameter(Mandatory)][hashtable]$ManagedHashes,
        [string]$BaseGuard = $HomePath,
        [switch]$SeedOnly
    )
    if (Test-ReparseAncestor -Path $DestinationPath -BaseHome $BaseGuard -IncludePath) {
        return 'conflict'
    }
    $parent = Split-Path -Parent $DestinationPath
    if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $sourceHash = Get-FileSha256 -Path $SourcePath
    if (Test-Path -LiteralPath $DestinationPath) {
        if (Test-Path -LiteralPath $DestinationPath -PathType Container) {
            return 'conflict'
        }
        $destHash = Get-FileSha256 -Path $DestinationPath
        if ($destHash -eq $sourceHash) {
            $ManagedHashes[$DestinationPath] = $sourceHash
            return 'already-managed'
        }
        if ($SeedOnly) {
            if (-not $RefreshSeeded) { return 'preserved' }
        } else {
            $previousHash = $ManagedHashes[$DestinationPath]
            if (-not $previousHash -or $destHash -ne $previousHash) {
                return 'conflict'
            }
        }
        Copy-Item -LiteralPath $SourcePath -Destination $DestinationPath -Force
        $ManagedHashes[$DestinationPath] = $sourceHash
        return $(if ($SeedOnly) { 'refreshed' } else { 'updated' })
    }
    Copy-Item -LiteralPath $SourcePath -Destination $DestinationPath
    $ManagedHashes[$DestinationPath] = $sourceHash
    return $(if ($SeedOnly) { 'seeded' } else { 'installed' })
}

function Install-PluginTree {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$SourceDir,
        [Parameter(Mandatory)][string]$Commit,
        [Parameter(Mandatory)][string]$DestinationDir
    )
    if (Test-ReparseAncestor -Path $DestinationDir -BaseHome $HomePath -IncludePath) {
        return 'conflict'
    }
    $existingExists = Test-Path -LiteralPath $DestinationDir
    if ($existingExists) {
        if (-not (Test-Path -LiteralPath $DestinationDir -PathType Container)) {
            return 'conflict'
        }
        $verifiedCommit = Test-CleanInstalledPluginTree -DestinationDir $DestinationDir
        if (-not $verifiedCommit) {
            return 'conflict'
        }
        if ($verifiedCommit -eq $Commit) {
            return 'already-managed'
        }
    }

    $parent = Split-Path -Parent $DestinationDir
    if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }

    # Stage incoming tree completely before touching any existing clean install.
    $guid = [System.Guid]::NewGuid().ToString('N')
    $stageDir = Join-Path $parent ".tmp-$Name-$guid"
    $backupDir = Join-Path $parent ".old-$Name-$guid"
    New-Item -ItemType Directory -Path $stageDir -Force | Out-Null
    try {
        Get-ChildItem -LiteralPath $SourceDir -Force | Where-Object { $_.Name -ne '.git' } | ForEach-Object {
            Copy-Item -LiteralPath $_.FullName -Destination $stageDir -Recurse -Force
        }
        $fileHashes = Get-TreeFileManifest -RootDir $stageDir
        if ($null -eq $fileHashes) {
            throw "Refusing reparse point inside staged plugin tree: $Name"
        }
        $manifestObj = [ordered]@{
            commit = $Commit
            files  = $fileHashes
        }
        $manifestPath = Join-Path $stageDir '.dotfiles-plugin-manifest.json'
        ($manifestObj | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $manifestPath -Encoding UTF8

        if ($existingExists) {
            Move-Item -LiteralPath $DestinationDir -Destination $backupDir
            try {
                Move-Item -LiteralPath $stageDir -Destination $DestinationDir
            } catch {
                if ((Test-Path -LiteralPath $backupDir) -and -not (Test-Path -LiteralPath $DestinationDir)) {
                    Move-Item -LiteralPath $backupDir -Destination $DestinationDir
                }
                throw
            }
            Remove-Item -LiteralPath $backupDir -Recurse -Force -ErrorAction SilentlyContinue
            return 'updated'
        }

        Move-Item -LiteralPath $stageDir -Destination $DestinationDir
        return 'installed'
    } finally {
        if (Test-Path -LiteralPath $stageDir) {
            Remove-Item -LiteralPath $stageDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Resolve-PowerShellProfileDestination {
    if ($IsAlternateHome) {
        return @{
            Path = (Join-SubPath -Base $HomePath -Parts @('Documents', 'PowerShell', 'Microsoft.PowerShell_profile.ps1'))
            Base = $HomePath
        }
    }
    $currentHostProfile = if ($PROFILE -and $PROFILE.PSObject.Properties['CurrentUserCurrentHost']) {
        [string]$PROFILE.CurrentUserCurrentHost
    } elseif ($PROFILE) {
        [string]$PROFILE
    } else {
        ''
    }
    if ($currentHostProfile) {
        $profilePath = [System.IO.Path]::GetFullPath($currentHostProfile)
        $profileRoot = Split-Path -Parent (Split-Path -Parent $profilePath)
        return @{
            Path = $profilePath
            Base = $(if ($profileRoot) { $profileRoot } else { $HomePath })
        }
    }
    $docs = [Environment]::GetFolderPath('MyDocuments')
    if (-not $docs) {
        $docs = Join-Path $HomePath 'Documents'
    }
    $psDir = if ($PSVersionTable.PSEdition -eq 'Desktop') { 'WindowsPowerShell' } else { 'PowerShell' }
    return @{
        Path = (Join-SubPath -Base $docs -Parts @($psDir, 'Microsoft.PowerShell_profile.ps1'))
        Base = $docs
    }
}

# Load managed hash table.
$ManagedHashes = @{}
if (-not (Test-ReparseAncestor -Path $ManagedStateFile -BaseHome $HomePath -IncludePath) -and (Test-Path -LiteralPath $ManagedStateFile -PathType Leaf)) {
    $loaded = Get-Content -LiteralPath $ManagedStateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($prop in $loaded.PSObject.Properties) {
        $ManagedHashes[$prop.Name] = [string]$prop.Value
    }
}

$Conflicts = New-Object System.Collections.Generic.List[string]
$MissingPlugins = New-Object System.Collections.Generic.List[string]

# Optional explicit plugin fetch step (-FetchPlugins).
if ($FetchPlugins) {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw 'Git is required for -FetchPlugins.'
    }
    if (Test-ReparseAncestor -Path $PluginCacheDir -BaseHome $HomePath -IncludePath) {
        throw "Refusing symlinked/reparse plugin cache path: $PluginCacheDir"
    }
    New-Item -ItemType Directory -Path $PluginCacheDir -Force | Out-Null
    $manifest = Get-PluginManifest
    foreach ($name in $manifest.Keys) {
        $commit = $manifest[$name].commit
        $url = $manifest[$name].url
        $cacheEntry = Join-Path $PluginCacheDir "$name-$commit"
        if (Test-Path -LiteralPath $cacheEntry) {
            if (-not (Test-VerifiedPlugin -SourceDir $cacheEntry -Commit $commit)) {
                throw "Plugin cache has unexpected content; preserved: $cacheEntry"
            }
            Write-Host "cached: $name ($($commit.Substring(0, 12)))"
            continue
        }
        $stageDir = Join-Path $PluginCacheDir (".tmp-$name-" + [System.Guid]::NewGuid().ToString('N'))
        $checkoutDir = Join-Path $stageDir 'checkout'
        New-Item -ItemType Directory -Path $stageDir -Force | Out-Null
        try {
            $r1 = Invoke-IsolatedGit -Arguments @('init', '--quiet', $checkoutDir)
            if ($r1.ExitCode -ne 0) { throw "git init failed for ${name}: $($r1.Output)" }
            $r2 = Invoke-IsolatedGit -Arguments @('-C', $checkoutDir, 'fetch', '--quiet', '--depth', '1', $url, $commit)
            if ($r2.ExitCode -ne 0) { throw "git fetch failed for ${name}: $($r2.Output)" }
            $r3 = Invoke-IsolatedGit -Arguments @('-C', $checkoutDir, 'checkout', '--quiet', '--detach', 'FETCH_HEAD')
            if ($r3.ExitCode -ne 0) { throw "git checkout failed for ${name}: $($r3.Output)" }
            if (-not (Test-VerifiedPlugin -SourceDir $checkoutDir -Commit $commit)) {
                throw "Plugin revision verification failed: $name"
            }
            Move-Item -LiteralPath $checkoutDir -Destination $cacheEntry
            Write-Host "fetched: $name ($($commit.Substring(0, 12))) -> $cacheEntry"
        } finally {
            Remove-Item -LiteralPath $stageDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

# Select zdiff3 (.gitconfig.modern) only when Git 2.35+ is installed; fall back to diff3 (.gitconfig) otherwise.
$gitSupportsZdiff3 = $false
if (Get-Command git -ErrorAction SilentlyContinue) {
    $gitVerOut = (& git --version 2>$null | Out-String)
    if ($gitVerOut -match '(\d+)\.(\d+)') {
        $gitMaj = [int]$Matches[1]
        $gitMin = [int]$Matches[2]
        if ($gitMaj -gt 2 -or ($gitMaj -eq 2 -and $gitMin -ge 35)) {
            $gitSupportsZdiff3 = $true
        }
    }
}
$gitConfigSource = if ($gitSupportsZdiff3) { @('exports', 'windows', '.gitconfig.modern') } else { @('exports', 'windows', '.gitconfig') }

$ManagedFiles = @(
    @{ Source = @('exports', 'windows', '_vimrc'); Dest = @('_vimrc') },
    @{ Source = @('config', '.vim', 'colors', 'dotfiles.vim'); Dest = @('vimfiles', 'colors', 'dotfiles.vim') },
    @{ Source = @('scripts', 'format.py'); Dest = @('vimfiles', 'dotfiles', 'format.py') },
    @{ Source = $gitConfigSource; Dest = @('.gitconfig') },
    @{ Source = @('exports', 'windows', 'ssh_config'); Dest = @('.ssh', 'config') }
)

foreach ($entry in $ManagedFiles) {
    $src = Join-SubPath -Base $Root -Parts $entry.Source
    if (-not (Test-Path -LiteralPath $src -PathType Leaf)) {
        throw "Missing generated file: $($entry.Source -join '/'); run python scripts/render.py"
    }
    $dst = Join-SubPath -Base $HomePath -Parts $entry.Dest
    $res = Install-ManagedFile -SourcePath $src -DestinationPath $dst -ManagedHashes $ManagedHashes
    if ($res -eq 'conflict') {
        $Conflicts.Add($dst)
    } else {
        Write-Host "${res}: $dst"
    }
}
if (-not $gitSupportsZdiff3) {
    Write-Host 'git < 2.35 or unavailable: installed diff3 gitconfig (exports/windows/.gitconfig)'
}

# Seed PowerShell profile (resolves redirected Documents on default install; stays inside DotfilesHome for alternate homes).
$psProfileSrc = Join-SubPath -Base $Root -Parts @('exports', 'windows', 'Microsoft.PowerShell_profile.ps1')
if (-not (Test-Path -LiteralPath $psProfileSrc -PathType Leaf)) {
    throw 'Missing generated PowerShell profile; run python scripts/render.py'
}
$psTarget = Resolve-PowerShellProfileDestination
$psRes = Install-ManagedFile -SourcePath $psProfileSrc -DestinationPath $psTarget.Path -ManagedHashes $ManagedHashes -BaseGuard $psTarget.Base -SeedOnly
if ($psRes -eq 'conflict') {
    $Conflicts.Add($psTarget.Path)
} else {
    Write-Host "${psRes}: $($psTarget.Path)"
}

# Offline verified plugin installation.
if (-not $SkipPlugins) {
    if ((Test-Path -LiteralPath $PluginCacheDir) -and (Test-ReparseAncestor -Path $PluginCacheDir -BaseHome $HomePath -IncludePath)) {
        $Conflicts.Add("refusing symlinked/reparse plugin cache path: $PluginCacheDir")
    } else {
        $manifest = Get-PluginManifest
        foreach ($name in $manifest.Keys) {
            $commit = $manifest[$name].commit
            $cacheEntry = Join-Path $PluginCacheDir "$name-$commit"
            $pluginDst = Join-SubPath -Base $HomePath -Parts @('vimfiles', 'pack', 'dotfiles', 'start', $name)
            if ((Test-ReparsePoint -Path $cacheEntry) -or ((Test-Path -LiteralPath $cacheEntry) -and -not (Test-VerifiedPlugin -SourceDir $cacheEntry -Commit $commit))) {
                $Conflicts.Add("dirty or unexpected plugin cache preserved: $cacheEntry")
                continue
            }
            if (-not (Test-Path -LiteralPath $cacheEntry)) {
                $MissingPlugins.Add("$name ($cacheEntry)")
                continue
            }
            $pRes = Install-PluginTree -Name $name -SourceDir $cacheEntry -Commit $commit -DestinationDir $pluginDst
            if ($pRes -eq 'conflict') {
                $Conflicts.Add($pluginDst)
            } else {
                Write-Host "plugin ${pRes}: $pluginDst"
            }
        }
    }
}

# Persist managed hashes safely.
if (-not (Test-ReparseAncestor -Path $ManagedStateFile -BaseHome $HomePath -IncludePath)) {
    New-Item -ItemType Directory -Path $StateDir -Force | Out-Null
    ($ManagedHashes | ConvertTo-Json -Depth 3) | Set-Content -LiteralPath $ManagedStateFile -Encoding UTF8
}

$wtScheme = Join-SubPath -Base $Root -Parts @('exports', 'windows-terminal-color-scheme.json')
Write-Host "Windows Terminal color scheme: $wtScheme (add to your Windows Terminal settings.json schemes array)."

if ($MissingPlugins.Count -gt 0) {
    Write-Host "Missing fetched Vim plugins (run 'scripts\install.ps1 -FetchPlugins' to fetch, then rerun 'scripts\install.ps1'):"
    foreach ($item in $MissingPlugins) {
        Write-Host "  - $item"
    }
}

if ($Conflicts.Count -gt 0) {
    foreach ($item in $Conflicts) {
        [Console]::Error.WriteLine("conflict preserved: $item")
    }
    [Console]::Error.WriteLine('Resolve the listed conflicts by moving the unmanaged file, then rerun scripts\install.ps1.')
    exit 1
}

Write-Host "Installed native Windows dotfiles into $HomePath. Local override files were left untouched."
exit 0
