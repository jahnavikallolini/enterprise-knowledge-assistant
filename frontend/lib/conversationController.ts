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
 *
 * Other tabs: the id is shared through storage, so a change made elsewhere
 * (see IdStorage.subscribe / startSync) is just another way the active
 * conversation changes, and goes through the same epoch mechanism.
 *
 * Timeouts: every request races a timer; whichever settles first wins, the
 * timer is always cleared, and a timed-out request is aborted. A POST is never
 * retried after a timeout (the server may have saved the turn).
 */
import {
  DELETE_MESSAGES,
  REQUEST_TIMEOUTS_MS,
  RESTORE_MESSAGES,
  SEND_ERRORS,
  THINKING_MESSAGE,
  ERROR_MESSAGE,
} from "../constants/chat.ts";
import {
  ApiError,
  isConversationFull,
  isConversationNotFound,
  isTimeout,
  statusOf,
} from "./apiError.ts";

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
  /** An action the banner offers besides dismissing it. */
  action?: "new_chat";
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
  sendChat(
    question: string,
    conversationId: string | null,
    signal?: AbortSignal
  ): Promise<ChatResponse>;
  getConversation(
    conversationId: string,
    signal?: AbortSignal
  ): Promise<ConversationResponse>;
  deleteConversation(conversationId: string, signal?: AbortSignal): Promise<void>;
}

/** Persists the active conversation id only. Must never throw. */
export interface IdStorage {
  read(): string | null;
  write(conversationId: string): void;
  clear(): void;
  /**
   * Optional. Calls `listener` with the stored id (null: none) whenever
   * *another* tab changes it. Returns the unsubscribe function.
   */
  subscribe?(listener: (conversationId: string | null) => void): () => void;
}

export interface ControllerOptions {
  timeouts?: { chat?: number; get?: number; delete?: number };
  /** Non-blocking diagnostics (for example a failed orphan cleanup). */
  onDiagnostic?: (message: string, error?: unknown) => void;
}

export type SendRejection = "busy" | "invalid";

export type SendResult =
  | { ok: true }
  | { ok: false; reason: SendRejection | "failed" | "stale" };

/**
 * The synchronous outcome of a submission: whether the controller took it.
 * `done` settles when the request does.
 */
export type Submission =
  | { accepted: true; done: Promise<SendResult> }
  | { accepted: false; reason: SendRejection };

// What another tab may legitimately have stored: a UUID, with or without hyphens.
const UUID_LIKE =
  /^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$/i;

