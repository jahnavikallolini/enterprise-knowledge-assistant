import {
  ConversationController,
  type ConversationApi,
  type ControllerOptions,
  type IdStorage,
} from "../lib/conversationController.ts";

import type { ChatResponse, ConversationResponse } from "../types/index.ts";

export interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (error: unknown) => void;
}

export function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });

  return { promise, resolve, reject };
}

/** Lets already-resolved promises and zero-delay timers run. */
export const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 5));

export const A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
export const B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
export const C = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";

export const SRC = [{ source: "hr.pdf", text: "Ten days of leave." }];

export function reply(id: string, answer = "Ten days."): ChatResponse {
  return { question: "q", answer, context: SRC, conversation_id: id };
}

export function conversation(id: string, text = "Ten days."): ConversationResponse {
  return {
    id,
    created_at: "t0",
    updated_at: "t1",
    messages: [
      { role: "user", content: "What is leave?", kind: null, sources: null, created_at: "t0" },
      { role: "assistant", content: text, kind: "answer", sources: SRC, created_at: "t0" },
    ],
  };
}

/** Storage that behaves like localStorage across tabs: emit() is "another tab". */
export function tabStorage(initial: string | null = null) {
  const listeners = new Set<(id: string | null) => void>();
  const store = { value: initial, writes: [] as string[], clears: 0 };
  const storage: IdStorage = {
    read: () => store.value,
    write: (id) => {
      store.value = id;
      store.writes.push(id);
    },
    clear: () => {
      store.value = null;
      store.clears += 1;
    },
    subscribe: (listener) => {
      listeners.add(listener);

      return () => {
        listeners.delete(listener);
      };
    },
  };

  /** Another tab sets (or, with null, clears) the id; this tab hears about it. */
  const emit = (id: string | null) => {
    store.value = id;

    for (const listener of [...listeners]) listener(id);
  };

  return { storage, store, emit, listeners };
}

export interface Harness {
  controller: ConversationController;
  calls: {
    chat: Array<{ question: string; id: string | null; signal?: AbortSignal }>;
    get: Array<{ id: string; signal?: AbortSignal }>;
    del: Array<{ id: string; signal?: AbortSignal }>;
  };
  diagnostics: Array<{ message: string; error?: unknown }>;
  store: ReturnType<typeof tabStorage>["store"];
  emit: (id: string | null) => void;
  listeners: ReturnType<typeof tabStorage>["listeners"];
}

export function harness(opts: {
  stored?: string | null;
  api?: Partial<ConversationApi>;
  timeouts?: ControllerOptions["timeouts"];
} = {}): Harness {
  const calls: Harness["calls"] = { chat: [], get: [], del: [] };
  const diagnostics: Harness["diagnostics"] = [];
  const api: ConversationApi = {
    sendChat: async (_q, id) => reply(id ?? A),
    getConversation: async (id) => conversation(id),
    deleteConversation: async () => {},
    ...opts.api,
  };
  const wrapped: ConversationApi = {
    sendChat: (question, id, signal) => {
      calls.chat.push({ question, id, signal });
      return api.sendChat(question, id, signal);
    },
    getConversation: (id, signal) => {
      calls.get.push({ id, signal });
      return api.getConversation(id, signal);
    },
    deleteConversation: (id, signal) => {
      calls.del.push({ id, signal });
      return api.deleteConversation(id, signal);
    },
  };
  const tab = tabStorage(opts.stored ?? null);
  const controller = new ConversationController(wrapped, tab.storage, {
    timeouts: opts.timeouts,
    onDiagnostic: (message, error) => diagnostics.push({ message, error }),
  });

  return {
    controller,
    calls,
    diagnostics,
    store: tab.store,
    emit: tab.emit,
    listeners: tab.listeners,
  };
}
