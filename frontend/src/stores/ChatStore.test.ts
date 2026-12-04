import { describe, expect, test } from 'bun:test';

import { ChatApiError } from '@/api';
import type { ChatMessage } from '@/api';
import type { Rating, savedChats, SavedMessage } from '@/api/chats';
import { ChatStore } from './ChatStore';

describe('ChatStore', () => {
  test('sends two consecutive messages and passes full dialogue history on turn 2', async () => {
    const calls: ChatMessage[][] = [];
    const store = new ChatStore(async (history) => {
      calls.push(history.map((item) => ({ ...item })));
      if (calls.length === 1) {
        return { role: 'assistant', content: 'Первый ответ ассистента' };
      }
      return { role: 'assistant', content: 'Второй ответ с учётом контекста' };
    });

    store.setInput('Первый вопрос');
    await store.sendMessage();

    expect(store.visibleMessages).toHaveLength(2);
    expect(store.visibleMessages[0].content).toBe('Первый вопрос');
    expect(store.visibleMessages[1].content).toBe('Первый ответ ассистента');
    expect(store.input).toBe('');
    expect(store.error).toBeNull();

    store.setInput('Уточняющий вопрос');
    await store.sendMessage();

    expect(calls).toHaveLength(2);
    expect(calls[0]).toEqual([{ role: 'user', content: 'Первый вопрос' }]);
    expect(calls[1]).toEqual([
      { role: 'user', content: 'Первый вопрос' },
      { role: 'assistant', content: 'Первый ответ ассистента' },
      { role: 'user', content: 'Уточняющий вопрос' },
    ]);
    expect(store.visibleMessages).toHaveLength(4);
    expect(store.visibleMessages[3].content).toBe('Второй ответ с учётом контекста');
  });

  test('ignores empty or whitespace-only input', async () => {
    let called = 0;
    const store = new ChatStore(async () => {
      called += 1;
      return { role: 'assistant', content: 'ok' };
    });

    store.setInput('   \n\t  ');
    expect(store.canSubmit).toBe(false);
    await store.sendMessage();

    expect(called).toBe(0);
    expect(store.visibleMessages).toHaveLength(0);
    expect(store.isLoading).toBe(false);
  });

  test('blocks duplicate submission while request is in flight', async () => {
    let resolvePending: ((msg: ChatMessage) => void) | null = null;
    let calls = 0;

    const store = new ChatStore(
      () =>
        new Promise<ChatMessage>((resolve) => {
          calls += 1;
          resolvePending = resolve;
        }),
    );

    store.setInput('Вопрос в обработке');
    const firstPromise = store.sendMessage();

    expect(store.isLoading).toBe(true);
    expect(store.canSubmit).toBe(false);
    expect(store.pendingMessage?.content).toBe('Вопрос в обработке');
    expect(store.visibleMessages).toHaveLength(1);

    store.setInput('Повторная попытка');
    await store.sendMessage();
    expect(calls).toBe(1);

    resolvePending!({ role: 'assistant', content: 'Готово' });
    await firstPromise;

    expect(store.isLoading).toBe(false);
    expect(store.pendingMessage).toBeNull();
    expect(store.visibleMessages).toHaveLength(2);
  });

  test('shows error, preserves question without duplicates, and retries cleanly', async () => {
    let attempt = 0;
    const payloads: ChatMessage[][] = [];

    const store = new ChatStore(async (history) => {
      attempt += 1;
      payloads.push(history.map((item) => ({ ...item })));
      if (attempt === 1) {
        throw new Error('Сервис временно недоступен');
      }
      return { role: 'assistant', content: 'Ответ после повтора' };
    });

    store.setInput('Сохраняемый вопрос');
    await store.sendMessage();

    expect(store.isLoading).toBe(false);
    expect(store.error).toBe('Сервис временно недоступен');
    expect(store.input).toBe('Сохраняемый вопрос');
    expect(store.visibleMessages).toHaveLength(0);

    await store.sendMessage();

    expect(attempt).toBe(2);
    expect(payloads[1]).toEqual([{ role: 'user', content: 'Сохраняемый вопрос' }]);
    expect(store.error).toBeNull();
    expect(store.input).toBe('');
    expect(store.visibleMessages).toHaveLength(2);
    expect(store.visibleMessages[0].content).toBe('Сохраняемый вопрос');
    expect(store.visibleMessages[1].content).toBe('Ответ после повтора');
  });
});

