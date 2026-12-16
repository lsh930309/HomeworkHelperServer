"""로컬 호스트의 가챠 수집 대상과 이력을 관리한다. 게임사 조회는 시작하지 않는다."""

import json
import logging
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from src.core import gacha_catalog_sources, gfl2_cert, gfl2_winsys
from src.core.gacha_catalog import register_catalog_item
from src.core.gfl2_winsys import WinSysUnsupportedError
from src.utils.app_paths import get_app_data_dir
from src.core.gacha_exilium_sync import sync_exilium
from src.core.gacha_history import MAX_BACKUP_BYTES, parse_backup_json
from src.core.gacha_rngmoe import prepare_rngmoe
from src.core.gacha_stardb import prepare_stardb, stardb_submission
from src.core.gacha_wuwatracker import check_wuwatracker, prepare_wuwatracker
from src.core.gacha_zzz_sync import sync_zzz
from src.data import crud


def wake_catalog_sync(request: Request) -> None:
    """저장된 이력이 바뀌었다는 신호만 보낸다. 요청의 DB 세션은 넘기지 않는다."""
    wakeup = getattr(request.app.state, "gacha_catalog_wakeup", None)
    if wakeup is not None:
        wakeup.set()


def run_catalog_sync(wakeup, shutdown_event, database_coordinator, database_session, *, retry_seconds=900):
    """기동·저장·복원 신호를 한 작업에서 처리하고 실패한 품목은 정기 점검 때 다시 시도한다."""
    from src.core.gacha_banner_history import sync_banner_history
    from src.core.gacha_catalog import sync_missing_catalog

    def stopped():
        return shutdown_event.is_set() or database_coordinator.snapshot().mode != "normal"

    deferred = set()
    checked_games = set()
    retry_at = time.monotonic() + retry_seconds
    while not shutdown_event.is_set():
        # 정본을 읽기 전에만 비워 조회 중 도착한 변경 신호를 다음 회차에 처리한다.
        wakeup.clear()
        now = time.monotonic()
        if now >= retry_at:
            deferred.clear()
            checked_games.clear()
            retry_at = now + retry_seconds
        if not stopped():
            try:
                sync_missing_catalog(database_session, stopped, deferred, changed=wakeup.is_set)
            except Exception:
                logging.getLogger(__name__).warning("가챠 도감 점검을 다음 시도로 연기합니다.")
            try:
                sync_banner_history(database_session, stopped, checked_games)
            except Exception:
                logging.getLogger(__name__).warning("가챠 일정 점검을 다음 시도로 연기합니다.")
        if not shutdown_event.is_set():
            wakeup.wait(max(0, retry_at - time.monotonic()))


def _rngmoe_config():
    # 설정 조회 실패와 사용자가 선택한 백업의 판독 실패를 구분한다.
    try:
        return gacha_catalog_sources.rngmoe_config()
    except (OSError, ValueError, RecursionError, OverflowError):
        raise HTTPException(502, "rng.moe 공개 배너 설정을 가져오지 못했습니다.") from None


def _gfl2_ca_dir() -> Path:
    return Path(get_app_data_dir()) / "gfl2"


def _gfl2_ca_der() -> bytes:
    """소녀전선2 기록 캡처용 호스트 전용 CA 인증서(DER). 신뢰 조회·등록의 단일 소유점을 통한다."""
    return gfl2_cert.ca_certificate_der(_gfl2_ca_dir())


def _uninstall_legacy_gfl2_ca(ca_dir: Path) -> bool:
    """이전 v1 CA가 있으면 신뢰 저장소에서 해제를 시도한다. 해제 결과와 무관하게 등록은 계속한다.

    v1 파일을 지워도 되는지(없었거나 해제 성공)를 돌려준다. 실패 원인에 경로가 들어갈 수 있어 남기지 않는다.
    """
    try:
        legacy = gfl2_cert.legacy_ca_der(ca_dir)
        return legacy is None or bool(gfl2_winsys.uninstall_ca(legacy))
    except WinSysUnsupportedError:
        raise
    except Exception:
        logging.getLogger(__name__).warning("이전 소녀전선2 CA 신뢰 해제에 실패했습니다.")
        return False


def gfl2_capture_trusted() -> bool:
    """호스트 전용 CA가 현재 사용자 신뢰 저장소에 등록돼 있는지. 비 Windows·조회 실패 시 False.

    gfl2_winsys.is_trusted는 crypt32 직접 조회라 프로세스와 무관하며, 정본 상태를 바꾸지 않는다.
    """
    try:
        return gfl2_winsys.is_trusted(_gfl2_ca_der())
    except Exception:
        return False


