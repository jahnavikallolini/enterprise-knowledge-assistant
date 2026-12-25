import assert from "node:assert/strict";
import { describe, it } from "node:test";

import axios, { AxiosError } from "axios";

import {
  ApiError,
  isConversationFull,
  isConversationNotFound,
  isTimeout,
} from "../lib/apiError.ts";
import { bannerActions } from "../lib/bannerModel.ts";
import {
  CONVERSATION_FULL_DETAIL,
  CONVERSATION_NOT_FOUND_DETAIL,
  DELETE_MESSAGES,
  ERROR_MESSAGE,
  RESTORE_MESSAGES,
  SEND_ERRORS,
} from "../constants/chat.ts";
import { toApiError } from "../services/errors.ts";
import {
  A, B, C, conversation, deferred, harness, reply, settle,
} from "./helpers.ts";

import type { ChatResponse, ConversationResponse } from "../types/index.ts";

type H = ReturnType<typeof harness>;

const gone = () => new ApiError(404, "nf", { detail: CONVERSATION_NOT_FOUND_DETAIL });
const proxy404 = () => new ApiError(404, "Not Found", { detail: "Not Found" });
const bare404 = () => new ApiError(404, "Not Found");
const full = () => new ApiError(409, "conflict", { detail: CONVERSATION_FULL_DETAIL });
const state = (h: H) => h.controller.getSnapshot();
const texts = (h: H) => state(h).messages.map((m) => m.message);
const never = () => new Promise<never>(() => {});

function axiosError(status: number, data: unknown) {
  return new AxiosError("bad", "ERR_BAD_REQUEST", undefined, undefined, {
    status, statusText: "", data, headers: {}, config: {} as never,
  });
}

// === ApiError detail preservation ================================================
describe("ApiError detail", () => {
  it("keeps the backend's string detail and the status", () => {
    const e = toApiError(axiosError(404, { detail: CONVERSATION_NOT_FOUND_DETAIL }));
    assert.equal(e.status, 404);
    assert.equal(e.detail, CONVERSATION_NOT_FOUND_DETAIL);
    assert.ok(isConversationNotFound(e));
  });

  it("ignores non-string details (422 lists) and non-object bodies", () => {
    assert.equal(toApiError(axiosError(422, { detail: [{ loc: ["body"] }] })).detail, null);
    assert.equal(toApiError(axiosError(404, "<html>Not Found</html>")).detail, null);
    assert.equal(toApiError(axiosError(404, null)).detail, null);
  });

  it("only the exact backend detail is a missing conversation", () => {
    assert.ok(isConversationNotFound(gone()));
    for (const e of [
      proxy404(), bare404(),
      new ApiError(404, "x", { detail: "Conversation not found" }),
      new ApiError(404, "x", { detail: "conversation not found." }),
      new ApiError(404, "x", { detail: `${CONVERSATION_NOT_FOUND_DETAIL} ` }),
      new ApiError(500, "x", { detail: CONVERSATION_NOT_FOUND_DETAIL }),
      new Error("x"), null, undefined,
    ]) {
      assert.equal(isConversationNotFound(e), false);
    }
  });

  it("only the exact backend detail on a 409 is the conversation limit", () => {
    assert.ok(isConversationFull(full()));
    assert.equal(isConversationFull(new ApiError(409, "x", { detail: "Conflict" })), false);
    assert.equal(isConversationFull(new ApiError(409, "x")), false);
    assert.equal(isConversationFull(new ApiError(422, "x", { detail: CONVERSATION_FULL_DETAIL })), false);
  });

  it("classifies timeouts and cancellations apart from HTTP errors", () => {
    const timedOut = toApiError(new AxiosError("timeout", "ECONNABORTED"));
    assert.equal(timedOut.kind, "timeout");
    assert.ok(isTimeout(timedOut) && timedOut.status === null);
    assert.equal(timedOut.isNetworkError, false);
    assert.equal(toApiError(new AxiosError("t", "ETIMEDOUT")).kind, "timeout");
    assert.equal(toApiError(new AxiosError("Network Error", "ERR_NETWORK")).kind, "network");
    const canceled = toApiError(new axios.CanceledError("canceled"));
    assert.equal(canceled.kind, "canceled");
    assert.equal(isConversationNotFound(canceled), false);
  });
});

