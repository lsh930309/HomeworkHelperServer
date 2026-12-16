"""게임이 소녀전선2 기록 서버로 보내는 요청에서 Authorization과 전체 URL을 얻는 로컬 HTTPS 프록시.

Elmo(vitafinn/elmo-tracker-gfl2) service/capture_scope.go·proxy.go와 같은 범위다.
- 127.0.0.1에서 받는다. 허용 호스트의 443 CONNECT만 호스트 CA의 leaf 인증서로 TLS를 종단하고,
  실제 서버로는 시스템 신뢰 저장소로 검증하는 TLS로 다시 연결해 요청·응답 바이트를 그대로 중계한다.
- 그 밖의 CONNECT는 내용을 보지 않는 양방향 바이트 터널이다.
- 시스템 프록시를 전체 형식(모든 프로토콜)으로 바꾸므로 다른 앱의 평문 HTTP(absolute-form)도 들어온다.
  대상에 직접 연결해 origin-form으로 바꿔 그대로 중계하고 캡처하지 않는다(기록 서버는 HTTPS다).
- 경로가 /list로 끝나는 POST의 Authorization 원값과 쿼리 포함 URL만 메모리에 최신 1건 둔다. 본문은 보지 않는다.
토큰·URL·헤더는 로그·예외에 넣지 않는다.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
import concurrent.futures
import json
import logging
from pathlib import Path
import ssl
import threading
import time
from urllib.parse import urlsplit

from src.core import gfl2_cert
from src.core.gfl2_history import RECORD_HOSTS, normalize_host


logger = logging.getLogger(__name__)

# Elmo는 캡처 후 5분 동안만 인증값을 재사용한다.
_FRESH_SECONDS = 300
_HEAD_LIMIT = 64 * 1024
_CONNECT_TIMEOUT = 10
_CHUNK = 65536
_LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})
# 평문 중계에서 다음 홉으로 넘기지 않는 헤더. Connection은 close로 다시 쓴다.
_HOP_HEADERS = frozenset({"proxy-connection", "proxy-authorization", "connection"})


class Gfl2Capture:
    def __init__(
        self,
        ca_dir: Path,
        hosts: Iterable[str] = RECORD_HOSTS,
        *,
        upstream_ssl: ssl.SSLContext | None = None,
        resolve: Callable[[str, int], tuple[str, int]] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        """upstream_ssl은 실제 서버 검증용 컨텍스트(기본: 시스템 신뢰 저장소), resolve는 연결 주소 변환이다.
        두 값은 검사에서 가짜 업스트림을 쓰기 위한 주입점이며 운영에서는 기본값을 쓴다."""
        self._ca_dir = Path(ca_dir)
        self._hosts = frozenset(normalize_host(host) for host in hosts)
        self._upstream_ssl = upstream_ssl
        self._resolve = resolve or (lambda host, port: (host, port))
        self._clock = clock
        self._lock = threading.Lock()
        self._seq = 0
        self._captured: tuple[int, float, str] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._tasks: set[asyncio.Task] = set()
        self._port: int | None = None

    # --- 공개 동작 ---------------------------------------------------------------

    def start(self) -> int:
        """프록시를 시작하고 127.0.0.1의 수신 포트를 돌려준다."""
        if self._thread is not None:
            raise RuntimeError("이미 실행 중입니다")
        contexts = self._server_contexts()
        upstream = self._upstream_ssl or _default_upstream_context()
        loop = asyncio.new_event_loop()
        ready: concurrent.futures.Future[int] = concurrent.futures.Future()
        thread = threading.Thread(
            target=self._run, args=(loop, ready, contexts, upstream), name="gfl2-capture", daemon=True)
        self._loop, self._thread = loop, thread
        thread.start()
        try:
            return ready.result(timeout=_CONNECT_TIMEOUT)
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        """열린 연결을 모두 닫고 포트를 해제한다. 캡처한 값은 남겨 둔다."""
        loop, thread = self._loop, self._thread
        if thread is None:
            return
        if not loop.is_closed():
            loop.call_soon_threadsafe(loop.stop)
        thread.join()
        self._loop = self._thread = None

    def latest(self, since_seq: int | None) -> tuple[int, str] | None:
        """since_seq 이후 새로 캡처했고 5분이 지나지 않은 (seq, auth)를 돌려준다.

        auth는 gfl2_history가 받는 {"url","token"} JSON 불투명 문자열이다.
        """
        with self._lock:
            captured = self._captured
        if captured is None:
            return None
        seq, at, auth = captured
        if (since_seq is not None and seq <= since_seq) or self._clock() - at > _FRESH_SECONDS:
            return None
        return seq, auth

    # --- 이벤트 루프 -------------------------------------------------------------

    def _run(self, loop, ready, contexts, upstream) -> None:
        asyncio.set_event_loop(loop)

        async def handle(reader, writer):
            task = asyncio.current_task()
            self._tasks.add(task)
            try:
                await self._handle(reader, writer, contexts, upstream)
            except Exception as exc:
                # 예외 문자열에는 주소가 들어갈 수 있어 종류만 남긴다.
                logger.debug("소녀전선2 프록시 연결 종료: %s", type(exc).__name__)
            finally:
                self._tasks.discard(task)
                writer.close()

        try:
            server = loop.run_until_complete(
                asyncio.start_server(handle, "127.0.0.1", 0, limit=_HEAD_LIMIT))
        except BaseException as exc:
            ready.set_exception(exc)
            loop.close()
            return
        self._port = server.sockets[0].getsockname()[1]
        ready.set_result(self._port)
        try:
            loop.run_forever()
        finally:
            server.close()
            for task in list(self._tasks):
                task.cancel()
            loop.run_until_complete(asyncio.gather(*self._tasks, return_exceptions=True))
            loop.run_until_complete(server.wait_closed())
            loop.close()

    async def _handle(self, reader, writer, contexts, upstream) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            return
        parts = head.split(b"\r\n", 1)[0].split(b" ")
        if len(parts) != 3:
            await _reply(writer, b"400 Bad Request")
            return
        if parts[0] != b"CONNECT":
            await self._forward(head, reader, writer)
            return
        host, sep, port_text = parts[1].decode("latin-1").rpartition(":")
        if not sep or not port_text.isdigit() or not host:
            await _reply(writer, b"400 Bad Request")
            return
        host, port = normalize_host(host), int(port_text)
        intercept = host in self._hosts and port == 443
        # 기록 서버 경로만 INFO로 남긴다. 그 밖의 터널은 로그 소음이 되므로 debug다.
        log = logger.info if intercept else logger.debug
        if intercept:
            logger.info("소녀전선2 기록 서버 연결 가로채기 시작")
        address = self._resolve(host, port)
        try:
            if intercept:
                up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(
                    *address, ssl=upstream, server_hostname=host), _CONNECT_TIMEOUT)
            else:
                up_reader, up_writer = await asyncio.wait_for(
                    asyncio.open_connection(*address), _CONNECT_TIMEOUT)
        except (OSError, asyncio.TimeoutError, ssl.SSLError) as exc:
            # 예외 문자열에는 주소가 들어갈 수 있어 종류만 남긴다.
            log("소녀전선2 프록시 업스트림 연결 실패(502): %s", type(exc).__name__)
            await _reply(writer, b"502 Bad Gateway")
            return
        try:
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            if intercept:
                try:
                    await writer.start_tls(contexts[host], ssl_handshake_timeout=_CONNECT_TIMEOUT)
                except (OSError, asyncio.TimeoutError) as exc:
                    # ssl.SSLError는 OSError다. reason은 TLSV1_ALERT_UNKNOWN_CA 같은 OpenSSL 오류 이름이다.
                    logger.info("소녀전선2 기록 서버 클라이언트 TLS 핸드셰이크 실패: %s %s",
                                type(exc).__name__, getattr(exc, "reason", None) or "-")
                    return
                outbound = self._inspect(host, reader, up_writer)
            else:
                outbound = _pipe(reader, up_writer)
            await _relay(outbound, _pipe(up_reader, writer))
        finally:
            up_writer.close()

    async def _forward(self, head: bytes, reader, writer) -> None:
        """평문 HTTP absolute-form 요청을 대상에 직접 연결해 origin-form으로 바꿔 중계한다. 캡처하지 않는다."""
        lines = head[:-4].decode("latin-1").split("\r\n")
        method, target, version = lines[0].split(" ")
        try:
            url = urlsplit(target)
            port = url.port or 80
        except ValueError:
            url = port = None
        if url is None or url.scheme.lower() != "http" or not url.hostname or url.username is not None:
            await _reply(writer, b"400 Bad Request")
            return
        if url.hostname in _LOOPBACK_NAMES and port == self._port:
            await _reply(writer, b"508 Loop Detected")
            return
        path = (url.path or "/") + (f"?{url.query}" if url.query else "")
        kept = [line for line in lines[1:] if line.partition(":")[0].strip().lower() not in _HOP_HEADERS]
        out = "\r\n".join([f"{method} {path} {version}", *kept, "Connection: close"]) + "\r\n\r\n"
        try:
            # 시스템 프록시를 다시 타지 않도록 직접 연결한다.
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(*self._resolve(url.hostname, port)), _CONNECT_TIMEOUT)
        except (OSError, asyncio.TimeoutError) as exc:
            logger.debug("소녀전선2 프록시 평문 중계 연결 실패(502): %s", type(exc).__name__)
            await _reply(writer, b"502 Bad Gateway")
            return
        logger.debug("소녀전선2 프록시 평문 HTTP 중계")
        try:
            up_writer.write(out.encode("latin-1"))
            # 이미 읽어 둔 본문 바이트는 reader 버퍼에 남아 있어 _pipe가 함께 보낸다.
            await _relay(_pipe(reader, up_writer), _pipe(up_reader, writer))
        finally:
            up_writer.close()

    async def _inspect(self, host: str, reader, writer) -> None:
        """클라이언트 요청을 바이트 그대로 보내면서 요청 머리만 읽어 캡처 조건을 본다."""
        while True:
            try:
                head = await reader.readuntil(b"\r\n\r\n")
            except asyncio.IncompleteReadError as exc:
                writer.write(exc.partial)
                await writer.drain()
                return
            except asyncio.LimitOverrunError:
                # 머리가 너무 크면 더 보지 않고 그대로 중계한다. 버퍼에 남은 바이트도 _pipe가 보낸다.
                await _pipe(reader, writer)
                return
            writer.write(head)
            length = self._observe(host, head)
            if length is None:
                # chunked 등 길이를 모르는 본문 뒤로는 요청 경계를 알 수 없으므로 검사 없이 중계한다.
                await writer.drain()
                await _pipe(reader, writer)
                return
            while length:
                chunk = await reader.read(min(_CHUNK, length))
                if not chunk:
                    await writer.drain()
                    return
                writer.write(chunk)
                length -= len(chunk)
            await writer.drain()

    def _observe(self, host: str, head: bytes) -> int | None:
        """요청 머리를 보고 캡처한 뒤 본문 길이를 돌려준다. 길이를 확정할 수 없으면 None이다."""
        lines = head.decode("latin-1").split("\r\n")
        request = lines[0].split(" ")
        headers: dict[str, list[str]] = {}
        length: int | None = None
        for line in lines[1:]:
            if line:
                name, sep, value = line.partition(":")
                if not sep:
                    break
                headers.setdefault(name.strip().lower(), []).append(value.strip())
        else:
            lengths = headers.get("content-length", ["0"])
            if "transfer-encoding" not in headers and len(set(lengths)) == 1 and lengths[0].isdigit():
                length = int(lengths[0])
        if len(request) == 3:
            method, target, _version = request
            path = target.split("?", 1)[0]
            tokens = headers.get("authorization", [])
            captured = (length is not None and method == "POST" and target.startswith("/")
                        and path.endswith("/list") and len(tokens) == 1 and bool(tokens[0]))
            if captured:
                self._capture(f"https://{host}{target}", tokens[0])
            # 쿼리·헤더 값은 남기지 않는다.
            logger.info("소녀전선2 기록 서버 요청 관찰: %s %s 캡처=%s", method, path, "예" if captured else "아니오")
        return length

    def _capture(self, url: str, token: str) -> None:
        auth = json.dumps({"url": url, "token": token})
        with self._lock:
            self._seq += 1
            self._captured = (self._seq, self._clock(), auth)
            seq = self._seq
        logger.info("소녀전선2 기록 요청 인증값을 새로 얻었습니다 (#%d)", seq)

    def _server_contexts(self) -> dict[str, ssl.SSLContext]:
        ca = gfl2_cert.load_or_create_ca(self._ca_dir, self._hosts)
        contexts = {}
        for host in sorted(self._hosts):
            chain, key = ca.issue_leaf(host)
            # ssl은 파일 경로로만 인증서를 읽는다. 키 파일은 읽은 직후 지운다.
            path = self._ca_dir / f"leaf-{host}.pem"
            gfl2_cert.write_private(path, chain + key)
            try:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.set_alpn_protocols(["http/1.1"])
                context.load_cert_chain(path)
            finally:
                path.unlink(missing_ok=True)
            contexts[host] = context
        return contexts


def _default_upstream_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    # 클라이언트 쪽을 HTTP/1.1로 고정했으므로 실제 서버와도 같은 프로토콜을 쓴다.
    context.set_alpn_protocols(["http/1.1"])
    return context


async def _reply(writer, status: bytes) -> None:
    writer.write(b"HTTP/1.1 %s\r\nConnection: close\r\nContent-Length: 0\r\n\r\n" % status)
    await writer.drain()


async def _relay(outbound, inbound) -> None:
    # 한쪽이 끝나면 다른 쪽도 닫는다. HTTP 클라이언트는 요청 뒤 반쯤 닫기를 쓰지 않는다.
    tasks = [asyncio.ensure_future(outbound), asyncio.ensure_future(inbound)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _pipe(reader, writer) -> None:
    while chunk := await reader.read(_CHUNK):
        writer.write(chunk)
        await writer.drain()
