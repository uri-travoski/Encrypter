use crate::{
    crypto::{self, Id, Key, Unlock},
    failure, Result,
};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, BTreeSet},
    fmt::Write as _,
    fs::{self, DirBuilder, File, FileTimes, Metadata, OpenOptions},
    io::{self, Read, Write},
    path::{Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tempfile::NamedTempFile;

const HEADER: [&str; 2] = ["header.0", "header.1"];
const INVENTORY: [&str; 2] = ["inventory.0", "inventory.1"];
const MAX_ITEMS: usize = 100_000;
const MAX_PATH: usize = 4096;
const MAX_METADATA: usize = 32 * 1024;
const MAX_INVENTORY: usize = MAX_ITEMS * 16 + 12 + crypto::TAG;

#[derive(Serialize, Deserialize, PartialEq, Eq)]
enum Kind {
    File,
    Directory,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Record {
    path: String,
    kind: Kind,
    len: u64,
    modified: (bool, u64, u32),
}

impl Record {
    fn mtime(&self) -> Result<SystemTime> {
        let (before_epoch, seconds, nanos) = self.modified;
        if nanos >= 1_000_000_000 {
            return Err(failure("invalid modification time"));
        }
        let duration = Duration::new(seconds, nanos);
        if before_epoch {
            UNIX_EPOCH.checked_sub(duration)
        } else {
            UNIX_EPOCH.checked_add(duration)
        }
        .ok_or_else(|| failure("unsupported modification time"))
    }
}

fn private_directory(path: &Path) -> Result<()> {
    #[cfg(unix)]
    let mut builder = DirBuilder::new();
    #[cfg(not(unix))]
    let builder = DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(path)?;
    Ok(())
}

fn sync_directory(path: &Path) -> Result<()> {
    #[cfg(unix)]
    File::open(path)?.sync_all()?;
    #[cfg(not(unix))]
    let _ = path;
    Ok(())
}

fn checked_metadata(path: &Path, directory: bool) -> Result<Metadata> {
    let metadata = fs::symlink_metadata(path)?;
    if (directory && metadata.is_dir()) || (!directory && metadata.is_file()) {
        Ok(metadata)
    } else {
        Err(failure("unexpected file type"))
    }
}

fn existing_directory(path: &Path) -> Result<PathBuf> {
    checked_metadata(path, true)?;
    Ok(path.canonicalize()?)
}

pub fn existing_file(path: &Path) -> Result<PathBuf> {
    checked_metadata(path, false)?;
    Ok(path.canonicalize()?)
}

fn new_path(path: &Path) -> Result<PathBuf> {
    let name = path
        .file_name()
        .ok_or_else(|| failure("destination requires a new name"))?;
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    let target = existing_directory(parent)?.join(name);
    match fs::symlink_metadata(&target) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(target),
        Err(error) => Err(error.into()),
        Ok(_) => Err(failure("destination already exists")),
    }
}

fn require_disjoint(paths: &[&Path]) -> Result<()> {
    for (index, a) in paths.iter().enumerate() {
        for b in &paths[index + 1..] {
            if a.starts_with(b) || b.starts_with(a) {
                return Err(failure(
                    "source, vault, output and kit paths must be disjoint",
                ));
            }
        }
    }
    Ok(())
}

pub fn read_bounded(path: &Path, maximum: usize) -> Result<Vec<u8>> {
    let metadata = checked_metadata(path, false)?;
    if metadata.len() > maximum as u64 {
        return Err(failure("record exceeds size limit"));
    }
    let mut buffer = Vec::with_capacity(metadata.len() as usize);
    File::open(path)?
        .take(maximum as u64 + 1)
        .read_to_end(&mut buffer)?;
    if buffer.len() > maximum {
        return Err(failure("record exceeds size limit"));
    }
    Ok(buffer)
}

fn save_new(path: &Path, bytes: &[u8]) -> Result<()> {
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(path)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    Ok(())
}

fn valid_component(name: &str) -> bool {
    if name.is_empty()
        || name.len() > 255
        || name.ends_with(['.', ' '])
        || name
            .chars()
            .any(|c| c.is_ascii_control() || "<>:\"/\\|?*".contains(c))
    {
        return false;
    }
    let stem = name
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end_matches(' ')
        .to_ascii_uppercase();
    if matches!(
        stem.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) {
        return false;
    }
    !["COM", "LPT"].iter().any(|prefix| {
        stem.strip_prefix(prefix).is_some_and(|digit| {
            matches!(
                digit,
                "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³"
            )
        })
    })
}

fn valid_path(path: &str) -> bool {
    !path.is_empty() && path.len() <= MAX_PATH && path.split('/').all(valid_component)
}

fn object_name(id: &Id) -> String {
    let mut name = String::with_capacity(32);
    for byte in id {
        write!(&mut name, "{byte:02x}").expect("writing to a string cannot fail");
    }
    name
}

fn parse_id(text: &str) -> Option<Id> {
    if text.len() != 32
        || !text
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    {
        return None;
    }
    let mut id = [0; 16];
    for (index, byte) in id.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&text[index * 2..index * 2 + 2], 16).ok()?;
    }
    Some(id)
}

