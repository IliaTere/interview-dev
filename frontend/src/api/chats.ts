import type { ChatMessage, GenerationMetadata, ModelMode } from './chat';
import { apiRequest, jsonRequest } from './http';

export interface ChatSummary {
  id: string;
  title: string;
  revision: number;
  updated_at: string;
}

export interface SavedMessage extends ChatMessage {
  id: string;
  meta?: GenerationMetadata;
}

export interface ChatDetail {
  chat: ChatSummary;
  messages: SavedMessage[];
}

export const savedChats = {
  list: () => apiRequest<ChatSummary[]>('/api/chats'),
  create: (id: string) => apiRequest<ChatSummary>('/api/chats', jsonRequest('POST', { id })),
  get: (id: string) => apiRequest<ChatDetail>(`/api/chats/${id}`),
  rename: (id: string, title: string) =>
    apiRequest<ChatSummary>(`/api/chats/${id}`, jsonRequest('PATCH', { title })),
  delete: (id: string) => apiRequest<void>(`/api/chats/${id}`, { method: 'DELETE' }),
  send: (
    chatId: string,
    id: string,
    content: string,
    memoryLimit?: number,
    modelMode: ModelMode = 'auto',
  ) => {
    const body = {
      id,
      content,
      model_mode: modelMode,
      ...(memoryLimit !== undefined ? { memory_limit: memoryLimit } : {}),
    };
    return apiRequest<ChatDetail>(
      `/api/chats/${chatId}/messages`,
      jsonRequest('POST', body),
    );
  },
};
