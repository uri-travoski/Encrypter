use aes_gcm::{
    aead::{Aead, AeadInPlace, KeyInit, Payload},
    Aes256Gcm, Nonce, Tag,
};
use argon2::{Algorithm, Argon2, Params, Version};
use hkdf::Hkdf;
use sha2::Sha384;
use std::{
    fs::File,
    io::{Read, Write},
};
use zeroize::Zeroizing;

use crate::{failure, Result};

pub const CHUNK: usize = 4 * 1024 * 1024;
pub const TAG: usize = 16;
pub const HEADER_BYTES: usize = 156;
pub const KIT_BYTES: usize = 52;
pub type Id = [u8; 16];
pub type Key = Zeroizing<[u8; 32]>;

pub fn random<const N: usize>() -> Result<[u8; N]> {
    let mut value = [0; N];
    getrandom::fill(&mut value).map_err(|_| failure("system randomness unavailable"))?;
    Ok(value)
}

pub fn random_key() -> Result<Key> {
    let mut value = Zeroizing::new([0; 32]);
    getrandom::fill(&mut *value).map_err(|_| failure("system randomness unavailable"))?;
    Ok(value)
}

fn key_from_password(password: &[u8], salt: &[u8]) -> Result<Key> {
    let mut key = Zeroizing::new([0; 32]);
    let params =
        Params::new(64 * 1024, 3, 4, Some(32)).map_err(|_| failure("invalid KDF parameters"))?;
    Argon2::new(Algorithm::Argon2id, Version::V0x13, params)
        .hash_password_into(password, salt, &mut *key)
        .map_err(|_| failure("password key derivation failed"))?;
    Ok(key)
}

fn context(vault: &Id, role: &[u8], object: Option<&Id>) -> Vec<u8> {
    let mut value = b"local-vault-v1\0".to_vec();
    value.extend_from_slice(role);
    value.push(0);
    value.extend_from_slice(vault);
    if let Some(object) = object {
        value.extend_from_slice(object);
    }
    value
}

fn derive(key: &Key, vault: &Id, role: &[u8], object: Option<&Id>) -> Result<Key> {
    let mut out = Zeroizing::new([0; 32]);
    Hkdf::<Sha384>::new(None, &**key)
        .expand(&context(vault, role, object), &mut *out)
        .map_err(|_| failure("subkey derivation failed"))?;
    Ok(out)
}

fn seal(key: &Key, aad: &[u8], plaintext: &[u8]) -> Result<Vec<u8>> {
    let nonce: [u8; 12] = random()?;
    let mut out = nonce.to_vec();
    let cipher =
        Aes256Gcm::new_from_slice(&**key).map_err(|_| failure("invalid encryption key"))?;
    out.extend(
        cipher
            .encrypt(
                Nonce::from_slice(&nonce),
                Payload {
                    msg: plaintext,
                    aad,
                },
            )
            .map_err(|_| failure("encryption failed"))?,
    );
    Ok(out)
}

fn open(key: &Key, aad: &[u8], sealed: &[u8]) -> Result<Zeroizing<Vec<u8>>> {
    if sealed.len() < 12 + TAG {
        return Err(failure("invalid encrypted record"));
    }
    let cipher =
        Aes256Gcm::new_from_slice(&**key).map_err(|_| failure("invalid encryption key"))?;
    let plaintext = cipher
        .decrypt(
            Nonce::from_slice(&sealed[..12]),
            Payload {
                msg: &sealed[12..],
                aad,
            },
        )
        .map_err(|_| failure("record authentication failed"))?;
    Ok(Zeroizing::new(plaintext))
}

pub fn header(vault: &Id, root: &Key, password: &[u8], kit: &Key) -> Result<Vec<u8>> {
    let salt: [u8; 16] = random()?;
    let pass_role = b"password-envelope";
    let kit_role = b"kit-envelope";
    let password_key = key_from_password(password, &salt)?;
    let kit_key = derive(kit, vault, kit_role, None)?;
    let mut out = Vec::with_capacity(HEADER_BYTES);
    out.extend_from_slice(b"VLT\x01");
    out.extend_from_slice(vault);
    out.extend_from_slice(&salt);
    out.extend(seal(
        &password_key,
        &context(vault, pass_role, None),
        &**root,
    )?);
    out.extend(seal(&kit_key, &context(vault, kit_role, None), &**root)?);
    Ok(out)
}

