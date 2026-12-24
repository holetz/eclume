//! A Chromium extension package (CRX3) signed on this computer: a header with the public key and an
//! ECDSA P-256 signature in front of the zip, which goes in byte for byte. The id of the extension is
//! the hash of the public key, so the same key gives the same extension at each update. Layout:
//! `components/crx_file/crx3.proto` in Chromium.

use anyhow::{anyhow, Result};
use ring::digest::{digest, SHA256};
use ring::rand::SystemRandom;
use ring::signature::{
    EcdsaKeyPair, KeyPair, UnparsedPublicKey, ECDSA_P256_SHA256_ASN1,
    ECDSA_P256_SHA256_ASN1_SIGNING,
};

/// "Cr24" and the version 3, little-endian.
const MAGIC: &[u8] = b"Cr24\x03\0\0\0";
/// What comes before the 65 bytes of a P-256 point in its DER `SubjectPublicKeyInfo`.
const P256_SPKI: &[u8] = &[
    0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01, 0x06, 0x08, 0x2a,
    0x86, 0x48, 0xce, 0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00,
];
/// Field numbers of `CrxFileHeader`: the ECDSA proof and the signed data.
const ECDSA_PROOF: u32 = 3;
const SIGNED_DATA: u32 = 10_000;

/// The key that signs the packages of this computer.
pub struct Key(EcdsaKeyPair);

impl Key {
    /// A new key, as the PKCS#8 bytes to keep.
    pub fn generate() -> Result<Vec<u8>> {
        EcdsaKeyPair::generate_pkcs8(&ECDSA_P256_SHA256_ASN1_SIGNING, &SystemRandom::new())
            .map(|document| document.as_ref().to_vec())
            .map_err(|err| anyhow!("could not generate a signing key: {err}"))
    }

    pub fn read(pkcs8: &[u8]) -> Result<Self> {
        EcdsaKeyPair::from_pkcs8(&ECDSA_P256_SHA256_ASN1_SIGNING, pkcs8, &SystemRandom::new())
            .map(Self)
            .map_err(|err| anyhow!("not a signing key: {err}"))
    }

    fn spki(&self) -> Vec<u8> {
        [P256_SPKI, self.0.public_key().as_ref()].concat()
    }

    /// The id the browser gives to what this key signs.
    pub fn extension_id(&self) -> String {
        extension_id(&self.spki())
    }

    /// The zip as a package signed by this key.
    pub fn sign(&self, archive: &[u8]) -> Result<Vec<u8>> {
        let public_key = self.spki();
        let signature = self
            .0
            .sign(&SystemRandom::new(), &signed_message(&public_key, archive))
            .map_err(|err| anyhow!("could not sign the extension: {err}"))?;
        Ok(assemble(&public_key, signature.as_ref(), archive))
    }

    /// Whether `file` is already this zip, whole and signed by this key. Two signatures of the same
    /// content differ, so the bytes of two packages say nothing.
    pub fn signed(&self, file: &[u8], archive: &[u8]) -> bool {
        read(file)
            .is_some_and(|package| package.public_key == self.spki() && package.archive == archive)
    }
}

/// A package whose layout and signature were checked.
struct Package<'a> {
    public_key: &'a [u8],
    archive: &'a [u8],
}

/// Reads a package with the one layout [`assemble`] writes; `None` for any other or a bad signature.
fn read(file: &[u8]) -> Option<Package<'_>> {
    let (length, rest) = file.strip_prefix(MAGIC)?.split_first_chunk::<4>()?;
    let length = usize::try_from(u32::from_le_bytes(*length)).ok()?;
    let (header, archive) = rest.split_at_checked(length)?;
    let (proof, _) = take_field(header, ECDSA_PROOF)?;
    let (public_key, proof) = take_field(proof, 1)?;
    let (signature, _) = take_field(proof, 2)?;
    if assemble(public_key, signature, archive) != file {
        return None;
    }
    let point = public_key.strip_prefix(P256_SPKI)?;
    UnparsedPublicKey::new(&ECDSA_P256_SHA256_ASN1, point)
        .verify(&signed_message(public_key, archive), signature)
        .ok()?;
    Some(Package {
        public_key,
        archive,
    })
}

