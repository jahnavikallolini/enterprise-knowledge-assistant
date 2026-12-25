import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { ApiError } from "../lib/apiError.ts";
import {
  ConversationController,
  type ConversationApi,
  type IdStorage,
} from "../lib/conversationController.ts";
import {
  CONVERSATION_NOT_FOUND_DETAIL,
  DELETE_MESSAGES,
  ERROR_MESSAGE,
  RESTORE_MESSAGES,
  SEND_ERRORS,
  THINKING_MESSAGE,
} from "../constants/chat.ts";

import type { ChatResponse, ConversationResponse } from "../types/index.ts";

// --- helpers --------------------------------------------------------------------
interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (error: unknown) => void;
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });

  return { promise, resolve, reject };
}

function memoryStorage(initial: string | null = null) {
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
  };

  return { storage, store };
}

/** The backend's own "no such conversation" answer (404 + its fixed detail). */
function goneError() {
  return new ApiError(404, "nf", { detail: CONVERSATION_NOT_FOUND_DETAIL });
}

const SRC = [{ source: "hr.pdf", text: "Ten days of leave." }];

function reply(id: string, answer = "Ten days.", context = SRC): ChatResponse {
  return { question: "q", answer, context, conversation_id: id };
}

function conversation(id: string): ConversationResponse {
  return {
    id,
    created_at: "t0",
    updated_at: "t1",
    messages: [
      { role: "user", content: "What is leave?", kind: null, sources: null, created_at: "t0" },
      { role: "assistant", content: "Ten days.", kind: "answer", sources: SRC, created_at: "t0" },
      { role: "user", content: "And sick?", kind: null, sources: null, created_at: "t1" },
      { role: "assistant", content: "No answer text", kind: "no_answer", sources: [], created_at: "t1" },
    ],
  };
}

interface Calls {
  chat: Array<{ question: string; id: string | null }>;
  get: string[];
  del: string[];
}

function setup(opts: {
  stored?: string | null;
  api?: Partial<ConversationApi>;
} = {}) {
  const calls: Calls = { chat: [], get: [], del: [] };
  const api: ConversationApi = {
    sendChat: async (question, id) => {
      calls.chat.push({ question, id });
      return reply(id ?? "new-id");
    },
    getConversation: async (id) => {
      calls.get.push(id);
      return conversation(id);
    },
    deleteConversation: async (id) => {
      calls.del.push(id);
    },
    ...opts.api,
  };
  const wrapped: ConversationApi = {
    sendChat: (q, id) => {
      if (!opts.api?.sendChat) return api.sendChat(q, id);
      calls.chat.push({ question: q, id });
      return opts.api.sendChat(q, id);
    },
    getConversation: (id) => {
      if (!opts.api?.getConversation) return api.getConversation(id);
      calls.get.push(id);
      return opts.api.getConversation(id);
    },
    deleteConversation: (id) => {
      if (!opts.api?.deleteConversation) return api.deleteConversation(id);
      calls.del.push(id);
      return opts.api.deleteConversation(id);
    },
  };
  const mem = memoryStorage(opts.stored ?? null);
  const controller = new ConversationController(wrapped, mem.storage);

  return { controller, calls, ...mem };
}

const state = (c: ConversationController) => c.getSnapshot();
const texts = (c: ConversationController) => state(c).messages.map((m) => m.message);

// --- initial state / SSR ----------------------------------------------------------
describe("initial state", () => {
  it("is empty and identical for server and client snapshots", () => {
    const { controller } = setup();
    assert.equal(controller.getServerSnapshot(), controller.getSnapshot());
    assert.deepEqual(state(controller).messages, []);
    assert.equal(state(controller).conversationId, null);
    assert.equal(state(controller).status, "idle");
  });

  it("touches storage only when a method runs, never on construction", () => {
    let touched = 0;
    const storage: IdStorage = {
      read: () => { touched += 1; return null; },
      write: () => { touched += 1; },
      clear: () => { touched += 1; },
    };
    new ConversationController(setup().controller["api"], storage);
    assert.equal(touched, 0);
  });

  it("notifies subscribers and stops after unsubscribe", async () => {
    const { controller } = setup();
    let n = 0;
    const off = controller.subscribe(() => { n += 1; });
    controller.newChat();
    assert.ok(n > 0);
    const seen = n;
    off();
    controller.newChat();
    assert.equal(n, seen);
  });
});

