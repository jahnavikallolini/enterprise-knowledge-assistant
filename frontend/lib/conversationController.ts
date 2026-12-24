/**
 * Conversation state for the chat UI, independent of React and axios so it can
 * be unit-tested with plain Node.
 *
 * The backend is the source of truth: only the active conversation id is kept
 * in storage, never message contents.
 *
 * Staleness: every change of "which conversation is active" (restore, New Chat,
 * delete, a conversation found missing) bumps `epoch`. An async operation
 * remembers the epoch it started in and silently discards its result if the
 * epoch moved on, so an old response can never overwrite a newer conversation
 * or write a stale id to storage.
 */
import {
  DELETE_MESSAGES,
  RESTORE_MESSAGES,
  SEND_ERRORS,
  THINKING_MESSAGE,
  ERROR_MESSAGE,
} from "../constants/chat.ts";
import { ApiError, statusOf } from "./apiError.ts";

import type {
  ChatResponse,
  ConversationResponse,
  Message,
} from "../types/index.ts";

export type Status =
  | "idle"
  | "restoring"
  | "restore_failed" // stored id kept, history could not be loaded: retry or New Chat
  | "sending"
  | "deleting";

export interface Banner {
  tone: "error" | "info";
  message: string;
}

/** A question whose request failed, offered back to the input box. */
export interface Draft {
  id: number;
  text: string;
}

export interface ChatState {
  initialized: boolean; // the stored id has been looked at (client only)
  conversationId: string | null;
  messages: Message[];
  status: Status;
  banner: Banner | null;
  draft: Draft | null;
}

export interface ConversationApi {
  sendChat(question: string, conversationId: string | null): Promise<ChatResponse>;
  getConversation(conversationId: string): Promise<ConversationResponse>;
  deleteConversation(conversationId: string): Promise<void>;
}

/** Persists the active conversation id only. Must never throw. */
export interface IdStorage {
  read(): string | null;
  write(conversationId: string): void;
  clear(): void;
}

export type SendResult = { ok: true } | { ok: false; reason: "busy" | "invalid" | "failed" | "stale" };

export const INITIAL_STATE: ChatState = {
  initialized: false,
  conversationId: null,
  messages: [],
  status: "idle",
  banner: null,
  draft: null,
};

export class ConversationController {
  private state: ChatState = INITIAL_STATE;
  private listeners = new Set<() => void>();
  private epoch = 0;
  private restoreRequested = false;
  private keySeq = 0;
  private draftSeq = 0;
  private api: ConversationApi;
  private storage: IdStorage;

  constructor(api: ConversationApi, storage: IdStorage) {
    this.api = api;
    this.storage = storage;
  }

