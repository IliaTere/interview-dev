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
