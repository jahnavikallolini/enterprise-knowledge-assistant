"use client";

import { chatStore } from "@/lib/chatStore";

import { createUseChat } from "./createUseChat.ts";

/** The app's chat hook: React binding for the shared conversation controller. */
const useChat = createUseChat(chatStore);

export default useChat;
