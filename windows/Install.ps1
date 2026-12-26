Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$installDir = Join-Path $env:LOCALAPPDATA 'Programs\Encrypter'
$startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Encrypter'
$files = @('Encrypter.exe', 'vault.exe', 'Uninstall.cmd', 'Uninstall.ps1')
foreach ($name in $files) {
    if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $name) -PathType Leaf)) {
        throw 'Extract the entire Encrypter ZIP before installing.'
    }
}

function Assert-OrdinaryPath([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "The installation path is redirected. $Path"
    }
}

Assert-OrdinaryPath $installDir
Assert-OrdinaryPath $startMenu
[void][IO.Directory]::CreateDirectory($installDir)
[void][IO.Directory]::CreateDirectory($startMenu)
foreach ($name in $files) {
    Assert-OrdinaryPath (Join-Path $installDir $name)
}
foreach ($name in $files) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $installDir -Force
}

$shell = New-Object -ComObject WScript.Shell
$gui = Join-Path $installDir 'Encrypter.exe'
$shortcuts = @{ 'Encrypter.lnk' = 'Encrypter.exe'; 'Uninstall Encrypter.lnk' = 'Uninstall.cmd' }
foreach ($name in $shortcuts.Keys) {
    $location = Join-Path $startMenu $name
    $target = Join-Path $installDir $shortcuts[$name]
    Assert-OrdinaryPath $location
    $shortcut = $shell.CreateShortcut($location)
    if ((Test-Path -LiteralPath $location) -and $shortcut.TargetPath -ne $target) {
        throw "The Start menu shortcut is already used by another program. $location"
    }
    $shortcut.TargetPath = $target
    $shortcut.WorkingDirectory = $installDir
    $shortcut.IconLocation = "$gui,0"
    $shortcut.Save()
}
Write-Host 'Encrypter is installed. Open Encrypter from the Start menu.'
