"""Exercise cloud snapshots with rclone's isolated local filesystem backend."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop"))
# This check shares a filename with the desktop implementation.
from cloud_backup import CloudBackup
from vault_backend import BusyVault, VaultBackend, VaultError, _encode


RCLONE = os.environ.get("ENCRYPTER_TEST_RCLONE") or shutil.which("rclone")
FILE = "A" * 22
FOLDER = "B" * 22


class LocalCloudBackup(CloudBackup):
    def __init__(self, backend, base):
        super().__init__(backend, executable=RCLONE, cache_dir=base / "cache")
        self.local = base / "remote"
        self.destinations = {
            "test-local": self.local,
            "test-drive": base / "drive",
            "test-onedrive": base / "onedrive",
        }
        self.config = base / "rclone.conf"
        self.config.write_text(
            "".join(f"[{name}]\ntype = local\n" for name in self.destinations), encoding="utf-8"
        )

    def _command(self, command, *args):
        return super()._command(command, "--config", self.config, *args)

    def _remote_path(self, remote):
        if remote not in self.destinations:
            raise AssertionError("Network remotes are disabled in this check")
        return f"{remote}:{self.destinations[remote]}"


@unittest.skipUnless(RCLONE, "rclone is required for local cloud backup checks")
class CloudBackupTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        runtime = self.base / "runtime"
        runtime.mkdir(mode=0o700)
        self.backend = VaultBackend(state_dir=self.base / "state", runtime_dir=runtime)
        self.source = self.base / "source"
        self.cipher = self.source / "ciphertext"
        self.cipher.mkdir(parents=True)
        config = json.dumps({
            "FeatureFlags": ["GCMIV128", "HKDF", "DirIV", "EMENames"],
            "ScryptObject": {"N": 65536, "R": 8, "P": 1, "KeyLen": 32},
        }).encode()
        (self.cipher / "gocryptfs.conf").write_bytes(config)
        (self.cipher / "gocryptfs.diriv").write_bytes(b"i" * 16)
        (self.source / "vault.json").write_text(json.dumps({
            "version": 1, "id": "a" * 32, "config": hashlib.sha256(config).hexdigest(),
            "salt": _encode(b"s" * 16), "password": _encode(b"p" * 60),
        }))
        self.data = self.cipher / FILE
        self.data.write_bytes(bytes(range(256)) * 8192)
        self.folder = self.cipher / FOLDER
        self.folder.mkdir()
        (self.folder / "gocryptfs.diriv").write_bytes(b"d" * 16)
        (self.folder / FILE).touch()
        self.vault = self.backend.open(self.source)
        self.cloud = LocalCloudBackup(self.backend, self.base)

    def test_local_round_trip_and_distinct_snapshots(self):
        self.assertEqual(self.cloud.list_snapshots("test-local"), [])
        first = self.cloud.backup("test-local", self.vault)
        second = self.cloud.backup("test-local", self.vault)
        self.assertNotEqual(first, second)
        self.assertEqual(set(dict(self.cloud.list_snapshots("test-local"))), {first, second})
        target = self.base / "restored"
        restored = self.cloud.restore("test-local", first, target)
        self.assertEqual(restored.id, self.vault.id)
        self.assertEqual(restored.path, target)
        self.assertEqual((target / "ciphertext" / FILE).read_bytes(), self.data.read_bytes())
        self.assertEqual((target / "ciphertext" / FILE).stat().st_mtime_ns, self.data.stat().st_mtime_ns)
        self.assertTrue((target / "ciphertext" / FOLDER / FILE).is_file())
        with self.assertRaisesRegex(VaultError, "new folder"):
            self.cloud.restore("test-local", first, target)
        self.assertTrue(self.source.is_dir())
        self.assertEqual(len(list(self.cloud.local.iterdir())), 4)

    def test_independent_destinations_survive_loss_of_one_revision(self):
        drive, onedrive = "test-drive", "test-onedrive"
        first_revision = self.data.read_bytes()
        drive_first = self.cloud.backup(drive, self.vault)
        onedrive_first = self.cloud.backup(onedrive, self.vault)

        second_revision = b"new encrypted file bytes"
        self.data.write_bytes(second_revision)
        drive_second = self.cloud.backup(drive, self.vault)
        onedrive_second = self.cloud.backup(onedrive, self.vault)
        self.assertEqual(set(dict(self.cloud.list_snapshots(drive))), {drive_first, drive_second})
        self.assertEqual(set(dict(self.cloud.list_snapshots(onedrive))), {onedrive_first, onedrive_second})

        (self.cloud.destinations[drive] / f"{drive_second}.zip").unlink()
        self.data.write_bytes(b"unbacked local revision")
        self.assertEqual(set(dict(self.cloud.list_snapshots(drive))), {drive_first})
        self.assertEqual(set(dict(self.cloud.list_snapshots(onedrive))), {onedrive_first, onedrive_second})

        target = self.base / "surviving-restore"
        with self.assertRaisesRegex(VaultError, "Choose a verified backup"):
            self.cloud.restore(drive, drive_second, target)
        self.assertFalse(target.exists())

        restored = self.cloud.restore(onedrive, onedrive_second, target)
        self.assertEqual(restored.path, target)
        self.assertEqual(restored.id, self.vault.id)
        latest_file = target / "ciphertext" / FILE
        self.assertEqual(latest_file.read_bytes(), second_revision)

        with self.assertRaisesRegex(VaultError, "new folder"):
            self.cloud.restore(drive, drive_first, target)
        self.assertEqual(latest_file.read_bytes(), second_revision)
        previous_target = self.base / "previous-restore"
        self.cloud.restore(drive, drive_first, previous_target)
        self.assertEqual((previous_target / "ciphertext" / FILE).read_bytes(), first_revision)

    def test_source_lock_and_unexpected_files(self):
        with self.backend._lease(self.backend._mount_directory() / f"{self.vault.id}.mount"):
            with self.assertRaisesRegex(BusyVault, "Lock this vault"):
                self.cloud.backup("test-local", self.vault)
        (self.cipher / ("C" * 22)).symlink_to(self.data)
        with self.assertRaisesRegex(VaultError, "contains a link"):
            self.cloud.backup("test-local", self.vault)
        self.assertFalse(self.cloud.local.exists())

    def test_changed_source_has_no_completion_marker(self):
        original_download = self.cloud._download

        def mutate(*args, **kwargs):
            digest = original_download(*args, **kwargs)
            self.data.write_bytes(b"modified while uploading")
            return digest

        with patch.object(self.cloud, "_download", side_effect=mutate):
            with self.assertRaisesRegex(VaultError, "changed during backup"):
                self.cloud.backup("test-local", self.vault)
        self.assertEqual(self.cloud.list_snapshots("test-local"), [])
        self.assertEqual(len(list(self.cloud.local.glob("*.zip"))), 1)

    def test_archive_damage_never_creates_destination(self):
        snapshot = self.cloud.backup("test-local", self.vault)
        (self.cloud.local / f"{snapshot}.zip").write_bytes(b"corrupted")
        target = self.base / "restored"
        with self.assertRaisesRegex(VaultError, "failed verification"):
            self.cloud.restore("test-local", snapshot, target)
        self.assertFalse(target.exists())

    def test_unsafe_archive_entries_are_rejected(self):
        self.cloud.local.mkdir()
        for name, mode in [("../escape", stat.S_IFREG), (f"ciphertext/{FILE}", stat.S_IFLNK)]:
            with self.subTest(name=name):
                candidate = self.base / "unsafe.zip"
                with ZipFile(candidate, "w") as archive:
                    item = ZipInfo(name)
                    item.external_attr = mode << 16
                    archive.writestr(item, "evil")
                digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
                snapshot = f"{'a' * 32}-{digest}"
                shutil.copyfile(candidate, self.cloud.local / f"{snapshot}.zip")
                (self.cloud.local / f"{snapshot}.verified").touch()
                target = self.base / "restored"
                with self.assertRaisesRegex(VaultError, "unsafe"):
                    self.cloud.restore("test-local", snapshot, target)
                self.assertFalse(target.exists())
                self.assertFalse((self.base / "escape").exists())

    def test_rclone_lists_only_cloud_remotes(self):
        self.cloud.config.write_text(
            "[Drive name]\ntype = drive\n[MS]\ntype = onedrive\n[Ignored]\ntype = local\n"
        )
        self.assertEqual(self.cloud.remotes(), [("Drive name", "Google Drive"), ("MS", "OneDrive")])


if __name__ == "__main__":
    unittest.main()
