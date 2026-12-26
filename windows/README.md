# Encrypter for Windows

Choose the ZIP for your Windows architecture, extract it, then double-click
**Install.cmd**. Open **Encrypter** from the Start menu. Installation is
per-user. Close Encrypter before updating or uninstalling.

Use **Create** to make an encrypted snapshot and a separate recovery kit.
**Verify** checks the encrypted snapshot, **Restore** opens it with your
password, and **Recover** opens it with the kit. Creation leaves the source
folder in place. Keep the kit separately from the snapshot and treat it as a
credential.

Use **Uninstall Encrypter** in the Start menu to remove the app. Snapshots,
source files, and kits remain in place.

## Build

On Windows with .NET Framework, supply a matching Rust snapshot CLI from the
release build. The script uses the Windows .NET Framework C# compiler, reads
the package version from the snapshot crate manifest, and validates the ZIP.
On a matching Windows host it also runs the WinForms executable's self-test
against the bundled CLI.

    powershell -NoProfile -File windows\build-package.ps1 -VaultExe path\to\vault.exe -Architecture x86_64 -OutputDirectory dist

For Windows on ARM use the AArch64 CLI and specify aarch64. Use a current
Windows 11 release with .NET Framework 4.8.1 on ARM.
