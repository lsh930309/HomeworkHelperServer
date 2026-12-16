"""소녀전선2 캡처 프록시가 허용 호스트의 POST /list만 복호해 인증값을 얻고, 나머지는 손대지 않고 중계하는지 확인한다.

외부 연결은 conftest가 막는다. 이 파일은 127.0.0.1 연결만 다시 열고, 실제 서버 대신 테스트 CA로 서명한
로컬 가짜 업스트림을 resolve·upstream_ssl 주입으로 쓴다.
"""

import json
import logging
import socket
import ssl
import threading
import time

import pytest

from src.core import gfl2_capture, gfl2_cert


_REAL_CONNECT = socket.socket.connect
HOST = "gf2-gacha-record-kr.haoplay.com"
OTHER_HOST = "gf2-gacha-record-kr.sunborngame.com"
TOKEN = "PRIVATE_GFL2_TOKEN"
QUERY = "/list?game_channel_id=5&u=1"
BODY = b"type_id=1&next=abc"
REPLY = b'{"code":0,"data":{"list":[],"next":""}}'
RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s" % (len(REPLY), REPLY)


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch):
    """conftest의 연결 차단 위에서 127.0.0.1 연결만 허용한다. 다른 주소는 계속 막힌다."""

    def connect(sock, address):
        if not (isinstance(address, tuple) and address[0] == "127.0.0.1"):
            raise AssertionError("검사에서 외부 연결을 차단했습니다")
        return _REAL_CONNECT(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


class Upstream:
    """요청을 머리·Content-Length 본문 단위로 받아 기록하고 같은 응답을 돌려주는 가짜 서버."""

    def __init__(self, context=None):
        self.context = context
        self.requests = []
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._session, args=(conn,), daemon=True).start()

    def _session(self, conn):
        try:
            if self.context:
                conn = self.context.wrap_socket(conn, server_side=True)
            buffer = b""
            while True:
                while b"\r\n\r\n" not in buffer:
                    chunk = conn.recv(65536)
                    if not chunk:
                        return
                    buffer += chunk
                head, buffer = buffer.split(b"\r\n\r\n", 1)
                length = 0
                for line in head.split(b"\r\n")[1:]:
                    name, _, value = line.partition(b":")
                    if name.strip().lower() == b"content-length":
                        length = int(value)
                while len(buffer) < length:
                    buffer += conn.recv(65536)
                self.requests.append(head + b"\r\n\r\n" + buffer[:length])
                buffer = buffer[length:]
                conn.sendall(RESPONSE)
        except (OSError, ssl.SSLError):
            pass
        finally:
            conn.close()

    def close(self):
        self.listener.close()


@pytest.fixture
def env(tmp_path):
    """가짜 TLS·평문 업스트림과 이들을 신뢰하도록 주입한 프록시. 시계도 주입한다."""
    upstream_ca = gfl2_cert.load_or_create_ca(tmp_path / "upstream-ca", [HOST, OTHER_HOST])
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    leaf = tmp_path / "upstream-leaf.pem"
    leaf.write_bytes(b"".join(upstream_ca.issue_leaf(HOST)))
    server_context.load_cert_chain(leaf)
    tls = Upstream(server_context)
    plain = Upstream()
    upstream_ssl = ssl.create_default_context(cadata=upstream_ca.cert_pem().decode())
    now = [1000.0]

    def resolve(host, port):
        return "127.0.0.1", (tls.port if (host, port) == (HOST, 443) else plain.port)

    ca_dir = tmp_path / "capture-ca"
    proxy = gfl2_capture.Gfl2Capture(ca_dir, upstream_ssl=upstream_ssl, resolve=resolve, clock=lambda: now[0])
    port = proxy.start()
    client_ssl = ssl.create_default_context(cafile=str(ca_dir / gfl2_cert.CA_CERT_FILE))
    yield type("Env", (), dict(proxy=proxy, port=port, tls=tls, plain=plain, now=now,
                               client_ssl=client_ssl, ca_dir=ca_dir, upstream_ca=upstream_ca))
    proxy.stop()
    tls.close()
    plain.close()


