import { askQuestion } from "../services/chatService";
import {
  deleteConversation,
  getConversation,
} from "../services/conversationService";

import { ConversationController } from "./conversationController.ts";
import { createBrowserIdStorage } from "./conversationStorage.ts";

/**
 * The one controller for the app. Module scope keeps it alive across React
 * Strict Mode's double effects and across remounts; it touches no browser API
 * until a method is called from an effect or event handler.
 */
export const chatStore = new ConversationController(
  {
    sendChat: askQuestion,
    getConversation,
    deleteConversation,
  },
  createBrowserIdStorage()
);
