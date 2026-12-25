//! In-memory authenticator pairing for the local managed recovery prototype.

use crate::{
    durable::{RecoveryStore, Rejected, VaultId},
    RecoveryId,
};
use base32::{encode, Alphabet};
use qrcodegen::{QrCode, QrCodeEcc};
use std::fmt::Write;
use zeroize::Zeroizing;

const LABEL_PREFIX: &str = "Vault";
const BASE32: Alphabet = Alphabet::Rfc4648 { padding: false };

/// A draft for a single vault and enrollment generation. The seed, provisioning
/// URI, and rendered QR code are secret. Keep them out of files and logs.
pub struct Pairing {
    vault: VaultId,
    generation: u64,
    id: RecoveryId,
    label: String,
    seed: Option<Zeroizing<[u8; 20]>>,
}

impl Pairing {
    pub fn new(vault: VaultId, generation: u64, id: RecoveryId) -> Result<Self, Rejected> {
        if generation == 0 || i64::try_from(generation).is_err() {
            return Err(Rejected);
        }
        let mut seed = Zeroizing::new([0; 20]);
        let mut account = [0; 10];
        getrandom::fill(&mut *seed).map_err(|_| Rejected)?;
        getrandom::fill(&mut account).map_err(|_| Rejected)?;
        Ok(Self {
            vault,
            generation,
            id,
            label: encode(BASE32, &account),
            seed: Some(seed),
        })
    }

    /// Authenticator provisioning text with a random account label. Display
    /// only to the user completing enrollment, then drop it.
    pub fn otpauth_uri(&self) -> Result<Zeroizing<String>, Rejected> {
        let seed = self.seed.as_ref().ok_or(Rejected)?;
        let encoded = Zeroizing::new(encode(BASE32, &seed[..]));
        let mut uri = Zeroizing::new(String::with_capacity(128));
        write!(
            &mut *uri,
            "otpauth://totp/{LABEL_PREFIX}:{}?secret={}&issuer={LABEL_PREFIX}&algorithm=SHA1&digits=6&period=30",
            self.label, *encoded
        )
        .map_err(|_| Rejected)?;
        Ok(uri)
    }

    /// An SVG with a four-module quiet zone. Treat it as a credential.
    pub fn qr_svg(&self) -> Result<Zeroizing<String>, Rejected> {
        let uri = self.otpauth_uri()?;
        let qr = QrCode::encode_text(&uri, QrCodeEcc::Medium).map_err(|_| Rejected)?;
        let size = qr.size();
        let canvas = size + 8;
        let mut svg = Zeroizing::new(String::with_capacity((size * size * 16) as usize));
        write!(
            &mut *svg,
            r#"<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {canvas} {canvas}" shape-rendering="crispEdges"><rect width="{canvas}" height="{canvas}" fill="white"/><path fill="black" d=""#
        )
        .map_err(|_| Rejected)?;
        for y in 0..size {
            for x in 0..size {
                if qr.get_module(x, y) {
                    write!(&mut *svg, "M{} {}h1v1h-1z", x + 4, y + 4).map_err(|_| Rejected)?;
                }
            }
        }
        svg.push_str("\"/></svg>");
        Ok(svg)
    }

    /// Confirm a live code and activate the generation. A rejected confirmation
    /// leaves the draft available for retry or cancellation.
    pub fn confirm(
        &mut self,
        store: &mut RecoveryStore<'_>,
        credential: &[u8],
        code: &str,
    ) -> Result<(), Rejected> {
        let seed = self.seed.as_ref().ok_or(Rejected)?;
        store.install_pairing(
            self.vault,
            self.generation,
            credential,
            code,
            &self.id,
            &seed[..],
        )?;
        self.seed.take();
        Ok(())
    }

    /// Discard a draft. Any staging from an ambiguous install requires the
    /// external checkpoint and enrollment stores to be reconciled.
    pub fn cancel(self) {}
}
