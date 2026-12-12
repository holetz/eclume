"""Own root with name constraints: profile, refusal to overwrite, the inside/outside proof and the MCP twin."""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from cryptography.x509.verification import PolicyBuilder, Store, VerificationError

from eclume_server import cli
from eclume_server.ca import CaError, derive_twin, generate, permitted_names, sha256, split_names, write_twin

if TYPE_CHECKING:
    from pathlib import Path


def _verify(root: x509.Certificate, leaf: x509.Certificate, ip: str) -> None:
    subject = x509.IPAddress(ipaddress.ip_address(ip))
    PolicyBuilder().store(Store([root])).build_server_verifier(subject).verify(leaf, [])


def _load(path: Path) -> x509.Certificate:
    return x509.load_pem_x509_certificate(path.read_bytes())


def test_root_profile(tmp_path: Path):
    root = generate(tmp_path, "192.0.2.10", ["workstation.local"])

    assert isinstance(root.public_key(), ec.EllipticCurvePublicKey)
    assert root.public_key().curve.name == "secp256r1"
    assert (root.not_valid_after_utc - root.not_valid_before_utc).days >= 3650
    constraints = root.extensions.get_extension_for_class(x509.NameConstraints)
    assert constraints.critical
    assert constraints.value.permitted_subtrees == [
        x509.IPAddress(ipaddress.ip_network("192.0.2.10/32")),
        x509.DNSName("workstation.local"),
        x509.RFC822Name("eclume.invalid"),
    ]
    assert constraints.value.excluded_subtrees is None
    eku = root.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert list(eku) == [ExtendedKeyUsageOID.SERVER_AUTH]
    assert root.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    key = (tmp_path / "raiz.key").read_bytes()
    assert b"PRIVATE KEY" in key
    assert _load(tmp_path / "raiz.crt") == root


def test_without_dns_name_restricts_dns_to_the_unusable_domain():
    assert permitted_names("10.0.0.5", []) == [
        x509.IPAddress(ipaddress.ip_network("10.0.0.5/32")),
        x509.DNSName("eclume.invalid"),
        x509.RFC822Name("eclume.invalid"),
    ]


def test_without_ip_refuses():
    with pytest.raises(CaError, match="IP permitido"):
        permitted_names("workstation.local", [])


def test_names_by_comma_or_space():
    assert split_names(" workstation.local, 10.0.0.6  eclume.lan ") == ["workstation.local", "10.0.0.6", "eclume.lan"]
    assert split_names(None) == []


def test_refuses_to_overwrite(tmp_path: Path):
    generate(tmp_path, "192.0.2.10", [])
    before = (tmp_path / "raiz.crt").read_bytes()
    with pytest.raises(CaError, match="não é sobrescrita"):
        generate(tmp_path, "192.0.2.10", [])
    assert (tmp_path / "raiz.crt").read_bytes() == before


