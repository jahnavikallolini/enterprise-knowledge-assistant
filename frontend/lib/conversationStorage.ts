import { STORAGE_KEY } from "../constants/chat.ts";

import type { IdStorage } from "./conversationController.ts";

/**
 * localStorage holding only the active conversation id. Every access is
 * guarded: during server rendering there is no window, and browsers can throw
 * (privacy mode, blocked storage, quota).
 */
export function createBrowserIdStorage(): IdStorage {
  const available = (): Storage | null => {
    try {
      return typeof window === "undefined" ? null : window.localStorage;
    } catch {
      return null;
    }
  };

  return {
    read() {
      try {
        const value = available()?.getItem(STORAGE_KEY);

        return value && value.trim() ? value : null;
      } catch {
        return null;
      }
    },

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
  };
}