// === 404 classification: restore, send, delete ===================================
describe("404 classification", () => {
  it("restore: the backend's 404 clears the stale id with a notice", async () => {
    const h = harness({ stored: A, api: { getConversation: async () => { throw gone(); } } });
    await h.controller.restore();
    assert.equal(h.store.value, null);
    assert.equal(state(h).conversationId, null);
    assert.deepEqual(state(h).banner, { tone: "info", message: RESTORE_MESSAGES.gone });
  });

  it("restore: a proxy/unrelated 404 keeps the id and offers retry", async () => {
    for (const make of [proxy404, bare404]) {
      const h = harness({ stored: A, api: { getConversation: async () => { throw make(); } } });
      await h.controller.restore();
      assert.equal(h.store.value, A);
      assert.equal(h.store.clears, 0);
      assert.equal(state(h).conversationId, A);
      assert.equal(state(h).status, "restore_failed");
      assert.equal(state(h).banner?.tone, "error");
    }
  });

  it("send: the backend's 404 clears the stale conversation and explains", async () => {
    const h = harness({ stored: A, api: { sendChat: async () => { throw gone(); } } });
    await h.controller.restore();
    await h.controller.sendMessage("hello");
    assert.equal(h.store.value, null);
    assert.equal(state(h).conversationId, null);
    assert.deepEqual(state(h).messages, []);
    assert.equal(state(h).banner?.message, SEND_ERRORS.conversationGone);
    assert.equal(state(h).draft?.text, "hello");
  });

  it("send: any other 404 keeps the conversation, transcript and storage", async () => {
    for (const make of [proxy404, bare404]) {
      const h = harness({ stored: A, api: { sendChat: async () => { throw make(); } } });
      await h.controller.restore();
      const before = texts(h);
      await h.controller.sendMessage("hello");
      assert.equal(h.store.value, A);
      assert.equal(h.store.clears, 0);
      assert.equal(state(h).conversationId, A);
      assert.deepEqual(texts(h), before);
      assert.equal(state(h).banner?.message, SEND_ERRORS.notFound);
      assert.equal(state(h).draft?.text, "hello");
      assert.equal(state(h).status, "idle");
    }
  });

  it("delete: the backend's 404 counts as a successful deletion", async () => {
    const h = harness({ stored: A, api: { deleteConversation: async () => { throw gone(); } } });
    await h.controller.restore();
    assert.equal(await h.controller.deleteConversation(), true);
    assert.equal(h.store.value, null);
    assert.equal(state(h).conversationId, null);
    assert.equal(state(h).banner?.message, DELETE_MESSAGES.done);
  });

  it("delete: any other 404 is a failure and keeps everything", async () => {
    for (const make of [proxy404, bare404]) {
      const h = harness({ stored: A, api: { deleteConversation: async () => { throw make(); } } });
      await h.controller.restore();
      assert.equal(await h.controller.deleteConversation(), false);
      assert.equal(h.store.value, A);
      assert.equal(state(h).conversationId, A);
      assert.equal(state(h).messages.length, 2);
      assert.equal(state(h).banner?.message, DELETE_MESSAGES.failed);
      assert.equal(state(h).status, "idle");
    }
  });
});