fn object_path(objects: &Path, id: &Id, suffix: &str) -> PathBuf {
    objects.join(format!("{}.{suffix}", object_name(id)))
}

fn time_record(timestamp: SystemTime) -> (bool, u64, u32) {
    let (before, distance) = match timestamp.duration_since(UNIX_EPOCH) {
        Ok(distance) => (false, distance),
        Err(error) => (true, error.duration()),
    };
    (before, distance.as_secs(), distance.subsec_nanos())
}

fn capture(source: &Path, objects: &Path, vault: &Id, root: &Key) -> Result<BTreeSet<Id>> {
    let mut dirs = vec![(source.to_owned(), String::new())];
    let mut ids = BTreeSet::new();
    let mut paths = BTreeSet::new();
    while let Some((directory, relative)) = dirs.pop() {
        for entry in fs::read_dir(directory)? {
            let entry = entry?;
            let name = entry.file_name();
            let name = name
                .to_str()
                .ok_or_else(|| failure("capture requires UTF-8 paths"))?;
            let path = if relative.is_empty() {
                name.to_owned()
            } else {
                format!("{relative}/{name}")
            };
            if !valid_path(&path) || !paths.insert(path.to_lowercase()) {
                return Err(failure("invalid or colliding portable path"));
            }
            if ids.len() == MAX_ITEMS {
                return Err(failure("snapshot exceeds object limit"));
            }
            let os_path = entry.path();
            let source = fs::symlink_metadata(&os_path)?;
            let kind = if source.is_dir() {
                dirs.push((os_path.clone(), path.clone()));
                Kind::Directory
            } else if source.is_file() {
                Kind::File
            } else {
                return Err(failure("source contains unsupported file types"));
            };
            let id: Id = crypto::random()?;
            if !ids.insert(id) {
                return Err(failure("object identifier collision"));
            }
            let mtime = source.modified()?;
            let len = if kind == Kind::File { source.len() } else { 0 };
            if kind == Kind::File {
                let mut input = File::open(&os_path)?;
                let mut output = OpenOptions::new()
                    .write(true)
                    .create_new(true)
                    .open(object_path(objects, &id, "data"))?;
                crypto::transfer_file(&mut input, &mut output, len, root, vault, &id, true)?;
                output.sync_all()?;
                let current = input.metadata()?;
                if current.len() != len || current.modified()? != mtime {
                    return Err(failure("source file changed during capture"));
                }
            }
            let record = Record {
                path,
                kind,
                len,
                modified: time_record(mtime),
            };
            let plaintext = zeroize::Zeroizing::new(serde_json::to_vec(&record)?);
            if plaintext.len() + 12 + crypto::TAG > MAX_METADATA {
                return Err(failure("metadata exceeds size limit"));
            }
            let sealed = crypto::seal_record(root, vault, b"metadata", Some(&id), &plaintext)?;
            save_new(&object_path(objects, &id, "m0"), &sealed)?;
            save_new(&object_path(objects, &id, "m1"), &sealed)?;
        }
    }
    Ok(ids)
}

