param(
    [string]$ProgramsDirectory = [Environment]::GetFolderPath('Programs')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$installDir = Join-Path $env:LOCALAPPDATA 'Programs\Encrypter'
$startMenu = Join-Path $ProgramsDirectory 'Encrypter'
$files = @('Encrypter.exe', 'vault.exe', 'Uninstall.cmd', 'Uninstall.ps1')
foreach ($name in $files) {
    if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $name) -PathType Leaf)) {
        throw 'Extract the entire Encrypter ZIP before installing.'
    }
}

$nativeArchitecture = $env:PROCESSOR_ARCHITECTURE
if ($env:PROCESSOR_ARCHITEW6432) { $nativeArchitecture = $env:PROCESSOR_ARCHITEW6432 }
$machine = switch ($nativeArchitecture) {
    'AMD64' { 0x8664 }
    'ARM64' { 0xaa64 }
    default { throw 'Encrypter for Windows requires x64 or ARM64 Windows.' }
}
$cli = [IO.BinaryReader]::new([IO.File]::OpenRead((Join-Path $PSScriptRoot 'vault.exe')))
try {
    if ($cli.ReadUInt16() -ne 0x5a4d) { throw 'The snapshot CLI is not a Windows executable.' }
    $cli.BaseStream.Position = 0x3c
    $cli.BaseStream.Position = $cli.ReadUInt32()
    if ($cli.ReadUInt32() -ne 0x4550) { throw 'The snapshot CLI lacks a PE header.' }
    if ($cli.ReadUInt16() -ne $machine) { throw "Download the Encrypter ZIP for $nativeArchitecture Windows." }
} finally {
    $cli.Dispose()
}

function Assert-OrdinaryPath([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "The installation path is redirected. $Path"
    }
}

Assert-OrdinaryPath $installDir
Assert-OrdinaryPath $startMenu
foreach ($name in $files) {
    Assert-OrdinaryPath (Join-Path $installDir $name)
}
$shell = New-Object -ComObject WScript.Shell
$gui = Join-Path $installDir 'Encrypter.exe'
$shortcuts = @{ 'Encrypter.lnk' = 'Encrypter.exe'; 'Uninstall Encrypter.lnk' = 'Uninstall.cmd' }
foreach ($name in $shortcuts.Keys) {
    $location = Join-Path $startMenu $name
    $target = Join-Path $installDir $shortcuts[$name]
    Assert-OrdinaryPath $location
    if ((Test-Path -LiteralPath $location) -and $shell.CreateShortcut($location).TargetPath -ne $target) {
        throw "The Start menu shortcut is already used by another program. $location"
    }
}

[void][IO.Directory]::CreateDirectory($installDir)
[void][IO.Directory]::CreateDirectory($startMenu)
foreach ($name in $files) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $installDir -Force
}
foreach ($name in $shortcuts.Keys) {
    $shortcut = $shell.CreateShortcut((Join-Path $startMenu $name))
    $shortcut.TargetPath = Join-Path $installDir $shortcuts[$name]
    $shortcut.WorkingDirectory = $installDir
    $shortcut.IconLocation = "$gui,0"
    $shortcut.Save()
}
Write-Host 'Encrypter is installed. Open Encrypter from the Start menu.'
