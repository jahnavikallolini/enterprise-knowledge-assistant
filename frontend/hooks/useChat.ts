"use client";

import { useEffect, useSyncExternalStore } from "react";

import { chatStore } from "@/lib/chatStore";

/**
 * React binding for the conversation controller (lib/conversationController).
 * All behaviour lives in the controller; this only subscribes to it and starts
 * restoration once (the controller ignores repeated calls, so Strict Mode's
 * double effect does not send a second request).
 */
export default function useChat() {
  const state = useSyncExternalStore(
    chatStore.subscribe,
    chatStore.getSnapshot,
    chatStore.getServerSnapshot
  );

  useEffect(() => {
    void chatStore.restore();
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
    sendMessage: chatStore.sendMessage,
    newChat: chatStore.newChat,
    deleteConversation: chatStore.deleteConversation,
    retryRestore: chatStore.retryRestore,
    dismissBanner: chatStore.dismissBanner,
  };
}