// === 409 conversation limit ======================================================
describe("409 conversation limit", () => {
  async function fullConversation() {
    const h = harness({ stored: A, api: { sendChat: async () => { throw full(); } } });
    await h.controller.restore();
    return h;
  }

  it("keeps the conversation and transcript, restores the draft, shows a message", async () => {
    const h = await fullConversation();
    const before = texts(h);
    await h.controller.sendMessage("one more");
    assert.equal(state(h).conversationId, A);
    assert.equal(h.store.value, A);
    assert.equal(h.store.clears, 0);
    assert.deepEqual(texts(h), before);                 // optimistic messages removed
    assert.equal(state(h).status, "idle");
    assert.equal(state(h).draft?.text, "one more");
    assert.equal(state(h).banner?.message, SEND_ERRORS.conversationFull);
    assert.equal(state(h).banner?.tone, "error");
    assert.equal(state(h).banner?.action, "new_chat");
  });

  it("offers Start new chat (and not Retry) through the banner model", async () => {
    const h = await fullConversation();
    await h.controller.sendMessage("x");
    assert.deepEqual(bannerActions(state(h).banner!, state(h).status), { retry: false, newChat: true });
    assert.deepEqual(
      bannerActions({ tone: "error", message: "m" }, "restore_failed"),
      { retry: true, newChat: false });
  });

  it("Start new chat leaves the old conversation on the server and never resends", async () => {
    const h = await fullConversation();
    await h.controller.sendMessage("one more");
    h.controller.newChat();                              // what the banner button calls
    assert.equal(state(h).conversationId, null);
    assert.deepEqual(state(h).messages, []);
    assert.equal(h.store.value, null);
    assert.equal(h.calls.del.length, 0);                 // nothing deleted
    await settle();
    assert.equal(h.calls.chat.length, 1);                // nothing automatically resent
  });

  it("a different 409 is not treated as the conversation limit", async () => {
    for (const e of [new ApiError(409, "c", { detail: "Conflict" }), new ApiError(409, "c")]) {
      const h = harness({ stored: A, api: { sendChat: async () => { throw e; } } });
      await h.controller.restore();
      await h.controller.sendMessage("q");
      assert.equal(state(h).banner?.message, ERROR_MESSAGE);
      assert.equal(state(h).banner?.action, undefined);
      assert.equal(state(h).conversationId, A);
    }
  });

  it("a limit reached mid-conversation keeps the earlier turns", async () => {
    let n = 0;
    const h = harness({ stored: A, api: { sendChat: async () => { if (n++ === 1) throw full(); return reply(A, "ok"); } } });
    await h.controller.restore();
    await h.controller.sendMessage("first");
    const kept = texts(h);
    await h.controller.sendMessage("second");
    assert.deepEqual(texts(h), kept);
  });
});

// === retry after another tab cleared the id ======================================
describe("retry after storage changes", () => {
  it("returns to a clean new-chat state without a request", async () => {
    const h = harness({ stored: A, api: { getConversation: async () => { throw new ApiError(null, "net"); } } });
    await h.controller.restore();
    assert.equal(state(h).status, "restore_failed");
    h.store.value = null;                                // another tab cleared the id
    const gets = h.calls.get.length;
    await h.controller.retryRestore();
    assert.equal(h.calls.get.length, gets);              // no unnecessary GET
    const s = state(h);
    assert.equal(s.status, "idle");
    assert.equal(s.banner, null);
    assert.equal(s.conversationId, null);
    assert.deepEqual(s.messages, []);
    await h.controller.sendMessage("fresh");
    assert.equal(h.calls.chat.at(-1)?.id, null);         // starts a new conversation
  });

  it("still retries normally while the id is stored", async () => {
    let fail = true;
    const h = harness({ stored: A, api: { getConversation: async (id) => { if (fail) throw new ApiError(null, "n"); return conversation(id); } } });
    await h.controller.restore();
    fail = false;
    await h.controller.retryRestore();
    assert.equal(state(h).status, "idle");
    assert.equal(state(h).messages.length, 2);
  });
});

