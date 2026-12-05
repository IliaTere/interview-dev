import { makeAutoObservable, runInAction } from 'mobx';

import { ChatApiError, sendChatTurn } from '@/api';
import type {
  ChatMessage,
  ChatResponsePayload,
  GenerationMetadata,
  MemoryMetadata,
  MemoryMode,
  MemoryState,
  ModelMode,
} from '@/api';
import type { ChatDetail, ChatSummary, Rating, SentTurn, savedChats } from '@/api/chats';

export interface UiChatMessage extends ChatMessage {
  id: string;
  turn_id?: string;
  rating?: Rating;
  meta?: GenerationMetadata;
}

export type SendChatFn = (
  messages: ChatMessage[],
  memoryLimit?: number,
  memory?: MemoryState,
  modelMode?: ModelMode,
) => Promise<ChatMessage | ChatResponsePayload>;

export const MIN_MEMORY_LIMIT = 1;
export const MAX_MEMORY_LIMIT = 20;
export const DEFAULT_MEMORY_LIMIT = 10;
const MEMORY_LIMIT_STORAGE_KEY = 'interview-chat:memory-limit';
const MEMORY_MODE_STORAGE_KEY = 'interview-chat:memory-mode';

function clampMemoryLimit(value: number): number {
  if (!Number.isFinite(value)) return DEFAULT_MEMORY_LIMIT;
  return Math.min(MAX_MEMORY_LIMIT, Math.max(MIN_MEMORY_LIMIT, Math.round(value)));
}

export class ChatStore {
  messages: UiChatMessage[] = [];
  pendingMessage: UiChatMessage | null = null;
  input = '';
  memoryLimit = DEFAULT_MEMORY_LIMIT;
  memoryMode: MemoryMode = 'auto';
  modelMode: ModelMode = 'auto';
  memoryState: MemoryState = { summary: '', revision: 0 };
  isLoading = false;
  isNavigating = false;
  error: string | null = null;
  navigationError: string | null = null;
  ratingError: string | null = null;
  chats: ChatSummary[] = [];
  activeChatId: string | null = null;

  private sequence = 0;
  private draftId: string | null = null;
  private failedTurn: { id: string; content: string } | null = null;
  private readonly ratingsInFlight = new Set<string>();

  constructor(
    private readonly sendChat: SendChatFn = sendChatTurn,
    private readonly storage?: typeof savedChats,
    private readonly onUnauthorized?: () => void,
  ) {
    makeAutoObservable<ChatStore, 'sendChat' | 'storage' | 'onUnauthorized' | 'sequence'>(
      this,
      { sendChat: false, storage: false, onUnauthorized: false, sequence: false },
      { autoBind: true },
    );
  }

  get visibleMessages(): UiChatMessage[] {
    return this.pendingMessage ? [...this.messages, this.pendingMessage] : this.messages;
  }

  get busy(): boolean {
    return this.isLoading || this.isNavigating;
  }

  get canSubmit(): boolean {
    return !this.busy && this.input.trim().length > 0;
  }

  get memoryWindowStartIndex(): number {
    if (this.memoryMode === 'auto') return 0;
    const visible = this.visibleMessages;
    if (visible.length === 0) return 0;
    const retained = this.pendingMessage ? this.memoryLimit : Math.max(0, this.memoryLimit - 1);
    const start = Math.max(0, visible.length - retained);
    return visible[start]?.role === 'assistant' ? start + 1 : start;
  }

  get retainedHistoryCount(): number {
    if (this.memoryMode === 'auto') return 0;
    return Math.max(0, this.messages.length - this.memoryWindowStartIndex);
  }

  get lastMemoryMetadata(): MemoryMetadata | null {
    for (let index = this.messages.length - 1; index >= 0; index -= 1) {
      const memory = this.messages[index].meta?.memory;
      if (memory) return memory;
    }
    return null;
  }

  setInput(value: string): void {
    this.input = value;
  }

