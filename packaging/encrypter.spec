%global debug_package %{nil}
%global _build_id_links none
%global __strip /bin/true
Name:           encrypter
Version:        %{encrypter_version}
Release:        1
Summary:        Linux encrypted folders and snapshot restore
License:        Unspecified
Requires:       python3 >= 3.9
Requires:       python3-gobject
Requires:       python3-cryptography
Requires:       python3-qrcode
Requires:       python3-pillow
Requires:       gtk3
Requires:       libsecret
Requires:       gocryptfs >= 2.3
Requires:       (fuse3 or fuse)
Recommends:     gnome-keyring
Recommends:     rclone

%description
Encrypter creates and unlocks encrypted folders through gocryptfs. It includes
the Encrypter snapshot CLI and a desktop tool for restoring legacy snapshots.

%install
mkdir -p "%{buildroot}"
cp -a "%{encrypter_stage}/usr" "%{buildroot}/usr"

%files
%{_bindir}/encrypter
%{_bindir}/encrypter-gui
%dir /usr/lib/encrypter
/usr/lib/encrypter/encrypter.py
/usr/lib/encrypter/legacy_restore.py
/usr/lib/encrypter/vault_backend.py
/usr/lib/encrypter/cloud_backup.py
/usr/lib/encrypter/release_updates.py
/usr/lib/encrypter/local.Encrypter.Vaults.svg
%{_datadir}/applications/local.Encrypter.Vaults.desktop
%{_datadir}/icons/hicolor/scalable/apps/local.Encrypter.Vaults.svg
