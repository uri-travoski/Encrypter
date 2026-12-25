"""Linux encrypted-folder backend. Device recovery trusts the local user session."""
import base64
from contextlib import closing, contextmanager, suppress
import ctypes
import errno
from dataclasses import dataclass, field
import fcntl
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


class VaultError(Exception):
    pass


class BusyVault(VaultError):
    pass


class ImportCancelled(VaultError):
    pass


@dataclass(frozen=True)
class Vault:
    path: Path
    id: str
    device_recovery: bool


@dataclass
class Pairing:
    id: str = field(repr=False)
    _seed: bytes = field(repr=False)
    _label: str = field(repr=False)

    @property
    def setup_key(self):
        if not self._seed:
            raise VaultError("Start a new authenticator setup.")
        return base64.b32encode(self._seed).decode("ascii")

    @property
    def uri(self):
        return f"otpauth://totp/Encrypter:{self._label}?" + urlencode(
            dict(secret=self.setup_key, issuer="Encrypter", algorithm="SHA1", digits=6, period=30)
        )

    def check_code(self, code):
        return bool(self._seed) and _time_step(self._seed, code, int(time.time())) is not None

    def cancel(self):
        self._seed = b""


def begin_enrollment(recovery_id):
    if "@" not in recovery_id:
        raise VaultError("The recovery ID must contain @.")
    return Pairing(recovery_id, secrets.token_bytes(20), secrets.token_hex(8))


def _time_step(seed, code, now):
    if not re.fullmatch(r"[0-9]{6}", code):
        return None
    step = now // 30
    match = None
    for candidate in range(max(0, step - 1), step + 2):
        mac = hmac.digest(seed, candidate.to_bytes(8, "big"), "sha1")
        offset = mac[-1] & 15
        number = (int.from_bytes(mac[offset:offset + 4], "big") & 0x7fffffff) % 1000000
        if hmac.compare_digest(f"{number:06d}", code):
            match = candidate
    return match


def _encode(data):
    return base64.b64encode(data).decode("ascii")


def _decode(text, length):
    data = base64.b64decode(text, validate=True)
    if len(data) != length:
        raise VaultError("Invalid vault record.")
    return data


def _read(path, maximum=16384):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > maximum:
            raise VaultError("Invalid vault file.")
        data = source.read(maximum + 1)
        if len(data) > maximum:
            raise VaultError("Invalid vault file.")
        return data


def _fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
            os.replace(temporary, path)
            _fsync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def _private_directory(path, create=False):
    if create:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise VaultError("The app needs a private local directory owned by this account.")
    return path


def _config_bytes(cipher):
    if not stat.S_ISDIR(cipher.lstat().st_mode):
        raise VaultError("The encrypted folder is invalid.")
    try:
        root_iv = _read(cipher / "gocryptfs.diriv", maximum=16)
    except FileNotFoundError:
        raise VaultError("The encrypted root is incomplete. Wait for sync to finish.") from None
    if len(root_iv) != 16:
        raise VaultError("The encrypted root directory record is invalid.")
    data = _read(cipher / "gocryptfs.conf")
    try:
        config = json.loads(data)
        if not {"GCMIV128", "HKDF", "DirIV", "EMENames"}.issubset(config["FeatureFlags"]):
            raise ValueError
        if "PlaintextNames" in config["FeatureFlags"]:
            raise ValueError
        scrypt = config["ScryptObject"]
        if scrypt["N"] != 65536 or scrypt["R"] != 8 or scrypt["P"] != 1 or scrypt["KeyLen"] != 32:
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise VaultError("Unsupported encrypted filesystem settings.") from None
    return data


def _password_key(password, salt):
    value = password.encode("utf-8")
    if not value or len(value) > 4096:
        raise VaultError("Enter a password of up to 4,096 UTF-8 bytes.")
    return Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(value)


def _aad(header, role):
    return b"encrypter-folder-v1\0" + role + b"\0" + bytes.fromhex(header["id"]) + bytes.fromhex(header["config"])


def _seal(header, role, key, plaintext):
    nonce = secrets.token_bytes(12)
    return _encode(nonce + AESGCM(key).encrypt(nonce, plaintext, _aad(header, role)))