  // --- external-store plumbing (useSyncExternalStore) ------------------------
  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);

    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): ChatState => this.state;

  getServerSnapshot = (): ChatState => INITIAL_STATE;

  private update(patch: Partial<ChatState>): void {
    this.state = { ...this.state, ...patch };

    for (const listener of [...this.listeners]) listener();
  }

  private newKey(): string {
    this.keySeq += 1;

    return `m${this.keySeq}`;
  }

  // --- restoring ---------------------------------------------------------------
  /**
   * Load the stored conversation, once. Safe to call repeatedly: React Strict
   * Mode runs mount effects twice in development, and a remounted component
   * must not trigger a second request.
   */
  restore = async (): Promise<void> => {
    if (this.restoreRequested) return;

    this.restoreRequested = true;

    await this.loadStored();
  };

  /** Try again after a failed restore (the stored id was kept). */
  retryRestore = async (): Promise<void> => {
    if (this.state.status !== "restore_failed") return;

    await this.loadStored();
  };

  private async loadStored(): Promise<void> {
    const storedId = this.storage.read();

    if (!storedId) {
      this.update({ initialized: true });
      return;
    }

    this.epoch += 1;

    const epoch = this.epoch;

    this.update({
      initialized: true,
      conversationId: storedId,
      messages: [],
      status: "restoring",
      banner: null,
      draft: null,
    });

    try {
      const conversation = await this.api.getConversation(storedId);

      if (epoch !== this.epoch) return;

      if (conversation.id !== storedId) this.storage.write(conversation.id);

      this.update({
        conversationId: conversation.id,
        messages: this.toMessages(conversation),
        status: "idle",
      });
    } catch (error) {
      if (epoch !== this.epoch) return;

      if (statusOf(error) === 404) {
        // Stale id (deleted, or never existed): forget it and start fresh.
        this.storage.clear();
        this.update({
          conversationId: null,
          messages: [],
          status: "idle",
          banner: { tone: "info", message: RESTORE_MESSAGES.gone },
        });
        return;
      }

      // Keep the id: the conversation probably still exists.
      this.update({
        status: "restore_failed",
        banner: { tone: "error", message: RESTORE_MESSAGES.failed },
      });
    }
  }

  private toMessages(conversation: ConversationResponse): Message[] {
    const messages: Message[] = [];

    for (const stored of conversation.messages ?? []) {
      if (
        (stored.role !== "user" && stored.role !== "assistant") ||
        typeof stored.content !== "string"
      ) {
        continue;
      }

      const message: Message = {
        key: this.newKey(),
        role: stored.role,
        message: stored.content,
      };

      if (stored.role === "assistant" && Array.isArray(stored.sources)) {
        message.sources = stored.sources;
      }

      messages.push(message);
    }

    return messages;
  }

  // --- sending -------------------------------------------------------------------
  sendMessage = async (question: string): Promise<SendResult> => {
    // Checked synchronously, before any await, so two rapid submissions cannot
    // both pass even if React has not re-rendered in between.
    if (this.state.status !== "idle") return { ok: false, reason: "busy" };

    if (!question.trim()) return { ok: false, reason: "invalid" };

    this.restoreRequested = true; // a send before restore ran must not be overwritten

    const epoch = this.epoch;
    const conversationId = this.state.conversationId;

    const userMessage: Message = {
      key: this.newKey(),
      role: "user",
      message: question,
    };
    const thinking: Message = {
      key: this.newKey(),
      role: "assistant",
      message: THINKING_MESSAGE,
      loading: true,
    };

    this.update({
      initialized: true,
      messages: [...this.state.messages, userMessage, thinking],
      status: "sending",
      banner: null,
      draft: null,
    });

    try {
      const response = await this.api.sendChat(question, conversationId);

      if (epoch !== this.epoch) return { ok: false, reason: "stale" };

      if (
        typeof response?.answer !== "string" ||
        typeof response?.conversation_id !== "string" ||
        !response.conversation_id
      ) {
        // Not a network problem: reported with the generic message.
        throw new ApiError(200, "Unexpected response from the server.");
      }

      if (response.conversation_id !== conversationId) {
        this.storage.write(response.conversation_id);
      }

      const answer: Message = {
        key: thinking.key,
        role: "assistant",
        message: response.answer,
        sources: Array.isArray(response.context) ? response.context : [],
      };

      this.update({
        conversationId: response.conversation_id,
        messages: this.state.messages.map((m) =>
          m.key === thinking.key ? answer : m
        ),
        status: "idle",
      });

      return { ok: true };
    } catch (error) {
      if (epoch !== this.epoch) return { ok: false, reason: "stale" };

      this.failSend(error, question, [userMessage.key, thinking.key]);

      return { ok: false, reason: "failed" };
    }
  };

  /** Roll the optimistic messages back and report the failure. */
  private failSend(
    error: unknown,
    question: string,
    optimisticKeys: Array<string | undefined>
  ): void {
    const status = statusOf(error);
    const draft: Draft = { id: (this.draftSeq += 1), text: question };

    if (status === 404) {
      // The conversation was deleted elsewhere: forget it, nothing was saved.
      this.epoch += 1;
      this.storage.clear();
      this.update({
        conversationId: null,
        messages: [],
        status: "idle",
        banner: { tone: "error", message: SEND_ERRORS.conversationGone },
        draft,
      });
      return;
    }

    this.update({
      messages: this.state.messages.filter(
        (m) => !optimisticKeys.includes(m.key)
      ),
      status: "idle",
      banner: { tone: "error", message: this.sendErrorMessage(status) },
      draft,
    });
  }

  private sendErrorMessage(status: number | null): string {
    if (status === null) return SEND_ERRORS.network;
    if (status === 422) return SEND_ERRORS.invalid;
    if (status === 503) return SEND_ERRORS.unavailable;
    if (status === 502) return SEND_ERRORS.rejected;

    return ERROR_MESSAGE;
  }

  // --- new chat / delete ---------------------------------------------------------
  /** Start a fresh chat. The old conversation stays on the server. */
  newChat = (): void => {
    if (this.state.status === "deleting") return;

    this.restoreRequested = true;
    this.epoch += 1; // abandons any in-flight restore or send
    this.storage.clear();
    this.update({
      initialized: true,
      conversationId: null,
      messages: [],
      status: "idle",
      banner: null,
      draft: null,
    });
  };

  canDelete = (): boolean =>
    this.state.conversationId !== null && this.state.status === "idle";

  deleteConversation = async (): Promise<boolean> => {
    const conversationId = this.state.conversationId;

    if (!conversationId || this.state.status !== "idle") return false;

    const epoch = this.epoch;

    this.update({ status: "deleting", banner: null });

    try {
      await this.api.deleteConversation(conversationId);
    } catch (error) {
      if (epoch !== this.epoch) return false;

      // 404: already gone, which is what the user wanted.
      if (statusOf(error) !== 404) {
        this.update({
          status: "idle",
          banner: { tone: "error", message: DELETE_MESSAGES.failed },
        });
        return false;
      }
    }

    if (epoch !== this.epoch) return false;

    this.epoch += 1;
    this.storage.clear();
    this.update({
      conversationId: null,
      messages: [],
      status: "idle",
      banner: { tone: "info", message: DELETE_MESSAGES.done },
      draft: null,
    });

    return true;
  };

  dismissBanner = (): void => {
    if (this.state.banner) this.update({ banner: null });
  };
}
