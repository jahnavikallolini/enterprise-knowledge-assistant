export const INITIAL_MESSAGE =
  "Hello! Upload a PDF and ask me anything about it.";

export const THINKING_MESSAGE =
  "Thinking...";

export const ERROR_MESSAGE =
  "Sorry, something went wrong while generating the response.";

export const STORAGE_KEY = "eka.activeConversationId";

// The backend's fixed `detail` strings (backend/routes/conversations.py). The
// frontend acts on a 404/409 only when its detail matches exactly.
export const CONVERSATION_NOT_FOUND_DETAIL = "Conversation not found.";
export const CONVERSATION_FULL_DETAIL =
  "This conversation has reached its maximum length. Please start a new conversation.";

function milliseconds(raw: string | undefined, fallback: number): number {
  const value = Number(raw);

  return raw && Number.isFinite(value) && value > 0 ? value : fallback;
}

// Client-side limits, overridable at build time. Literal `process.env.NAME`
// accesses so Next.js can inline them. The chat limit is long: answering can
// involve several model calls and retries on the backend.
export const REQUEST_TIMEOUTS_MS = {
  chat: milliseconds(process.env.NEXT_PUBLIC_CHAT_TIMEOUT_MS, 120_000),
  get: milliseconds(process.env.NEXT_PUBLIC_GET_TIMEOUT_MS, 20_000),
  delete: milliseconds(process.env.NEXT_PUBLIC_DELETE_TIMEOUT_MS, 20_000),
} as const;

export const SEND_ERRORS = {
  invalid:
    "That question can't be sent. Check that it isn't empty and contains only supported characters.",
  conversationGone:
    "This conversation no longer exists, so your question wasn't sent. Start a new chat and ask again.",
  unavailable:
    "The assistant is temporarily unavailable. Please try again in a moment.",
  rejected:
    "The AI service couldn't process this request. Please try again.",
  network:
    "Can't reach the server. Check your connection and try again.",
  conversationFull:
    "This conversation has reached its maximum length, so your question wasn't sent. Start a new chat to keep asking; this conversation stays saved.",
  notFound:
    "The server couldn't find the chat service. Please try again later or check the server address.",
  timeout:
    "The request timed out. Your question may still have been processed, so check this conversation (or start a new chat) before sending it again. Your text has been kept.",
} as const;

export const RESTORE_MESSAGES = {
  gone: "Your previous conversation is no longer available. Starting a new chat.",
  failed: "Couldn't load your conversation. Check your connection and try again.",
  timeout: "Loading your conversation took too long. Try again.",
  switched: "Switched to the conversation opened in another tab.",
  cleared: "This chat was closed in another tab. Starting a new chat.",
} as const;

export const DELETE_MESSAGES = {
  done: "Conversation deleted.",
  failed: "Couldn't delete the conversation. It has been kept; please try again.",
  timeout:
    "Deleting took too long, so it may or may not have been deleted. Please check and try again.",
} as const;

export const NEW_CHAT_ACTION_LABEL = "Start new chat";
