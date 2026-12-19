from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app import db
from app.services.fish import chat
from app.session import current_player

router = APIRouter(prefix="/api/fish")


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=500)


@router.post("/chat")
def fish_chat(payload: ChatIn, request: Request):
    message = payload.message.strip()
    if not message:
        raise HTTPException(422, "message 不能为空")
    with db.engine().connect() as conn:
        player = current_player(request, conn)
    return {"reply": chat(message, player)}
