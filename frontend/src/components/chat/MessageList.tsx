'use client';

import { useEffect, useRef } from 'react';
import { observer } from 'mobx-react-lite';

import type { ChatStore } from '@/stores';
import { RatingButtons } from './RatingButtons';
import styles from './Chat.module.css';

interface MessageListProps {
  store: ChatStore;
}

export const MessageList = observer(({ store }: MessageListProps) => {
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const messages = store.visibleMessages;

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [messages.length, store.isLoading]);

  return (
    <section className={styles.feed} aria-label="История диалога">
      {messages.length === 0 ? (
        <div className={styles.emptyState}>
          Задайте вопрос или опишите задачу, чтобы начать диалог.
        </div>
      ) : (
        messages.map((message) => {
          const isUser = message.role === 'user';
          return (
            <article
              key={message.id}
              className={`${styles.messageRow} ${isUser ? styles.userRow : styles.assistantRow}`}
            >
              <span className={styles.roleLabel}>{isUser ? 'Вы' : 'Ассистент'}</span>
              <div
                className={`${styles.bubble} ${isUser ? styles.userBubble : styles.assistantBubble}`}
              >
                {message.content}
              </div>
              {!isUser && message.turn_id && <RatingButtons store={store} message={message} />}
            </article>
          );
        })
      )}

      {store.isLoading && (
        <div className={styles.statusRow} role="status" aria-live="polite">
          <span className={styles.statusDot} aria-hidden="true" />
          <span>Ассистент готовит ответ…</span>
        </div>
      )}

      <div ref={bottomRef} />
    </section>
  );
});
