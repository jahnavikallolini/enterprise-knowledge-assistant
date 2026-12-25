import { STORAGE_KEY } from "../constants/chat.ts";

import type { IdStorage } from "./conversationController.ts";

/** The slice of `window` this module uses (injectable for tests). */
export interface StorageWindow {
  localStorage: Storage;
  addEventListener(type: "storage", listener: (event: StorageEvent) => void): void;
  removeEventListener(type: "storage", listener: (event: StorageEvent) => void): void;
}

function currentWindow(): StorageWindow | null {
  try {
    return typeof window === "undefined" ? null : window;
  } catch {
    return null;
  }
}

/**
 * localStorage holding only the active conversation id. Every access is
 * guarded: during server rendering there is no window, and browsers can throw
 * (privacy mode, blocked storage, quota).
 *
 * subscribe() relays the browser's `storage` event, which fires in the *other*
 * tabs of the same origin (never in the tab that wrote). Only events about the
 * active-conversation key (or a whole-storage clear) are passed on, with the
 * id re-read from storage so blank values count as "no conversation".
 */
export function createBrowserIdStorage(
  getWindow: () => StorageWindow | null = currentWindow
): IdStorage {
  const available = (): Storage | null => {
    try {
      return getWindow()?.localStorage ?? null;
    } catch {
      return null;
    }
  };

  const read = (): string | null => {
    try {
      const value = available()?.getItem(STORAGE_KEY);

      return value && value.trim() ? value : null;
    } catch {
      return null;
    }
  };

  return {
    read,

    write(conversationId) {
      try {
        available()?.setItem(STORAGE_KEY, conversationId);
      } catch {
        /* storage unavailable: the conversation just won't survive a refresh */
      }
    },

    clear() {
      try {
        available()?.removeItem(STORAGE_KEY);
      } catch {
        /* nothing to do */
      }
    },

    subscribe(listener) {
      const win = getWindow();

      if (!win) return () => {};

      const onStorage = (event: StorageEvent) => {
        // Another storage area (sessionStorage) or another key: not ours.
        if (event.storageArea && event.storageArea !== available()) return;
        if (event.key !== null && event.key !== STORAGE_KEY) return;

        listener(read());
      };

      win.addEventListener("storage", onStorage);

      return () => win.removeEventListener("storage", onStorage);
    },
  };
}