// === send result and draft ========================================================
describe("submissions and drafts", () => {
  it("a rejected submission reports it synchronously and changes nothing", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ api: { sendChat: () => d.promise } });
    const first = h.controller.submitMessage("one");
    assert.equal(first.accepted, true);
    const before = state(h);
    const second = h.controller.submitMessage("two");
    assert.deepEqual(second, { accepted: false, reason: "busy" });
    assert.equal(state(h), before);                      // no state change at all
    assert.equal(h.calls.chat.length, 1);
    d.resolve(reply(A));
    if (first.accepted) await first.done;
  });

  it("blank text is rejected as invalid", () => {
    const h = harness();
    assert.deepEqual(h.controller.submitMessage("   "), { accepted: false, reason: "invalid" });
    assert.equal(h.calls.chat.length, 0);
  });

  it("many rapid submissions create exactly one request", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ api: { sendChat: () => d.promise } });
    const results = Array.from({ length: 20 }, (_, i) => h.controller.submitMessage(`q${i}`));
    assert.equal(results.filter((r) => r.accepted).length, 1);
    assert.equal(h.calls.chat.length, 1);
    d.resolve(reply(A));
    await settle();
    assert.equal(state(h).messages.filter((m) => m.role === "user").length, 1);
  });

  it("accepting a submission clears an earlier failed draft", async () => {
    const d = deferred<ChatResponse>();
    let fail = true;
    const h = harness({ api: { sendChat: () => (fail ? Promise.reject(new ApiError(503, "x")) : d.promise) } });
    await h.controller.sendMessage("first");
    assert.equal(state(h).draft?.text, "first");
    fail = false;
    const s = h.controller.submitMessage("second");
    assert.equal(s.accepted, true);
    assert.equal(state(h).draft, null);                  // cleared when the request starts
    d.resolve(reply(A));
    if (s.accepted) await s.done;
    assert.equal(state(h).draft, null);
  });

  it("a failed accepted send restores its own text as a new draft each time", async () => {
    const h = harness({ api: { sendChat: async () => { throw new ApiError(502, "x"); } } });
    await h.controller.sendMessage("one");
    const first = state(h).draft!;
    await h.controller.sendMessage("two");
    const second = state(h).draft!;
    assert.equal(first.text, "one");
    assert.equal(second.text, "two");
    assert.notEqual(first.id, second.id);                // each failure is applied once
  });

  it("a stale response never restores a draft or rolls anything back", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ stored: A, api: { sendChat: () => d.promise } });
    await h.controller.restore();
    const s = h.controller.submitMessage("q");
    h.controller.newChat();
    d.reject(new ApiError(503, "late"));
    if (s.accepted) assert.deepEqual(await s.done, { ok: false, reason: "stale" });
    assert.equal(state(h).draft, null);
    assert.equal(state(h).banner, null);
  });
});

// === timeouts and cancellation ===================================================
describe("timeouts", () => {
  it("a chat timeout rolls back, keeps the draft, warns, and does not retry", async () => {
    let signal: AbortSignal | undefined;
    const h = harness({
      stored: A, timeouts: { chat: 20 },
      api: { sendChat: (_q, _id, s) => { signal = s; return never(); } },
    });
    await h.controller.restore();
    const before = texts(h);
    const result = await h.controller.sendMessage("slow");
    assert.deepEqual(result, { ok: false, reason: "failed" });
    assert.equal(state(h).status, "idle");               // not stuck in "sending"
    assert.deepEqual(texts(h), before);
    assert.equal(state(h).banner?.message, SEND_ERRORS.timeout);
    assert.equal(state(h).draft?.text, "slow");
    assert.equal(state(h).conversationId, A);            // a timeout is not "not found"
    assert.equal(h.store.value, A);
    assert.equal(signal?.aborted, true);                 // the request was aborted
    await settle();
    assert.equal(h.calls.chat.length, 1);                // no automatic retry
  });

  it("recovers: the next send after a timeout works", async () => {
    let n = 0;
    const h = harness({
      timeouts: { chat: 20 },
      api: { sendChat: () => (n++ === 0 ? never() : Promise.resolve(reply(A, "fine"))) },
    });
    await h.controller.sendMessage("a");
    assert.equal(state(h).status, "idle");
    assert.deepEqual(await h.controller.sendMessage("b"), { ok: true });
    assert.equal(texts(h).at(-1), "fine");
  });

  it("a restore timeout is retryable and keeps the id", async () => {
    let n = 0;
    const h = harness({
      stored: A, timeouts: { get: 20 },
      api: { getConversation: (id) => (n++ === 0 ? never() : Promise.resolve(conversation(id))) },
    });
    await h.controller.restore();
    assert.equal(state(h).status, "restore_failed");
    assert.equal(state(h).banner?.message, RESTORE_MESSAGES.timeout);
    assert.equal(h.store.value, A);
    await h.controller.retryRestore();
    assert.equal(state(h).status, "idle");
    assert.equal(state(h).messages.length, 2);
  });

  it("a delete timeout keeps the conversation and says it may have gone through", async () => {
    const h = harness({ stored: A, timeouts: { delete: 20 }, api: { deleteConversation: never } });
    await h.controller.restore();
    assert.equal(await h.controller.deleteConversation(), false);
    assert.equal(state(h).status, "idle");
    assert.equal(state(h).conversationId, A);
    assert.equal(h.store.value, A);
    assert.equal(state(h).banner?.message, DELETE_MESSAGES.timeout);
  });

  it("a timeout is not mistaken for a missing conversation", async () => {
    const h = harness({ stored: A, timeouts: { get: 10 }, api: { getConversation: never } });
    await h.controller.restore();
    assert.equal(h.store.clears, 0);
    assert.notEqual(state(h).banner?.message, RESTORE_MESSAGES.gone);
  });

  it("every timer is cleared when requests finish, however they end", async () => {
    const MARK = 60_000;
    const created = new Set<unknown>();
    const cleared = new Set<unknown>();
    const realSet = globalThis.setTimeout;
    const realClear = globalThis.clearTimeout;
    globalThis.setTimeout = ((fn: () => void, ms?: number, ...rest: unknown[]) => {
      const t = realSet(fn, ms, ...rest);
      if (ms === MARK) created.add(t);
      return t;
    }) as typeof setTimeout;
    globalThis.clearTimeout = ((t: never) => {
      if (created.has(t)) cleared.add(t);
      realClear(t);
    }) as typeof clearTimeout;
    try {
      const h = harness({
        stored: A, timeouts: { chat: MARK, get: MARK, delete: MARK },
        api: { sendChat: async (_q, id) => { if (!id) throw new ApiError(503, "x"); return reply(A); } },
      });
      await h.controller.restore();                      // success
      await h.controller.sendMessage("ok");              // success
      h.controller.newChat();
      await h.controller.sendMessage("fails");           // failure
      assert.ok(created.size >= 3);
      assert.equal(cleared.size, created.size);
    } finally {
      globalThis.setTimeout = realSet;
      globalThis.clearTimeout = realClear;
    }
  });

  it("a late response after a timeout cannot change the state", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ timeouts: { chat: 15 }, api: { sendChat: () => d.promise } });
    await h.controller.sendMessage("slow");
    const after = state(h);
    d.resolve(reply(A, "too late"));
    await settle();
    assert.equal(state(h), after);
    assert.equal(h.store.value, null);
  });
});