fn assemble(public_key: &[u8], signature: &[u8], archive: &[u8]) -> Vec<u8> {
    let proof = [field(1, public_key), field(2, signature)].concat();
    let header = [
        field(ECDSA_PROOF, &proof),
        field(SIGNED_DATA, &signed_data(public_key)),
    ]
    .concat();
    [MAGIC, &length(&header), &header, archive].concat()
}

/// The bytes the signature covers.
fn signed_message(public_key: &[u8], archive: &[u8]) -> Vec<u8> {
    let signed = signed_data(public_key);
    [
        b"CRX3 SignedData\0".as_slice(),
        &length(&signed),
        &signed,
        archive,
    ]
    .concat()
}

fn signed_data(public_key: &[u8]) -> Vec<u8> {
    field(1, &id_bytes(public_key))
}

fn id_bytes(public_key: &[u8]) -> Vec<u8> {
    digest(&SHA256, public_key).as_ref()[..16].to_vec()
}

/// The first 16 bytes of the hash, each half byte as a letter from `a` to `p`.
pub fn extension_id(public_key: &[u8]) -> String {
    id_bytes(public_key)
        .iter()
        .flat_map(|byte| [byte >> 4, byte & 15])
        .map(|half| char::from(b'a' + half))
        .collect()
}

fn length(bytes: &[u8]) -> [u8; 4] {
    u32::try_from(bytes.len())
        .expect("a header of a few hundred bytes")
        .to_le_bytes()
}

/// A length-delimited protobuf field.
fn field(number: u32, value: &[u8]) -> Vec<u8> {
    let size = u32::from_le_bytes(length(value));
    [varint((number << 3) | 2), varint(size), value.to_vec()].concat()
}

/// The value of the field that `bytes` starts with, and what follows it.
fn take_field(bytes: &[u8], number: u32) -> Option<(&[u8], &[u8])> {
    let rest = bytes.strip_prefix(varint((number << 3) | 2).as_slice())?;
    let end = rest.iter().position(|byte| byte & 0x80 == 0)?;
    let (size, rest) = rest.split_at_checked(end + 1)?;
    let size = size.iter().rev().try_fold(0usize, |total, byte| {
        total.checked_mul(128)?.checked_add(usize::from(byte & 127))
    })?;
    rest.split_at_checked(size)
}

fn varint(mut value: u32) -> Vec<u8> {
    let mut bytes = Vec::new();
    while value >= 128 {
        bytes.push(((value & 127) | 128) as u8);
        value >>= 7;
    }
    bytes.push(value as u8);
    bytes
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Made by another program and installed by Edge 159 and Chromium 153 from `External Extensions`.
    const INSTALLED: &[u8] = include_bytes!("../tests/fixtures/installed.crx");

    #[test]
    fn a_package_the_browsers_installed_is_read_and_built_the_same() {
        let package = read(INSTALLED).expect("the layout and the signature of the fixture");
        assert_eq!(
            extension_id(package.public_key),
            "fjloddakdlmmplkecleaggdbciknghjp"
        );
        assert_eq!(package.archive.len(), 179);
        assert!(package.archive.starts_with(b"PK"));
    }

    #[test]
    fn what_a_key_signs_is_read_back_as_its_own() {
        let kept = Key::generate().unwrap();
        let key = Key::read(&kept).unwrap();
        let archive = read(INSTALLED).unwrap().archive;
        let file = key.sign(archive).unwrap();
        assert!(key.signed(&file, archive));
        assert_eq!(
            extension_id(read(&file).unwrap().public_key),
            key.extension_id()
        );
        assert_eq!(
            Key::read(&kept).unwrap().extension_id(),
            key.extension_id(),
            "the kept key gives the same extension"
        );

        assert!(!key.signed(&file, b"another content"));
        assert!(!key.signed(INSTALLED, archive), "signed by another key");
    }

    #[test]
    fn a_damaged_package_is_refused() {
        for at in 0..INSTALLED.len() {
            let mut damaged = INSTALLED.to_vec();
            damaged[at] ^= 1;
            assert!(read(&damaged).is_none(), "byte {at}");
            assert!(read(&INSTALLED[..at]).is_none(), "cut at {at}");
        }
        assert!(Key::read(b"not a key").is_err());
    }
}