def _unseal(header, role, key, encoded):
    value = _decode(encoded, 60)
    return AESGCM(key).decrypt(value[:12], value[12:], _aad(header, role))


def _set_password(header, password, mount_key):
    salt = secrets.token_bytes(16)
    header["salt"] = _encode(salt)
    header["password"] = _seal(header, b"password", _password_key(password, salt), mount_key)


def _password_unlock(header, password):
    try:
        key = _password_key(password, _decode(header["salt"], 16))
        return _unseal(header, b"password", key, header["password"])
    except InvalidTag:
        raise VaultError("The password is incorrect or the vault record is damaged.") from None


def _metadata(path):
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise VaultError("Select the encrypted vault folder.")
    try:
        header = json.loads(_read(path / "vault.json"))
        if type(header["version"]) is not int or header["version"] != 1:
            raise ValueError
        if not re.fullmatch(r"[0-9a-f]{32}", header["id"]) or not re.fullmatch(r"[0-9a-f]{64}", header["config"]):
            raise ValueError
        _decode(header["salt"], 16)
        _decode(header["password"], 60)
        if "recovery" in header:
            _decode(header["recovery"], 60)
    except (TypeError, ValueError, KeyError):
        raise VaultError("Invalid vault record.") from None
    config = _config_bytes(path / "ciphertext")
    if hashlib.sha256(config).hexdigest() != header["config"]:
        raise VaultError("The encrypted filesystem configuration changed.")
    return header, config


class SecretStore:
    """Store recovery material under an opaque ID in the desktop keyring."""
    @staticmethod
    def _schema():
        import gi
        gi.require_version("Secret", "1")
        from gi.repository import Secret
        schema = Secret.Schema.new("local.Encrypter.Recovery", Secret.SchemaFlags.NONE,
                                   {"vault": Secret.SchemaAttributeType.STRING})
        return Secret, schema

    def put(self, vault, value):
        Secret, schema = self._schema()
        if not Secret.password_store_sync(schema, {"vault": vault}, Secret.COLLECTION_DEFAULT,
                                          "Encrypter device recovery", json.dumps(value), None):
            raise VaultError("The desktop keyring could not save device recovery.")

    def get(self, vault):
        Secret, schema = self._schema()
        result = Secret.password_lookup_sync(schema, {"vault": vault}, None)
        if result is None:
            raise VaultError("Device recovery is unavailable.")
        return json.loads(result)

    def remove(self, vault):
        Secret, schema = self._schema()
        Secret.password_clear_sync(schema, {"vault": vault}, None)


def _mount_entry(path):
    for line in Path("/proc/self/mountinfo").read_bytes().splitlines():
        key, _, suffix = line.partition(b" - ")
        fields = key.split()
        if len(fields) < 5:
            continue
        mount_path = re.sub(rb"\\([0-7]{3})", lambda match: bytes([int(match[1], 8)]), fields[4])
        if mount_path == os.fsencode(path):
            return suffix.split()[:2]
    return None