pub fn kit_bytes(vault: &Id, kit: &Key) -> Zeroizing<Vec<u8>> {
    let mut out = Zeroizing::new(Vec::with_capacity(KIT_BYTES));
    out.extend_from_slice(b"KIT\x01");
    out.extend_from_slice(vault);
    out.extend_from_slice(&**kit);
    out
}

pub enum Unlock<'a> {
    Password(&'a [u8]),
    Kit(&'a [u8]),
}

pub fn unlock(header: &[u8], secret: &Unlock<'_>) -> Result<(Id, Key)> {
    if header.len() != HEADER_BYTES || &header[..4] != b"VLT\x01" {
        return Err(failure("invalid vault header version or size"));
    }
    let vault: Id = header[4..20].try_into()?;
    let root = match secret {
        Unlock::Password(password) => {
            let key = key_from_password(password, &header[20..36])?;
            open(
                &key,
                &context(&vault, b"password-envelope", None),
                &header[36..96],
            )?
        }
        Unlock::Kit(kit) => {
            if kit.len() != KIT_BYTES || &kit[..4] != b"KIT\x01" || kit[4..20] != vault {
                return Err(failure("invalid recovery kit"));
            }
            let mut raw = Zeroizing::new([0; 32]);
            raw.copy_from_slice(&kit[20..]);
            let key = derive(&raw, &vault, b"kit-envelope", None)?;
            open(&key, &context(&vault, b"kit-envelope", None), &header[96..])?
        }
    };
    if root.len() != 32 {
        return Err(failure("invalid root key"));
    }
    let mut key = Zeroizing::new([0; 32]);
    key.copy_from_slice(&root);
    Ok((vault, key))
}

pub fn seal_record(
    key: &Key,
    vault: &Id,
    role: &[u8],
    object: Option<&Id>,
    plaintext: &[u8],
) -> Result<Vec<u8>> {
    let subkey = derive(key, vault, role, object)?;
    seal(&subkey, &context(vault, role, object), plaintext)
}

pub fn open_record(
    key: &Key,
    vault: &Id,
    role: &[u8],
    object: Option<&Id>,
    sealed: &[u8],
) -> Result<Zeroizing<Vec<u8>>> {
    let subkey = derive(key, vault, role, object)?;
    open(&subkey, &context(vault, role, object), sealed)
}

pub fn transfer_file(
    input: &mut File,
    output: &mut impl Write,
    size: u64,
    root: &Key,
    vault: &Id,
    object: &Id,
    encrypt: bool,
) -> Result<()> {
    let key = derive(root, vault, b"file-chunk", Some(object))?;
    let cipher = Aes256Gcm::new_from_slice(&*key).map_err(|_| failure("invalid file key"))?;
    let mut buffer = Zeroizing::new(vec![0; size.min(CHUNK as u64) as usize]);
    let mut remaining = size;
    let mut aad = context(vault, b"file-chunk", Some(object));
    aad.extend_from_slice(&size.to_be_bytes());
    let chunk_context_end = aad.len();
    for index in 0_u64.. {
        if remaining == 0 {
            break;
        }
        let length = remaining.min(CHUNK as u64) as usize;
        let bytes = &mut buffer[..length];
        input.read_exact(bytes)?;
        aad.truncate(chunk_context_end);
        aad.extend_from_slice(&index.to_be_bytes());
        aad.extend_from_slice(&(length as u64).to_be_bytes());
        let mut nonce = [0; 12];
        nonce[4..].copy_from_slice(&index.to_be_bytes());
        if encrypt {
            let tag = cipher
                .encrypt_in_place_detached(Nonce::from_slice(&nonce), &aad, bytes)
                .map_err(|_| failure("chunk encryption failed"))?;
            output.write_all(bytes)?;
            output.write_all(&tag)?;
        } else {
            let mut tag = [0; TAG];
            input.read_exact(&mut tag)?;
            cipher
                .decrypt_in_place_detached(
                    Nonce::from_slice(&nonce),
                    &aad,
                    bytes,
                    Tag::from_slice(&tag),
                )
                .map_err(|_| failure("chunk authentication failed"))?;
            output.write_all(bytes)?;
        }
        remaining -= length as u64;
    }
    if input.read(&mut [0])? != 0 {
        return Err(failure("unexpected trailing data"));
    }
    Ok(())
}
