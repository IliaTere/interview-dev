import type { ChatMessage } from './chat';
import { apiRequest, jsonRequest } from './http';

export interface ChatSummary {
  id: string;
  title: string;
  updated_at: string;
}

export type Rating = 1 | -1 | null;

export interface SavedMessage extends ChatMessage {
  id: string;
  turn_id: string;
  /** Set only for answers. */
  rating: Rating;
}

export interface ChatDetail {
  chat: ChatSummary;
  messages: SavedMessage[];
}

/** Only the new turn: a gap in `position` means another tab has added turns in between. */
export interface SentTurn {
  chat: ChatSummary;
  position: number;
  messages: SavedMessage[];
}

export const savedChats = {
  list: () => apiRequest<ChatSummary[]>('/api/chats'),
  create: (id: string) => apiRequest<ChatSummary>('/api/chats', jsonRequest('POST', { id })),
  get: (id: string) => apiRequest<ChatDetail>(`/api/chats/${id}`),
  rename: (id: string, title: string) =>
    apiRequest<ChatSummary>(`/api/chats/${id}`, jsonRequest('PATCH', { title })),
  delete: (id: string) => apiRequest<void>(`/api/chats/${id}`, { method: 'DELETE' }),
  send: (chatId: string, id: string, content: string) =>
    apiRequest<SentTurn>(`/api/chats/${chatId}/messages`, jsonRequest('POST', { id, content })),
  rate: (chatId: string, turnId: string, rating: Rating) =>
    apiRequest<void>(`/api/chats/${chatId}/turns/${turnId}/rating`, jsonRequest('PUT', { rating })),
};
