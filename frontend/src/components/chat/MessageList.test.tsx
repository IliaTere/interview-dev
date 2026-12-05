import { expect, test } from 'bun:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { ChatStore } from '@/stores';
import { MessageList } from './MessageList';

test('message content is escaped instead of becoming executable markup', () => {
  const store = new ChatStore();
  store.messages = [
    {
      id: 'xss',
      role: 'user',
      content: '<img src=x onerror="window.__chat_xss=true"><script>alert(1)</script>',
    },
  ];

  const html = renderToStaticMarkup(<MessageList store={store} />);

  expect(html.includes('<img src=x')).toBe(false);
  expect(html.includes('<script>alert(1)</script>')).toBe(false);
  expect(html.includes('&lt;img')).toBe(true);
  expect(html.includes('&lt;script&gt;')).toBe(true);
});


test('assistant latency includes the summary update and discloses it', () => {
  const store = new ChatStore();
  store.messages = [
    {
      id: 'summary',
      role: 'assistant',
      content: 'Ответ',
      meta: {
        model: 'fast-model',
        model_mode: 'auto',
        route_reason: 'simple_request',
        latency_ms: 1000,
        memory: {
          mode: 'auto',
          estimated_tokens: 100,
          retained_messages: 3,
          summarized_turns: 2,
          summary_revision: 2,
          summary_updated: true,
          summary_model: 'fast-model',
          summary_latency_ms: 500,
        },
      },
    },
  ];

  const html = renderToStaticMarkup(<MessageList store={store} />);

  expect(html.includes('1.5 с')).toBe(true);
  expect(html.includes('со сводкой')).toBe(true);
  expect(html.includes('Включает время обновления сводки')).toBe(true);
});