// --- restoring --------------------------------------------------------------------
describe("restoring", () => {
  it("with nothing stored: no request, empty chat", async () => {
    const { controller, calls } = setup();
    await controller.restore();
    assert.equal(calls.get.length, 0);
    assert.equal(state(controller).initialized, true);
    assert.deepEqual(state(controller).messages, []);
  });

  it("rehydrates messages in order with citations", async () => {
    const { controller, calls, store } = setup({ stored: "abc" });
    await controller.restore();
    const s = state(controller);
    assert.deepEqual(calls.get, ["abc"]);
    assert.equal(s.conversationId, "abc");
    assert.equal(s.status, "idle");
    assert.deepEqual(texts(controller), ["What is leave?", "Ten days.", "And sick?", "No answer text"]);
    assert.deepEqual(s.messages.map((m) => m.role), ["user", "assistant", "user", "assistant"]);
    assert.deepEqual(s.messages[1].sources, SRC);
    assert.equal(s.messages[0].sources, undefined);
    assert.deepEqual(s.messages[3].sources, []);
    assert.equal(store.value, "abc");
    assert.equal(new Set(s.messages.map((m) => m.key)).size, 4);   // unique keys
  });

  it("shows restoring while the request is in flight", async () => {
    const d = deferred<ConversationResponse>();
    const { controller } = setup({ stored: "abc", api: { getConversation: () => d.promise } });
    const p = controller.restore();
    assert.equal(state(controller).status, "restoring");
    d.resolve(conversation("abc"));
    await p;
    assert.equal(state(controller).status, "idle");
  });

  it("a second restore call (Strict Mode / remount) sends no second request", async () => {
    const d = deferred<ConversationResponse>();
    const { controller, calls } = setup({ stored: "abc", api: { getConversation: () => d.promise } });
    const first = controller.restore();
    const second = controller.restore();
    d.resolve(conversation("abc"));
    await Promise.all([first, second]);
    assert.equal(calls.get.length, 1);
  });

  it("404: clears the stale id and starts an empty chat with a notice", async () => {
    const { controller, store } = setup({
      stored: "gone",
      api: { getConversation: async () => { throw goneError(); } },
    });
    await controller.restore();
    const s = state(controller);
    assert.equal(store.value, null);
    assert.equal(s.conversationId, null);
    assert.deepEqual(s.messages, []);
    assert.equal(s.status, "idle");
    assert.deepEqual(s.banner, { tone: "info", message: RESTORE_MESSAGES.gone });
  });

  for (const status of [null, 500, 503]) {
    it(`failure (${status ?? "network"}): keeps the id, offers retry, blocks sending`, async () => {
      let fail = true;
      const { controller, store, calls } = setup({
        stored: "abc",
        api: {
          getConversation: async (id) => {
            if (fail) throw new ApiError(status, "down");
            return conversation(id);
          },
        },
      });
      await controller.restore();
      assert.equal(state(controller).status, "restore_failed");
      assert.equal(store.value, "abc");
      assert.equal(store.clears, 0);
      assert.equal(state(controller).banner?.message, RESTORE_MESSAGES.failed);
      assert.deepEqual(await controller.sendMessage("hi"), { ok: false, reason: "busy" });
      assert.equal(calls.chat.length, 0);

      fail = false;
      await controller.retryRestore();
      assert.equal(state(controller).status, "idle");
      assert.equal(texts(controller).length, 4);
      assert.equal(state(controller).banner, null);
    });
  }

  it("retryRestore does nothing unless a restore failed", async () => {
    const { controller, calls } = setup({ stored: "abc" });
    await controller.restore();
    await controller.retryRestore();
    assert.equal(calls.get.length, 1);
  });

  it("New Chat during a slow restore wins: the late response is discarded", async () => {
    const d = deferred<ConversationResponse>();
    const { controller, store } = setup({ stored: "old", api: { getConversation: () => d.promise } });
    const p = controller.restore();
    controller.newChat();
    d.resolve(conversation("old"));
    await p;
    const s = state(controller);
    assert.equal(s.conversationId, null);
    assert.deepEqual(s.messages, []);
    assert.equal(s.status, "idle");
    assert.equal(store.value, null);
  });

  it("a late restore failure after New Chat does not clear or banner the new chat", async () => {
    const d = deferred<ConversationResponse>();
    const { controller } = setup({ stored: "old", api: { getConversation: () => d.promise } });
    const p = controller.restore();
    controller.newChat();
    d.reject(new ApiError(null, "late"));
    await p;
    assert.equal(state(controller).status, "idle");
    assert.equal(state(controller).banner, null);
  });

  it("skips malformed stored messages without crashing", async () => {
    const bad = {
      ...conversation("abc"),
      messages: [
        { role: "system", content: "x", kind: null, sources: null, created_at: "t" },
        { role: "user", content: 5, kind: null, sources: null, created_at: "t" },
        { role: "user", content: "ok", kind: null, sources: null, created_at: "t" },
      ],
    } as unknown as ConversationResponse;
    const { controller } = setup({ stored: "abc", api: { getConversation: async () => bad } });
    await controller.restore();
    assert.deepEqual(texts(controller), ["ok"]);
  });

  it("tolerates a storage that returns blank values", async () => {
    const { controller, calls } = setup({ stored: "" });
    await controller.restore();
    assert.equal(calls.get.length, 0);
  });
});

