"""소녀전선2 기록 요청을 가로챌 때 쓰는 호스트 전용 루트 CA와 leaf 인증서를 만든다.

CA에는 NameConstraints로 허용 호스트 DNSName만 넣는다. 이 확장은 RFC 5280(4.2.1.10)이 critical로 두라고
정하지만 의도적으로 non-critical로 둔다. 실호스트에서 게임(Unity)의 TLS 구현이 critical NameConstraints를
처리하지 못해 `SSLV3_ALERT_BAD_CERTIFICATE`로 연결을 끊었기 때문이다. Windows CryptoAPI와 Chrome 검증기는
non-critical이어도 이름 제약을 적용하므로, 시스템 신뢰 저장소에 등록된 이 CA로 다른 도메인 인증서를 유효하게
만들 수 없다는 보호는 그 검증기들에서 유지된다. 개인 키 내용은 로그·예외에 넣지 않는다.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


# NameConstraints critical 여부가 바뀐 v2. 이전 v1 CA는 신뢰 등록 해제 뒤 지우도록 이름을 남긴다.
CA_CERT_FILE = "gfl2-ca-v2.pem"
CA_KEY_FILE = "gfl2-ca-v2-key.pem"
LEGACY_CA_CERT_FILE = "gfl2-ca.pem"
LEGACY_CA_KEY_FILE = "gfl2-ca-key.pem"
_CA_NAME = "HomeworkHelper GFL2 Record Capture CA"
_CA_DAYS = 3 * 365
# 매 프록시 시작마다 새로 발급하므로 짧게 둔다. macOS는 TLS 서버 인증서 825일 초과를 거부한다.
_LEAF_DAYS = 30
# 호스트와 게임 PC의 시계 차이로 방금 만든 인증서가 아직 유효하지 않게 보이지 않도록 한다.
_BACKDATE = timedelta(hours=1)


@dataclass(frozen=True)
class CertificateAuthority:
    key: ec.EllipticCurvePrivateKey
    cert: x509.Certificate
    hosts: frozenset[str]

    def cert_pem(self) -> bytes:
        return self.cert.public_bytes(serialization.Encoding.PEM)

    def issue_leaf(self, host: str) -> tuple[bytes, bytes]:
        """허용 호스트 하나의 서버 인증서(leaf+CA 체인 PEM)와 개인 키 PEM을 돌려준다."""
        if host not in self.hosts:
            raise ValueError("허용하지 않은 호스트의 인증서는 발급하지 않습니다")
        key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.now(timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
            .issuer_name(self.cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - _BACKDATE)
            .not_valid_after(min(now + timedelta(days=_LEAF_DAYS), self.cert.not_valid_after_utc))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(_key_usage(digital_signature=True), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()), critical=False)
            .sign(self.key, hashes.SHA256())
        )
        chain = cert.public_bytes(serialization.Encoding.PEM) + self.cert_pem()
        return chain, _key_pem(key)


def load_or_create_ca(ca_dir: Path, hosts: Iterable[str]) -> CertificateAuthority:
    """ca_dir의 CA를 읽고, 없으면 만들어 저장한다.

    저장된 CA의 허용 호스트가 요청과 다르거나 만료됐으면 ValueError로 끝낸다. 이미 시스템 저장소에
    등록된 CA를 조용히 바꾸면 게임 연결이 끊기므로, 교체는 등록 해제와 함께 호출자가 결정한다.
    """
    wanted = frozenset(hosts)
    if not wanted:
        raise ValueError("허용 호스트가 비어 있습니다")
    ca_dir = Path(ca_dir)
    cert_path, key_path = ca_dir / CA_CERT_FILE, ca_dir / CA_KEY_FILE
    if cert_path.exists() or key_path.exists():
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        if (not isinstance(key, ec.EllipticCurvePrivateKey)
                or key.public_key().public_numbers() != cert.public_key().public_numbers()
                or permitted_hosts(cert) != wanted
                or cert.not_valid_after_utc <= datetime.now(timezone.utc)):
            raise ValueError("저장된 소녀전선2 CA를 현재 설정에 사용할 수 없습니다")
        return CertificateAuthority(key, cert, wanted)

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, _CA_NAME)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _BACKDATE)
        .not_valid_after(now + timedelta(days=_CA_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_key_usage(key_cert_sign=True, crl_sign=True), critical=True)
        .add_extension(
            x509.NameConstraints(
                permitted_subtrees=[x509.DNSName(host) for host in sorted(wanted)], excluded_subtrees=None),
            # 모듈 설명의 Unity 실증 때문에 RFC 5280 권고와 달리 non-critical로 둔다.
            critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    ca_dir.mkdir(parents=True, exist_ok=True)
    write_private(key_path, _key_pem(key))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return CertificateAuthority(key, cert, wanted)


def ca_certificate_der(ca_dir: Path) -> bytes:
    """기록 캡처용 호스트 전용 CA 인증서를 DER로 돌려준다.

    신뢰 조회(`is_trusted`)·등록(`install_ca`)과 런타임이 모두 쓰는 단일 소유점이다. 허용 호스트는
    기록 조회 서버 목록(`RECORD_HOSTS`)과 같아야 하므로 여기서 함께 결정한다.
    """
    from src.core.gfl2_history import RECORD_HOSTS

    pem = load_or_create_ca(Path(ca_dir), RECORD_HOSTS).cert_pem()
    return x509.load_pem_x509_certificate(pem).public_bytes(serialization.Encoding.DER)


def legacy_ca_der(ca_dir: Path) -> bytes | None:
    """이전 v1 CA 인증서가 남아 있으면 그 DER을, 없으면 None을 돌려준다. 키 파일은 읽지 않는다."""
    path = Path(ca_dir) / LEGACY_CA_CERT_FILE
    if not path.exists():
        return None
    return x509.load_pem_x509_certificate(path.read_bytes()).public_bytes(serialization.Encoding.DER)


def remove_legacy_ca_files(ca_dir: Path) -> None:
    """이전 v1 CA 인증서와 개인 키 파일을 지운다. 없으면 아무것도 하지 않는다."""
    for name in (LEGACY_CA_CERT_FILE, LEGACY_CA_KEY_FILE):
        (Path(ca_dir) / name).unlink(missing_ok=True)


def permitted_hosts(cert: x509.Certificate) -> frozenset[str]:
    """CA의 NameConstraints 허용 DNSName 집합.

    제약이 없거나, critical이거나(v1 형식), 제외 목록이 있거나, DNSName 밖의 항목이 있으면 빈 집합이다.
    """
    try:
        constraints = cert.extensions.get_extension_for_class(x509.NameConstraints)
    except x509.ExtensionNotFound:
        return frozenset()
    subtrees = constraints.value.permitted_subtrees or []
    if (constraints.critical or constraints.value.excluded_subtrees
            or not all(isinstance(name, x509.DNSName) for name in subtrees)):
        return frozenset()
    return frozenset(name.value for name in subtrees)


def write_private(path: Path, data: bytes) -> None:
    """개인 키가 든 파일을 소유자만 읽을 수 있게 쓴다.

    POSIX에서는 생성 시 0o600으로 만든다. Windows에서 mode는 읽기 전용 플래그만 바꾸므로, 호출자가
    사용자 전용 ACL을 상속하는 사용자 AppData 아래 디렉터리를 넘겨야 한다.
    """
    path = Path(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    if os.name != "nt":
        # 이미 있던 파일은 os.open의 mode가 적용되지 않으므로 다시 좁힌다.
        os.chmod(path, 0o600)


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _key_usage(*, digital_signature=False, key_cert_sign=False, crl_sign=False) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=digital_signature, content_commitment=False, key_encipherment=False,
        data_encipherment=False, key_agreement=False, key_cert_sign=key_cert_sign, crl_sign=crl_sign,
        encipher_only=False, decipher_only=False)