pub fn create(source: &Path, vault_path: &Path, kit_path: &Path, password: &[u8]) -> Result<()> {
    let source = existing_directory(source)?;
    let vault_path = new_path(vault_path)?;
    let kit_path = new_path(kit_path)?;
    require_disjoint(&[&source, &vault_path, &kit_path])?;
    let vault_parent = vault_path
        .parent()
        .ok_or_else(|| failure("missing vault parent"))?;
    let kit_parent = kit_path
        .parent()
        .ok_or_else(|| failure("missing kit parent"))?;
    let staging = tempfile::tempdir_in(vault_parent)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(staging.path(), fs::Permissions::from_mode(0o700))?;
    }
    let objects = staging.path().join("objects");
    private_directory(&objects)?;

    let root_key = crypto::random_key()?;
    let kit_secret = crypto::random_key()?;
    let vault: Id = crypto::random()?;
    let ids = capture(&source, &objects, &vault, &root_key)?;
    sync_directory(&objects)?;

    let inventory: Vec<u8> = ids.into_iter().flatten().collect();
    let inventory = crypto::seal_record(&root_key, &vault, b"inventory", None, &inventory)?;
    for name in INVENTORY {
        save_new(&staging.path().join(name), &inventory)?;
    }
    let header = crypto::header(&vault, &root_key, password, &kit_secret)?;
    for name in HEADER {
        save_new(&staging.path().join(name), &header)?;
    }
    sync_directory(staging.path())?;
    let kit_bytes = crypto::kit_bytes(&vault, &kit_secret);
    verify_snapshot(staging.path(), password, Some(&kit_bytes))?;

    let mut kit = NamedTempFile::new_in(kit_parent)?;
    kit.write_all(&kit_bytes)?;
    kit.as_file().sync_all()?;
    kit.persist_noclobber(&kit_path)?;
    sync_directory(kit_parent)?;

    // Publish the checked tree in a single move. Do not replace a racing destination.
    #[cfg(any(target_os = "linux", target_os = "android"))]
    rustix::fs::renameat_with(
        rustix::fs::CWD,
        staging.path(),
        rustix::fs::CWD,
        &vault_path,
        rustix::fs::RenameFlags::NOREPLACE,
    )?;
    #[cfg(not(any(target_os = "linux", target_os = "android")))]
    fs::rename(staging.path(), &vault_path)?;
    let _ = staging.keep();
    sync_directory(vault_parent)?;
    Ok(())
}

fn load_header(path: &Path, secret: &Unlock<'_>) -> Result<(Id, Key)> {
    let mut previous = None;
    let mut fallback = None;
    for name in HEADER {
        if let Ok(bytes) = read_bounded(&path.join(name), crypto::HEADER_BYTES) {
            if previous.as_ref() == Some(&bytes) {
                continue;
            }
            if let Ok(opened) = crypto::unlock(&bytes, secret) {
                // A valid header from a different snapshot may use the same password.
                if load_inventory(path, &opened.0, &opened.1).is_ok() {
                    return Ok(opened);
                }
                fallback = Some(opened);
            }
            previous = Some(bytes);
        }
    }
    fallback.ok_or_else(|| failure("vault unlock failed"))
}

fn load_inventory(path: &Path, vault: &Id, root: &Key) -> Result<BTreeSet<Id>> {
    for name in INVENTORY {
        let opened = read_bounded(&path.join(name), MAX_INVENTORY)
            .and_then(|sealed| crypto::open_record(root, vault, b"inventory", None, &sealed));
        if let Ok(inventory) = opened.and_then(|bytes| decode_inventory(&bytes)) {
            return Ok(inventory);
        }
    }
    Err(failure("inventory unavailable"))
}

fn decode_inventory(bytes: &[u8]) -> Result<BTreeSet<Id>> {
    let (entries, trailing) = bytes.as_chunks::<16>();
    let ids: BTreeSet<_> = entries.iter().copied().collect();
    if !trailing.is_empty() || ids.len() != entries.len() {
        return Err(failure("invalid inventory"));
    }
    Ok(ids)
}

fn scan_objects(objects: &Path) -> Result<BTreeSet<Id>> {
    let mut ids = BTreeSet::new();
    for entry in fs::read_dir(objects)? {
        let name = entry?.file_name();
        let parsed = name.to_str().and_then(|name| {
            let (text, suffix) = name.split_once('.')?;
            if !matches!(suffix, "m0" | "m1" | "data") {
                return None;
            }
            parse_id(text)
        });
        if let Some(id) = parsed {
            ids.insert(id);
            if ids.len() > MAX_ITEMS {
                return Err(failure("snapshot exceeds object limit"));
            }
        }
    }
    Ok(ids)
}