// --- sending ----------------------------------------------------------------------
describe("sending", () => {
  it("first message creates a conversation and stores only its id", async () => {
    const { controller, calls, store } = setup();
    await controller.restore();
    assert.deepEqual(await controller.sendMessage("What is leave?"), { ok: true });
    assert.deepEqual(calls.chat, [{ question: "What is leave?", id: null }]);
    const s = state(controller);
    assert.equal(s.conversationId, "new-id");
    assert.equal(store.value, "new-id");
    assert.deepEqual(store.writes, ["new-id"]);
    assert.deepEqual(texts(controller), ["What is leave?", "Ten days."]);
    assert.deepEqual(s.messages[1].sources, SRC);
    assert.equal(s.messages[1].loading, undefined);
    assert.equal(s.status, "idle");
  });

  it("the second message continues the same conversation", async () => {
    const { controller, calls, store } = setup();
    await controller.sendMessage("one");
    await controller.sendMessage("two");
    assert.deepEqual(calls.chat.map((c) => c.id), [null, "new-id"]);
    assert.deepEqual(texts(controller), ["one", "Ten days.", "two", "Ten days."]);
    assert.deepEqual(store.writes, ["new-id"]);   // not rewritten for the same id
  });

  it("shows the question and a thinking bubble immediately", async () => {
    const d = deferred<ChatResponse>();
    const { controller } = setup({ api: { sendChat: () => d.promise } });
    const p = controller.sendMessage("hello");
    const s = state(controller);
    assert.equal(s.status, "sending");
    assert.deepEqual(texts(controller), ["hello", THINKING_MESSAGE]);
    assert.equal(s.messages[1].loading, true);
    d.resolve(reply("c1", "Hi"));
    await p;
    assert.deepEqual(texts(controller), ["hello", "Hi"]);
  });

  it("rapid double submission sends exactly one request", async () => {
    const d = deferred<ChatResponse>();
    const { controller, calls } = setup({ api: { sendChat: () => d.promise } });
    const a = controller.sendMessage("same");
    const b = controller.sendMessage("same");
    assert.deepEqual(await b, { ok: false, reason: "busy" });
    d.resolve(reply("c1"));
    await a;
    assert.equal(calls.chat.length, 1);
    assert.deepEqual(texts(controller), ["same", "Ten days."]);
  });

  it("rejects blank questions without a request", async () => {
    const { controller, calls } = setup();
    assert.deepEqual(await controller.sendMessage("   "), { ok: false, reason: "invalid" });
    assert.equal(calls.chat.length, 0);
    assert.deepEqual(state(controller).messages, []);
  });

  it("is blocked while a restore is running", async () => {
    const d = deferred<ConversationResponse>();
    const { controller, calls } = setup({ stored: "abc", api: { getConversation: () => d.promise } });
    const p = controller.restore();
    assert.deepEqual(await controller.sendMessage("x"), { ok: false, reason: "busy" });
    assert.equal(calls.chat.length, 0);
    d.resolve(conversation("abc"));
    await p;
  });

  it("a send before restore ran is not overwritten by a later restore", async () => {
    const { controller, calls } = setup({ stored: "abc" });
    await controller.sendMessage("early");
    await controller.restore();
    assert.equal(calls.get.length, 0);
    assert.deepEqual(texts(controller), ["early", "Ten days."]);
  });

  const failures: Array<[string, number | null, string]> = [
    ["422", 422, SEND_ERRORS.invalid],
    ["502", 502, SEND_ERRORS.rejected],
    ["503", 503, SEND_ERRORS.unavailable],
    ["network", null, SEND_ERRORS.network],
    ["500", 500, ERROR_MESSAGE],
  ];

  for (const [label, status, message] of failures) {
    it(`${label} failure rolls the optimistic messages back and restores the draft`, async () => {
      const { controller, store } = setup({
        api: { sendChat: async () => { throw new ApiError(status, "boom"); } },
      });
      assert.deepEqual(await controller.sendMessage("my question"), { ok: false, reason: "failed" });
      const s = state(controller);
      assert.deepEqual(s.messages, []);                   // no duplicate / orphan messages
      assert.equal(s.status, "idle");
      assert.deepEqual(s.banner, { tone: "error", message });
      assert.equal(s.draft?.text, "my question");
      assert.equal(store.value, null);                    // nothing stored for a failed first turn
    });
  }

  it("failure in an existing conversation keeps the earlier messages intact", async () => {
    let fail = false;
    const { controller, store } = setup({
      api: {
        sendChat: async (q, id) => {
          if (fail) throw new ApiError(503, "x");
          return reply(id ?? "c1");
        },
      },
    });
    await controller.sendMessage("one");
    fail = true;
    await controller.sendMessage("two");
    assert.deepEqual(texts(controller), ["one", "Ten days."]);
    assert.equal(state(controller).conversationId, "c1");
    assert.equal(store.value, "c1");
    fail = false;
    await controller.sendMessage("two");                   // the retry works, once
    assert.deepEqual(texts(controller), ["one", "Ten days.", "two", "Ten days."]);
  });

  it("each failure produces a new draft id, so the same text can be restored again", async () => {
    const { controller } = setup({
      api: { sendChat: async () => { throw new ApiError(503, "x"); } },
    });
    await controller.sendMessage("q");
    const first = state(controller).draft?.id;
    await controller.sendMessage("q");
    assert.notEqual(state(controller).draft?.id, first);
  });

  it("404 on send: the conversation is gone, so the id and transcript are cleared", async () => {
    let gone = false;
    const { controller, store } = setup({
      api: {
        sendChat: async (q, id) => {
          if (gone) throw goneError();
          return reply(id ?? "c1");
        },
      },
    });
    await controller.sendMessage("one");
    gone = true;
    await controller.sendMessage("two");
    const s = state(controller);
    assert.equal(s.conversationId, null);
    assert.deepEqual(s.messages, []);
    assert.equal(store.value, null);
    assert.equal(s.banner?.message, SEND_ERRORS.conversationGone);
    assert.equal(s.draft?.text, "two");
    gone = false;
    await controller.sendMessage("fresh");                 // starts a NEW conversation
    assert.equal(state(controller).conversationId, "c1");
  });

  it("a malformed success response is treated as a failure", async () => {
    const { controller } = setup({
      api: { sendChat: async () => ({ answer: 5 }) as unknown as ChatResponse },
    });
    await controller.sendMessage("q");
    assert.deepEqual(state(controller).messages, []);
    assert.equal(state(controller).banner?.message, ERROR_MESSAGE);
    assert.equal(state(controller).conversationId, null);
  });

  it("a response arriving after New Chat is discarded and its id never stored", async () => {
    const d = deferred<ChatResponse>();
    const { controller, store } = setup({ api: { sendChat: () => d.promise } });
    const p = controller.sendMessage("slow");
    controller.newChat();
    d.resolve(reply("stale-id"));
    assert.deepEqual(await p, { ok: false, reason: "stale" });
    const s = state(controller);
    assert.equal(s.conversationId, null);
    assert.deepEqual(s.messages, []);
    assert.equal(s.status, "idle");
    assert.equal(store.value, null);
  });

  it("a failure arriving after New Chat leaves the new chat alone", async () => {
    const d = deferred<ChatResponse>();
    const { controller } = setup({ api: { sendChat: () => d.promise } });
    const p = controller.sendMessage("slow");
    controller.newChat();
    d.reject(new ApiError(503, "x"));
    await p;
    assert.equal(state(controller).banner, null);
    assert.equal(state(controller).draft, null);
  });

  it("after New Chat a new send is allowed while the old one is still pending", async () => {
    const slow = deferred<ChatResponse>();
    let n = 0;
    const { controller, calls } = setup({
      api: { sendChat: () => (n++ === 0 ? slow.promise : Promise.resolve(reply("fresh-id", "Fresh"))) },
    });
    const old = controller.sendMessage("old");
    controller.newChat();
    await controller.sendMessage("new");
    slow.resolve(reply("old-id", "Old"));
    await old;
    assert.deepEqual(texts(controller), ["new", "Fresh"]);
    assert.equal(state(controller).conversationId, "fresh-id");
    assert.deepEqual(calls.chat.map((c) => c.id), [null, null]);
  });
});

