"""소녀전선2 자동 수집 CA 신뢰 조회·등록 라우트를 가짜 winsys 백엔드로 검증한다.

실제 Windows 신뢰 저장소·확인창은 건드리지 않는다. is_trusted/install_ca는 crypt32 직접 호출이라
프로세스와 무관하며, 여기서는 가짜 백엔드를 주입해 호출 경계만 확인한다.
"""

import pytest

from src.api import gacha_history_routes as routes
from src.core import gfl2_cert, gfl2_winsys
from src.core.gfl2_winsys import WinSysUnsupportedError

# gacha_history_router(/api/gacha-history/*)를 포함하는 격리 클라이언트를 재사용한다.
from test_gacha_history_storage import client  # noqa: F401

TRUST = "/api/gacha-history/gfl2/trust-capture"


class FakeStore:
    """WinSysBackend 중 인증서 조회·등록만 흉내 내고 호출 횟수를 기록한다."""

    def __init__(self, *, trusted=False, accept=True, unsupported=False):
        self._trusted = trusted
        self._accept = accept
        self._unsupported = unsupported
        self.added = 0
        self.queried = 0

    def cert_add(self, cert_der):
        if self._unsupported:
            raise WinSysUnsupportedError("not windows")
        self.added += 1
        return self._accept

    def cert_contains(self, sha1):
        if self._unsupported:
            raise WinSysUnsupportedError("not windows")
        self.queried += 1
        return self._trusted

    def cert_delete(self, sha1):  # 미사용
        return True


@pytest.fixture
def fake_backend(monkeypatch):
    # DER 계산은 실제 CA 파일을 만들지 않도록 고정 바이트로 대체한다.
    monkeypatch.setattr(routes, "_gfl2_ca_der", lambda: b"fake-der")
    store = FakeStore()
    monkeypatch.setattr(gfl2_winsys, "_default_backend", lambda backend: store)
    return store


# ---- 공유 DER 헬퍼(단일 소유점) --------------------------------------------------

def test_ca_der_helper_is_single_owner_and_stable(tmp_path):
    first = gfl2_cert.ca_certificate_der(tmp_path)
    assert isinstance(first, bytes) and first
    # 두 번째 호출은 저장된 CA를 읽어 같은 인증서를 돌려준다.
    assert gfl2_cert.ca_certificate_der(tmp_path) == first
    # 런타임의 _ca_der도 같은 헬퍼를 쓴다. 런타임 CA 디렉터리는 app_data_dir/gfl2이므로 같은 경로로 맞춘다.
    from src.core.gfl2_runtime import Gfl2Runtime
    assert Gfl2Runtime(tmp_path)._ca_der() == gfl2_cert.ca_certificate_der(tmp_path / "gfl2")


# ---- 신뢰 조회(capture_trusted) --------------------------------------------------

def test_attach_marks_only_gfl2_and_queries_once(monkeypatch):
    monkeypatch.setattr(routes, "_gfl2_ca_der", lambda: b"fake-der")
    store = FakeStore(trusted=True)
    monkeypatch.setattr(gfl2_winsys, "_default_backend", lambda backend: store)
    accounts = [{"game": "gfl2"}, {"game": "gfl2"}, {"game": "wuwa"}]
    routes.attach_gfl2_capture_trusted(accounts)
    assert accounts[0]["capture_trusted"] is True
    assert accounts[1]["capture_trusted"] is True
    assert "capture_trusted" not in accounts[2]
    # OS 조회는 계정 수와 무관하게 1회로 묶고, 조회 경로는 등록을 부르지 않는다.
    assert store.queried == 1
    assert store.added == 0


def test_attach_skips_when_no_gfl2_account(monkeypatch):
    store = FakeStore(trusted=True)
    monkeypatch.setattr(gfl2_winsys, "_default_backend", lambda backend: store)
    monkeypatch.setattr(routes, "_gfl2_ca_der",
                        lambda: pytest.fail("gfl2 계정이 없으면 DER를 계산하지 않아야 한다"))
    accounts = [{"game": "wuwa"}, {"game": "zzz"}]
    routes.attach_gfl2_capture_trusted(accounts)
    assert all("capture_trusted" not in a for a in accounts)
    assert store.queried == 0


def test_capture_trusted_false_when_unsupported(monkeypatch):
    monkeypatch.setattr(routes, "_gfl2_ca_der", lambda: b"fake-der")
    monkeypatch.setattr(gfl2_winsys, "_default_backend", lambda backend: FakeStore(unsupported=True))
    assert routes.gfl2_capture_trusted() is False


def test_capture_trusted_false_when_der_fails(monkeypatch):
    def boom():
        raise OSError("cannot read ca")
    monkeypatch.setattr(routes, "_gfl2_ca_der", boom)
    assert routes.gfl2_capture_trusted() is False


# ---- 신뢰 등록 POST 라우트 -------------------------------------------------------

def test_post_installs_ca_and_reports_trusted(client, fake_backend):
    response = client.post(TRUST)
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    assert response.json() == {"trusted": True, "supported": True}
    # 등록은 이 라우트에서만 1회 호출하고, 조회 경로의 cert_contains는 부르지 않는다.
    assert fake_backend.added == 1
    assert fake_backend.queried == 0


def test_post_reports_declined_when_user_refuses(client, monkeypatch):
    monkeypatch.setattr(routes, "_gfl2_ca_der", lambda: b"fake-der")
    store = FakeStore(accept=False)
    monkeypatch.setattr(gfl2_winsys, "_default_backend", lambda backend: store)
    response = client.post(TRUST)
    assert response.status_code == 200
    assert response.json() == {"trusted": False, "supported": True}
    assert store.added == 1


def test_post_reports_unsupported_off_windows(client, monkeypatch):
    monkeypatch.setattr(routes, "_gfl2_ca_der", lambda: b"fake-der")
    monkeypatch.setattr(gfl2_winsys, "_default_backend", lambda backend: FakeStore(unsupported=True))
    response = client.post(TRUST)
    assert response.status_code == 200
    assert response.json() == {"trusted": False, "supported": False}


def test_post_hides_der_failure_as_trusted_false(client, monkeypatch):
    def boom():
        raise OSError("/secret/path/ca.pem")
    monkeypatch.setattr(routes, "_gfl2_ca_der", boom)
    response = client.post(TRUST)
    assert response.status_code == 200
    assert response.json() == {"trusted": False, "supported": True}
    # 경로·원인은 응답에 새지 않는다.
    assert "secret" not in response.text
