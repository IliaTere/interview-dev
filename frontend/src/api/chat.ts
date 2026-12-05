import { apiRequest, ChatApiError } from './http';

export type ChatRole = 'user' | 'assistant';
export type ModelMode = 'auto' | 'default';
export type MemoryMode = 'auto' | 'manual';

export interface ChatMessage {
  role: ChatRole;
  content: string;
}

export interface MemoryState {
  summary: string;
  revision: number;
}

export interface MemoryMetadata {
  mode: MemoryMode;
  estimated_tokens: number;
  retained_messages: number;
  summarized_turns: number;
  summary_revision: number;
  summary?: string;
  summary_updated?: boolean;
  summary_model?: string;
  summary_latency_ms?: number;
  summary_prompt_tokens?: number;
  summary_completion_tokens?: number;
}

export interface GenerationMetadata {
  model: string;
  model_mode: ModelMode;
  route_reason: string;
  latency_ms: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  memory: MemoryMetadata;
}

export interface ChatRequestPayload {
  messages: ChatMessage[];
  memory_limit?: number;
  memory?: MemoryState;
  model_mode?: ModelMode;
}

export interface ChatResponsePayload {
  message: ChatMessage;
  meta: GenerationMetadata;
}

export async function sendChatTurn(
  messages: ChatMessage[],
  memoryLimit?: number,
  memory?: MemoryState,
  modelMode: ModelMode = 'auto',
): Promise<ChatResponsePayload> {
  const payload: ChatRequestPayload = { messages, model_mode: modelMode };
  if (memoryLimit !== undefined) payload.memory_limit = memoryLimit;
  if (memory !== undefined) payload.memory = memory;
  const parsed = await apiRequest<Partial<ChatResponsePayload> | null>('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const reply = parsed?.message;
  if (
    !reply ||
    reply.role !== 'assistant' ||
    typeof reply.content !== 'string' ||
    !reply.content.trim() ||
    !parsed?.meta ||
    typeof parsed.meta.model !== 'string' ||
    !parsed.meta.memory
  ) {
    throw new ChatApiError('Получен некорректный ответ от сервера.');
  }

  return parsed as ChatResponsePayload;
}

export async function sendChatMessage(
  messages: ChatMessage[],
  memoryLimit?: number,
): Promise<ChatMessage> {
  const response = await sendChatTurn(messages, memoryLimit);
  return response.message;
}