def test_proof_accepts_inside_and_rejects_outside(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert cli.main(["ca", "gerar", "--prova", str(tmp_path)]) == 0
    assert "sha256 " in capsys.readouterr().out

    root = _load(tmp_path / "raiz.crt")
    assert not (tmp_path / "raiz.key").exists()
    _verify(root, _load(tmp_path / "dentro.crt"), "127.0.0.1")
    with pytest.raises(VerificationError, match="name constraint"):
        _verify(root, _load(tmp_path / "fora.crt"), "127.0.0.2")
    for stem in ("dentro", "fora"):
        assert b"PRIVATE KEY" in (tmp_path / f"{stem}.key").read_bytes()


def test_proof_can_be_redone(tmp_path: Path):
    assert cli.main(["ca", "gerar", "--prova", str(tmp_path)]) == 0
    assert cli.main(["ca", "gerar", "--prova", str(tmp_path)]) == 0


def test_cli_generate_and_refuse(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    folder = tmp_path / "secrets" / "ca"
    args = ["ca", "gerar", "--pasta", str(folder), "--host", "192.0.2.10", "--nomes", "workstation.local"]
    assert cli.main(args) == 0
    assert capsys.readouterr().out.startswith("sha256 ")
    assert cli.main(args) == 2
    assert "não é sobrescrita" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"ECLUME_CA_NAMES": "new.local"}, "new.local"),
        ({"ECLUME_CA_NOMES": "old.local"}, "old.local"),
        ({"ECLUME_CA_NAMES": "new.local", "ECLUME_CA_NOMES": "old.local"}, "new.local"),
        ({}, None),
    ],
)
def test_cli_names_default_reads_ca_names_then_the_deprecated_ca_nomes(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], expected: str | None
):
    monkeypatch.delenv("ECLUME_CA_NAMES", raising=False)
    monkeypatch.delenv("ECLUME_CA_NOMES", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    args = cli.build_parser().parse_args(["ca", "gerar", "--pasta", "x", "--host", "10.0.0.1"])
    assert args.nomes == expected


def _key(folder: Path) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key((folder / "raiz.key").read_bytes(), password=None)
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    return key


def _issue(
    issuer: x509.Certificate,
    issuer_key: ec.EllipticCurvePrivateKey,
    name: x509.GeneralName | None,
) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    """A CA under `issuer` when `name` is None (Caddy's intermediate), else a server leaf for `name`."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "intermediate" if name is None else "leaf")]))
        .issuer_name(issuer.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=7))
        .add_extension(x509.BasicConstraints(ca=name is None, path_length=0 if name is None else None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=name is not None,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=name is None,
                crl_sign=name is None,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
    )
    if name is not None:
        builder = builder.add_extension(x509.SubjectAlternativeName([name]), critical=False).add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
    return builder.sign(issuer_key, hashes.SHA256()), key


def _verify_chain(anchor: x509.Certificate, intermediate: x509.Certificate, leaf: x509.Certificate) -> None:
    sans = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    PolicyBuilder().store(Store([anchor])).build_server_verifier(next(iter(sans))).verify(leaf, [intermediate])


@pytest.fixture
def own_root(tmp_path: Path) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    return generate(tmp_path, "192.0.2.10", ["workstation.local"]), _key(tmp_path)


def test_twin_drops_only_the_ip_subtrees(own_root: tuple[x509.Certificate, ec.EllipticCurvePrivateKey]):
    root, key = own_root
    twin = derive_twin(root, key)

    assert twin.subject == root.subject
    assert twin.issuer == root.issuer
    assert twin.public_key() == root.public_key()
    assert twin.not_valid_before_utc == root.not_valid_before_utc
    assert twin.not_valid_after_utc == root.not_valid_after_utc
    assert twin.serial_number != root.serial_number
    constraints = twin.extensions.get_extension_for_class(x509.NameConstraints)
    assert constraints.critical
    assert constraints.value.permitted_subtrees == [
        x509.DNSName("workstation.local"),
        x509.RFC822Name("eclume.invalid"),
    ]
    others = [e for e in twin.extensions if not isinstance(e.value, x509.NameConstraints)]
    assert others == [e for e in root.extensions if not isinstance(e.value, x509.NameConstraints)]
    assert [e.oid for e in twin.extensions] == [e.oid for e in root.extensions]
    twin.verify_directly_issued_by(twin)


def test_twin_anchors_the_served_chain(own_root: tuple[x509.Certificate, ec.EllipticCurvePrivateKey]):
    root, key = own_root
    twin = derive_twin(root, key)
    intermediate, intermediate_key = _issue(root, key, None)
    leaf, _ = _issue(intermediate, intermediate_key, x509.IPAddress(ipaddress.ip_address("192.0.2.10")))

    _verify_chain(root, intermediate, leaf)
    _verify_chain(twin, intermediate, leaf)


def test_twin_still_limits_dns(own_root: tuple[x509.Certificate, ec.EllipticCurvePrivateKey]):
    root, key = own_root
    twin = derive_twin(root, key)
    intermediate, intermediate_key = _issue(root, key, None)
    inside, _ = _issue(intermediate, intermediate_key, x509.DNSName("workstation.local"))
    outside, _ = _issue(intermediate, intermediate_key, x509.DNSName("example.com"))

    _verify_chain(twin, intermediate, inside)
    with pytest.raises(VerificationError, match="name constraint"):
        _verify_chain(twin, intermediate, outside)


def test_twin_no_longer_limits_ips_the_documented_risk(
    own_root: tuple[x509.Certificate, ec.EllipticCurvePrivateKey],
):
    root, key = own_root
    twin = derive_twin(root, key)
    intermediate, intermediate_key = _issue(root, key, None)
    elsewhere, _ = _issue(intermediate, intermediate_key, x509.IPAddress(ipaddress.ip_address("192.0.2.99")))

    with pytest.raises(VerificationError, match="name constraint"):
        _verify_chain(root, intermediate, elsewhere)
    _verify_chain(twin, intermediate, elsewhere)


def _root_with(constraints: x509.NameConstraints | None) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "eclume CA raiz")])
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    )
    if constraints is not None:
        builder = builder.add_extension(constraints, critical=True)
    return builder.sign(key, hashes.SHA256()), key


IP = x509.IPAddress(ipaddress.ip_network("192.0.2.10/32"))


@pytest.mark.parametrize(
    ("constraints", "message"),
    [
        (x509.NameConstraints(permitted_subtrees=[IP], excluded_subtrees=None), "unconstrained"),
        (None, "no name constraint"),
        (
            x509.NameConstraints(permitted_subtrees=[x509.DNSName("workstation.local")], excluded_subtrees=[IP]),
            "excludes an IP",
        ),
    ],
)
def test_twin_refuses_a_root_it_cannot_derive_safely(constraints: x509.NameConstraints | None, message: str):
    root, key = _root_with(constraints)
    with pytest.raises(CaError, match=message):
        derive_twin(root, key)


def test_twin_refuses_a_key_that_is_not_the_roots(own_root: tuple[x509.Certificate, ec.EllipticCurvePrivateKey]):
    root, _ = own_root
    with pytest.raises(CaError, match="does not belong"):
        derive_twin(root, ec.generate_private_key(ec.SECP256R1()))


def test_write_twin_writes_keeps_and_rewrites(tmp_path: Path):
    generate(tmp_path, "192.0.2.10", [])
    twin, written = write_twin(tmp_path)
    assert written
    path = tmp_path / "mcp-twin.crt"
    assert _load(path) == twin
    assert path.stat().st_mode & 0o777 == 0o644
    before = path.read_bytes()

    assert write_twin(tmp_path) == (twin, False)
    assert path.read_bytes() == before

    for name in ("raiz.crt", "raiz.key"):
        (tmp_path / name).unlink()
    root = generate(tmp_path, "192.0.2.10", [])
    rewritten, written = write_twin(tmp_path)
    assert written
    assert rewritten.public_key() == root.public_key()
    assert not list(tmp_path.glob("*.partial"))


def test_write_twin_replaces_an_unreadable_file(tmp_path: Path):
    generate(tmp_path, "192.0.2.10", [])
    (tmp_path / "mcp-twin.crt").write_text("not a certificate")
    twin, written = write_twin(tmp_path)
    assert written
    assert _load(tmp_path / "mcp-twin.crt") == twin


def test_write_twin_without_a_root_refuses(tmp_path: Path):
    with pytest.raises(CaError, match="generate the root first"):
        write_twin(tmp_path)


def test_cli_twin_writes_keeps_and_rewrites(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert cli.main(["ca", "gerar", "--pasta", str(tmp_path), "--host", "192.0.2.10", "--nomes", ""]) == 0
    capsys.readouterr()

    assert cli.main(["ca", "twin", "--folder", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"mcp-twin.crt written in {tmp_path}\n")
    twin = _load(tmp_path / "mcp-twin.crt")
    assert f"sha256 {sha256(twin)}" in out

    assert cli.main(["ca", "twin", "--folder", str(tmp_path)]) == 0
    assert capsys.readouterr().out.startswith("mcp-twin.crt kept in ")

    for name in ("raiz.crt", "raiz.key"):
        (tmp_path / name).unlink()
    assert cli.main(["ca", "gerar", "--pasta", str(tmp_path), "--host", "192.0.2.10", "--nomes", ""]) == 0
    assert cli.main(["ca", "twin", "--folder", str(tmp_path)]) == 0
    assert "mcp-twin.crt written in " in capsys.readouterr().out
    assert _load(tmp_path / "mcp-twin.crt").public_key() == _load(tmp_path / "raiz.crt").public_key()


def test_cli_twin_without_a_root_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    assert cli.main(["ca", "twin", "--folder", str(tmp_path)]) == 2
    assert "generate the root first" in capsys.readouterr().err
    assert not (tmp_path / "mcp-twin.crt").exists()