class Mount:
    def __init__(self, path, process, helper, lease, fsname, vault_path):
        self.path = path
        self._process = process
        self._helper = helper
        self._lease = lease
        self._fsname = fsname
        self._vault_path = vault_path
        self._operation = threading.Lock()

    @contextmanager
    def _exclusive_operation(self):
        if not self._operation.acquire(blocking=False):
            raise BusyVault("Wait for the current vault operation to finish.")
        try:
            yield
        finally:
            self._operation.release()

    @contextmanager
    def _data_access(self):
        with self._exclusive_operation():
            if not self.active:
                raise VaultError("Unlock the vault before importing or verifying files.")
            fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                if not self.active:
                    raise VaultError("The unlocked vault is no longer available.")
                yield fd
            finally:
                os.close(fd)

    def import_file(self, source, *, progress=None, cancelled=None):
        """Copy a regular file into the unlocked root and return its verified path."""
        with self._data_access() as root:
            return _import_file(self, root, Path(source), progress, cancelled)

    def verify_imported(self, *, progress=None, cancelled=None):
        """Read and verify tracked files, returning their count on success."""
        with self._data_access() as root:
            return _verify_imported(root, progress, cancelled)

    def inspect_import_cleanup(self):
        """Return a snapshot of cleanup candidates for explicit user review."""
        with self._data_access() as root:
            return tuple(_cleanup_candidates(root))

    def cleanup_imports(self, candidates):
        """Remove only the reviewed artifacts that still match the preview."""
        with self._data_access() as root:
            accepted = set(candidates)
            current = set(_cleanup_candidates(root))
            if not accepted <= current:
                raise VaultError("Import cleanup changed. Review it again before removing anything.")
            with _receipts(root) as receipts:
                for item in accepted:
                    if item.kind == "copy":
                        os.unlink(item.filename, dir_fd=root)
                    else:
                        os.unlink(item.filename, dir_fd=receipts)
                if receipts is not None:
                    os.fsync(receipts)
                os.fsync(root)
            return len(accepted)

    @property
    def active(self):
        return _mount_entry(self.path) == [b"fuse.gocryptfs", self._fsname.encode("ascii")]

    def lock(self):
        with self._exclusive_operation():
            self._lock()

    def _lock(self):
        entry = _mount_entry(self.path)
        if entry is not None:
            if not self.active:
                raise VaultError("The mount location changed unexpectedly.")
            try:
                subprocess.run([self._helper, "-u", str(self.path)], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            except (subprocess.SubprocessError, OSError):
                if _mount_entry(self.path) is not None:
                    raise BusyVault("Close files and windows using this vault, then try locking again.") from None
        if _mount_entry(self.path) is not None:
            raise BusyVault("The vault is still mounted.")
        _stop_process(self._process)
        with suppress(FileNotFoundError):
            self.path.rmdir()
        self._lease.close()



_IMPORT_INDEX = ".encrypter-imports"
_IMPORT_PREFIX = ".encrypter-copy-"
_RECEIPT_PREFIX = ".encrypter-receipt-"
_IMPORT_MARKER = "user.encrypter.import"
_COPY_CHUNK = 4 * 1024 * 1024


@dataclass(frozen=True)
class ImportCleanup:
    kind: str
    filename: str
    name: str
    identity: tuple


def _check_cancelled(cancelled):
    if cancelled is not None and cancelled.is_set():
        raise ImportCancelled("Operation canceled.")


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _open_regular(path, directory=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    stream = os.fdopen(fd, "rb")
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise VaultError("Choose a regular file.")
    return stream


def _transfer(stream, size, phase, progress, cancelled, destination=None):
    digest = hashlib.sha256()
    completed = 0
    if progress is not None:
        progress(phase, completed, size)
    while completed < size:
        _check_cancelled(cancelled)
        block = stream.read(min(_COPY_CHUNK, size - completed))
        if not block:
            raise VaultError("The file is shorter than expected.")
        digest.update(block)
        if destination is not None:
            destination.write(block)
        completed += len(block)
        if progress is not None:
            progress(phase, completed, size)
    if stream.read(1):
        raise VaultError("The file is larger than expected.")
    _check_cancelled(cancelled)
    return digest.hexdigest()


def _receipt_name(name):
    return hashlib.sha256(os.fsencode(name)).hexdigest() + ".json"


def _valid_import_name(name):
    return bool(name and name not in (".", "..") and "/" not in name and "\0" not in name
                and not name.startswith(".encrypter-"))


@contextmanager
def _receipts(root, create=False):
    if create:
        try:
            os.mkdir(_IMPORT_INDEX, mode=0o700, dir_fd=root)
        except FileExistsError:
            pass
        else:
            os.fsync(root)
    try:
        directory = os.open(_IMPORT_INDEX, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
    except FileNotFoundError:
        if create:
            raise
        yield None
    else:
        try:
            yield directory
        finally:
            os.close(directory)


def _exists_at(directory, name):
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _publish_file(root, temporary, name):
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.renameat2(root, os.fsencode(temporary), root, os.fsencode(name), 1)
    if result == 0:
        return
    error = ctypes.get_errno()
    if error in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
        os.link(temporary, name, src_dir_fd=root, dst_dir_fd=root, follow_symlinks=False)
        return
    raise OSError(error, os.strerror(error), name)


def _mark_temporary(stream, name):
    try:
        os.setxattr(stream.fileno(), _IMPORT_MARKER, os.fsencode(name), os.XATTR_CREATE)
    except OSError as error:
        if error.errno not in (errno.ENOSYS, errno.EOPNOTSUPP):
            raise


def _prepare_receipt(receipts, receipt, information):
    temporary = _RECEIPT_PREFIX + secrets.token_hex(16)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temporary, flags, 0o600, dir_fd=receipts)
    try:
        with os.fdopen(fd, "wb") as record:
            _mark_temporary(record, temporary)
            record.write(json.dumps(information).encode())
            record.flush()
            os.fsync(record.fileno())
        _publish_file(receipts, temporary, receipt)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=receipts)


def _import_file(mount, root, source, progress, cancelled):
    _check_cancelled(cancelled)
    name = source.name
    if not _valid_import_name(name):
        raise VaultError("This file name is reserved in the vault.")
    real_source = source.resolve(strict=True)
    if real_source.is_relative_to(mount.path) or real_source.is_relative_to(mount._vault_path):
        raise VaultError("Choose a source file outside this vault.")
    temporary = _IMPORT_PREFIX + secrets.token_hex(16)
    receipt = _receipt_name(name)
    with _open_regular(source) as original:
        before = os.fstat(original.fileno())
        if before.st_dev == os.fstat(root).st_dev:
            raise VaultError("Choose a source file outside this vault.")
        # gocryptfs stores an IV and authentication tag per 4 KiB block.
        required = before.st_size + ((before.st_size + 4095) // 4096) * 32 + 2 * 1024 * 1024
        space = os.fstatvfs(root)
        if required > space.f_bavail * space.f_frsize:
            raise VaultError("There is not enough free space for the encrypted copy.")
        if _exists_at(root, name):
            raise VaultError("A file with this name already exists in the vault.")
        with _receipts(root, create=True) as receipts:
            if _exists_at(receipts, receipt):
                raise VaultError("This file name already has an import record. Verify imported files first.")
            temp_created = receipt_created = published = False
            try:
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                fd = os.open(temporary, flags, 0o600, dir_fd=root)
                temp_created = True
                with os.fdopen(fd, "wb") as output:
                    _mark_temporary(output, temporary)
                    checksum = _transfer(original, before.st_size, "copy", progress, cancelled, output)
                    output.flush()
                    os.fsync(output.fileno())
                with _open_regular(temporary, root) as readback:
                    actual = _transfer(readback, before.st_size, "readback", progress, cancelled)
                if not hmac.compare_digest(checksum, actual):
                    raise VaultError("The copied file failed readback verification.")
                if (_identity(os.fstat(original.fileno())) != _identity(before)
                        or _identity(source.stat(follow_symlinks=False)) != _identity(before)):
                    raise VaultError("The source changed during the import.")
                if not mount.active:
                    raise VaultError("The unlocked vault is no longer available.")
                _check_cancelled(cancelled)
                _prepare_receipt(receipts, receipt, {"name": name, "size": before.st_size, "sha256": checksum})
                receipt_created = True
                # Publish the receipt first so a crash can be detected as missing data.
                os.fsync(receipts)
                _check_cancelled(cancelled)
                try:
                    _publish_file(root, temporary, name)
                except FileExistsError:
                    raise VaultError("A file with this name already exists in the vault.") from None
                published = True
                with suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=root)
                temp_created = False
                os.fsync(root)
            finally:
                if temp_created:
                    with suppress(FileNotFoundError):
                        os.unlink(temporary, dir_fd=root)
                if receipt_created and not published:
                    os.unlink(receipt, dir_fd=receipts)
                    os.fsync(receipts)
    return mount.path / name


def _load_receipt(directory, filename):
    try:
        if not re.fullmatch(r"[0-9a-f]{64}\.json", filename):
            raise ValueError
        with _open_regular(filename, directory) as stream:
            data = stream.read(8193)
        if len(data) > 8192:
            raise ValueError
        record = json.loads(data)
        name, size, checksum = record["name"], record["size"], record["sha256"]
        if (not _valid_import_name(name) or _receipt_name(name) != filename or type(size) is not int
                or size < 0 or not re.fullmatch(r"[0-9a-f]{64}", checksum)):
            raise ValueError
        return name, size, checksum
    except (OSError, VaultError, ValueError, TypeError, KeyError):
        raise VaultError("An import verification record is damaged.") from None


def _marked_artifacts(directory, prefix, kind):
    for filename in os.listdir(directory):
        if not filename.startswith(prefix) or not re.fullmatch(r"[0-9a-f]{32}", filename[len(prefix):]):
            continue
        try:
            with _open_regular(filename, directory) as stream:
                marker = os.getxattr(stream.fileno(), _IMPORT_MARKER)
                identity = _identity(os.fstat(stream.fileno()))
                if marker == os.fsencode(filename):
                    yield ImportCleanup(kind, filename, "", identity)
        except (VaultError, OSError):
            continue


def _cleanup_candidates(root):
    yield from _marked_artifacts(root, _IMPORT_PREFIX, "copy")
    with _receipts(root) as receipts:
        if receipts is None:
            return
        yield from _marked_artifacts(receipts, _RECEIPT_PREFIX, "record")
        for filename in os.listdir(receipts):
            if not re.fullmatch(r"[0-9a-f]{64}\.json", filename):
                continue
            try:
                identity = _identity(os.stat(filename, dir_fd=receipts, follow_symlinks=False))
                name, _, _ = _load_receipt(receipts, filename)
                if not _exists_at(root, name):
                    yield ImportCleanup("missing", filename, name, identity)
            except (VaultError, OSError):
                continue


def _verify_imported(root, progress, cancelled):
    _check_cancelled(cancelled)
    if any(name.startswith(_IMPORT_PREFIX) for name in os.listdir(root)):
        raise VaultError("An interrupted import left a temporary copy in the vault.")
    count = 0
    with _receipts(root) as receipts:
        if receipts is None:
            return count
        for filename in os.listdir(receipts):
            _check_cancelled(cancelled)
            name, size, expected = _load_receipt(receipts, filename)
            try:
                with _open_regular(name, root) as stream:
                    before = os.fstat(stream.fileno())
                    if before.st_size != size:
                        raise VaultError("The file size changed.")
                    actual = _transfer(stream, size, "verify", progress, cancelled)
                    if (_identity(os.fstat(stream.fileno())) != _identity(before)
                            or _identity(os.stat(name, dir_fd=root, follow_symlinks=False)) != _identity(before)
                            or not hmac.compare_digest(actual, expected)):
                        raise VaultError("The file changed.")
            except ImportCancelled:
                raise
            except (OSError, VaultError):
                raise VaultError(f"Verification failed for {name}. It is missing, changed, or unreadable.") from None
            count += 1
    return count

def _stop_process(process):
    if process.poll() is None:
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=1)
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


