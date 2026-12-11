# PowerShell Kanagawa workstation profile (native Windows)
$env:EDITOR = 'vim'
$env:VISUAL = 'vim'
if (-not $env:COLORTERM) {
    $env:COLORTERM = 'truecolor'
}

function global:prompt {
    $lastExit = $LASTEXITCODE
    $esc = [char]27
    $reset = "$esc[0m"
    $cUser = "$esc[38;2;149;127;184m"
    $cHost = "$esc[38;2;152;187;108m"
    $cPath = "$esc[38;2;126;156;216m"
    $cGit = "$esc[38;2;230;195;132m"

    $user = $env:USERNAME
    $machine = $env:COMPUTERNAME
    $location = (Get-Location).Path
    if ($HOME -and $location.StartsWith($HOME, [System.StringComparison]::OrdinalIgnoreCase)) {
        $location = '~' + $location.Substring($HOME.Length)
    }

    $gitBranch = ''
    if (Get-Command git -ErrorAction SilentlyContinue) {
        $branch = & git rev-parse --abbrev-ref HEAD 2>$null
        if ($LASTEXITCODE -eq 0 -and $branch) {
            $gitBranch = " $cGit($branch)$reset"
        }
    }

    $global:LASTEXITCODE = $lastExit
    return "$cUser$user$reset@$cHost$machine$reset`:$cPath$location$reset$gitBranch> "
}

# Workstation-specific settings load last. Absence is normal.
$dotfilesLocalProfile = Join-Path $HOME '.powershell.local.ps1'
if (Test-Path -LiteralPath $dotfilesLocalProfile -PathType Leaf) {
    . $dotfilesLocalProfile
}
Remove-Variable dotfilesLocalProfile -ErrorAction SilentlyContinue
