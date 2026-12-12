"""eclume's own name-constrained root (`eclume-server ca gerar`).

The key stays on the host so Caddy issues intermediates and leaves by itself; the critical name
constraint limits the damage of whoever steals it to impersonating the server itself
(`docs/standards/code/server-mcp-e-dispositivos.md` `§Fixação da CA`).
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

if TYPE_CHECKING:
    from pathlib import Path

ROOT_CERT = "raiz.crt"
ROOT_KEY = "raiz.key"
# The root without its IP constraint, for MCP clients that refuse an `iPAddress` name constraint
# (Claude Code's runtime answers UNSUPPORTED_CONSTRAINT_TYPE); `publish-ca` serves it as
# /downloads/eclume-root-mcp.crt.
TWIN_CERT = "mcp-twin.crt"
ROOT_LIFETIME = timedelta(days=3650)
# With no subtree of a type, names of that type are free (RFC 5280): DNS and e-mail always go in,
# with a reserved name that does not resolve when the installation uses none.
UNUSED_DOMAIN = "eclume.invalid"
# Disposable root for the proof in the clients: accepts the first address and refuses the second.
PROOF_INSIDE = "127.0.0.1"
PROOF_OUTSIDE = "127.0.0.2"
PROOF_LIFETIME = timedelta(days=30)
_BACKDATE = timedelta(minutes=5)


class CaError(Exception):
    """A generation failure, with a message for the operator."""


def _ip_network(value: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    return ipaddress.ip_network(address)  # /32 or /128


def permitted_names(host: str, names: list[str]) -> list[x509.GeneralName]:
    """Permitted subtrees: each exact IP and each DNS name of `host` and `names`, plus the useless e-mail."""
    ips: list[x509.GeneralName] = []
    dns: list[x509.GeneralName] = []
    for value in dict.fromkeys(v.strip().lower() for v in [host, *names] if v.strip()):
        network = _ip_network(value)
        if network is not None:
            ips.append(x509.IPAddress(network))
        else:
            dns.append(x509.DNSName(value))
    if not ips:
        raise CaError("a raiz precisa de um IP permitido (ECLUME_PUBLIC_HOST ou ECLUME_CA_NAMES)")
    return [*ips, *(dns or [x509.DNSName(UNUSED_DOMAIN)]), x509.RFC822Name(UNUSED_DOMAIN)]


def split_names(raw: str | None) -> list[str]:
    """`ECLUME_CA_NAMES`: names or IPs separated by comma or space."""
    return [n for n in re.split(r"[,\s]+", raw or "") if n]


def _root(key: ec.EllipticCurvePrivateKey, permitted: list[x509.GeneralName], now: datetime) -> x509.Certificate:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "eclume CA raiz")])
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _BACKDATE)
        .not_valid_after(now + ROOT_LIFETIME)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.NameConstraints(permitted_subtrees=permitted, excluded_subtrees=None), critical=True)
        # On the root, so Windows does not accept it for code signing or S/MIME.
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )


def _leaf(root: x509.Certificate, root_key: ec.EllipticCurvePrivateKey, ip: str, now: datetime) -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ip)]))
        .issuer_name(root.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _BACKDATE)
        .not_valid_after(now + PROOF_LIFETIME)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), critical=False)
        .sign(root_key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM), _key_pem(key)


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)


def sha256(cert: x509.Certificate) -> str:
    """Fingerprint in the descriptor format (`ca_sha256`)."""
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def generate(folder: Path, host: str, names: list[str], now: datetime | None = None) -> x509.Certificate:
    """Create `raiz.crt` and `raiz.key` in `folder`; refuse to overwrite a root that already exists."""
    cert_path, key_path = folder / ROOT_CERT, folder / ROOT_KEY
    existing = [p.name for p in (cert_path, key_path) if p.exists()]
    if existing:
        raise CaError(f"{folder} já tem {', '.join(existing)}; a raiz não é sobrescrita")
    permitted = permitted_names(host, names)
    folder.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    root = _root(key, permitted, now or datetime.now(UTC))
    _write_private(key_path, _key_pem(key))
    cert_path.write_bytes(root.public_bytes(serialization.Encoding.PEM))
    return root


def _der(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _twin_extensions(root: x509.Certificate) -> list[x509.Extension[x509.ExtensionType]]:
    """The root's extensions in order, its name constraint without the IP subtrees."""
    try:
        constraints = root.extensions.get_extension_for_class(x509.NameConstraints).value
    except x509.ExtensionNotFound:
        raise CaError("the root has no name constraint; its clients use it as it is") from None
    if any(isinstance(n, x509.IPAddress) for n in constraints.excluded_subtrees or []):
        raise CaError("the root excludes an IP; dropping it would widen the root, so no twin is derived")
    kept = [n for n in constraints.permitted_subtrees or [] if not isinstance(n, x509.IPAddress)]
    if not kept:
        raise CaError("without its IP subtrees the root would be unconstrained, so no twin is derived")
    twin_constraints = x509.NameConstraints(permitted_subtrees=kept, excluded_subtrees=constraints.excluded_subtrees)
    return [
        x509.Extension(
            ext.oid, ext.critical, twin_constraints if isinstance(ext.value, x509.NameConstraints) else ext.value
        )
        for ext in root.extensions
    ]