describe("cancellation", () => {
  it("New Chat aborts an in-flight restore request", async () => {
    const d = deferred<ConversationResponse>();
    const h = harness({ stored: A, api: { getConversation: () => d.promise } });
    const restoring = h.controller.restore();
    const restoreSignal = h.calls.get[0].signal!;
    h.controller.newChat();
    assert.equal(restoreSignal.aborted, true);
    await restoring;                                     // settles, nothing stuck
    assert.equal(state(h).status, "idle");
    d.resolve(conversation(A));
    await settle();
    assert.equal(state(h).conversationId, null);          // the old result changed nothing
    assert.deepEqual(state(h).messages, []);
  });

  it("cancelling an old request does not cancel the newer one", async () => {
    const first = deferred<ConversationResponse>();
    const second = deferred<ConversationResponse>();
    const queue = [first, second];
    const h = harness({ stored: A, api: { getConversation: () => queue.shift()!.promise } });
    h.controller.startSync();
    const p1 = h.controller.restore();
    h.emit(B);                                           // another tab selects B
    const [s1, s2] = h.calls.get.map((c) => c.signal!);
    assert.equal(s1.aborted, true);
    assert.equal(s2.aborted, false);                     // B's request is untouched
    second.resolve(conversation(B, "from B"));
    await p1;
    await settle();
    assert.equal(state(h).conversationId, B);
    assert.equal(texts(h).at(-1), "from B");
    first.resolve(conversation(A, "from A"));            // older request finishing later
    await settle();
    assert.equal(texts(h).at(-1), "from B");
  });

  it("New Chat does not abort an in-flight send", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ api: { sendChat: () => d.promise } });
    h.controller.submitMessage("first");
    const signal = h.calls.chat[0].signal!;
    h.controller.newChat();
    assert.equal(signal.aborted, false);                 // its reply is still needed (orphan cleanup)
    d.resolve(reply(A));
    await settle();
  });
});