  setMemoryLimit(value: number): void {
    const clamped = clampMemoryLimit(value);
    this.memoryLimit = clamped;
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.setItem(MEMORY_LIMIT_STORAGE_KEY, String(clamped));
      } catch {
        // Ignore storage errors (private mode / quota).
      }
    }
  }

  setMemoryMode(mode: MemoryMode): void {
    this.memoryMode = mode;
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.setItem(MEMORY_MODE_STORAGE_KEY, mode);
      } catch {
        // Ignore storage errors.
      }
    }
  }

  setModelMode(mode: ModelMode): void {
    this.modelMode = mode;
  }

  hydrateMemoryLimit(): void {
    if (typeof window === 'undefined') return;
    try {
      const stored = window.localStorage.getItem(MEMORY_LIMIT_STORAGE_KEY);
      if (stored !== null) {
        const parsed = Number.parseInt(stored, 10);
        if (Number.isFinite(parsed)) {
          this.memoryLimit = clampMemoryLimit(parsed);
        }
      }
      const mode = window.localStorage.getItem(MEMORY_MODE_STORAGE_KEY);
      if (mode === 'auto' || mode === 'manual') this.memoryMode = mode;
    } catch {
      // Ignore storage errors.
    }
  }

  async loadChats(): Promise<void> {
    await this.navigate(async (storage) => {
      const chats = await storage.list();
      const active = chats.find((chat) => chat.id === this.activeChatId);
      runInAction(() => {
        this.chats = chats;
        if (this.activeChatId && !active) {
          this.activeChatId = null;
          this.messages = [];
          this.clearDraft();
        }
      });
      const next = active ?? chats[0];
      if (!next || (!active && this.input)) return;
      const detail = await storage.get(next.id);
      runInAction(() => {
        if (active) {
          this.messages = detail.messages;
        } else {
          this.openChat(detail);
        }
      });
    });
  }

  async selectChat(id: string): Promise<void> {
    if (id === this.activeChatId) return;
    await this.navigate(async (storage) => {
      const detail = await storage.get(id);
      runInAction(() => this.openChat(detail));
    });
  }

  startNewChat(): void {
    if (this.busy) return;
    this.clearDraft();
    this.navigationError = null;
    this.activeChatId = null;
    this.messages = [];
  }

  async renameChat(id: string, title: string): Promise<void> {
    await this.navigate(async (storage) => {
      const chat = await storage.rename(id, title);
      runInAction(() => this.updateChat(chat));
    });
  }

  async deleteChat(id: string): Promise<void> {
    await this.navigate(async (storage) => {
      await storage.delete(id);
      runInAction(() => {
        this.chats = this.chats.filter((chat) => chat.id !== id);
        if (id === this.activeChatId) {
          this.clearDraft();
          this.activeChatId = null;
          this.messages = [];
        }
      });
    });
  }

  async sendMessage(): Promise<void> {
    if (!this.canSubmit) return;

    const content = this.input.trim();
    const turnId =
      this.failedTurn?.content === content
        ? this.failedTurn.id
        : this.storage
          ? crypto.randomUUID()
          : this.nextId();
    const userMessage: UiChatMessage = { id: turnId, role: 'user', content };

    this.pendingMessage = userMessage;
    this.input = '';
    this.error = null;
    this.isLoading = true;

    try {
      if (this.storage) {
        const chatId = await this.ensureChat(this.storage);
        const memoryLimit = this.memoryMode === 'manual' ? this.memoryLimit : undefined;
        const sent = await this.storage.send(
          chatId,
          turnId,
          content,
          memoryLimit,
          this.modelMode,
        );
        await this.showSentTurn(this.storage, sent);
      } else {
        const fullHistory = [...this.messages, userMessage];
        const history = fullHistory.map(({ role, content }) => ({ role, content }));
        const memoryLimit = this.memoryMode === 'manual' ? this.memoryLimit : undefined;
        const result = await this.sendChat(
          history,
          memoryLimit,
          this.memoryMode === 'auto' ? this.memoryState : undefined,
          this.modelMode,
        );
        const responseMessage = 'message' in result ? result.message : result;
        const metadata = 'message' in result ? result.meta : undefined;
        runInAction(() => {
          if (metadata?.memory?.summary !== undefined) {
            this.memoryState = {
              summary: metadata.memory.summary,
              revision: metadata.memory.summary_revision,
            };
          }
          this.messages.push(userMessage, {
            ...responseMessage,
            id: this.nextId(),
            meta: metadata,
          });
        });
      }
      runInAction(() => {
        this.failedTurn = null;
      });
    } catch (err) {
      runInAction(() => {
        this.failedTurn = { id: turnId, content };
        this.input = content;
        this.error = this.describeError(err, 'Не удалось получить ответ. Попробуйте ещё раз.');
      });
      if (err instanceof ChatApiError && ['chat_busy', 'chat_changed'].includes(err.code ?? '')) {
        await this.refreshAfterConflict();
      }
    } finally {
      runInAction(() => {
        this.pendingMessage = null;
        this.isLoading = false;
      });
    }
  }

  async rateMessage(messageId: string, value: 1 | -1): Promise<void> {
    const message = this.messages.find((item) => item.id === messageId);
    const chatId = this.activeChatId;
    if (!this.storage || !chatId || !message?.turn_id) return;
    if (this.ratingsInFlight.has(messageId)) return;

    const previous = message.rating ?? null;
    const next = previous === value ? null : value;
    this.ratingsInFlight.add(messageId);
    this.ratingError = null;
    this.setRating(messageId, next);
    try {
      await this.storage.rate(chatId, message.turn_id, next);
    } catch (err) {
      runInAction(() => {
        this.setRating(messageId, previous);
        this.ratingError = this.describeError(err, 'Не удалось сохранить оценку.');
      });
    } finally {
      runInAction(() => {
        this.ratingsInFlight.delete(messageId);
      });
    }
  }

  private setRating(messageId: string, rating: Rating): void {
    this.messages = this.messages.map((item) =>
      item.id === messageId ? { ...item, rating } : item,
    );
  }

  private async showSentTurn(storage: typeof savedChats, sent: SentTurn): Promise<void> {
    const isNext = sent.position === this.messages.length / 2 + 1;
    runInAction(() => {
      this.updateChat(sent.chat);
      if (this.activeChatId === sent.chat.id && isNext) {
        this.messages = [...this.messages, ...sent.messages];
      }
    });
    if (isNext && this.activeChatId === sent.chat.id) return;
    try {
      const detail = await storage.get(sent.chat.id);
      runInAction(() => {
        this.messages = detail.messages;
        this.updateChat(detail.chat);
      });
    } catch (err) {
      runInAction(() => {
        this.navigationError = this.describeError(err, 'Не удалось обновить чат.');
      });
    }
  }

  private async refreshAfterConflict(): Promise<void> {
    if (!this.storage || !this.activeChatId) return;
    try {
      const detail = await this.storage.get(this.activeChatId);
      runInAction(() => {
        this.messages = detail.messages;
        this.updateChat(detail.chat);
      });
    } catch {
      // Сохраняем исходный конфликт; retry повторит проверку ревизии.
    }
  }

  private async ensureChat(storage: typeof savedChats): Promise<string> {
    if (this.activeChatId) return this.activeChatId;
    const id = this.draftId ?? crypto.randomUUID();
    runInAction(() => { this.draftId = id; });
    const chat = await storage.create(id);
    runInAction(() => {
      this.activeChatId = chat.id;
      this.updateChat(chat);
    });
    return chat.id;
  }

  private async navigate(action: (storage: typeof savedChats) => Promise<void>): Promise<void> {
    if (!this.storage || this.busy) return;
    this.isNavigating = true;
    this.navigationError = null;
    try {
      await action(this.storage);
    } catch (err) {
      runInAction(() => {
        this.navigationError = this.describeError(err, 'Не удалось загрузить или изменить чат.');
      });
    } finally {
      runInAction(() => { this.isNavigating = false; });
    }
  }

  private openChat(detail: ChatDetail): void {
    this.clearDraft();
    this.activeChatId = detail.chat.id;
    this.messages = detail.messages;
    this.updateChat(detail.chat);
  }

  private updateChat(chat: ChatSummary): void {
    this.chats = [chat, ...this.chats.filter((item) => item.id !== chat.id)].sort(
      (a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at),
    );
  }

  private clearDraft(): void {
    this.input = '';
    this.error = null;
    this.ratingError = null;
    this.failedTurn = null;
    this.draftId = null;
  }

  private describeError(error: unknown, fallback: string): string {
    if (error instanceof ChatApiError && error.status === 401) this.onUnauthorized?.();
    return error instanceof Error && error.message.trim() ? error.message : fallback;
  }

  private nextId(): string {
    this.sequence += 1;
    return `msg-${this.sequence}`;
  }
}
