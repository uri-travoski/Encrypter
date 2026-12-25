# Encrypter Linux packages

Build version 0.2.0 packages for x86-64 or AArch64 with the matching Rust musl target. Packages include the GTK app, its launcher and icon, and the statically linked legacy snapshot CLI. Build commands leave output in `dist/` by default. Add an output directory as the final argument to override it.

```sh
rustup target add x86_64-unknown-linux-musl aarch64-unknown-linux-musl
packaging/build-linux.sh deb x86_64
packaging/build-linux.sh rpm aarch64
APPIMAGETOOL=/path/to/appimagetool packaging/build-linux.sh appimage x86_64
packaging/smoke-linux.sh dist/encrypter_0.2.0_amd64.deb
```

The build uses Rust’s bundled LLD. Install `dpkg-deb` for DEB, `rpmbuild` for RPM, or the upstream `appimagetool` and `rsvg-convert` for AppImage. Use an appimagetool executable that runs on the build host. For AppImage the tool normally downloads the runtime for the requested architecture. Set `APPIMAGE_RUNTIME_FILE` to a verified matching runtime for offline or pinned builds. Smoke checks use Python 3 and the corresponding extractors, `dpkg-deb`, `rpm2archive` (or `rpm2cpio` and `cpio`), and `unsquashfs`. Checks can inspect either architecture without executing a foreign binary. [AppImage tooling](https://github.com/AppImage/appimagetool)

## Install and launch

Install the DEB through APT or the RPM through DNF so the package manager resolves dependencies. Open **Encrypter** from the application menu or run `encrypter-gui`. Run `encrypter --version` to confirm the legacy snapshot CLI is available. The GUI’s **Snapshot restore** button opens the legacy tools.

The AppImage contains Encrypter and its snapshot CLI. It uses the host's Python, desktop libraries and gocryptfs. Use a Linux desktop session with a Secret Service keyring enabled. The prerequisites on Debian 12, LMDE 6 and compatible systems are:

```sh
sudo apt install python3 python3-gi python3-cryptography python3-qrcode python3-pil \
  gir1.2-gtk-3.0 gir1.2-secret-1 gnome-keyring gocryptfs fuse3
```

On recent Fedora:

```sh
sudo dnf install python3 python3-gobject python3-cryptography python3-qrcode python3-pillow \
  gtk3 libsecret gnome-keyring gocryptfs fuse3
```

Install `rclone` separately if you use cloud backup. The FUSE mount requires access to `/dev/fuse` and a working user-session FUSE helper regardless of package format. [Debian gocryptfs package](https://packages.debian.org/bookworm/gocryptfs) [Fedora gocryptfs package](https://packages.fedoraproject.org/pkgs/gocryptfs/gocryptfs/)

```sh
chmod +x Encrypter-0.2.0-x86_64.AppImage
./Encrypter-0.2.0-x86_64.AppImage
./Encrypter-0.2.0-x86_64.AppImage --snapshot-cli --version
```

For an AppImage runtime unable to mount its own payload, use `--appimage-extract-and-run`. The app itself still needs working FUSE to unlock an encrypted folder.