// === multi-tab synchronisation =====================================================
describe("multi-tab storage events", () => {
  it("another tab clearing the id puts this tab into a new-chat state", async () => {
    const h = harness({ stored: A });
    h.controller.startSync();
    await h.controller.restore();
    h.emit(null);
    const s = state(h);
    assert.equal(s.conversationId, null);
    assert.deepEqual(s.messages, []);
    assert.equal(s.status, "idle");
    assert.equal(s.banner?.message, RESTORE_MESSAGES.cleared);
    await h.controller.sendMessage("new");
    assert.equal(h.calls.chat.at(-1)?.id, null);
  });

  it("another tab selecting a different id restores that conversation", async () => {
    const h = harness({ stored: A });
    h.controller.startSync();
    await h.controller.restore();
    h.emit(B);
    assert.equal(state(h).status, "restoring");
    await settle();
    assert.equal(state(h).conversationId, B);
    assert.equal(state(h).status, "idle");
    assert.equal(state(h).banner?.message, RESTORE_MESSAGES.switched);
    assert.equal(state(h).messages.length, 2);
    assert.deepEqual(h.calls.get.map((c) => c.id), [A, B]);
  });

  it("never writes to storage in response (no echo loops)", async () => {
    const h = harness({ stored: A });
    h.controller.startSync();
    await h.controller.restore();
    const writes = h.store.writes.length;
    const clears = h.store.clears;
    h.emit(B);
    await settle();
    h.emit(null);
    h.emit(C);
    await settle();
    assert.equal(h.store.writes.length, writes);
    assert.equal(h.store.clears, clears);
  });

  it("ignores events that do not change the active conversation", async () => {
    const h = harness({ stored: A });
    h.controller.startSync();
    await h.controller.restore();
    const snapshot = state(h);
    h.emit(A);                                           // same id
    h.emit("not-a-uuid");                                // garbage
    h.emit("   ");                                       // blank
    assert.equal(state(h), snapshot);
    assert.equal(h.calls.get.length, 1);
  });

  it("a clear while already in a new chat changes nothing", async () => {
    const h = harness();
    h.controller.startSync();
    await h.controller.restore();
    const snapshot = state(h);
    h.emit(null);
    assert.equal(state(h), snapshot);
  });

  it("events before the initial restore are left to that restore", async () => {
    const h = harness({ stored: A });
    h.controller.startSync();
    h.emit(B);                                           // restore() reads the current id
    assert.equal(h.calls.get.length, 0);
    await h.controller.restore();
    assert.deepEqual(h.calls.get.map((c) => c.id), [B]);
  });

  it("an older tab's slow restore cannot overwrite a newer selection", async () => {
    const slowA = deferred<ConversationResponse>();
    const h = harness({
      stored: A,
      api: { getConversation: (id) => (id === A ? slowA.promise : Promise.resolve(conversation(id, `from ${id}`))) },
    });
    h.controller.startSync();
    const restoring = h.controller.restore();
    h.emit(B);
    await settle();
    assert.equal(state(h).conversationId, B);
    slowA.resolve(conversation(A, "from A"));
    await restoring;
    await settle();
    assert.equal(state(h).conversationId, B);
    assert.equal(texts(h).at(-1), `from ${B}`);
    assert.equal(h.store.value, B);
  });

  it("rapid changes: the last one wins whatever order replies arrive in", async () => {
    const replies = new Map<string, ReturnType<typeof deferred<ConversationResponse>>>();
    const h = harness({
      stored: A,
      api: { getConversation: (id) => { const d = deferred<ConversationResponse>(); replies.set(id, d); return d.promise; } },
    });
    h.controller.startSync();
    void h.controller.restore();
    h.emit(B);
    h.emit(C);
    replies.get(C)!.resolve(conversation(C, "from C"));
    await settle();
    replies.get(B)!.resolve(conversation(B, "from B"));
    replies.get(A)!.resolve(conversation(A, "from A"));
    await settle();
    assert.equal(state(h).conversationId, C);
    assert.equal(texts(h).at(-1), "from C");
  });

  it("a send in flight when another tab switches is abandoned and its text returned", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ stored: A, api: { sendChat: () => d.promise } });
    h.controller.startSync();
    await h.controller.restore();
    const s = h.controller.submitMessage("my question");
    h.emit(B);
    assert.equal(state(h).draft?.text, "my question");
    d.resolve(reply(A, "answer for A"));
    if (s.accepted) assert.deepEqual(await s.done, { ok: false, reason: "stale" });
    await settle();
    assert.equal(state(h).conversationId, B);
    assert.ok(!texts(h).includes("answer for A"));
    assert.equal(h.store.value, B);                      // not overwritten by the old reply
  });

  it("startSync is idempotent and stoppable", () => {
    const h = harness({ stored: A });
    const stop1 = h.controller.startSync();
    const stop2 = h.controller.startSync();              // Strict Mode style re-subscribe
    assert.equal(h.listeners.size, 1);
    stop1();                                             // a stale stop must not drop the live one
    assert.equal(h.listeners.size, 1);
    stop2();
    assert.equal(h.listeners.size, 0);
  });
});

