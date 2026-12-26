Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

Set-Location -LiteralPath $env:TEMP
$installDir = Join-Path $env:LOCALAPPDATA 'Programs\Encrypter'
$startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Encrypter'
foreach ($path in @($installDir, $startMenu)) {
    $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "The installation path is redirected. $path"
    }
}
foreach ($name in @('Encrypter.exe', 'vault.exe', 'Uninstall.cmd', 'Uninstall.ps1')) {
    $file = Join-Path $installDir $name
    if (Test-Path -LiteralPath $file -PathType Leaf) {
        Remove-Item -LiteralPath $file -Force
    }
}
$shell = New-Object -ComObject WScript.Shell
$shortcuts = @{ 'Encrypter.lnk' = 'Encrypter.exe'; 'Uninstall Encrypter.lnk' = 'Uninstall.cmd' }
foreach ($name in $shortcuts.Keys) {
    $location = Join-Path $startMenu $name
    if (Test-Path -LiteralPath $location -PathType Leaf) {
        $shortcut = $shell.CreateShortcut($location)
        if ($shortcut.TargetPath -eq (Join-Path $installDir $shortcuts[$name])) {
            Remove-Item -LiteralPath $location
        }
    }
}
foreach ($directory in @($startMenu, $installDir)) {
    if ((Test-Path -LiteralPath $directory -PathType Container) -and
        -not (Get-ChildItem -LiteralPath $directory -Force)) {
        [IO.Directory]::Delete($directory, $false)
    }
}
Write-Host 'Encrypter is uninstalled. Your snapshots and recovery kits remain in place.'