// --- new chat ----------------------------------------------------------------------
describe("new chat", () => {
  it("clears id, messages and banner without deleting anything on the server", async () => {
    const { controller, calls, store } = setup();
    await controller.sendMessage("one");
    controller.newChat();
    const s = state(controller);
    assert.equal(s.conversationId, null);
    assert.deepEqual(s.messages, []);
    assert.equal(s.banner, null);
    assert.equal(store.value, null);
    assert.equal(calls.del.length, 0);
  });

  it("the next message creates a separate conversation", async () => {
    let counter = 0;
    const { controller, calls } = setup({
      api: { sendChat: async (q, id) => reply(id ?? `c${++counter}`) },
    });
    await controller.sendMessage("one");
    controller.newChat();
    await controller.sendMessage("two");
    assert.deepEqual(calls.chat.map((c) => c.id), [null, null]);
    assert.equal(state(controller).conversationId, "c2");
    assert.deepEqual(texts(controller), ["two", "Ten days."]);
  });

  it("recovers from a failed restore", async () => {
    const { controller, store } = setup({
      stored: "abc",
      api: { getConversation: async () => { throw new ApiError(null, "down"); } },
    });
    await controller.restore();
    controller.newChat();
    assert.equal(state(controller).status, "idle");
    assert.equal(state(controller).banner, null);
    assert.equal(store.value, null);
  });

  it("is ignored while a delete is in progress", async () => {
    const d = deferred<void>();
    const { controller } = setup({ api: { deleteConversation: () => d.promise } });
    await controller.sendMessage("one");
    const del = controller.deleteConversation();
    controller.newChat();
    assert.equal(state(controller).conversationId, "new-id");
    assert.equal(state(controller).status, "deleting");
    d.resolve();
    await del;
  });
});