class VaultBackend:
    def __init__(self, gocryptfs=None, state_dir=None, runtime_dir=None, secret_store=None):
        self._engine = gocryptfs
        self._state = Path(state_dir or Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "encrypter")
        self._runtime = Path(runtime_dir or os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
        self._secrets = secret_store if secret_store is not None else SecretStore()

    def _find_engine(self):
        candidates = [self._engine] if self._engine is not None else [
            Path.home() / ".local/lib/encrypter/gocryptfs",
            Path("/run/host/home") / getpass.getuser() / ".local/lib/encrypter/gocryptfs",
            "gocryptfs",
        ]
        for candidate in candidates:
            found = shutil.which(candidate)
            if found:
                return str(Path(found).resolve())
        raise VaultError("The gocryptfs executable is unavailable.")

    @staticmethod
    def _engine_args(engine, action, *paths):
        return [engine, *action, "-nosyslog", "-q", "-passfile", "/dev/stdin", "--", *map(str, paths)]

    @staticmethod
    def _secret_line(key):
        return base64.urlsafe_b64encode(key) + b"\n"

    @staticmethod
    def _vault(path, header):
        return Vault(path, header["id"], "recovery" in header)

    def open(self, path):
        path = Path(os.path.abspath(path))
        header, _ = _metadata(path)
        return self._vault(path.resolve(), header)

    def _state_directory(self):
        return _private_directory(self._state, create=True)

    def _recovery_db(self):
        db_path = self._state_directory() / "recovery.sqlite"
        fd = os.open(db_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise VaultError("Device recovery is unavailable.")
        finally:
            os.close(fd)
        db = sqlite3.connect(db_path, timeout=5, isolation_level=None)
        try:
            db.execute("PRAGMA synchronous = FULL")
            db.execute("""CREATE TABLE IF NOT EXISTS recovery (
                vault TEXT PRIMARY KEY, step INTEGER NOT NULL, failures INTEGER NOT NULL,
                cooldown INTEGER NOT NULL, observed INTEGER NOT NULL)""")
        except BaseException:
            db.close()
            raise
        return db

    def create(self, path, password, pairing, code, enable_device_recovery=True):
        now = int(time.time())
        step = _time_step(pairing._seed, code, now) if pairing._seed else None
        if step is None:
            raise VaultError("Enter a current six-digit authenticator code.")
        engine = self._find_engine()
        path = Path(os.path.abspath(path))
        parent = path.parent.resolve(strict=True)
        path = parent / path.name
        if path.exists() or path.is_symlink():
            raise VaultError("Choose a new folder name for the vault.")
        vault_id = secrets.token_hex(16)
        mount_key = secrets.token_bytes(32)
        staged_recovery = False
        published = False
        try:
            with tempfile.TemporaryDirectory(prefix=".encrypter-", dir=parent) as stage:
                root = Path(stage) / "vault"
                root.mkdir(mode=0o700)
                cipher = root / "ciphertext"
                cipher.mkdir(mode=0o700)
                try:
                    subprocess.run(self._engine_args(engine, ["-init"], cipher), check=True,
                                   input=self._secret_line(mount_key), stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=30)
                except (subprocess.SubprocessError, OSError):
                    raise VaultError("Could not initialize the encrypted folder.") from None
                config = _config_bytes(cipher)
                header = {"version": 1, "id": vault_id, "config": hashlib.sha256(config).hexdigest()}
                _set_password(header, password, mount_key)
                if enable_device_recovery:
                    recovery_key = secrets.token_bytes(32)
                    header["recovery"] = _seal(header, b"recovery", recovery_key, mount_key)
                    staged_recovery = True
                    try:
                        self._secrets.put(vault_id, {"id": pairing.id, "seed": _encode(pairing._seed),
                                                     "key": _encode(recovery_key)})
                        with closing(self._recovery_db()) as db:
                            db.execute("INSERT INTO recovery VALUES (?, ?, 0, 0, ?)", (vault_id, step, now))
                    except Exception:
                        raise VaultError("Device recovery could not be saved in this desktop session.") from None
                _atomic_write(root / "vault.json", json.dumps(header).encode())
                _fsync_directory(cipher)
                _publish(root, path)
                published = True
                _fsync_directory(parent)
        finally:
            if staged_recovery and not published:
                with suppress(Exception):
                    self._secrets.remove(vault_id)
                with suppress(Exception), closing(self._recovery_db()) as db:
                    db.execute("DELETE FROM recovery WHERE vault = ?", (vault_id,))
            if published:
                pairing.cancel()
        return self._vault(path, header)

    def _read_vault(self, vault):
        header, config = _metadata(vault.path)
        if header["id"] != vault.id:
            raise VaultError("The vault at this location has changed.")
        return header, config

    @contextmanager
    def _update_lock(self, vault):
        with self._lease(self._state_directory() / f"{vault.id}.update") as lease:
            yield lease

    @staticmethod
    def _lease(path):
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        lease = os.fdopen(fd, "rb+")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lease.close()
            raise BusyVault("This vault is already in use by Encrypter.") from None
        return lease

    def change_password(self, vault, current, new):
        with self._update_lock(vault):
            header, _ = self._read_vault(vault)
            mount_key = _password_unlock(header, current)
            _set_password(header, new, mount_key)
            _atomic_write(vault.path / "vault.json", json.dumps(header).encode())

    def _recovery_unlock(self, vault, header, recovery_id, code):
        with closing(self._recovery_db()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT step, failures, cooldown, observed FROM recovery WHERE vault = ?",
                             (vault.id,)).fetchone()
            now = int(time.time())
            if row is None or now < row[2] or now < row[3]:
                raise VaultError("Device recovery was rejected. Try again later.")
            previous, failures, _, _ = row
            try:
                secret = self._secrets.get(vault.id)
                step = _time_step(_decode(secret["seed"], 20), code, now)
                valid = step is not None and step > previous and hmac.compare_digest(
                    secret["id"].encode(), recovery_id.encode())
                key = _unseal(header, b"recovery", _decode(secret["key"], 32), header["recovery"]) if valid else None
            except Exception:
                key = None
            if key is None:
                failures += 1
                cooldown = now + 300 if failures >= 5 else 0
                db.execute("UPDATE recovery SET failures = ?, cooldown = ?, observed = ? WHERE vault = ?",
                           (0 if cooldown else failures, cooldown, now, vault.id))
            else:
                db.execute("UPDATE recovery SET step = ?, failures = 0, cooldown = 0, observed = ? WHERE vault = ?",
                           (step, now, vault.id))
            db.execute("COMMIT")
            if key is None:
                raise VaultError("Device recovery was rejected. Try again later.")
            return key

    def reset_password(self, vault, recovery_id, code, new):
        with self._update_lock(vault):
            header, _ = self._read_vault(vault)
            if "recovery" not in header:
                raise VaultError("Device recovery is unavailable.")
            mount_key = self._recovery_unlock(vault, header, recovery_id, code)
            _set_password(header, new, mount_key)
            _atomic_write(vault.path / "vault.json", json.dumps(header).encode())

    def _mount_directory(self):
        return _private_directory(_private_directory(self._runtime) / "encrypter", create=True)

    @contextmanager
    def locked_for_backup(self, vault):
        with self._update_lock(vault):
            try:
                lease = self._lease(self._mount_directory() / f"{vault.id}.mount")
            except BusyVault:
                raise BusyVault("Lock this vault in Encrypter before backing it up.") from None
            with lease:
                self._read_vault(vault)
                yield

    def unlock(self, vault, password):
        engine = self._find_engine()
        helper = shutil.which("fusermount3") or shutil.which("fusermount")
        if helper is None or not Path("/dev/fuse").exists():
            raise VaultError("FUSE mounting is unavailable in this session.")
        header, config = self._read_vault(vault)
        mount_key = _password_unlock(header, password)
        root = self._mount_directory()
        lease = self._lease(root / f"{vault.id}.mount")
        path = None
        process = None
        fsname = f"encrypter-{vault.id}"
        try:
            path = Path(tempfile.mkdtemp(prefix="mount-", dir=root))
            config_fd = os.memfd_create("encrypter-config", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
            try:
                with os.fdopen(os.dup(config_fd), "wb") as config_file:
                    config_file.write(config)
                fcntl.fcntl(config_fd, fcntl.F_ADD_SEALS,
                            fcntl.F_SEAL_SEAL | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE)
                os.lseek(config_fd, 0, os.SEEK_SET)
                args = self._engine_args(engine, ["-fg", "-noexec", "-fsname", fsname,
                                                 "-config", f"/proc/self/fd/{config_fd}"],
                                         vault.path / "ciphertext", path)
                process = subprocess.Popen([sys.executable, __file__, "--mount-helper", str(os.getpid()), *args],
                                           pass_fds=(config_fd, lease.fileno()), stdin=subprocess.PIPE,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with process.stdin:
                    process.stdin.write(self._secret_line(mount_key))
            finally:
                os.close(config_fd)
            mount = Mount(path, process, helper, lease, fsname, vault.path)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if mount.active:
                    return mount
                if process.poll() is not None:
                    break
                time.sleep(0.05)
            raise VaultError("Could not mount the vault. Check FUSE and the encrypted folder.")
        except BaseException:
            try:
                if process is not None:
                    _stop_process(process)
                if path is not None:
                    if _mount_entry(path) == [b"fuse.gocryptfs", fsname.encode()]:
                        with suppress(OSError, subprocess.SubprocessError):
                            subprocess.run([helper, "-u", str(path)], stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, timeout=5)
                    with suppress(OSError):
                        path.rmdir()
            finally:
                lease.close()
            raise


def _publish(source, target):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:
        raise OSError(ctypes.get_errno(), "Could not publish the new vault folder.")


def _mount_helper(parent, args):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != parent:
        sys.exit(1)
    os.execv(args[0], args)


if __name__ == "__main__" and len(sys.argv) >= 5 and sys.argv[1] == "--mount-helper":
    _mount_helper(int(sys.argv[2]), sys.argv[3:])
