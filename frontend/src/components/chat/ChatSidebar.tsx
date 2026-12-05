'use client';

import { useState } from 'react';
import { observer } from 'mobx-react-lite';

import type { Account } from '@/api/accounts';
import type { ChatStore } from '@/stores';
import styles from './Chat.module.css';

interface ChatSidebarProps {
  account: Account;
  store: ChatStore;
  signingOut: boolean;
  open: boolean;
  onSignOut: () => void;
  onClose: () => void;
}

export const ChatSidebar = observer(
  ({ account, store, signingOut, open, onSignOut, onClose }: ChatSidebarProps) => {
    const [editing, setEditing] = useState<{ id: string; title: string } | null>(null);

    return (
      <aside
        id="chat-sidebar"
        className={`${styles.sidebar} ${open ? styles.sidebarOpen : ''}`}
        aria-label="Навигация по чатам"
      >
        <div className={styles.sidebarMobileHeader}>
          <strong>Чаты</strong>
          <button type="button" aria-label="Закрыть меню" onClick={onClose}>
            <svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true">
              <path d="m5 5 10 10M15 5 5 15" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
            </svg>
          </button>
        </div>
        <div className={styles.accountRow}>
          <span title={account.email}>{account.display_name}</span>
          <button type="button" disabled={store.busy || signingOut} onClick={onSignOut}>
            {signingOut ? 'Выход…' : 'Выйти'}
          </button>
        </div>
        <button
          type="button"
          disabled={store.busy || signingOut}
          onClick={() => {
            store.startNewChat();
            onClose();
          }}
        >
          Новый чат
        </button>
        <nav className={styles.sidebarNav} aria-label="Сохранённые чаты">
          {store.navigationError && (
            <div className={styles.sidebarError}>
              <p role="alert">{store.navigationError}</p>
              <button type="button" disabled={store.busy} onClick={() => void store.loadChats()}>
                Обновить список
              </button>
            </div>
          )}
          {store.isNavigating && <p role="status" className={styles.sidebarStatus}>Загрузка…</p>}
          <ul className={styles.chatList}>
            {store.chats.map((chat) => (
              <li key={chat.id}>
                {editing?.id === chat.id ? (
                  <form
                    className={styles.renameForm}
                    onSubmit={(event) => {
                      event.preventDefault();
                      if (!editing.title.trim()) return;
                      void store.renameChat(chat.id, editing.title).then(() => {
                        if (!store.navigationError) setEditing(null);
                      });
                    }}
                  >
                    <input
                      aria-label="Название чата"
                      value={editing.title}
                      maxLength={80}
                      required
                      disabled={store.busy || signingOut}
                      onChange={(event) => setEditing({ id: chat.id, title: event.target.value })}
                    />
                    <button type="submit" disabled={store.busy || signingOut}>Сохранить</button>
                    <button type="button" onClick={() => setEditing(null)}>Отмена</button>
                  </form>
                ) : (
                  <>
                    <button
                      type="button"
                      className={styles.chatLink}
                      aria-current={store.activeChatId === chat.id ? 'true' : undefined}
                      disabled={store.busy || signingOut}
                      title={chat.title}
                      onClick={() => {
                        void store.selectChat(chat.id);
                        onClose();
                      }}
                    >
                      {chat.title}
                    </button>
                    {store.activeChatId === chat.id && (
                      <div className={styles.chatActions}>
                        <button
                          type="button"
                          disabled={store.busy || signingOut}
                          onClick={() => setEditing({ id: chat.id, title: chat.title })}
                        >
                          Переименовать
                        </button>
                        <button
                          type="button"
                          disabled={store.busy || signingOut}
                          onClick={() => {
                            if (window.confirm(`Удалить чат «${chat.title}»?`)) {
                              void store.deleteChat(chat.id);
                            }
                          }}
                        >
                          Удалить
                        </button>
                      </div>
                    )}
                  </>
                )}
              </li>
            ))}
          </ul>
        </nav>
      </aside>
    );
  },
);
