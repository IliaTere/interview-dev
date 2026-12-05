'use client';

import { Fragment, useEffect, useRef } from 'react';
import { observer } from 'mobx-react-lite';

import type { ChatStore } from '@/stores';
import { RatingButtons } from './RatingButtons';
import { formatMessageCount } from './MemoryWindowControl';
import styles from './Chat.module.css';

interface MessageListProps {
  store: ChatStore;
}

function formatLatency(milliseconds: number): string {
  if (milliseconds < 1000) return `${milliseconds} мс`;
  return `${(milliseconds / 1000).toFixed(1)} с`;
}

export const MessageList = observer(({ store }: MessageListProps) => {
  const feedRef = useRef<HTMLElement | null>(null);
  const messages = store.visibleMessages;
  const windowStart = store.memoryWindowStartIndex;

  useEffect(() => {
    const feed = feedRef.current;
    if (!feed) return;
    feed.scrollTo({ top: feed.scrollHeight, behavior: 'smooth' });
  }, [messages.length, store.isLoading]);

  const dividerLabel =
    store.memoryLimit === 1 && !store.pendingMessage
      ? 'Выше — вне памяти · следующий запрос без истории'
      : `Граница окна памяти · до ${formatMessageCount(store.memoryLimit)} · целые ходы`;

  return (
    <section ref={feedRef} className={styles.feed} aria-label="История диалога">
      {messages.length === 0 ? (
        <div className={styles.emptyState}>
          Задайте вопрос или опишите задачу, чтобы начать диалог.
        </div>
      ) : (
        <>
          {messages.map((message, index) => {
            const isUser = message.role === 'user';
            const isOutOfMemory = index < windowStart;
            const totalLatency = message.meta
              ? message.meta.latency_ms + (message.meta.memory.summary_latency_ms ?? 0)
              : 0;
            const showDividerBefore = windowStart > 0 && index === windowStart;
            return (
              <Fragment key={message.id}>
                {showDividerBefore && (
                  <div className={styles.memoryDivider} role="separator">
                    <span>{dividerLabel}</span>
                  </div>
                )}
                <article
                  className={`${styles.messageRow} ${isUser ? styles.userRow : styles.assistantRow} ${
                    isOutOfMemory ? styles.messageOutOfMemory : ''
                  }`}
                >
                  <div className={styles.messageHeading}>
                    <span className={styles.roleLabel}>{isUser ? 'Вы' : 'Ассистент'}</span>
                    {!isUser && message.meta && (
                      <span
                        className={styles.messageMeta}
                        title={message.meta.memory.summary_updated ? 'Включает время обновления сводки' : undefined}
                      >
                        {message.meta.model} · {formatLatency(totalLatency)}
                        {message.meta.memory.summary_updated ? ' · со сводкой' : ''}
                      </span>
                    )}
                  </div>
                  <div
                    className={`${styles.bubble} ${isUser ? styles.userBubble : styles.assistantBubble}`}
                  >
                    {message.content}
                  </div>
                  {!isUser && message.turn_id && (
                    <RatingButtons store={store} message={message} />
                  )}
                </article>
              </Fragment>
            );
          })}
          {windowStart === messages.length && messages.length > 0 && (
            <div className={styles.memoryDivider} role="separator">
              <span>{dividerLabel}</span>
            </div>
          )}
        </>
      )}

      {store.isLoading && (
        <div className={styles.statusRow} role="status" aria-live="polite">
          <span className={styles.statusDot} aria-hidden="true" />
          <span>Ассистент готовит ответ…</span>
        </div>
      )}

    </section>
  );
});