interface TrackedCall<T> {
  promise: Promise<T>;
  cancel: () => void;
}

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
  private timeouts: { chat: number; get: number; delete: number };
  private onDiagnostic: (message: string, error?: unknown) => void;
  private restoreCall: TrackedCall<ConversationResponse> | null = null;
  private pendingSend: { epoch: number; question: string } | null = null;
  private stopSync: (() => void) | null = null;

  constructor(
    api: ConversationApi,
    storage: IdStorage,
    options: ControllerOptions = {}
  ) {
    this.api = api;
    this.storage = storage;
    this.timeouts = {
      chat: options.timeouts?.chat ?? REQUEST_TIMEOUTS_MS.chat,
      get: options.timeouts?.get ?? REQUEST_TIMEOUTS_MS.get,
      delete: options.timeouts?.delete ?? REQUEST_TIMEOUTS_MS.delete,
    };
    this.onDiagnostic =
      options.onDiagnostic ??
      ((message, error) => console.warn(`[chat] ${message}`, error));
  }

  // --- timeouts and cancellation ---------------------------------------------
  /**
   * Runs one request with its own AbortController and timer. It settles
   * exactly once: with the request's result, a timeout error, or (after
   * cancel()) a "canceled" error, and the timer never outlives it. Each call
   * owns its controller, so cancelling or timing out one request cannot touch
   * another.
   */
  private call<T>(
    ms: number,
    run: (signal: AbortSignal) => Promise<T>
  ): TrackedCall<T> {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let cancel: () => void = () => {};

    const interruption = new Promise<never>((_, reject) => {
      timer = setTimeout(() => {
        reject(new ApiError(null, "Request timed out", { kind: "timeout" }));
        controller.abort();
      }, ms);

      cancel = () => {
        clearTimeout(timer);
        reject(new ApiError(null, "Request canceled", { kind: "canceled" }));
        controller.abort();
      };
    });

    let request: Promise<T>;

    try {
      request = run(controller.signal);
    } catch (error) {
      request = Promise.reject(error);
    }

    const promise = Promise.race([request, interruption]).finally(() =>
      clearTimeout(timer)
    );

    return { promise, cancel };
  }

  /** Every change of the active conversation: stale results are discarded. */
  private abandon(): void {
    this.epoch += 1;
    this.restoreCall?.cancel();
    this.restoreCall = null;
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
      // Nothing (any longer) stored: a clean new-chat state. This also clears
      // a failed restore whose stored id another tab has since removed, and
      // needs no request.
      this.abandon();
      this.update({
        initialized: true,
        conversationId: null,
        messages: [],
        status: "idle",
        banner: null,
      });
      return;
    }

    await this.loadConversation(storedId, null, null);
  }

  /** Load a conversation as the new active one (stored id or another tab's). */
  private async loadConversation(
    id: string,
    notice: Banner | null,
    draft: Draft | null
  ): Promise<void> {
    this.abandon();

    const epoch = this.epoch;

    this.update({
      initialized: true,
      conversationId: id,
      messages: [],
      status: "restoring",
      banner: null,
      draft,
    });

    const call = this.call(this.timeouts.get, (signal) =>
      this.api.getConversation(id, signal)
    );

    this.restoreCall = call;

    try {
      const conversation = await call.promise;

      if (epoch !== this.epoch) return;

      if (conversation.id !== id) this.storage.write(conversation.id);

      this.update({
        conversationId: conversation.id,
        messages: this.toMessages(conversation),
        status: "idle",
        banner: notice,
      });
    } catch (error) {
      if (epoch !== this.epoch) return;

      if (isConversationNotFound(error)) {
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

      // Keep the id: the conversation probably still exists (a proxy 404, a
      // timeout or an outage says nothing about it).
      this.update({
        status: "restore_failed",
        banner: {
          tone: "error",
          message: isTimeout(error)
            ? RESTORE_MESSAGES.timeout
            : RESTORE_MESSAGES.failed,
        },
      });
    } finally {
      if (this.restoreCall === call) this.restoreCall = null;
    }
  }

  // --- other tabs --------------------------------------------------------------
  /**
   * Start following the active-conversation id as changed by other tabs.
   * Returns the stop function (call it on unmount). Safe to call again: a
   * previous subscription is replaced, never duplicated.
   */
  startSync = (): (() => void) => {
    this.stopSync?.();

    // A fresh function per subscription: with one shared function a stale
    // stop() would also remove the live subscription (listener sets and
    // addEventListener both de-duplicate identical functions).
    const stop =
      this.storage.subscribe?.((id) => this.handleExternalId(id)) ?? (() => {});

    this.stopSync = stop;

    return () => {
      stop();

      if (this.stopSync === stop) this.stopSync = null;
    };
  };

  /**
   * Another tab changed the stored id. Never writes to storage (so tabs cannot
   * trigger each other in a loop) and never copies messages: the backend is
   * the source of truth, a newly selected conversation is fetched.
   */
  private handleExternalId = (rawId: string | null): void => {
    // Before the initial restore the stored id has not been consumed yet; that
    // restore will read whatever is current.
    if (!this.restoreRequested) return;

    const id = rawId ? rawId.trim() : null;

    if (id !== null && !UUID_LIKE.test(id)) return; // not something we stored

    if (id === this.state.conversationId) return;

    // A question being sent is abandoned with its conversation: give the text
    // back rather than lose it.
    const draft =
      this.state.status === "sending" && this.pendingSend
        ? { id: (this.draftSeq += 1), text: this.pendingSend.question }
        : this.state.draft;

    if (id === null) {
      this.abandon();
      this.update({
        conversationId: null,
        messages: [],
        status: "idle",
        banner: { tone: "info", message: RESTORE_MESSAGES.cleared },
        draft,
      });
      return;
    }

    void this.loadConversation(
      id,
      { tone: "info", message: RESTORE_MESSAGES.switched },
      draft
    );
  };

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
  /**
   * Offer a question to the controller. The answer to "was it taken?" is
   * synchronous, so the input box can clear itself only when it was, and two
   * rapid submissions cannot both be taken (the status check and the move to
   * "sending" happen in the same synchronous step, before any await).
   */
  submitMessage = (question: string): Submission => {
    if (this.state.status !== "idle") return { accepted: false, reason: "busy" };

    if (!question.trim()) return { accepted: false, reason: "invalid" };

    return { accepted: true, done: this.runSend(question) };
  };

  /** Like submitMessage, resolving to the final outcome (for non-UI callers). */
  sendMessage = async (question: string): Promise<SendResult> => {
    const submission = this.submitMessage(question);

    return submission.accepted
      ? submission.done
      : { ok: false, reason: submission.reason };
  };

  private async runSend(question: string): Promise<SendResult> {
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

    this.pendingSend = { epoch, question };

    this.update({
      initialized: true,
      messages: [...this.state.messages, userMessage, thinking],
      status: "sending",
      banner: null,
      draft: null,
    });

    // Never aborted by New Chat or another tab: if the server does save the
    // turn we want to learn its id (see cleanupOrphan). Only the timeout ends it.
    const call = this.call(this.timeouts.chat, (signal) =>
      this.api.sendChat(question, conversationId, signal)
    );

    try {
      const response = await call.promise;

      if (epoch !== this.epoch) {
        await this.cleanupOrphan(conversationId, response);

        return { ok: false, reason: "stale" };
      }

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
    } finally {
      if (this.pendingSend?.epoch === epoch) this.pendingSend = null;
    }
  }

  /**
   * A first message whose conversation was abandoned (New Chat, another tab)
   * before the reply arrived has still been saved by the backend, under an id
   * nobody holds. Delete it, best effort. Only for requests that *created* a
   * conversation (`startedWith === null`): a stale continuation reply belongs
   * to an existing conversation, which is never touched. The id is also
   * checked against the active and stored ids, so a conversation that has
   * since become active is never deleted.
   */
  private async cleanupOrphan(
    startedWith: string | null,
    response: ChatResponse | undefined
  ): Promise<void> {
    if (startedWith !== null) return;

    const orphanId = response?.conversation_id;

    if (typeof orphanId !== "string" || !orphanId) return;

    if (orphanId === this.state.conversationId || orphanId === this.storage.read()) {
      return;
    }

    try {
      await this.call(this.timeouts.delete, (signal) =>
        this.api.deleteConversation(orphanId, signal)
      ).promise;
    } catch (error) {
      if (isConversationNotFound(error)) return; // already gone

      this.onDiagnostic(
        "Could not delete a conversation abandoned before its first reply arrived.",
        error
      );
    }
  }

  /** Roll the optimistic messages back and report the failure. */
  private failSend(
    error: unknown,
    question: string,
    optimisticKeys: Array<string | undefined>
  ): void {
    const draft: Draft = { id: (this.draftSeq += 1), text: question };

    if (isConversationNotFound(error)) {
      // The conversation was deleted elsewhere: forget it, nothing was saved.
      this.abandon();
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

    // Every other failure keeps the conversation and its transcript.
    const banner: Banner = isConversationFull(error)
      ? {
          tone: "error",
          message: SEND_ERRORS.conversationFull,
          action: "new_chat",
        }
      : { tone: "error", message: this.sendErrorMessage(error) };

    this.update({
      messages: this.state.messages.filter(
        (m) => !optimisticKeys.includes(m.key)
      ),
      status: "idle",
      banner,
      draft,
    });
  }

  private sendErrorMessage(error: unknown): string {
    if (isTimeout(error)) return SEND_ERRORS.timeout;

    const status = statusOf(error);

    if (status === null) return SEND_ERRORS.network;
    if (status === 404) return SEND_ERRORS.notFound; // not the backend's own 404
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
    this.abandon(); // abandons any in-flight restore or send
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
      await this.call(this.timeouts.delete, (signal) =>
        this.api.deleteConversation(conversationId, signal)
      ).promise;
    } catch (error) {
      if (epoch !== this.epoch) return false;

      // The backend's own 404: already gone, which is what the user wanted.
      // Any other failure (including another kind of 404) keeps everything.
      if (!isConversationNotFound(error)) {
        this.update({
          status: "idle",
          banner: {
            tone: "error",
            message: isTimeout(error)
              ? DELETE_MESSAGES.timeout
              : DELETE_MESSAGES.failed,
          },
        });
        return false;
      }
    }

    if (epoch !== this.epoch) return false;

    this.abandon();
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
