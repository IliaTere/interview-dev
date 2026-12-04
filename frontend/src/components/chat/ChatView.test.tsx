import { expect, test } from 'bun:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { ChatStore } from '@/stores';
import { ChatView } from './ChatView';

test('account chat exposes accessible mobile navigation controls', () => {
  const store = new ChatStore();
  const html = renderToStaticMarkup(
    <ChatView store={store} account={{ email: 'user@example.com', display_name: 'User' }} />,
  );

  expect(html.includes('aria-label="Открыть список чатов"')).toBe(true);
  expect(html.includes('aria-controls="chat-sidebar"')).toBe(true);
  expect(html.includes('aria-expanded="false"')).toBe(true);
  expect(html.includes('aria-label="Навигация по чатам"')).toBe(true);
});