fn load_record(objects: &Path, id: &Id, vault: &Id, root: &Key) -> Result<Record> {
    for suffix in ["m0", "m1"] {
        let opened = read_bounded(&object_path(objects, id, suffix), MAX_METADATA)
            .and_then(|sealed| crypto::open_record(root, vault, b"metadata", Some(id), &sealed));
        if let Ok(plain) = opened {
            if let Ok(record) = serde_json::from_slice::<Record>(&plain) {
                if valid_path(&record.path)
                    && (record.kind == Kind::File || record.len == 0)
                    && record.mtime().is_ok()
                {
                    return Ok(record);
                }
            }
        }
    }
    Err(failure("record unavailable or invalid"))
}

pub fn verify(path: &Path, password: &[u8]) -> Result<()> {
    verify_snapshot(&existing_directory(path)?, password, None)
}

fn read_matching(first: &Path, second: &Path, maximum: usize) -> Result<Vec<u8>> {
    let bytes = read_bounded(first, maximum)?;
    if bytes != read_bounded(second, maximum)? {
        return Err(failure("redundant copies differ"));
    }
    Ok(bytes)
}

fn verify_snapshot(path: &Path, password: &[u8], creation_kit: Option<&[u8]>) -> Result<()> {
    let header = read_matching(
        &path.join(HEADER[0]),
        &path.join(HEADER[1]),
        crypto::HEADER_BYTES,
    )
    .map_err(|error| format!("header verification failed: {error}"))?;
    // Exact copies authenticate together without repeating Argon2.
    let (vault, root) = crypto::unlock(&header, &Unlock::Password(password))?;
    if let Some(kit) = creation_kit {
        let (kit_vault, kit_root) = crypto::unlock(&header, &Unlock::Kit(kit))?;
        if kit_vault != vault || *kit_root != *root {
            return Err(failure(
                "recovery kit and password unlock different vault keys",
            ));
        }
    }

    let inventory = read_matching(
        &path.join(INVENTORY[0]),
        &path.join(INVENTORY[1]),
        MAX_INVENTORY,
    )
    .map_err(|error| format!("inventory verification failed: {error}"))?;
    let inventory = crypto::open_record(&root, &vault, b"inventory", None, &inventory)
        .map_err(|error| format!("inventory verification failed: {error}"))?;
    let ids = decode_inventory(&inventory)?;
    let objects = existing_directory(&path.join("objects"))?;
    if ids != scan_objects(&objects)? {
        return Err(failure("inventory does not match objects on disk"));
    }

    let mut paths = BTreeSet::new();
    for id in &ids {
        verify_object(&objects, id, &vault, &root, &mut paths)
            .map_err(|error| format!("object {} verification failed: {error}", object_name(id)))?;
    }
    Ok(())
}

fn verify_object(
    objects: &Path,
    id: &Id,
    vault: &Id,
    root: &Key,
    paths: &mut BTreeSet<String>,
) -> Result<()> {
    let encrypted_metadata = read_matching(
        &object_path(objects, id, "m0"),
        &object_path(objects, id, "m1"),
        MAX_METADATA,
    )?;
    let plain = crypto::open_record(root, vault, b"metadata", Some(id), &encrypted_metadata)?;
    let record: Record = serde_json::from_slice(&plain)?;
    if !valid_path(&record.path) || !paths.insert(record.path.to_lowercase()) {
        return Err(failure("invalid or colliding portable path"));
    }
    record.mtime()?;

    let data = object_path(objects, id, "data");
    if record.kind == Kind::File {
        checked_metadata(&data, false)?;
        crypto::transfer_file(
            &mut File::open(data)?,
            &mut io::sink(),
            record.len,
            root,
            vault,
            id,
            false,
        )
    } else {
        match fs::symlink_metadata(data) {
            Err(error) if error.kind() == io::ErrorKind::NotFound && record.len == 0 => Ok(()),
            _ => Err(failure("unexpected data for a directory")),
        }
    }
}