// --- delete -------------------------------------------------------------------------
describe("deleting", () => {
  it("success: calls the API, then clears id, storage and messages", async () => {
    const { controller, calls, store } = setup();
    await controller.sendMessage("one");
    assert.equal(await controller.deleteConversation(), true);
    const s = state(controller);
    assert.deepEqual(calls.del, ["new-id"]);
    assert.equal(s.conversationId, null);
    assert.deepEqual(s.messages, []);
    assert.equal(store.value, null);
    assert.equal(s.status, "idle");
    assert.deepEqual(s.banner, { tone: "info", message: DELETE_MESSAGES.done });
  });

  it("failure: the conversation, id and storage are kept, with an error", async () => {
    for (const status of [null, 500, 503]) {
      const { controller, store } = setup({
        api: { deleteConversation: async () => { throw new ApiError(status, "x"); } },
      });
      await controller.sendMessage("one");
      assert.equal(await controller.deleteConversation(), false);
      const s = state(controller);
      assert.equal(s.conversationId, "new-id");
      assert.deepEqual(texts(controller), ["one", "Ten days."]);
      assert.equal(store.value, "new-id");
      assert.equal(s.status, "idle");
      assert.deepEqual(s.banner, { tone: "error", message: DELETE_MESSAGES.failed });
      assert.equal(controller.canDelete(), true);          // can try again
    }
  });

  it("404 means it is already gone: treated as success", async () => {
    const { controller, store } = setup({
      api: { deleteConversation: async () => { throw goneError(); } },
    });
    await controller.sendMessage("one");
    assert.equal(await controller.deleteConversation(), true);
    assert.equal(state(controller).conversationId, null);
    assert.equal(store.value, null);
  });

  it("is unavailable without a conversation", async () => {
    const { controller, calls } = setup();
    assert.equal(controller.canDelete(), false);
    assert.equal(await controller.deleteConversation(), false);
    assert.equal(calls.del.length, 0);
  });

  it("is unavailable while sending, restoring, or already deleting", async () => {
    const send = deferred<ChatResponse>();
    const a = setup({ api: { sendChat: () => send.promise } });
    const p = a.controller.sendMessage("x");
    assert.equal(a.controller.canDelete(), false);
    assert.equal(await a.controller.deleteConversation(), false);
    send.resolve(reply("c1"));
    await p;

    const restore = deferred<ConversationResponse>();
    const b = setup({ stored: "abc", api: { getConversation: () => restore.promise } });
    const r = b.controller.restore();
    assert.equal(await b.controller.deleteConversation(), false);
    assert.equal(b.calls.del.length, 0);
    restore.resolve(conversation("abc"));
    await r;

    const del = deferred<void>();
    const c = setup({ api: { deleteConversation: () => del.promise } });
    await c.controller.sendMessage("x");
    const first = c.controller.deleteConversation();
    assert.equal(await c.controller.deleteConversation(), false);
    del.resolve();
    await first;
    assert.equal(c.calls.del.length, 1);
  });

  it("while deleting, sending is blocked", async () => {
    const del = deferred<void>();
    const { controller, calls } = setup({ api: { deleteConversation: () => del.promise } });
    await controller.sendMessage("x");
    const p = controller.deleteConversation();
    assert.deepEqual(await controller.sendMessage("y"), { ok: false, reason: "busy" });
    assert.equal(calls.chat.length, 1);
    del.resolve();
    await p;
  });

  it("a deleted conversation id left in storage is handled on the next load", async () => {
    const { controller, store } = setup({
      stored: "deleted-elsewhere",
      api: { getConversation: async () => { throw goneError(); } },
    });
    await controller.restore();
    assert.equal(store.value, null);
    assert.equal(state(controller).status, "idle");
  });
});

// --- banners ------------------------------------------------------------------------
describe("banner", () => {
  it("can be dismissed and is cleared by the next send", async () => {
    const { controller } = setup({
      api: { sendChat: async () => { throw new ApiError(503, "x"); } },
    });
    await controller.sendMessage("q");
    assert.ok(state(controller).banner);
    controller.dismissBanner();
    assert.equal(state(controller).banner, null);
    await controller.sendMessage("q");
    assert.ok(state(controller).banner);
  });
});

// --- backend contract ---------------------------------------------------------------
describe("only the id is persisted", () => {
  it("storage is written with ids only, never message text", async () => {
    const { controller, store } = setup();
    await controller.sendMessage("a secret question");
    assert.deepEqual(store.writes, ["new-id"]);
    assert.ok(!JSON.stringify(store).includes("secret"));
  });
});