def attach_gfl2_capture_trusted(accounts: list[dict]) -> None:
    """소녀전선2 계정 응답에만 CA 신뢰 상태(capture_trusted)를 붙인다. OS 조회는 1회로 묶는다."""
    if not any(account.get("game") == "gfl2" for account in accounts):
        return
    trusted = gfl2_capture_trusted()
    for account in accounts:
        if account.get("game") == "gfl2":
            account["capture_trusted"] = trusted


def create_gacha_history_router(get_db) -> APIRouter:
    router = APIRouter(prefix="/api/gacha-history")

    @router.post("/catalog")
    def register_item(payload: Any = Body(None)):
        if not isinstance(payload, dict) or payload.keys() != {"game", "item_id"}:
            raise HTTPException(400, "게임과 품목 ID만 지정하세요.")
        try:
            return register_catalog_item(payload["game"], payload["item_id"])
        except ValueError:
            raise HTTPException(400, "게임과 품목 ID를 확인하세요.") from None
        except LookupError:
            raise HTTPException(502, "공개 도감에서 품목을 확인하지 못했습니다.") from None
        except OSError:
            raise HTTPException(500, "도감 품목을 저장하지 못했습니다.") from None

    @router.get("/targets")
    def get_targets(db=Depends(get_db)):
        try:
            return crud.get_gacha_history_targets(db)
        except SQLAlchemyError:
            raise HTTPException(500, "가챠 수집 대상을 조회하지 못했습니다.") from None

    @router.get("/active/{game}")
    def get_active_target(game: str, db=Depends(get_db)):
        try:
            return crud.get_active_gacha_target(db, game)
        except ValueError:
            raise HTTPException(422, "지원하지 않는 게임입니다.") from None
        except SQLAlchemyError:
            raise HTTPException(500, "실행 중인 가챠 수집 대상을 조회하지 못했습니다.") from None

    private = {"Cache-Control": "no-store"}

    def require_dashboard_origin(request: Request) -> None:
        # 전용 브라우저·호스트 보안 설정 변경은 호스트 대시보드와 같은 출처에서만 허용한다.
        local = {"127.0.0.1", "::1", "localhost"}
        client = request.client.host if request.client else None
        if (client not in local | {"testclient"}
                or not (request.url.hostname in local or (client == "testclient" and request.url.hostname == "testserver"))
                or any(origin != f"{request.url.scheme}://{request.url.netloc}"
                       for origin in request.headers.getlist("origin"))
                or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"):
            raise HTTPException(403, "호스트 대시보드에서만 실행할 수 있습니다.", headers=private)

    @router.post("/target")
    def set_target(request: Request, payload: Any = Body(...), db=Depends(get_db)):
        # 대시보드는 같은 출처에서, 로컬 CLI는 Origin 없이 루프백에서 호출한다.
        require_dashboard_origin(request)
        if not isinstance(payload, dict) or payload.keys() not in ({"game"}, {"game", "server", "uid"}):
            raise HTTPException(422, "등록할 게임과 서버·계정 또는 해제할 게임을 지정하세요.")
        try:
            target = None if "uid" not in payload else {"server": payload["server"], "uid": payload["uid"]}
            return crud.set_gacha_history_target(db, payload["game"], target)
        except ValueError:
            raise HTTPException(422, "게임과 서버, 계정을 확인하세요.") from None
        except SQLAlchemyError:
            raise HTTPException(500, "가챠 수집 대상을 저장하지 못했습니다.") from None

    @router.get("")
    def get_history(game: str, server: str, uid: str, db=Depends(get_db)):
        try:
            return crud.get_gacha_history(db, game=game, server=server, uid=uid)
        except ValueError:
            raise HTTPException(422, "게임과 서버, 계정을 확인하세요.") from None
        except SQLAlchemyError:
            raise HTTPException(500, "가챠 기록을 조회하지 못했습니다.") from None

    @router.post("/records")
    def read_records(payload: Any = Body(None), db=Depends(get_db)):
        """로컬 복원 파일을 만들 때 UID를 URL에 남기지 않고 한 계정의 기록만 조회한다."""
        headers = {"Cache-Control": "no-store"}
        try:
            if (not isinstance(payload, dict) or payload.keys() != {"game", "server", "uid"}
                    or payload["game"] not in ("wuwa", "zzz")):
                raise ValueError
            return JSONResponse(crud.get_gacha_history(db, **payload), headers=headers)
        except ValueError:
            raise HTTPException(422, "게임과 서버, 계정을 확인하세요.", headers=headers) from None
        except SQLAlchemyError:
            raise HTTPException(500, "가챠 기록을 조회하지 못했습니다.", headers=headers) from None

    def stardb_result(payload, db, *, export):
        headers = {"Cache-Control": "no-store"}
        fields = {"game", "server", "uid", "data"}
        try:
            if (not isinstance(payload, dict) or not fields <= payload.keys() <= fields | {"confirm_server", "format"}
                    or payload["game"] != "zzz" or type(payload.get("confirm_server", False)) is not bool):
                raise ValueError
            history = crud.get_gacha_history(db, game="zzz", server=payload["server"], uid=payload["uid"])
            summary, candidates = prepare_stardb(
                history, payload["data"], confirm_server=payload.get("confirm_server", False),
                format=payload.get("format", "uigf"),
            )
            if not export:
                return JSONResponse(summary, headers=headers)
            data = stardb_submission(candidates) if candidates else None
            return JSONResponse({"summary": summary, "data": data}, headers=headers)
        except (ValueError, RecursionError, OverflowError):
            raise HTTPException(422, "젠존제 계정과 StarDB 내보내기 파일을 확인하세요.", headers=headers) from None
        except SQLAlchemyError:
            raise HTTPException(500, "가챠 기록을 조회하지 못했습니다.", headers=headers) from None

    @router.post("/stardb/preview")
    def preview_stardb(payload: Any = Body(None), db=Depends(get_db)):
        """한 계정의 저장 이력과 파일을 대조하고 집계만 반환한다."""
        return stardb_result(payload, db, export=False)

    @router.post("/stardb/export")
    def export_stardb(payload: Any = Body(None), db=Depends(get_db)):
        """동일한 시점의 대조 결과와 선택한 형식의 제출 자료를 반환한다."""
        return stardb_result(payload, db, export=True)

    def submit(request, db, payload, action, *, site=None):
        # 자동 검증 오류에 계정이나 원본 백업이 포함되지 않도록 입력 전체를 돌려주지 않는다.
        if not isinstance(payload, dict):
            raise HTTPException(422, "기록을 객체로 지정하세요.")
        fields = {"game", "server", "uid", "data"}
        if action == "import":
            fields.add("expected")
            if not isinstance(payload.get("expected"), dict):
                raise HTTPException(422, "확인한 미리보기 결과가 필요합니다.")
        if action == "collect":
            fields.update({"process_id", "session_id", "runtime_token"})
        if action in ("preview", "import") and "confirm_server" in payload:
            fields.add("confirm_server")
        if payload.keys() != fields:
            raise HTTPException(422, "게임과 서버, 계정, 기록을 지정하세요.")
        try:
            if action == "save":
                result = crud.save_gacha_history(db, **payload)
            elif action == "collect":
                result = crud.collect_gacha_history(db, **payload)
            else:
                result = crud.import_gacha_history(db, **payload, site=site)
        except crud.GachaHistoryConflict:
            raise HTTPException(409, "기록이 충돌하거나 대상 또는 미리보기가 변경되어 저장하지 않았습니다.") from None
        except ValueError:
            raise HTTPException(422, "가챠 기록의 형식과 대상 계정을 확인하세요.") from None
        except SQLAlchemyError:
            raise HTTPException(500, "가챠 기록을 저장하지 못했습니다.") from None
        if result.get("inserted", 0) > 0:
            wake_catalog_sync(request)
        return result

    @router.post("")
    def save_history(request: Request, payload: Any = Body(...), db=Depends(get_db)):
        return submit(request, db, payload, "save")

    @router.post("/preview")
    def preview_history(request: Request, payload: Any = Body(...), db=Depends(get_db)):
        return submit(request, db, payload, "preview")

    @router.post("/import")
    def import_history(request: Request, payload: Any = Body(...), db=Depends(get_db)):
        return submit(request, db, payload, "import")

    def dashboard_transfer(request, db, payload, game, action):
        headers = {"Cache-Control": "no-store"}
        fields = {"server", "uid_masked", "backup"}
        if game == "zzz":
            fields.add("site")
        if action == "import":
            fields.add("expected")
        try:
            if (not isinstance(payload, dict) or not fields <= payload.keys() <= fields | {"confirm_server"}
                    or not all(isinstance(payload[k], str) for k in ("server", "uid_masked", "backup"))
                    or type(payload.get("confirm_server", False)) is not bool):
                raise ValueError
            site = payload.get("site")
            if game == "zzz" and site not in ("stardb", "rngmoe"):
                raise ValueError
            text = payload["backup"]
            if len(text.encode("utf-8")) > MAX_BACKUP_BYTES:
                raise ValueError
            data = parse_backup_json(text.removeprefix("\ufeff"))
            server = payload["server"]
            uid = crud.get_dashboard_gacha_uid(db, game=game, server=server, uid_masked=payload["uid_masked"])
            owner = {"game": game, "server": server, "uid": uid}
            if game == "wuwa":
                check_wuwatracker(data, **owner)
            confirmed = payload.get("confirm_server", False)
            if action == "export":
                history = crud.get_gacha_history(db, **owner)
                if site == "stardb":
                    summary, candidates = prepare_stardb(history, data, confirm_server=confirmed, format="rng")
                    merged = stardb_submission(candidates) if candidates else None
                elif site == "rngmoe":
                    summary, merged = prepare_rngmoe(history, data, load_config=_rngmoe_config)
                else:
                    summary, merged = prepare_wuwatracker(history, data, confirm_server=confirmed)
                # 브라우저에서 숫자 식별자를 다시 해석하지 않도록 완성한 JSON을 문자열로 준다.
                backup = None if merged is None else json.dumps(
                    merged, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
                )
                return JSONResponse({"summary": summary, "backup": backup}, headers=headers)

            source = {**owner, "data": data, "confirm_server": confirmed}
            if action == "import":
                expected = payload["expected"]
                if not isinstance(expected, dict) or "uid" in expected:
                    raise ValueError
                source["expected"] = {**expected, "uid": uid}
            result = submit(request, db, source, action, site=site)
            del result["uid"]
            return JSONResponse(result, headers=headers)
        except HTTPException as exc:
            exc.headers = headers
            raise
        except (ValueError, RecursionError, OverflowError):
            detail = ("선택한 명조 계정과 WuWa Tracker 뽑기 백업을 확인하세요." if game == "wuwa"
                      else "선택한 젠존제 계정과 사이트의 내보내기 파일을 확인하세요.")
            raise HTTPException(422, detail, headers=headers) from None
        except SQLAlchemyError:
            raise HTTPException(500, "가챠 기록을 조회하지 못했습니다.", headers=headers) from None

    @router.post("/wuwatracker/preview")
    def preview_wuwatracker(request: Request, payload: Any = Body(None), db=Depends(get_db)):
        return dashboard_transfer(request, db, payload, "wuwa", "preview")

    @router.post("/wuwatracker/import")
    def import_wuwatracker(request: Request, payload: Any = Body(None), db=Depends(get_db)):
        return dashboard_transfer(request, db, payload, "wuwa", "import")

    @router.post("/wuwatracker/export")
    def export_wuwatracker(request: Request, payload: Any = Body(None), db=Depends(get_db)):
        return dashboard_transfer(request, db, payload, "wuwa", "export")

    @router.post("/zzz/preview")
    def preview_zzz(request: Request, payload: Any = Body(None), db=Depends(get_db)):
        return dashboard_transfer(request, db, payload, "zzz", "preview")

    @router.post("/zzz/import")
    def import_zzz(request: Request, payload: Any = Body(None), db=Depends(get_db)):
        return dashboard_transfer(request, db, payload, "zzz", "import")

    @router.post("/zzz/export")
    def export_zzz(request: Request, payload: Any = Body(None), db=Depends(get_db)):
        return dashboard_transfer(request, db, payload, "zzz", "export")

    async def browser_request(request: Request):
        require_dashboard_origin(request)
        try:
            if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
                raise ValueError
            return parse_backup_json((await request.body()).decode("utf-8"))
        except (ValueError, RecursionError):
            raise HTTPException(422, "연결 또는 동기화 요청 형식을 확인하세요.", headers=private) from None

    def run_browser(request, payload, *, game, setup, db=None):
        from src.services import gacha_firefox

        try:
            fields = set() if setup else {"direction", "server", "uid_masked"}
            if game == "zzz":
                fields.add("site")
                if payload.get("site") not in ("stardb", "rngmoe"):
                    raise ValueError
                if not setup and "confirm_server" in payload:
                    if type(payload["confirm_server"]) is not bool:
                        raise ValueError
                    fields.add("confirm_server")
            elif not setup and payload == {"direction": "import"}:
                fields = {"direction"}  # EXILIUM의 첫 가져오기는 계정을 생략할 수 있다.
            if (payload.keys() != fields
                    or not setup and payload["direction"] not in ("import", "export")
                    or not all(isinstance(payload[k], str) and payload[k].strip() for k in fields - {"confirm_server"})):
                raise ValueError
            session = (gacha_firefox.zzz_browser(payload["site"], setup=setup) if game == "zzz"
                       else gacha_firefox.exilium_browser(setup=setup))
            with session as browser:
                if setup:
                    result = {"connected": True}
                else:
                    if game == "zzz":
                        result = sync_zzz(db, browser, **payload, load_config=_rngmoe_config)
                    else:
                        result = sync_exilium(db, browser, **payload)
                    if payload["direction"] == "import" and result["changed"]:
                        wake_catalog_sync(request)
            return JSONResponse(result, headers=private)
        except HTTPException as exc:
            exc.headers = private
            raise
        except BlockingIOError:
            raise HTTPException(409, "전용 Firefox에서 연결이나 동기화가 진행 중입니다.", headers=private) from None
        except crud.GachaHistoryConflict:
            detail = ("서버 확인이 필요하거나 기록이 바뀌어 동기화하지 않았습니다." if game == "zzz"
                      else "기록이 바뀌었거나 발주 순서를 확인할 수 없습니다.")
            raise HTTPException(409, detail, headers=private) from None
        except (ValueError, ArithmeticError, RecursionError):
            detail = "선택한 사이트와 젠존제 계정·기록을 확인하세요." if game == "zzz" else "EXILIUM 계정과 발주 기록을 확인하세요."
            raise HTTPException(422, detail, headers=private) from None
        except (FileNotFoundError, SQLAlchemyError):
            raise HTTPException(503, "호스트의 전용 Firefox 연결과 기록 저장소를 확인하세요.", headers=private) from None
        except (LookupError, OSError):
            raise HTTPException(502, "처리 결과를 확인할 수 없습니다. 다시 시도하기 전에 사이트 연결과 양쪽 기록을 확인하세요.",
                                headers=private) from None

    @router.post("/zzz/connect")
    def connect_zzz(request: Request, payload=Depends(browser_request)):
        return run_browser(request, payload, game="zzz", setup=True)

    @router.post("/zzz/sync")
    def sync_zzz_history(request: Request, payload=Depends(browser_request), db=Depends(get_db)):
        return run_browser(request, payload, game="zzz", setup=False, db=db)

    @router.post("/exilium/connect")
    def connect_exilium(request: Request, payload=Depends(browser_request)):
        return run_browser(request, payload, game="gfl2", setup=True)

    @router.post("/exilium/sync")
    def sync_exilium_history(request: Request, payload=Depends(browser_request), db=Depends(get_db)):
        return run_browser(request, payload, game="gfl2", setup=False, db=db)

    @router.post("/gfl2/trust-capture")
    def trust_gfl2_capture(request: Request):
        """사용자가 대시보드에서 확정했을 때만 호스트 전용 CA를 신뢰 등록한다(Windows 확인창).

        자동 경로(스케줄러·시작)에서는 호출하지 않는다. 게임사 조회는 시작하지 않는다.
        토큰·키·경로는 응답·로그에 넣지 않는다. 비 Windows는 supported=False로만 알린다.
        """
        require_dashboard_origin(request)
        try:
            der = _gfl2_ca_der()
        except Exception:
            # 인증서 준비 실패. 원인에 경로가 포함될 수 있어 응답에는 담지 않는다.
            return JSONResponse({"trusted": False, "supported": True}, headers=private)
        ca_dir = _gfl2_ca_dir()
        try:
            # critical NameConstraints를 쓰던 이전 CA를 먼저 해제한다(Windows 확인창이 뜰 수 있다).
            legacy_cleared = _uninstall_legacy_gfl2_ca(ca_dir)
            trusted = bool(gfl2_winsys.install_ca(der))
            if trusted and legacy_cleared:
                # 해제하지 못한 이전 CA는 다음 확정 때 다시 해제할 수 있도록 파일을 남긴다.
                try:
                    gfl2_cert.remove_legacy_ca_files(ca_dir)
                except OSError:
                    logging.getLogger(__name__).warning("이전 소녀전선2 CA 파일을 지우지 못했습니다.")
            return JSONResponse({"trusted": trusted, "supported": True}, headers=private)
        except WinSysUnsupportedError:
            return JSONResponse({"trusted": False, "supported": False}, headers=private)
        except Exception:
            return JSONResponse({"trusted": False, "supported": True}, headers=private)

    @router.post("/collect")
    def collect_history(request: Request, payload: Any = Body(...), db=Depends(get_db)):
        return submit(request, db, payload, "collect")

    return router