fn ensure_directory(output: &Path, relative: &Path) -> Result<()> {
    let mut current = output.to_path_buf();
    for part in relative {
        current.push(part);
        match fs::symlink_metadata(&current) {
            Ok(metadata) if metadata.is_dir() => {}
            Ok(_) => return Err(failure("restore directory collision")),
            Err(error) if error.kind() == io::ErrorKind::NotFound => private_directory(&current)?,
            Err(error) => return Err(error.into()),
        }
    }
    Ok(())
}

fn restore_file(
    objects: &Path,
    out: &Path,
    id: &Id,
    record: &Record,
    vault: &Id,
    root: &Key,
) -> Result<()> {
    let relative = Path::new(&record.path);
    let target = out.join(relative);
    let source = object_path(objects, id, "data");
    let chunks = record.len.div_ceil(crypto::CHUNK as u64);
    let expected = chunks
        .checked_mul(crypto::TAG as u64)
        .and_then(|tags| tags.checked_add(record.len))
        .ok_or_else(|| failure("invalid encrypted file length"))?;
    if checked_metadata(&source, false)?.len() != expected {
        return Err(failure("encrypted file length mismatch"));
    }
    let relative_parent = relative
        .parent()
        .ok_or_else(|| failure("invalid restore file parent"))?;
    ensure_directory(out, relative_parent)?;
    let mut input = File::open(source)?;
    let mut temp = NamedTempFile::new_in(out.join(relative_parent))?;
    crypto::transfer_file(
        &mut input,
        temp.as_file_mut(),
        record.len,
        root,
        vault,
        id,
        false,
    )?;
    temp.as_file()
        .set_times(FileTimes::new().set_modified(record.mtime()?))?;
    temp.as_file().sync_all()?;
    temp.persist_noclobber(&target)?;
    Ok(())
}

pub fn restore(
    vault_path: &Path,
    output: &Path,
    secret: Unlock<'_>,
    kit: Option<&Path>,
) -> Result<()> {
    let vault_path = existing_directory(vault_path)?;
    let output = new_path(output)?;
    require_disjoint(&[&vault_path, &output])?;
    if let Some(kit) = kit {
        require_disjoint(&[&vault_path, &output, kit])?;
    }
    let (vault, root) = load_header(&vault_path, &secret)?;
    let objects = existing_directory(&vault_path.join("objects"))?;
    let observed = scan_objects(&objects)?;
    let (ids, mut damaged) = match load_inventory(&vault_path, &vault, &root) {
        Ok(inventory) => {
            let damaged = inventory != observed;
            (inventory, damaged)
        }
        Err(_) => {
            eprintln!("vault: inventory unavailable, scanning authenticated records");
            (observed, true)
        }
    };

    let mut records = Vec::new();
    let mut counts = BTreeMap::new();
    for id in ids {
        match load_record(&objects, &id, &vault, &root) {
            Ok(record) => {
                *counts.entry(record.path.to_lowercase()).or_insert(0_u32) += 1;
                records.push((id, record));
            }
            Err(_) => {
                damaged = true;
                eprintln!(
                    "vault: metadata unavailable for object {}",
                    object_name(&id)
                );
            }
        }
    }
    records.sort_unstable_by(|a, b| a.1.path.cmp(&b.1.path));
    private_directory(&output)?;
    let mut directories = Vec::new();
    for (id, record) in &records {
        let result = if counts[&record.path.to_lowercase()] != 1 {
            Err(failure("conflicting restore paths"))
        } else if record.kind == Kind::Directory {
            ensure_directory(&output, Path::new(&record.path)).map(|()| directories.push(record))
        } else {
            restore_file(&objects, &output, id, record, &vault, &root)
        };
        if result.is_err() {
            damaged = true;
            eprintln!("vault: unable to restore object {}", object_name(id));
        }
    }
    for record in directories.into_iter().rev() {
        let result = (|| -> Result<()> {
            let directory = output.join(&record.path);
            #[cfg(unix)]
            File::open(&directory)?.set_times(FileTimes::new().set_modified(record.mtime()?))?;
            sync_directory(&directory)
        })();
        damaged |= result.is_err();
    }
    sync_directory(&output)?;
    sync_directory(
        output
            .parent()
            .ok_or_else(|| failure("missing output parent"))?,
    )?;
    if damaged {
        Err(failure("snapshot is incomplete or damaged"))
    } else {
        Ok(())
    }
}