test('retries a saved turn with the same IDs and restores history on a fresh store', async () => {
  const creates: string[] = [];
  const sends: string[] = [];
  const chat = { id: '', title: 'Привет', updated_at: '2026-11-26T12:00:00Z' };
  const detail = {
    chat,
    messages: [
      { id: 'saved-user', turn_id: 't', role: 'user' as const, content: 'Привет', rating: null },
      { id: 'saved-assistant', turn_id: 't', role: 'assistant' as const, content: 'Ответ', rating: null },
    ],
  };
  const storage = {
    list: async () => [chat],
    get: async () => detail,
    rename: async () => chat,
    delete: async () => {},
    create: async (id: string) => {
      creates.push(id);
      if (creates.length === 1) throw new Error('Ответ на создание потерян');
      chat.id = id;
      return chat;
    },
    send: async (_chatId: string, id: string) => {
      sends.push(id);
      if (sends.length === 1) throw new Error('Ответ на отправку потерян');
      return { ...detail, position: 1 };
    },
    rate: async () => {},
  };
  const store = new ChatStore(undefined, storage);
  store.setInput('Привет');

  await store.sendMessage();
  expect(store.input).toBe('Привет');
  await store.sendMessage();
  expect(store.input).toBe('Привет');
  expect(store.visibleMessages).toHaveLength(0);
  await store.sendMessage();

  expect(creates).toHaveLength(2);
  expect(creates[0]).toBe(creates[1]);
  expect(sends).toHaveLength(2);
  expect(sends[0]).toBe(sends[1]);
  expect(store.messages).toEqual(detail.messages);
  expect(store.chats).toEqual([chat]);

  const reopened = new ChatStore(undefined, storage);
  await reopened.loadChats();
  expect(reopened.activeChatId).toBe(chat.id);
  expect(reopened.messages).toEqual(detail.messages);
});

const chat = { id: 'chat-1', title: 'Чат', updated_at: '2026-11-26T12:00:00Z' };

function savedTurn(position: number): SavedMessage[] {
  const turn_id = `turn-${position}`;
  return [
    { id: `${turn_id}-user`, turn_id, role: 'user', content: `Вопрос ${position}`, rating: null },
    { id: `${turn_id}-assistant`, turn_id, role: 'assistant', content: `Ответ ${position}`, rating: null },
  ];
}

function fakeStorage(overrides: Partial<typeof savedChats>): typeof savedChats {
  return {
    list: async () => [chat],
    get: async () => ({ chat, messages: [] }),
    rename: async () => chat,
    delete: async () => {},
    create: async () => chat,
    send: async () => ({ chat, position: 1, messages: savedTurn(1) }),
    rate: async () => {},
    ...overrides,
  };
}

