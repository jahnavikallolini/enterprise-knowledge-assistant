"use client";

import { useEffect, useSyncExternalStore } from "react";

import type { ConversationController } from "../lib/conversationController.ts";

/**
 * React binding for a conversation controller (lib/conversationController).
 * All behaviour lives in the controller; this only subscribes to it, starts
 * restoration once (the controller ignores repeated calls, so Strict Mode's
 * double effect does not send a second request) and follows the active
 * conversation id as changed by other tabs.
 *
 * A factory so the hook can be exercised against a controller with fake
 * services; hooks/useChat.ts binds it to the app's controller.
 */
export function createUseChat(store: ConversationController) {
  return function useChat() {
    const state = useSyncExternalStore(
      store.subscribe,
      store.getSnapshot,
      store.getServerSnapshot
    );

    useEffect(() => {
      const stopSync = store.startSync();

      void store.restore();

      return stopSync;
    }, []);

    const { status } = state;

    return {
      ...state,
      loading: status === "sending",
      restoring: status === "restoring",
      // The input and delete are unavailable while anything is in progress, or
      // while a failed restore is waiting for Retry / New Chat.
      busy: status !== "idle",
      canDelete: state.conversationId !== null && status === "idle",
      submitMessage: store.submitMessage,
      sendMessage: store.sendMessage,
      newChat: store.newChat,
      deleteConversation: store.deleteConversation,
      retryRestore: store.retryRestore,
      dismissBanner: store.dismissBanner,
    };
  };
}
