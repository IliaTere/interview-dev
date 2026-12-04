'use client';

import { observer } from 'mobx-react-lite';

import type { ChatStore } from '@/stores';
import styles from './Chat.module.css';

interface ModelModeControlProps {
  store: ChatStore;
  disabled?: boolean;
}

export const ModelModeControl = observer(({ store, disabled }: ModelModeControlProps) => (
  <label
    className={styles.modelControl}
    title="Оптимальный режим выбирает быструю модель для простых запросов и основную для сложных"
  >
    <span>Модель</span>
    <select
      className={styles.modeSelect}
      aria-label="Режим модели"
      value={store.modelMode}
      disabled={disabled || store.busy}
      onChange={(event) => store.setModelMode(event.target.value as 'auto' | 'default')}
    >
      <option value="auto">Оптимальная</option>
      <option value="default">Основная</option>
    </select>
  </label>
));
