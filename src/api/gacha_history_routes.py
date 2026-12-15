"""로컬 호스트의 가챠 수집 대상과 이력을 관리한다. 게임사 조회는 시작하지 않는다."""

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from src.core.gacha_catalog import register_catalog_item
from src.data import crud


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

    @router.post("/target")
    def set_target(payload: Any = Body(...), db=Depends(get_db)):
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

    def submit(db, payload, action):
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
                return crud.save_gacha_history(db, **payload)
            if action == "collect":
                return crud.collect_gacha_history(db, **payload)
            return crud.import_gacha_history(db, **payload)
        except crud.GachaHistoryConflict:
            raise HTTPException(409, "기록이 충돌하거나 대상 또는 미리보기가 변경되어 저장하지 않았습니다.") from None
        except ValueError:
            raise HTTPException(422, "가챠 기록의 형식과 대상 계정을 확인하세요.") from None
        except SQLAlchemyError:
            raise HTTPException(500, "가챠 기록을 저장하지 못했습니다.") from None

    @router.post("")
    def save_history(payload: Any = Body(...), db=Depends(get_db)):
        return submit(db, payload, "save")

    @router.post("/preview")
    def preview_history(payload: Any = Body(...), db=Depends(get_db)):
        return submit(db, payload, "preview")

    @router.post("/import")
    def import_history(payload: Any = Body(...), db=Depends(get_db)):
        return submit(db, payload, "import")

    @router.post("/collect")
    def collect_history(payload: Any = Body(...), db=Depends(get_db)):
        return submit(db, payload, "collect")

    return router