def dial(port):
    # socket.create_connection은 차단된 getaddrinfo를 거치므로 주소를 직접 연결한다.
    sock = socket.socket()
    sock.settimeout(5)
    try:
        sock.connect(("127.0.0.1", port))
    except BaseException:
        sock.close()
        raise
    return sock


def connect(env, target):
    sock = dial(env.port)
    sock.sendall(b"CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n" % (target.encode(), target.encode()))
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = sock.recv(1)
        assert chunk
        head += chunk
    return sock, head


def request(method, target, token=TOKEN, body=BODY):
    auth = b"Authorization: %s\r\n" % token.encode() if token else b""
    return (b"%s %s HTTP/1.1\r\nHost: %s\r\n%sContent-Length: %d\r\n\r\n%s"
            % (method.encode(), target.encode(), HOST.encode(), auth, len(body), body))


def read_response(sock):
    data = b""
    while len(data) < len(RESPONSE):
        chunk = sock.recv(65536)
        assert chunk
        data += chunk
    return data


def intercepted(env, host=HOST):
    sock, head = connect(env, f"{host}:443")
    assert head.startswith(b"HTTP/1.1 200")
    return env.client_ssl.wrap_socket(sock, server_hostname=host.lower().rstrip("."))


def test_post_list_is_captured_and_relayed_unchanged(env):
    sent = request("POST", QUERY)
    with intercepted(env) as tls:
        tls.sendall(sent)
        assert read_response(tls) == RESPONSE
    assert env.tls.requests == [sent]
    seq, auth = env.proxy.latest(None)
    assert seq == 1
    assert json.loads(auth) == {"url": f"https://{HOST}{QUERY}", "token": TOKEN}


def test_only_post_list_is_captured_on_keep_alive_connection(env):
    sent = [request("GET", "/list"), request("POST", "/list/other"), request("POST", "/other"),
            request("POST", "/list", token=None)]
    with intercepted(env) as tls:
        for raw in sent:
            tls.sendall(raw)
            assert read_response(tls) == RESPONSE
        assert env.proxy.latest(None) is None
        tls.sendall(request("POST", "/list"))
        assert read_response(tls) == RESPONSE
    assert env.tls.requests == sent + [request("POST", "/list")]
    assert env.proxy.latest(None)[0] == 1


@pytest.mark.parametrize("target", ["example.com:443", f"{HOST}:8443"])
def test_other_connect_is_tunneled_without_decryption(env, target):
    sent = request("POST", "/list")
    sock, head = connect(env, target)
    with sock:
        assert head.startswith(b"HTTP/1.1 200")
        sock.sendall(sent)
        assert read_response(sock) == RESPONSE
    assert env.plain.requests == [sent]
    assert env.tls.requests == []
    assert env.proxy.latest(None) is None


def test_host_is_compared_case_insensitively_without_trailing_dot(env):
    with intercepted(env, HOST.upper() + ".") as tls:
        tls.sendall(request("POST", "/list"))
        assert read_response(tls) == RESPONSE
    assert json.loads(env.proxy.latest(None)[1])["url"] == f"https://{HOST}/list"


def test_untrusted_upstream_is_not_relayed(env, tmp_path):
    stranger = gfl2_cert.load_or_create_ca(tmp_path / "stranger", [HOST])
    proxy = gfl2_capture.Gfl2Capture(
        env.ca_dir, upstream_ssl=ssl.create_default_context(cadata=stranger.cert_pem().decode()),
        resolve=lambda host, port: ("127.0.0.1", env.tls.port))
    env.port = proxy.start()
    try:
        sock, head = connect(env, f"{HOST}:443")
        sock.close()
    finally:
        proxy.stop()
    assert head.startswith(b"HTTP/1.1 502")
    assert proxy.latest(None) is None


def read_until_closed(sock):
    data = b""
    while chunk := sock.recv(65536):
        data += chunk
    return data