describe('ChatStore with a chat open in several tabs', () => {
  async function send(store: ChatStore, content: string): Promise<void> {
    store.setInput(content);
    await store.sendMessage();
  }

  test('appends the new turn when position is next', async () => {
    let reloads = 0;
    let position = 0;
    const store = new ChatStore(undefined, fakeStorage({
      get: async () => { reloads += 1; return { chat, messages: [] }; },
      send: async () => { position += 1; return { chat, position, messages: savedTurn(position) }; },
    }));

    await send(store, 'Вопрос 1');
    await send(store, 'Вопрос 2');

    expect(store.messages).toEqual([...savedTurn(1), ...savedTurn(2)]);
    expect(reloads).toBe(0);
  });

  test('reloads chat when another tab added turns', async () => {
    const full = [...savedTurn(1), ...savedTurn(2), ...savedTurn(3)];
    let reloads = 0;
    const store = new ChatStore(undefined, fakeStorage({
      get: async () => { reloads += 1; return { chat, messages: full }; },
      send: async () => ({ chat, position: 3, messages: savedTurn(3) }),
    }));

    await send(store, 'Вопрос 3');

    expect(reloads).toBe(1);
    expect(store.messages).toEqual(full);
    expect(store.input).toBe('');
  });

  test('keeps input and refreshes history when chat is busy', async () => {
    const ids: string[] = [];
    const store = new ChatStore(undefined, fakeStorage({
      get: async () => ({ chat, messages: savedTurn(1) }),
      send: async (_chatId, id) => {
        ids.push(id);
        if (ids.length === 1) throw new ChatApiError('Чат занят', 409, 'chat_busy');
        return { chat, position: 2, messages: savedTurn(2) };
      },
    }));

    await send(store, 'Вопрос 2');

    expect(store.input).toBe('Вопрос 2');
    expect(store.error).toBe('Чат занят');
    expect(store.messages).toEqual(savedTurn(1));

    await store.sendMessage();

    expect(ids[1]).toBe(ids[0]);
    expect(store.messages).toEqual([...savedTurn(1), ...savedTurn(2)]);
  });

  test('keeps the conflict error when refreshing history also fails', async () => {
    const store = new ChatStore(undefined, fakeStorage({
      get: async () => { throw new Error('Нет сети'); },
      send: async () => { throw new ChatApiError('Чат изменился', 409, 'chat_changed'); },
    }));

    await send(store, 'Вопрос');

    expect(store.error).toBe('Чат изменился');
    expect(store.input).toBe('Вопрос');
  });

  test('does not offer resend when reload fails after a saved turn', async () => {
    const store = new ChatStore(undefined, fakeStorage({
      get: async () => { throw new Error('Нет сети'); },
      send: async () => ({ chat, position: 3, messages: savedTurn(3) }),
    }));

    await send(store, 'Вопрос 3');

    expect(store.input).toBe('');
    expect(store.error).toBeNull();
    expect(store.navigationError).toBe('Нет сети');
  });
});

describe('ChatStore ratings', () => {
  const answerId = 'turn-1-assistant';

  async function openChat(rate: typeof savedChats.rate): Promise<ChatStore> {
    const store = new ChatStore(
      undefined,
      fakeStorage({ get: async () => ({ chat, messages: savedTurn(1) }), rate }),
    );
    await store.loadChats();
    return store;
  }

  function shownRating(store: ChatStore): Rating | undefined {
    return store.messages.find((message) => message.id === answerId)?.rating;
  }

  test('shows rating at once and removes it on second click', async () => {
    const sent: Array<[string, string, Rating]> = [];
    const store = await openChat(async (...args) => { sent.push(args); });

    const first = store.rateMessage(answerId, 1);
    expect(shownRating(store)).toBe(1);
    await first;
    await store.rateMessage(answerId, 1);

    expect(shownRating(store)).toBeNull();
    expect(sent).toEqual([['chat-1', 'turn-1', 1], ['chat-1', 'turn-1', null]]);
  });

  test('restores previous rating and explains when saving fails', async () => {
    const store = await openChat(async () => { throw new Error('Нет сети'); });

    await store.rateMessage(answerId, -1);

    expect(shownRating(store)).toBeNull();
    expect(store.ratingError).toBe('Нет сети');
    expect(store.error).toBeNull();
  });

  test('ignores clicks while the same rating is being saved', async () => {
    let finish: () => void = () => {};
    let calls = 0;
    const store = await openChat(() => {
      calls += 1;
      return new Promise<void>((resolve) => { finish = resolve; });
    });

    const first = store.rateMessage(answerId, 1);
    await store.rateMessage(answerId, -1);
    finish();
    await first;

    expect(calls).toBe(1);
    expect(shownRating(store)).toBe(1);
  });
});
