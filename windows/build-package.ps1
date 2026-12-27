[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$VaultExe,
    [Parameter(Mandatory)][ValidateSet('x86_64', 'aarch64')][string]$Architecture,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [string]$Compiler
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$repo = Split-Path -Parent $PSScriptRoot
$manifest = Get-Content -Raw -LiteralPath (Join-Path $repo 'local\Cargo.toml')
$match = [regex]::Match($manifest, '(?m)^version\s*=\s*"(\d+\.\d+\.\d+)"\s*$')
if (-not $match.Success) { throw 'Expected a release version in local/Cargo.toml.' }
$version = $match.Groups[1].Value

$vaultPath = (Resolve-Path -LiteralPath $VaultExe).Path
$reader = New-Object System.IO.BinaryReader ([IO.File]::OpenRead($vaultPath))
try {
    if ($reader.ReadUInt16() -ne 0x5A4D) { throw 'The snapshot CLI is not a Windows executable.' }
    $reader.BaseStream.Position = 0x3c
    $reader.BaseStream.Position = $reader.ReadUInt32()
    if ($reader.ReadUInt32() -ne 0x4550) { throw 'The snapshot CLI lacks a PE header.' }
    $expected = if ($Architecture -eq 'aarch64') { 0xaa64 } else { 0x8664 }
    if ($reader.ReadUInt16() -ne $expected) { throw "The snapshot CLI does not match $Architecture." }
} finally {
    $reader.Dispose()
}

if (-not $Compiler) {
    $framework = Join-Path $env:WINDIR 'Microsoft.NET'
    foreach ($directory in @('Framework64', 'Framework')) {
        $candidate = Join-Path $framework "$directory\v4.0.30319\csc.exe"
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $Compiler = $candidate
            break
        }
    }
}
if (-not $Compiler) { throw 'Could not find the Windows .NET Framework C# compiler.' }

$outputPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
[void][IO.Directory]::CreateDirectory($outputPath)
$work = Join-Path ([IO.Path]::GetTempPath()) ('encrypter-package-' + [guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($work)
try {
    $app = Join-Path $work 'Encrypter.exe'
    $assembly = Join-Path $work 'AssemblyInfo.cs'
    @"
using System.Reflection;
[assembly: AssemblyTitle("Encrypter")]
[assembly: AssemblyProduct("Encrypter")]
[assembly: AssemblyDescription("Encrypted snapshots")]
[assembly: AssemblyVersion("$version.0")]
[assembly: AssemblyFileVersion("$version.0")]
"@ | Set-Content -LiteralPath $assembly -Encoding ASCII
    $source = Join-Path $PSScriptRoot 'Encrypter.cs'
    $updates = Join-Path $PSScriptRoot 'ReleaseUpdates.cs'
    $icon = Join-Path $PSScriptRoot 'Encrypter.ico'
    $flags = @(
        '/nologo', '/target:winexe', '/platform:anycpu', '/optimize+', '/warnaserror+',
        '/reference:System.Drawing.dll', '/reference:System.Windows.Forms.dll',
        '/reference:System.Runtime.Serialization.dll', '/reference:System.Xml.dll',
        "/out:$app", "/win32icon:$icon", $source, $updates, $assembly
    )
    & $Compiler @flags
    if ($LASTEXITCODE -ne 0) { throw 'The Encrypter GUI failed to compile.' }
    Remove-Item -LiteralPath $assembly
    Copy-Item -LiteralPath $vaultPath -Destination (Join-Path $work 'vault.exe')
    $names = @('Install.cmd', 'Install.ps1', 'Uninstall.cmd', 'Uninstall.ps1', 'README.md')
    foreach ($name in $names) {
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $work
    }
    $names += 'Encrypter.exe', 'vault.exe'

    $hostArchitecture = $env:PROCESSOR_ARCHITECTURE
    if ($env:PROCESSOR_ARCHITEW6432) { $hostArchitecture = $env:PROCESSOR_ARCHITEW6432 }
    if (($hostArchitecture -eq 'AMD64' -and $Architecture -eq 'x86_64') -or
        ($hostArchitecture -eq 'ARM64' -and $Architecture -eq 'aarch64')) {
        $check = Start-Process -FilePath $app -ArgumentList '--self-test' -Wait -PassThru
        if ($check.ExitCode -ne 0) { throw 'The GUI could not run the bundled snapshot CLI.' }
    }

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archiveName = "Encrypter-$version-windows-$Architecture.zip"
    $temporaryZip = Join-Path $outputPath ('.' + [guid]::NewGuid().ToString('N') + '.zip')
    try {
        [IO.Compression.ZipFile]::CreateFromDirectory($work, $temporaryZip)
        $zip = [IO.Compression.ZipFile]::OpenRead($temporaryZip)
        try {
            if (Compare-Object ($names | Sort-Object) ($zip.Entries.FullName | Sort-Object)) {
                throw 'The generated package has unexpected contents.'
            }
        } finally {
            $zip.Dispose()
        }
        $archive = Join-Path $outputPath $archiveName
        Move-Item -LiteralPath $temporaryZip -Destination $archive -Force
    } finally {
        if (Test-Path -LiteralPath $temporaryZip) { Remove-Item -LiteralPath $temporaryZip }
    }
    Write-Output $archive
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force
}