// === orphaned first messages =======================================================
describe("orphan cleanup", () => {
  it("deletes the conversation a New-Chat-abandoned first message created", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ api: { sendChat: () => d.promise } });
    const s = h.controller.submitMessage("first ever");
    h.controller.newChat();
    d.resolve(reply(A));
    if (s.accepted) assert.deepEqual(await s.done, { ok: false, reason: "stale" });
    assert.deepEqual(h.calls.del.map((c) => c.id), [A]);
    assert.equal(state(h).conversationId, null);          // the current chat is untouched
    assert.deepEqual(state(h).messages, []);
    assert.equal(h.store.value, null);
    assert.equal(h.diagnostics.length, 0);
  });

  it("never touches a stale reply for an existing conversation", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ stored: A, api: { sendChat: () => d.promise } });
    await h.controller.restore();
    const s = h.controller.submitMessage("follow-up");
    h.controller.newChat();
    d.resolve(reply(A));
    if (s.accepted) await s.done;
    assert.equal(h.calls.del.length, 0);
  });

  it("never deletes a conversation that has become active", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ api: { sendChat: () => d.promise } });
    h.controller.startSync();
    await h.controller.restore();
    const s = h.controller.submitMessage("first");
    h.emit(A);                                           // another tab opened that very id
    await settle();
    assert.equal(state(h).conversationId, A);
    d.resolve(reply(A));
    if (s.accepted) await s.done;
    assert.equal(h.calls.del.length, 0);                 // it is now the active conversation
    assert.equal(state(h).conversationId, A);
  });

  it("a stale failure deletes nothing", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ api: { sendChat: () => d.promise } });
    const s = h.controller.submitMessage("first");
    h.controller.newChat();
    d.reject(new ApiError(503, "x"));
    if (s.accepted) await s.done;
    assert.equal(h.calls.del.length, 0);
  });

  it("a failed cleanup is a diagnostic and does not disturb the chat", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({
      api: { sendChat: () => d.promise, deleteConversation: async () => { throw new ApiError(503, "down"); } },
    });
    const s = h.controller.submitMessage("first");
    h.controller.newChat();
    d.resolve(reply(A));
    if (s.accepted) assert.deepEqual(await s.done, { ok: false, reason: "stale" });
    assert.equal(h.diagnostics.length, 1);
    assert.match(h.diagnostics[0].message, /abandoned/);
    assert.equal(state(h).status, "idle");
    assert.equal(state(h).banner, null);
    assert.equal(state(h).conversationId, null);
  });

  it("an already-deleted orphan (404) is not a diagnostic", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({ api: { sendChat: () => d.promise, deleteConversation: async () => { throw gone(); } } });
    const s = h.controller.submitMessage("first");
    h.controller.newChat();
    d.resolve(reply(A));
    if (s.accepted) await s.done;
    assert.equal(h.diagnostics.length, 0);
  });

  it("a cleanup that never answers is bounded by the timeout and reported", async () => {
    const d = deferred<ChatResponse>();
    const h = harness({
      timeouts: { delete: 15 },
      api: { sendChat: () => d.promise, deleteConversation: never },
    });
    const s = h.controller.submitMessage("first");
    h.controller.newChat();
    d.resolve(reply(A));
    if (s.accepted) await s.done;
    assert.equal(h.diagnostics.length, 1);
  });

  it("a newer chat keeps its own conversation while only the abandoned one is deleted", async () => {
    const first = deferred<ChatResponse>();
    let n = 0;
    const h = harness({ api: { sendChat: () => (n++ === 0 ? first.promise : Promise.resolve(reply(B, "second"))) } });
    const s1 = h.controller.submitMessage("first");
    h.controller.newChat();
    await h.controller.sendMessage("second");
    assert.equal(state(h).conversationId, B);
    first.resolve(reply(A));
    if (s1.accepted) await s1.done;
    assert.deepEqual(h.calls.del.map((c) => c.id), [A]);  // only the abandoned one
    assert.equal(state(h).conversationId, B);
    assert.equal(h.store.value, B);
    assert.equal(texts(h).at(-1), "second");
  });
});
