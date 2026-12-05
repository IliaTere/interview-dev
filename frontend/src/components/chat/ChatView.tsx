'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { observer } from 'mobx-react-lite';

import { sendChatTurn } from '@/api';
import { logout, type Account } from '@/api/accounts';
import { savedChats } from '@/api/chats';
import { ChatStore } from '@/stores';
import { ChatComposer } from './ChatComposer';
import { ChatSidebar } from './ChatSidebar';
import { MessageList } from './MessageList';
import styles from './Chat.module.css';

interface ChatViewProps {
  store?: ChatStore;
  account?: Account;
  onSignedOut?: () => void;
}

export const ChatView = observer(({ store: providedStore, account, onSignedOut }: ChatViewProps) => {
  const [store] = useState(
    () => providedStore ?? new ChatStore(sendChatTurn, account ? savedChats : undefined, onSignedOut),
  );
  const [signingOut, setSigningOut] = useState(false);
  const [logoutError, setLogoutError] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const menuButtonRef = useRef<HTMLButtonElement | null>(null);
  const closeSidebar = useCallback(() => {
    setSidebarOpen(false);
    if (window.matchMedia('(max-width: 620px)').matches) {
      menuButtonRef.current?.focus();
    }
  }, []);

  useEffect(() => {
    store.hydrateMemoryLimit();
  }, [store]);

  useEffect(() => {
    if (account) void store.loadChats();
  }, [account, store]);

  useEffect(() => {
    if (!sidebarOpen) return;
    const previousOverflow = document.body.style.overflow;
    const media = window.matchMedia('(max-width: 620px)');
    const sidebar = document.getElementById('chat-sidebar');
    const focusableElements = () => Array.from(
      sidebar?.querySelectorAll<HTMLElement>(
        'button:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex="0"]',
      ) ?? [],
    ).filter((element) => element.getClientRects().length > 0);
    const focusTimer = window.setTimeout(() => focusableElements()[0]?.focus(), 200);
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') {
        closeSidebar();
        return;
      }
      if (event.key !== 'Tab') return;
      const elements = focusableElements();
      if (elements.length === 0) return;
      const first = elements[0];
      const last = elements[elements.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && (active === first || !sidebar?.contains(active))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (active === last || !sidebar?.contains(active))) {
        event.preventDefault();
        first.focus();
      }
    };
    const handleMediaChange = () => {
      if (!media.matches) setSidebarOpen(false);
    };
    document.body.style.overflow = 'hidden';
    window.addEventListener('keydown', handleKeyDown);
    media.addEventListener('change', handleMediaChange);
    return () => {
      window.clearTimeout(focusTimer);
      document.body.style.overflow = previousOverflow;
      window.removeEventListener('keydown', handleKeyDown);
      media.removeEventListener('change', handleMediaChange);
    };
  }, [sidebarOpen, closeSidebar]);

  async function signOut() {
    if (signingOut || store.busy) return;
    setSigningOut(true);
    setLogoutError(null);
    try {
      await logout();
      onSignedOut?.();
    } catch (error) {
      setLogoutError(error instanceof Error ? error.message : 'Не удалось выйти из аккаунта.');
    } finally {
      setSigningOut(false);
    }
  }

  const activeChat = store.chats.find((chat) => chat.id === store.activeChatId);

  return (
    <div className={account ? styles.workspace : undefined}>
      {account && (
        <>
          <ChatSidebar
            account={account}
            store={store}
            signingOut={signingOut}
            open={sidebarOpen}
            onSignOut={() => void signOut()}
            onClose={closeSidebar}
          />
          {sidebarOpen && (
            <button
              type="button"
              className={styles.sidebarBackdrop}
              aria-label="Закрыть меню"
              onClick={closeSidebar}
            />
          )}
        </>
      )}
      <main className={styles.shell}>
        <header className={styles.header}>
          {account && (
            <button
              ref={menuButtonRef}
              type="button"
              className={styles.menuButton}
              aria-label="Открыть список чатов"
              aria-controls="chat-sidebar"
              aria-expanded={sidebarOpen}
              onClick={() => setSidebarOpen(true)}
            >
              <svg viewBox="0 0 20 20" width="20" height="20" aria-hidden="true">
                <path d="M3 5h14M3 10h14M3 15h14" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
              </svg>
            </button>
          )}
          <h1 className={styles.title} title={activeChat?.title}>
            {activeChat?.title ?? 'AI-ассистент'}
          </h1>
        </header>

        <MessageList store={store} />

        {logoutError && <p className={styles.errorBanner} role="alert">{logoutError}</p>}
        {store.ratingError && (
          <p className={styles.errorBanner} role="alert">{store.ratingError}</p>
        )}
        {store.error && (
          <div className={styles.errorBanner} role="alert">
            <p className={styles.errorText}>{store.error}</p>
            <button
              type="button"
              className={styles.retryButton}
              disabled={signingOut || !store.canSubmit}
              onClick={() => void store.sendMessage()}
            >
              Повторить
            </button>
          </div>
        )}

        <ChatComposer store={store} disabled={signingOut} />
      </main>
    </div>
  );
});
