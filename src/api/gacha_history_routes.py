"""게임에 접속하지 않고 선택한 계정의 가챠 기록을 저장하고 조회한다."""

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError

from src.data import crud


def create_gacha_history_router(get_db) -> APIRouter:
    router = APIRouter(prefix="/api/gacha-history")

    @router.get("")
    def get_history(game: str, server: str, uid: str, db=Depends(get_db)):
        try:
            return crud.get_gacha_history(db, game=game, server=server, uid=uid)
        except ValueError:
            raise HTTPException(422, "게임과 서버, 계정을 확인하세요.") from None
        except SQLAlchemyError:
            raise HTTPException(500, "가챠 기록을 조회하지 못했습니다.") from None

    @router.post("")
    def save_history(payload: Any = Body(...), db=Depends(get_db)):
        # 자동 검증 오류에 계정이나 원본 백업이 포함되지 않도록 입력 전체를 돌려주지 않는다.
        if not isinstance(payload, dict) or payload.keys() != {"game", "server", "uid", "data"}:
            raise HTTPException(422, "게임과 서버, 계정, 기록을 지정하세요.")
        try:
            return crud.save_gacha_history(db, **payload)
        except crud.GachaHistoryConflict:
            raise HTTPException(409, "기존 기록과 일치하지 않아 저장하지 않았습니다.") from None
        except ValueError:
            raise HTTPException(422, "가챠 기록의 형식과 대상 계정을 확인하세요.") from None
        except SQLAlchemyError:
            raise HTTPException(500, "가챠 기록을 저장하지 못했습니다.") from None

    return router
