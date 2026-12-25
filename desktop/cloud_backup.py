"""Immutable encrypted-vault snapshots using existing rclone configurations."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import struct
import subprocess
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile, ZipInfo

from vault_backend import VaultError, _fsync_directory, _private_directory, _publish


REMOTE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_. -]*")
SNAPSHOT = re.compile(r"[a-f0-9]{32}-[a-f0-9]{64}")
CIPHER_NAME = re.compile(r"(?:[A-Za-z0-9_-]{22,}={0,2}|gocryptfs\.longname\.[A-Za-z0-9_-]{43}=?(?:\.name)?)")
PROVIDERS = {"drive": "Google Drive", "onedrive": "OneDrive"}
CLOUD_DIRECTORY = "Encrypter/backups"
BUFFER_SIZE = 1024 * 1024
MTIME_FIELD = 0x6E65


class _HashingOutput:
    """Give ZIP a streaming destination and hash every archive byte it writes."""

    def __init__(self, output):
        self.output = output
        self.digest = hashlib.sha256()

    def write(self, data):
        written = self.output.write(data)
        self.digest.update(memoryview(data)[:written])
        return written

    def flush(self):
        self.output.flush()


def _entry_kind(parts, is_directory):
    if len(parts) == 1:
        return parts[0] == ("ciphertext" if is_directory else "vault.json")
    if parts[0] != "ciphertext":
        return False
    name = parts[-1]
    if not is_directory and (name == "gocryptfs.diriv" or (len(parts) == 2 and name == "gocryptfs.conf")):
        return True
    return CIPHER_NAME.fullmatch(name) is not None


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _copy_and_hash(source, destination=None):
    digest = hashlib.sha256()
    while block := source.read(BUFFER_SIZE):
        if destination is not None:
            destination.write(block)
        digest.update(block)
    return digest.hexdigest()


def _require_space(directory, required):
    if shutil.disk_usage(directory).free < required:
        raise VaultError("There is insufficient free space to stage the encrypted backup. Free space and retry.")


def _archive_entry(archive, name, info, is_directory):
    item = ZipInfo(name + "/" if is_directory else name)
    item.external_attr = (stat.S_IFDIR | 0o700 if is_directory else stat.S_IFREG | 0o600) << 16
    seconds, nanoseconds = divmod(info.st_mtime_ns, 1_000_000_000)
    item.extra = struct.pack("<HHqI", MTIME_FIELD, 12, seconds, nanoseconds)
    if is_directory:
        item.external_attr |= 0x10
        archive.writestr(item, b"")
    return item


def _mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", "rb") as details:
        return next(line for line in details if line.startswith(b"mnt_id:"))


def _scan_vault(path, archive=None, *, hash_files=True):
    """Capture paths, file digests and change indicators without following links."""
    inventory = {}

    def walk(fd, parts, device, mount_id):
        initial = os.fstat(fd)
        for name in sorted(os.listdir(fd)):
            entry = (*parts, name)
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            is_directory = stat.S_ISDIR(info.st_mode)
            if not (is_directory or stat.S_ISREG(info.st_mode)) or info.st_dev != device:
                raise VaultError("The encrypted vault contains a link, mount or special file. Backup stopped.")
            if not _entry_kind(entry, is_directory):
                raise VaultError("The vault contains an unexpected path. Only the encrypted vault layout can be backed up.")
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if is_directory:
                flags |= os.O_DIRECTORY
            child = os.open(name, flags, dir_fd=fd)
            try:
                if _mount_id(child) != mount_id:
                    raise VaultError("The encrypted vault contains a nested mount. Backup stopped.")
                if _identity(os.fstat(child)) != _identity(info):
                    raise VaultError("The encrypted vault changed during backup. Close other writers and retry.")
                archive_name = "/".join(entry)
                if is_directory:
                    if archive is not None:
                        _archive_entry(archive, archive_name, info, is_directory)
                    walk(child, entry, device, mount_id)
                    digest = None
                elif hash_files:
                    with os.fdopen(os.dup(child), "rb") as source:
                        if archive is None:
                            digest = _copy_and_hash(source)
                        else:
                            item = _archive_entry(archive, archive_name, info, is_directory)
                            with archive.open(item, "w", force_zip64=True) as destination:
                                digest = _copy_and_hash(source, destination)
                else:
                    digest = None
                if _identity(os.fstat(child)) != _identity(info):
                    raise VaultError("The encrypted vault changed during backup. Close other writers and retry.")
            finally:
                os.close(child)
            inventory[entry] = (_identity(info), digest)
        if _identity(os.fstat(fd)) != _identity(initial):
            raise VaultError("The encrypted vault changed during backup. Close other writers and retry.")
        inventory[parts] = (_identity(initial), None)

    root = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        walk(root, (), os.fstat(root).st_dev, _mount_id(root))
    finally:
        os.close(root)
    return inventory


def _restore_mtime(path, item):
    if len(item.extra) >= 16:
        field, length, seconds, nanoseconds = struct.unpack_from("<HHqI", item.extra)
        if field == MTIME_FIELD and length == 12:
            mtime = seconds * 1_000_000_000 + nanoseconds
            os.utime(path, ns=(mtime, mtime))


def _extract(archive_path, destination):
    try:
        with ZipFile(archive_path) as archive:
            entries = {}
            for item in archive.infolist():
                name = item.orig_filename
                is_directory = item.is_dir()
                parts = tuple(name.removesuffix("/").split("/"))
                mode = stat.S_IFMT(item.external_attr >> 16)
                expected_mode = stat.S_IFDIR if is_directory else stat.S_IFREG
                if (name != item.filename or not all(part and part not in {".", ".."} for part in parts)
                        or parts in entries or not _entry_kind(parts, is_directory)
                        or mode not in {0, expected_mode} or item.compress_type != 0
                        or (is_directory and item.file_size)):
                    raise VaultError("The backup archive has an unsafe or unsupported vault layout.")
                entries[parts] = item

            directories = {parts for parts, item in entries.items() if item.is_dir()}
            if any(parts[:-1] not in directories for parts in entries if len(parts) > 1):
                raise VaultError("The backup archive is missing vault directories.")
            _require_space(destination, sum(item.file_size + 4096 for item in entries.values()))
            for parts in sorted(directories):
                destination.joinpath(*parts).mkdir(mode=0o700)
            for parts, item in entries.items():
                if not item.is_dir():
                    file = destination.joinpath(*parts)
                    fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as output, archive.open(item) as source:
                        shutil.copyfileobj(source, output, BUFFER_SIZE)
                        output.flush()
                        _restore_mtime(file, item)
                        os.fsync(output.fileno())
            for parts in sorted(directories, reverse=True):
                directory = destination.joinpath(*parts)
                _restore_mtime(directory, entries[parts])
                _fsync_directory(directory)
            _fsync_directory(destination)
    except (BadZipFile, NotImplementedError, RuntimeError, UnicodeError, ValueError):
        raise VaultError("The backup archive is damaged or unsupported.") from None


class CloudBackup:
    def __init__(self, backend, executable=None, cache_dir=None):
        self.backend = backend
        self.executable = executable
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        self.cache_dir = Path(cache_dir or base / "encrypter")

    def _command(self, command, *args):
        executable = self.executable or shutil.which("rclone")
        if not executable:
            # Graphical launchers may omit the user's conventional binary directory.
            executable = shutil.which(str(Path.home() / ".local/bin/rclone"))
        if not executable:
            raise VaultError("Install rclone, then run rclone config to connect Google Drive or OneDrive.")
        return [executable, command, "--ask-password=false", *map(str, args)]

    def _run(self, command, *args, message, missing_ok=False):
        try:
            result = subprocess.run(self._command(command, *args), stdin=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, stdout=subprocess.PIPE)
        except OSError:
            raise VaultError("Could not start rclone. Check that it is installed and executable.") from None
        if missing_ok and result.returncode == 3:
            return ""
        if result.returncode:
            raise VaultError(message)
        return result.stdout.decode("utf-8", errors="replace")

    def remotes(self):
        output = self._run("listremotes", "--long",
                           message="Could not read rclone remotes. Check your rclone config and unlock it if needed.")
        remotes = []
        for line in output.splitlines():
            name, separator, details = line.partition(":")
            fields = details.split()
            if separator and REMOTE_NAME.fullmatch(name) and fields and fields[0] in PROVIDERS:
                remotes.append((name, PROVIDERS[fields[0]]))
        return sorted(remotes)

    def _remote_path(self, remote):
        if remote not in dict(self.remotes()):
            raise VaultError("Choose a configured Google Drive or OneDrive rclone remote.")
        return f"{remote}:{CLOUD_DIRECTORY}"

    def _download(self, remote_file, destination=None):
        try:
            process = subprocess.Popen(self._command("cat", remote_file), stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            raise VaultError("Could not start rclone to download the backup.") from None
        with process, closing(process.stdout):
            try:
                digest = _copy_and_hash(process.stdout, destination)
            except BaseException:
                process.kill()
                raise
            if process.wait():
                raise VaultError("Could not download the backup. Check the connection, remote access and backup availability.")
        return digest

    def list_snapshots(self, remote):
        root = self._remote_path(remote)
        output = self._run("lsf", "--files-only", "--format", "pt", "--separator", "|", root,
                           missing_ok=True, message="Could not list backups. Check the connection and rclone remote access.")
        files = dict(line.split("|", 1) for line in output.splitlines() if "|" in line)
        snapshots = []
        for name, timestamp in files.items():
            snapshot = name.removesuffix(".verified")
            if snapshot != name and SNAPSHOT.fullmatch(snapshot) and f"{snapshot}.zip" in files:
                snapshots.append((snapshot, timestamp))
        return sorted(snapshots, key=lambda entry: entry[1], reverse=True)

    def backup(self, remote, vault):
        root = self._remote_path(remote)
        with self.backend.locked_for_backup(vault):
            cache = self.cache_dir.resolve()
            if cache.is_relative_to(vault.path):
                raise VaultError("Choose a cache location outside the encrypted vault.")
            _private_directory(self.cache_dir, create=True)
            metadata = _scan_vault(vault.path, hash_files=False)
            staged_size = sum(
                (identity[3] if stat.S_ISREG(identity[2]) else 0) + 4096 + 2 * len("/".join(parts))
                for parts, (identity, _) in metadata.items()
            )
            _require_space(cache, staged_size)
            with TemporaryDirectory(prefix="cloud-backup-", dir=cache) as stage:
                return self._backup(root, vault, Path(stage))

    def _backup(self, root, vault, stage):
        archive_path = stage / "snapshot.zip"
        with archive_path.open("xb") as archive_file:
            output = _HashingOutput(archive_file)
            with ZipFile(output, "w") as archive:
                inventory = _scan_vault(vault.path, archive)
            digest = output.digest.hexdigest()
        snapshot = f"{secrets.token_hex(16)}-{digest}"
        remote_file = f"{root}/{snapshot}.zip"
        self._run("copyto", "--immutable", archive_path, remote_file,
                  message="Could not upload the encrypted backup. Check the connection, remote access and available space.")
        if self._download(remote_file) != digest:
            raise VaultError("The downloaded backup did not match the upload. Retry with a new backup.")
        if inventory != _scan_vault(vault.path):
            raise VaultError("The encrypted vault changed during backup. Close other writers and retry.")
        marker = stage / "verified"
        marker.touch()
        self._run("copyto", "--immutable", marker, f"{root}/{snapshot}.verified",
                  message="The backup was verified but could not be marked ready. Check remote access and retry.")
        return snapshot

    def restore(self, remote, snapshot, target):
        if not SNAPSHOT.fullmatch(snapshot) or snapshot not in dict(self.list_snapshots(remote)):
            raise VaultError("Choose a verified backup from this remote.")
        root = self._remote_path(remote)
        target = Path(os.path.abspath(target))
        target = target.parent.resolve(strict=True) / target.name
        if target.exists() or target.is_symlink():
            raise VaultError("Choose a new folder name for the restored vault.")
        remote_file = f"{root}/{snapshot}.zip"
        information = self._run("lsjson", "--stat", remote_file,
                                message="Could not read backup size. Check the connection and remote access.")
        try:
            size = json.loads(information)["Size"]
            if type(size) is not int or size <= 0:
                raise ValueError
        except (TypeError, ValueError, KeyError):
            raise VaultError("Could not determine the encrypted backup size.") from None
        _require_space(target.parent, size * 2)
        with TemporaryDirectory(prefix=".encrypter-restore-", dir=target.parent) as stage:
            archive = Path(stage) / "snapshot.zip"
            with archive.open("xb") as output:
                digest = self._download(remote_file, output)
            if digest != snapshot.rsplit("-", 1)[1]:
                raise VaultError("The downloaded backup failed verification. Select another backup.")
            restored = Path(stage) / "vault"
            restored.mkdir(mode=0o700)
            _extract(archive, restored)
            self.backend.open(restored)
            _publish(restored, target)
            _fsync_directory(target.parent)
        return self.backend.open(target)
