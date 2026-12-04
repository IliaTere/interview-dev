'use client';

import { observer } from 'mobx-react-lite';

import type { ChatStore, UiChatMessage } from '@/stores';
import styles from './Chat.module.css';

const OPTIONS = [
  { value: 1, icon: '👍', label: 'Полезный ответ' },
  { value: -1, icon: '👎', label: 'Плохой ответ' },
] as const;

interface RatingButtonsProps {
  store: ChatStore;
  message: UiChatMessage;
}

export const RatingButtons = observer(({ store, message }: RatingButtonsProps) => (
  <div className={styles.rating} role="group" aria-label="Оценка ответа">
    {OPTIONS.map(({ value, icon, label }) => (
      <button
        key={value}
        type="button"
        className={styles.ratingButton}
        aria-label={label}
        aria-pressed={message.rating === value}
        title={label}
        onClick={() => void store.rateMessage(message.id, value)}
      >
        <span aria-hidden="true">{icon}</span>
      </button>
    ))}
  </div>
));
