"""소녀전선2 캡처 CA가 허용 호스트에만 유효한 인증서를 만들고 다시 읽히는지 확인한다."""

from datetime import datetime, timedelta, timezone
import os

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509 import verification
from cryptography.x509.oid import NameOID

from src.core import gfl2_cert


HOSTS = ("gf2-gacha-record-kr.haoplay.com", "gf2-gacha-record-kr.sunborngame.com")


def test_ca_name_constraints_cover_only_allowed_hosts(tmp_path):
    ca = gfl2_cert.load_or_create_ca(tmp_path, HOSTS)
    constraints = ca.cert.extensions.get_extension_for_class(x509.NameConstraints)
    # Unity TLS가 critical NameConstraints를 거부해 non-critical로 둔다(gfl2_cert 모듈 설명).
    assert not constraints.critical
    assert {name.value for name in constraints.value.permitted_subtrees} == set(HOSTS)
    assert all(isinstance(name, x509.DNSName) for name in constraints.value.permitted_subtrees)
    assert constraints.value.excluded_subtrees is None
    basic = ca.cert.extensions.get_extension_for_class(x509.BasicConstraints)
    assert basic.critical and basic.value.ca and basic.value.path_length == 0
    assert ca.cert.not_valid_after_utc > datetime.now(timezone.utc) + timedelta(days=365)


def test_ca_is_saved_and_reloaded(tmp_path):
    first = gfl2_cert.load_or_create_ca(tmp_path, HOSTS)
    again = gfl2_cert.load_or_create_ca(tmp_path, reversed(HOSTS))
    assert again.cert == first.cert
    if os.name != "nt":
        assert (tmp_path / gfl2_cert.CA_KEY_FILE).stat().st_mode & 0o077 == 0


def test_saved_ca_for_other_hosts_is_not_reused(tmp_path):
    gfl2_cert.load_or_create_ca(tmp_path, HOSTS[:1])
    with pytest.raises(ValueError):
        gfl2_cert.load_or_create_ca(tmp_path, HOSTS)


def test_leaf_verifies_for_allowed_host(tmp_path):
    ca = gfl2_cert.load_or_create_ca(tmp_path, HOSTS)
    chain, _key = ca.issue_leaf(HOSTS[0])
    leaf = x509.load_pem_x509_certificates(chain)[0]
    verifier = (verification.PolicyBuilder().store(verification.Store([ca.cert]))
                .build_server_verifier(x509.DNSName(HOSTS[0])))
    verifier.verify(leaf, [])


def test_other_domain_leaf_is_refused_and_invalid_even_if_forged(tmp_path):
    ca = gfl2_cert.load_or_create_ca(tmp_path, HOSTS)
    with pytest.raises(ValueError):
        ca.issue_leaf("example.com")

    # 발급 함수를 거치지 않고 CA 키로 직접 서명해도 NameConstraints 때문에 검증되지 않는다.
    # cryptography 검증기는 non-critical NameConstraints도 강제한다(51.0.1에서 확인).
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    forged = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "example.com")]))
        .issuer_name(ca.cert.subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("example.com")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.key.public_key()), critical=False)
        .sign(ca.key, hashes.SHA256())
    )
    verifier = (verification.PolicyBuilder().store(verification.Store([ca.cert]))
                .build_server_verifier(x509.DNSName("example.com")))
    with pytest.raises(verification.VerificationError):
        verifier.verify(forged, [])


def _write_v1_ca(ca_dir, hosts):
    """이전 v1 형식(critical NameConstraints) CA를 v1 파일명으로 저장한다."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "v1")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.NameConstraints(
            permitted_subtrees=[x509.DNSName(h) for h in hosts], excluded_subtrees=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    ca_dir.mkdir(parents=True, exist_ok=True)
    (ca_dir / gfl2_cert.LEGACY_CA_CERT_FILE).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (ca_dir / gfl2_cert.LEGACY_CA_KEY_FILE).write_bytes(gfl2_cert._key_pem(key))
    return cert


def test_v1_only_creates_v2_and_keeps_v1_for_untrust(tmp_path):
    v1 = _write_v1_ca(tmp_path, HOSTS)
    ca = gfl2_cert.load_or_create_ca(tmp_path, HOSTS)
    assert ca.cert != v1
    assert (tmp_path / gfl2_cert.CA_CERT_FILE).exists()
    # v1은 신뢰 해제에 DER이 필요하므로 그대로 남는다.
    assert (tmp_path / gfl2_cert.LEGACY_CA_CERT_FILE).exists()
    assert (tmp_path / gfl2_cert.LEGACY_CA_KEY_FILE).exists()
    assert gfl2_cert.legacy_ca_der(tmp_path) == v1.public_bytes(serialization.Encoding.DER)
    gfl2_cert.remove_legacy_ca_files(tmp_path)
    assert gfl2_cert.legacy_ca_der(tmp_path) is None
    assert not (tmp_path / gfl2_cert.LEGACY_CA_KEY_FILE).exists()
    assert (tmp_path / gfl2_cert.CA_CERT_FILE).exists()


def test_legacy_helpers_without_v1(tmp_path):
    assert gfl2_cert.legacy_ca_der(tmp_path) is None
    gfl2_cert.remove_legacy_ca_files(tmp_path)


def test_critical_constraints_in_v2_file_are_rejected(tmp_path):
    # v2 파일 자리에 critical 형식 CA가 있으면 현재 설정에 쓸 수 없다.
    _write_v1_ca(tmp_path, HOSTS)
    (tmp_path / gfl2_cert.LEGACY_CA_CERT_FILE).rename(tmp_path / gfl2_cert.CA_CERT_FILE)
    (tmp_path / gfl2_cert.LEGACY_CA_KEY_FILE).rename(tmp_path / gfl2_cert.CA_KEY_FILE)
    with pytest.raises(ValueError):
        gfl2_cert.load_or_create_ca(tmp_path, HOSTS)
