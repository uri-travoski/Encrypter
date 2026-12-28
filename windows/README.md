# Encrypter for Windows

Choose the ZIP for your Windows architecture, extract it, then double-click
**Install.cmd**. Open **Encrypter** from the Start menu. Installation is
per-user. The installer checks that the ZIP matches your Windows architecture.
Close Encrypter before updating or uninstalling.

Use **Vaults → New Vault** to make an encrypted snapshot and a separate recovery kit.
Use **Open Vault** to select a snapshot folder for this session.
**Verify** checks the encrypted snapshot, **Restore** opens it with your
password, and **Recover** opens it with the kit. Creation leaves the source
folder in place. Keep the kit separately from the snapshot and treat it as a
credential.

Use **Uninstall Encrypter** in the Start menu to remove the app. Snapshots,
source files, and kits remain in place.

## Updates

Encrypter checks GitHub in the background when it starts. A successful check
suppresses startup checks for the next 24 hours. Use **Settings → Check for updates**
to check again at any time. If the release repository is private, the app can
use an already signed-in GitHub CLI from a standard Windows install location
or your PATH. GitHub CLI needs access to the repository and its releases. When an automatic check
fails, the manual check can offer to open GitHub, where you can sign in.

Encrypter asks before opening a release page in your browser. Download and
install the matching Windows package yourself. The app does not download or
install updates.

## Build

On Windows with .NET Framework, supply a matching Rust snapshot CLI from the
release build. The script uses the Windows .NET Framework C# compiler, reads
the package version from the snapshot crate manifest, and validates the ZIP.
On a matching Windows host it tests installation with isolated per-user
directories, checks Start Menu collision handling and runs a snapshot round
trip through the installed executable.

    powershell -NoProfile -File windows\build-package.ps1 -VaultExe path\to\vault.exe -Architecture x86_64 -OutputDirectory dist

For Windows on ARM use the AArch64 CLI and specify aarch64. Use a current
Windows 11 release with .NET Framework 4.8.1 on ARM.
