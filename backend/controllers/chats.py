from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from dishka.integrations.fastapi import DishkaRoute, FromDishka
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from controllers.chat import MAX_MESSAGE_CHARS, ChatMessage, get_chat_service
from models import Chat, ChatTurn
from services.accounts import SESSION_COOKIE, AccountService
from services.chat import ChatService
from services.chat_storage import ChatStorage
from services.conversation import ConversationService

router = APIRouter(prefix='/api/chats', tags=['chats'], route_class=DishkaRoute)


async def get_owner(request: Request) -> UUID:
    accounts = await request.state.dishka_container.get(AccountService)
    return (await accounts.current_user(request.cookies.get(SESSION_COOKIE))).id


Owner = Annotated[UUID, Depends(get_owner)]


class ChatSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    updated_at: datetime


class SavedMessage(ChatMessage):
    id: str
    turn_id: UUID
    rating: int | None = None


class ChatDetail(BaseModel):
    chat: ChatSummary
    messages: list[SavedMessage]


class SentTurn(BaseModel):
    """Only the new turn; a gap in `position` tells the client to reload the chat."""

    chat: ChatSummary
    position: int
    messages: list[SavedMessage]


class NewChat(BaseModel):
    id: UUID = Field(default_factory=uuid4)


class RateTurn(BaseModel):
    rating: Literal[1, -1] | None


class RenameChat(BaseModel):
    title: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=80, pattern=r'^[^\x00]+$'
        ),
    ]


class SendTurn(BaseModel):
    id: UUID
    content: Annotated[
        str,
        StringConstraints(
            strict=True,
            strip_whitespace=True,
            min_length=1,
            max_length=MAX_MESSAGE_CHARS,
            pattern=r'^[^\x00]+$',
        ),
    ]


def _turn_messages(turn: ChatTurn) -> list[SavedMessage]:
    return [
        SavedMessage(
            id=f'{turn.id}-user', turn_id=turn.id, role='user', content=turn.user_content
        ),
        SavedMessage(
            id=f'{turn.id}-assistant',
            turn_id=turn.id,
            role='assistant',
            content=turn.assistant_content,
            rating=turn.rating,
        ),
    ]


def _detail(chat: Chat, turns: list[ChatTurn]) -> ChatDetail:
    messages = [message for turn in turns for message in _turn_messages(turn)]
    return ChatDetail(chat=ChatSummary.model_validate(chat), messages=messages)


@router.get('')
async def list_chats(owner: Owner, storage: FromDishka[ChatStorage]) -> list[ChatSummary]:
    return [ChatSummary.model_validate(chat) for chat in await storage.list_chats(owner)]


@router.post('', status_code=201)
async def create_chat(
    payload: NewChat,
    owner: Owner,
    storage: FromDishka[ChatStorage],
) -> ChatSummary:
    return ChatSummary.model_validate(await storage.create(owner, payload.id))


@router.get('/{chat_id}')
async def get_chat(
    chat_id: UUID,
    owner: Owner,
    storage: FromDishka[ChatStorage],
) -> ChatDetail:
    return _detail(*await storage.get(owner, chat_id))


@router.patch('/{chat_id}')
async def rename_chat(
    chat_id: UUID,
    payload: RenameChat,
    owner: Owner,
    storage: FromDishka[ChatStorage],
) -> ChatSummary:
    return ChatSummary.model_validate(await storage.rename(owner, chat_id, payload.title))


@router.delete('/{chat_id}', status_code=204)
async def delete_chat(chat_id: UUID, owner: Owner, storage: FromDishka[ChatStorage]) -> Response:
    await storage.delete(owner, chat_id)
    return Response(status_code=204)


@router.post('/{chat_id}/messages')
async def send_message(
    chat_id: UUID,
    payload: SendTurn,
    owner: Owner,
    conversations: FromDishka[ConversationService],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> SentTurn:
    chat, turn = await conversations.send(owner, chat_id, payload.id, payload.content, service)
    return SentTurn(
        chat=ChatSummary.model_validate(chat),
        position=turn.position,
        messages=_turn_messages(turn),
    )


@router.put('/{chat_id}/turns/{turn_id}/rating', status_code=204)
async def rate_turn(
    chat_id: UUID,
    turn_id: UUID,
    payload: RateTurn,
    owner: Owner,
    storage: FromDishka[ChatStorage],
) -> Response:
    await storage.rate(owner, chat_id, turn_id, payload.rating)
    return Response(status_code=204)