@pytest.mark.parametrize("method, body", [("GET", b""), ("POST", BODY)])
def test_plain_http_request_is_relayed_in_origin_form(env, method, body):
    sent_head = (b"%s http://Example.com:8080/a/b?q=1 HTTP/1.1\r\nHost: example.com:8080\r\n"
                 b"Proxy-Connection: keep-alive\r\nProxy-Authorization: Basic c2VjcmV0\r\n"
                 b"Connection: keep-alive\r\nContent-Length: %d\r\n\r\n" % (method.encode(), len(body)))
    with dial(env.port) as sock:
        sock.sendall(sent_head + body)
        assert read_response(sock) == RESPONSE
    [received] = env.plain.requests
    head, _, received_body = received.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    assert lines[0] == b"%s /a/b?q=1 HTTP/1.1" % method.encode()
    assert not [line for line in lines if line.lower().startswith(b"proxy-")]
    assert [line for line in lines if line.lower().startswith(b"connection:")] == [b"Connection: close"]
    assert b"Host: example.com:8080" in lines
    assert received_body == body
    assert env.tls.requests == []
    assert env.proxy.latest(None) is None


@pytest.mark.parametrize("target, status", [
    ("http://127.0.0.1:{port}/", b"HTTP/1.1 508"),
    ("http://localhost:{port}/x", b"HTTP/1.1 508"),
    ("/relative", b"HTTP/1.1 400"),
    ("https://example.com/", b"HTTP/1.1 400"),
    ("http://example.com:99999/", b"HTTP/1.1 400"),
])
def test_self_targeted_or_malformed_plain_request_is_refused(env, target, status):
    with dial(env.port) as sock:
        sock.sendall(b"GET %s HTTP/1.1\r\nHost: x\r\n\r\n" % target.format(port=env.port).encode())
        assert read_until_closed(sock).startswith(status)
    assert env.plain.requests == []


def test_client_tls_failure_logs_only_ssl_error_name(env, caplog):
    caplog.set_level(logging.INFO)
    untrusting = ssl.create_default_context(cadata=env.upstream_ca.cert_pem().decode())
    sock, head = connect(env, f"{HOST}:443")
    assert head.startswith(b"HTTP/1.1 200")
    with pytest.raises(ssl.SSLCertVerificationError):
        untrusting.wrap_socket(sock, server_hostname=HOST)
    sock.close()
    deadline = time.monotonic() + 5
    while "TLS 핸드셰이크 실패" not in caplog.text and time.monotonic() < deadline:
        time.sleep(0.02)
    assert "소녀전선2 기록 서버 연결 가로채기 시작" in caplog.text
    assert "TLSV1_ALERT_UNKNOWN_CA" in caplog.text
    assert TOKEN not in caplog.text and "game_channel_id" not in caplog.text and HOST not in caplog.text


def test_latest_returns_only_new_and_fresh_capture(env):
    for _ in range(2):
        with intercepted(env) as tls:
            tls.sendall(request("POST", "/list"))
            read_response(tls)
    assert env.proxy.latest(None)[0] == 2
    assert env.proxy.latest(1)[0] == 2
    assert env.proxy.latest(2) is None
    env.now[0] += gfl2_capture._FRESH_SECONDS
    assert env.proxy.latest(1)[0] == 2
    env.now[0] += 1
    assert env.proxy.latest(None) is None


def test_stop_releases_port(env):
    port = env.port
    env.proxy.stop()
    with pytest.raises(ConnectionRefusedError):
        dial(port)
    probe = socket.socket()
    try:
        probe.bind(("127.0.0.1", port))
    finally:
        probe.close()
    assert not list(env.ca_dir.glob("leaf-*"))


def test_token_and_url_never_logged(env, caplog):
    caplog.set_level(logging.DEBUG)
    with intercepted(env) as tls:
        tls.sendall(request("POST", QUERY))
        read_response(tls)
    with intercepted(env) as tls:
        tls.sendall(request("GET", QUERY))
        read_response(tls)
    sock, _ = connect(env, "example.com:443")
    sock.close()
    with dial(env.port) as plain:
        plain.sendall(b"GET http://example.com%s HTTP/1.1\r\nHost: example.com\r\n\r\n" % QUERY.encode())
        read_response(plain)
    assert env.proxy.latest(None)
    assert "POST /list 캡처=예" in caplog.text and "GET /list 캡처=아니오" in caplog.text
    assert TOKEN not in caplog.text and "game_channel_id" not in caplog.text and HOST not in caplog.text
