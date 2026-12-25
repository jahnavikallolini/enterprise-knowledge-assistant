/**
 * React-level tests: the real useChat binding (createUseChat) and the real
 * input logic (useDraftInput), rendered with react-dom into a jsdom document.
 *
 * Limitation: Node's type stripping cannot load .tsx, so the JSX components
 * themselves (ChatInput, ChatWindow, ConversationBanner) are not rendered
 * here. Everything with logic was moved into plain .ts modules that are tested
 * below; the .tsx files only lay those out.
 */
import assert from "node:assert/strict";
import { after, afterEach, before, describe, it } from "node:test";

import { JSDOM } from "jsdom";

import { ApiError } from "../lib/apiError.ts";
import type { Submission } from "../lib/conversationController.ts";
import { createBrowserIdStorage, type StorageWindow } from "../lib/conversationStorage.ts";
import { CONVERSATION_FULL_DETAIL, SEND_ERRORS, STORAGE_KEY } from "../constants/chat.ts";
import { A, B, conversation, deferred, harness, reply, settle } from "./helpers.ts";

import type { ChatResponse } from "../types/index.ts";

// --- a jsdom document, installed before React is loaded --------------------------
const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
});

Object.assign(globalThis, {
  window: dom.window,
  document: dom.window.document,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { value: dom.window.navigator, configurable: true });

const React = await import("react");
const { createRoot } = await import("react-dom/client");
const { createUseChat } = await import("../hooks/createUseChat.ts");
const { useDraftInput } = await import("../hooks/useDraftInput.ts");

const { act, createElement: h, StrictMode } = React;

type Root = ReturnType<typeof createRoot>;

const mounted: Array<{ root: Root; node: HTMLElement }> = [];

async function render(element: React.ReactElement) {
  const node = document.createElement("div");
  document.body.appendChild(node);
  const root = createRoot(node);
  mounted.push({ root, node });
  await act(async () => {
    root.render(element);
  });

  return { root, node };
}

afterEach(async () => {
  for (const { root, node } of mounted.splice(0)) {
    await act(async () => root.unmount());
    node.remove();
  }
});

after(() => dom.window.close());

/** A component exposing the useChat result (and the input logic) to the test. */
function probe<T>(useHook: () => T) {
  const box = { current: null as unknown as T };

  function Probe() {
    box.current = useHook();

    return null;
  }

  return { box, element: h(Probe) };
}

const flush = async () => act(async () => { await settle(); });

// === useChat ======================================================================
describe("useChat (React binding)", () => {
  it("restores the stored conversation and renders its state", async () => {
    const t = harness({ stored: A });
    const { box, element } = probe(createUseChat(t.controller));
    await render(element);
    await flush();
    assert.equal(box.current.status, "idle");
    assert.equal(box.current.conversationId, A);
    assert.equal(box.current.messages.length, 2);
    assert.equal(box.current.busy, false);
    assert.equal(box.current.canDelete, true);
  });

  it("shows restoring while the request is pending", async () => {
    const d = deferred<ReturnType<typeof conversation>>();
    const t = harness({ stored: A, api: { getConversation: () => d.promise } });
    const { box, element } = probe(createUseChat(t.controller));
    await render(element);
    assert.equal(box.current.restoring, true);
    assert.equal(box.current.busy, true);
    await act(async () => { d.resolve(conversation(A)); await settle(); });
    assert.equal(box.current.restoring, false);
  });

  it("Strict Mode double effects send one request and keep one subscription", async () => {
    const t = harness({ stored: A });
    const { element } = probe(createUseChat(t.controller));
    const { root } = await render(h(StrictMode, null, element));
    await flush();
    assert.equal(t.calls.get.length, 1);
    assert.equal(t.listeners.size, 1);
    await act(async () => root.unmount());
    mounted.length = 0;
    assert.equal(t.listeners.size, 0);                    // no leaked storage subscription
  });

  it("follows another tab: clear, then a different id", async () => {
    const t = harness({ stored: A });
    const { box, element } = probe(createUseChat(t.controller));
    await render(element);
    await flush();
    await act(async () => t.emit(B));
    await flush();
    assert.equal(box.current.conversationId, B);
    assert.equal(box.current.banner?.message.includes("another tab"), true);
    await act(async () => t.emit(null));
    assert.equal(box.current.conversationId, null);
    assert.deepEqual(box.current.messages, []);
  });

  it("a slow restore from before a tab switch does not show up", async () => {
    const slow = deferred<ReturnType<typeof conversation>>();
    const t = harness({
      stored: A,
      api: { getConversation: (id) => (id === A ? slow.promise : Promise.resolve(conversation(id, "B text"))) },
    });
    const { box, element } = probe(createUseChat(t.controller));
    await render(element);
    await act(async () => t.emit(B));
    await flush();
    await act(async () => { slow.resolve(conversation(A, "A text")); await settle(); });
    assert.equal(box.current.conversationId, B);
    assert.equal(box.current.messages.at(-1)?.message, "B text");
  });

  it("409: keeps the transcript, offers Start new chat, and Start new chat never deletes", async () => {
    const t = harness({
      stored: A,
      api: { sendChat: async () => { throw new ApiError(409, "c", { detail: CONVERSATION_FULL_DETAIL }); } },
    });
    const { box, element } = probe(createUseChat(t.controller));
    await render(element);
    await flush();
    let submission!: Submission;
    await act(async () => { submission = box.current.submitMessage("one more"); if (submission.accepted) await submission.done; });
    assert.equal(submission.accepted, true);
    assert.equal(box.current.messages.length, 2);
    assert.equal(box.current.banner?.message, SEND_ERRORS.conversationFull);
    assert.equal(box.current.banner?.action, "new_chat");
    assert.equal(box.current.draft?.text, "one more");
    assert.equal(box.current.conversationId, A);
    await act(async () => box.current.newChat());
    assert.equal(box.current.conversationId, null);
    assert.equal(t.calls.del.length, 0);
    assert.equal(t.calls.chat.length, 1);
  });

  it("an abandoned first message is cleaned up through the hook too", async () => {
    const d = deferred<ChatResponse>();
    const t = harness({ api: { sendChat: () => d.promise } });
    const { box, element } = probe(createUseChat(t.controller));
    await render(element);
    await act(async () => { box.current.submitMessage("hello"); });
    assert.equal(box.current.loading, true);
    await act(async () => box.current.newChat());
    await act(async () => { d.resolve(reply(A)); await settle(); });
    assert.deepEqual(t.calls.del.map((c) => c.id), [A]);
    assert.equal(box.current.conversationId, null);
    assert.deepEqual(box.current.messages, []);
  });
});

// === useDraftInput + useChat together (the ChatInput / ChatWindow wiring) =========
describe("input draft handling with the real chat hook", () => {
  function wiring(t: ReturnType<typeof harness>) {
    const useChat = createUseChat(t.controller);

    return probe(() => {
      const chat = useChat();
      const input = useDraftInput({
        onSubmit: chat.submitMessage,
        disabled: chat.busy,
        draft: chat.draft,
      });

      return { chat, input };
    });
  }

  it("an accepted submission clears the input", async () => {
    const d = deferred<ChatResponse>();
    const t = harness({ api: { sendChat: () => d.promise } });
    const { box, element } = wiring(t);
    await render(element);
    await act(async () => box.current.input.setMessage("hello"));
    let sent = false;
    await act(async () => { sent = box.current.input.submit(); });
    assert.equal(sent, true);
    assert.equal(box.current.input.message, "");
    assert.equal(box.current.chat.loading, true);
    await act(async () => { d.resolve(reply(A)); await settle(); });
    assert.equal(box.current.input.message, "");
  });

  it("a rejected (busy) submission keeps the text", async () => {
    const d = deferred<ChatResponse>();
    const t = harness({ api: { sendChat: () => d.promise } });
    const { box, element } = wiring(t);
    await render(element);
    await act(async () => box.current.input.setMessage("first"));
    await act(async () => { box.current.input.submit(); });
    // The controller is busy. The input is "disabled" in the UI, but even a
    // submit that gets through (a stale closure, a double Enter) must not
    // discard text the controller refused.
    await act(async () => box.current.input.setMessage("second"));
    const refused = box.current.chat.submitMessage("second");
    assert.deepEqual(refused, { accepted: false, reason: "busy" });
    let sent = true;
    await act(async () => { sent = box.current.input.submit(); });
    assert.equal(sent, false);
    assert.equal(box.current.input.message, "second");
    assert.equal(t.calls.chat.length, 1);
    await act(async () => { d.resolve(reply(A)); await settle(); });
  });

  it("the controller rejecting a submission leaves the text, even when not disabled", async () => {
    const t = harness();
    const useChat = createUseChat(t.controller);
    const { box, element } = probe(() => {
      const chat = useChat();
      // `disabled` deliberately false: only the controller's answer decides.
      const input = useDraftInput({ onSubmit: () => chat.submitMessage("   "), disabled: false, draft: chat.draft });

      return input;
    });
    await render(element);
    await act(async () => box.current.setMessage("keep me"));
    let sent = true;
    await act(async () => { sent = box.current.submit(); });
    assert.equal(sent, false);
    assert.equal(box.current.message, "keep me");
  });

  it("a failed accepted send puts the text back, once", async () => {
    let fail = true;
    const t = harness({ api: { sendChat: async () => { if (fail) throw new ApiError(503, "x"); return reply(A); } } });
    const { box, element } = wiring(t);
    await render(element);
    await act(async () => box.current.input.setMessage("question"));
    await act(async () => { box.current.input.submit(); await settle(); });
    assert.equal(box.current.input.message, "question");   // restored from the draft
    assert.equal(box.current.chat.messages.length, 0);     // rolled back
    // The user edits the restored text; the same draft is not applied again.
    await act(async () => box.current.input.setMessage(""));
    await flush();
    assert.equal(box.current.input.message, "");
    fail = false;
    await act(async () => box.current.input.setMessage("again"));
    await act(async () => { box.current.input.submit(); await settle(); });
    assert.equal(box.current.input.message, "");
    assert.equal(box.current.chat.messages.length, 2);
  });

  it("a stale failure after New Chat does not bring the text back", async () => {
    const d = deferred<ChatResponse>();
    const t = harness({ api: { sendChat: () => d.promise } });
    const { box, element } = wiring(t);
    await render(element);
    await act(async () => box.current.input.setMessage("question"));
    await act(async () => { box.current.input.submit(); });
    await act(async () => box.current.chat.newChat());
    await act(async () => { d.reject(new ApiError(503, "late")); await settle(); });
    assert.equal(box.current.input.message, "");
    assert.equal(box.current.chat.draft, null);
  });

  it("restored text never overwrites what the user has typed since", async () => {
    const d = deferred<ChatResponse>();
    const t = harness({ api: { sendChat: () => d.promise } });
    const { box, element } = wiring(t);
    await render(element);
    await act(async () => box.current.input.setMessage("question"));
    await act(async () => { box.current.input.submit(); });
    await act(async () => box.current.input.setMessage("typing meanwhile"));
    await act(async () => { d.reject(new ApiError(503, "x")); await settle(); });
    assert.equal(box.current.input.message, "typing meanwhile");
    assert.equal(box.current.chat.draft?.text, "question");
  });

  it("works with a real <input>: Enter submits, a busy Enter keeps the text", async () => {
    const d = deferred<ChatResponse>();
    const t = harness({ api: { sendChat: () => d.promise } });
    const useChat = createUseChat(t.controller);

    function Box() {
      const chat = useChat();
      const input = useDraftInput({ onSubmit: chat.submitMessage, disabled: false, draft: chat.draft });

      return h("input", {
        value: input.message,
        onChange: (e: React.ChangeEvent<HTMLInputElement>) => input.setMessage(e.target.value),
        onKeyDown: (e: React.KeyboardEvent) => { if (e.key === "Enter") input.submit(); },
      });
    }

    const { node } = await render(h(Box));
    const field = node.querySelector("input") as HTMLInputElement;
    const type = async (value: string) => act(async () => {
      const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
      setter.call(field, value);
      field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    const enter = async () => act(async () => {
      field.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });

    await type("hello");
    await enter();
    assert.equal(field.value, "");                        // accepted: cleared
    assert.equal(t.calls.chat.length, 1);
    await type("second");
    await enter();                                        // busy: refused
    assert.equal(field.value, "second");
    assert.equal(t.calls.chat.length, 1);
    await act(async () => { d.resolve(reply(A)); await settle(); });
  });

  it("rapid double Enter creates one turn", async () => {
    const d = deferred<ChatResponse>();
    const t = harness({ api: { sendChat: () => d.promise } });
    const { box, element } = wiring(t);
    await render(element);
    await act(async () => box.current.input.setMessage("once"));
    await act(async () => {
      box.current.input.submit();
      box.current.input.submit();
    });
    assert.equal(t.calls.chat.length, 1);
    await act(async () => { d.resolve(reply(A)); await settle(); });
    assert.equal(box.current.chat.messages.filter((m) => m.role === "user").length, 1);
  });
});

// === browser storage events ========================================================
describe("createBrowserIdStorage", () => {
  const storageDom = new JSDOM("", { url: "http://localhost/" });
  const win = storageDom.window as unknown as StorageWindow & Window;
  const storage = createBrowserIdStorage(() => win);
  const fire = (init: StorageEventInit) =>
    win.dispatchEvent(new storageDom.window.StorageEvent("storage", init));

  after(() => storageDom.window.close());

  it("relays events for the active-conversation key with the stored value", () => {
    const seen: Array<string | null> = [];
    const stop = storage.subscribe!((id) => seen.push(id));
    storage.write(A);
    fire({ key: STORAGE_KEY, newValue: A, storageArea: win.localStorage });
    storage.clear();
    fire({ key: STORAGE_KEY, newValue: null, storageArea: win.localStorage });
    assert.deepEqual(seen, [A, null]);
    stop();
  });

  it("ignores other keys and other storage areas", () => {
    const seen: Array<string | null> = [];
    const stop = storage.subscribe!((id) => seen.push(id));
    fire({ key: "something.else", newValue: "x", storageArea: win.localStorage });
    fire({ key: STORAGE_KEY, newValue: A, storageArea: win.sessionStorage });
    assert.deepEqual(seen, []);
    stop();
  });

  it("treats a whole-storage clear (key null) as the id being cleared", () => {
    storage.write(A);
    const seen: Array<string | null> = [];
    const stop = storage.subscribe!((id) => seen.push(id));
    win.localStorage.clear();
    fire({ key: null, storageArea: win.localStorage });
    assert.deepEqual(seen, [null]);
    stop();
  });

  it("a blank stored value reads as no conversation", () => {
    win.localStorage.setItem(STORAGE_KEY, "   ");
    const seen: Array<string | null> = [];
    const stop = storage.subscribe!((id) => seen.push(id));
    fire({ key: STORAGE_KEY, newValue: "   ", storageArea: win.localStorage });
    assert.deepEqual(seen, [null]);
    stop();
  });

  it("stops relaying after unsubscribe", () => {
    const seen: Array<string | null> = [];
    const stop = storage.subscribe!((id) => seen.push(id));
    stop();
    fire({ key: STORAGE_KEY, newValue: A, storageArea: win.localStorage });
    assert.deepEqual(seen, []);
  });

  it("is inert without a window (server rendering) and when storage throws", () => {
    const none = createBrowserIdStorage(() => null);
    assert.equal(none.read(), null);
    none.write(A);
    none.clear();
    none.subscribe!(() => {})();
    const throwing = createBrowserIdStorage(() => ({
      get localStorage(): Storage { throw new Error("blocked"); },
      addEventListener() {}, removeEventListener() {},
    }));
    assert.equal(throwing.read(), null);
    throwing.write(A);
    throwing.clear();
  });
});

before(() => {});
