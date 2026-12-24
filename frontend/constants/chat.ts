export const INITIAL_MESSAGE =
  "Hello! Upload a PDF and ask me anything about it.";

export const THINKING_MESSAGE =
  "Thinking...";

export const ERROR_MESSAGE =
  "Sorry, something went wrong while generating the response.";

export const STORAGE_KEY = "eka.activeConversationId";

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
} as const;

export const RESTORE_MESSAGES = {
  gone: "Your previous conversation is no longer available. Starting a new chat.",
  failed: "Couldn't load your conversation. Check your connection and try again.",
} as const;

export const DELETE_MESSAGES = {
  done: "Conversation deleted.",
  failed: "Couldn't delete the conversation. It has been kept; please try again.",
} as const;
