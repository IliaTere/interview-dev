from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StrictInt, StrictStr, StringConstraints, field_validator

from db import database_enabled
from services.accounts import SESSION_COOKIE, AccountService
from services.chat import ChatService, ChatServiceError, GenerationResult
from services.memory import (
    MAX_MEMORY_LIMIT,
    MIN_MEMORY_LIMIT,
    MemoryMetadata,
    MemoryState,
    memory_suffix,
    prepare_context,
    validate_alternating_history,
)
from services.model_router import ModelMode


class ChatMessage(BaseModel):
    role: Literal['user', 'assistant']
    content: StrictStr

    @field_validator('content')
    @classmethod
    def validate_content(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError('Текст сообщения не может быть пустым.')
        return stripped


class MemoryStatePayload(BaseModel):
    summary: Annotated[str, StringConstraints(max_length=1600, pattern=r'^[^\x00]*$')] = ''
    revision: StrictInt = Field(default=0, ge=0)


class MemoryMetadataPayload(BaseModel):
    mode: str
    estimated_tokens: int
    retained_messages: int
    summarized_turns: int
    summary_revision: int
    summary: str | None = None
    summary_updated: bool = False
    summary_model: str | None = None
    summary_latency_ms: int = 0
    summary_prompt_tokens: int | None = None
    summary_completion_tokens: int | None = None


class GenerationMetadata(BaseModel):
    model: str
    model_mode: ModelMode
    route_reason: str
    is_fallback: bool = False
    latency_ms: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    memory: MemoryMetadataPayload


class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    memory_limit: StrictInt | None = Field(default=None, ge=MIN_MEMORY_LIMIT, le=MAX_MEMORY_LIMIT)
    memory: MemoryStatePayload | None = None
    model_mode: ModelMode = 'auto'

    @field_validator('messages')
    @classmethod
    def validate_messages(cls, value: list[ChatMessage]) -> list[ChatMessage]:
        if len(value) == 0:
            raise ValueError('История сообщений не может быть пустой.')
        try:
            validate_alternating_history(
                [{'role': item.role, 'content': item.content} for item in value]
            )
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        return value


class ChatResponse(BaseModel):
    message: ChatMessage
    meta: GenerationMetadata


router = APIRouter(prefix='/api', tags=['chat'])


def get_chat_service() -> ChatService:
    try:
        return ChatService()
    except ValueError as exc:
        raise ChatServiceError(500, 'configuration_error', str(exc)) from exc


def generation_metadata(
    result: GenerationResult, memory: MemoryMetadata, *, include_summary: bool = True
) -> GenerationMetadata:
    return GenerationMetadata.model_validate(
        result.as_dict(memory, include_summary=include_summary)
    )


@router.post('/chat', response_model=ChatResponse)
async def create_chat_reply(
    payload: ChatRequest,
    request: Request,
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> ChatResponse:
    if database_enabled():
        accounts = await request.state.dishka_container.get(AccountService)
        await accounts.current_user(request.cookies.get(SESSION_COOKIE))
    history = [{'role': item.role, 'content': item.content} for item in payload.messages]
    state = MemoryState(
        summary=payload.memory.summary if payload.memory else '',
        revision=payload.memory.revision if payload.memory else 0,
    )
    try:
        context_history = (
            memory_suffix(history, state.revision) if payload.memory_limit is None else history
        )
        prepared = await prepare_context(
            context_history,
            memory_limit=payload.memory_limit,
            state=state,
            summarizer=service,
            token_budget=service.settings.context_token_budget,
            recent_turns=service.settings.context_recent_turns,
            summary_batch=service.settings.summary_batch,
        )
    except ValueError as exc:
        raise ChatServiceError(422, 'invalid_memory_state', str(exc)) from exc
    result = await service.generate_reply(prepared.messages, model_mode=payload.model_mode)
    return ChatResponse(
        message=ChatMessage(role='assistant', content=result.content),
        meta=generation_metadata(result, prepared.metadata),
    )
