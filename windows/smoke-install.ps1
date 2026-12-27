[CmdletBinding()]
param([Parameter(Mandatory)][string]$PackageDirectory)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$installer = Join-Path $PackageDirectory 'Install.ps1'
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('Encrypter installer test ' + [guid]::NewGuid().ToString('N'))
$previousLocalAppData = $env:LOCALAPPDATA
try {
    $env:LOCALAPPDATA = Join-Path $testRoot 'Local AppData'
    $programs = Join-Path $testRoot 'Start Menu\Programs'
    $menu = Join-Path $programs 'Encrypter'
    $installDir = Join-Path $env:LOCALAPPDATA 'Programs\Encrypter'
    [void][IO.Directory]::CreateDirectory($menu)

    $shell = New-Object -ComObject WScript.Shell
    $linkPath = Join-Path $menu 'Encrypter.lnk'
    $unrelated = Join-Path $env:WINDIR 'System32\cmd.exe'
    $collision = $shell.CreateShortcut($linkPath)
    $collision.TargetPath = $unrelated
    $collision.Save()

    $refused = $false
    try {
        & $installer -ProgramsDirectory $programs
    } catch {
        if ($_.Exception.Message -notlike 'The Start menu shortcut is already used by another program.*') {
            throw
        }
        $refused = $true
    }
    if (-not $refused -or (Test-Path -LiteralPath $installDir) -or
        $shell.CreateShortcut($linkPath).TargetPath -ne $unrelated) {
        throw 'The installer did not safely refuse a Start Menu name collision.'
    }

    Remove-Item -LiteralPath $linkPath
    & $installer -ProgramsDirectory $programs
    $shortcut = $shell.CreateShortcut($linkPath)
    $installed = Join-Path $installDir 'Encrypter.exe'
    if ($shortcut.TargetPath -ne $installed -or $shortcut.WorkingDirectory -ne $installDir) {
        throw 'The Start Menu link points outside the isolated installation.'
    }
    if ((Get-FileHash -LiteralPath $installed).Hash -ne
        (Get-FileHash -LiteralPath (Join-Path $PackageDirectory 'Encrypter.exe')).Hash) {
        throw 'The installed executable differs from the packaged executable.'
    }
    $uninstall = $shell.CreateShortcut((Join-Path $menu 'Uninstall Encrypter.lnk'))
    if ($uninstall.TargetPath -ne (Join-Path $installDir 'Uninstall.cmd')) {
        throw 'The uninstall shortcut points outside the isolated installation.'
    }
    $check = Start-Process -FilePath $shortcut.TargetPath -WorkingDirectory $shortcut.WorkingDirectory -ArgumentList '--self-test' -Wait -PassThru
    if ($check.ExitCode -ne 0) { throw 'The linked Encrypter executable failed its snapshot round trip.' }
    Write-Host 'Verified isolated Windows installation, shortcut collision protection and the linked executable.'
} finally {
    $env:LOCALAPPDATA = $previousLocalAppData
    if (Test-Path -LiteralPath $testRoot) { Remove-Item -LiteralPath $testRoot -Recurse -Force }
}