def derive_twin(root: x509.Certificate, key: ec.EllipticCurvePrivateKey) -> x509.Certificate:
    """The root without its IP name constraints, under a new serial.

    Same subject, key, validity and other extensions (so the same SKI, and Caddy's intermediate
    chains to it); DNS and e-mail stay constrained. Refuses to emit a root left with no constraint.
    """
    if _der(key.public_key()) != _der(root.public_key()):
        raise CaError("the key does not belong to the root")
    builder = (
        x509.CertificateBuilder()
        .subject_name(root.subject)
        .issuer_name(root.issuer)
        .public_key(root.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(root.not_valid_before_utc)
        .not_valid_after(root.not_valid_after_utc)
    )
    for ext in _twin_extensions(root):
        builder = builder.add_extension(ext.value, critical=ext.critical)
    return builder.sign(key, hashes.SHA256())


def _is_twin_of(candidate: x509.Certificate, root: x509.Certificate) -> bool:
    try:
        candidate.verify_directly_issued_by(root)
    except (ValueError, InvalidSignature):
        return False
    return (
        candidate.subject == root.subject
        and _der(candidate.public_key()) == _der(root.public_key())
        and candidate.not_valid_before_utc == root.not_valid_before_utc
        and candidate.not_valid_after_utc == root.not_valid_after_utc
        and list(candidate.extensions) == _twin_extensions(root)
    )


def write_twin(folder: Path) -> tuple[x509.Certificate, bool]:
    """Write `mcp-twin.crt` beside the root, keeping one already derived from it; True when written.

    The twin is public: the never-overwrite rule guards the root's key, not this file.
    """
    cert_path, key_path = folder / ROOT_CERT, folder / ROOT_KEY
    missing = [p.name for p in (cert_path, key_path) if not p.exists()]
    if missing:
        raise CaError(f"{folder} has no {', '.join(missing)}; generate the root first (ca gerar)")
    root = x509.load_pem_x509_certificate(cert_path.read_bytes())
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise CaError(f"{key_path.name} is not an EC key")
    twin_path = folder / TWIN_CERT
    if twin_path.exists():
        try:
            current = x509.load_pem_x509_certificate(twin_path.read_bytes())
        except ValueError:
            current = None
        if current is not None and _is_twin_of(current, root):
            return current, False
    twin = derive_twin(root, key)
    partial = folder / f"{TWIN_CERT}.partial"
    partial.write_bytes(twin.public_bytes(serialization.Encoding.PEM))
    partial.chmod(0o644)
    partial.replace(twin_path)
    return twin, True


def generate_proof(folder: Path, now: datetime | None = None) -> x509.Certificate:
    """Disposable `127.0.0.1` root and the leaves `dentro` (127.0.0.1) and `fora` (127.0.0.2).

    The root key is not written: the proof only serves for the clients to accept one and refuse the other.
    """
    now = now or datetime.now(UTC)
    folder.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    root = _root(key, permitted_names(PROOF_INSIDE, []), now)
    (folder / ROOT_CERT).write_bytes(root.public_bytes(serialization.Encoding.PEM))
    for stem, ip in (("dentro", PROOF_INSIDE), ("fora", PROOF_OUTSIDE)):
        cert_pem, key_pem = _leaf(root, key, ip, now)
        (folder / f"{stem}.crt").write_bytes(cert_pem)
        (folder / f"{stem}.key").unlink(missing_ok=True)
        _write_private(folder / f"{stem}.key", key_pem)
    return root
