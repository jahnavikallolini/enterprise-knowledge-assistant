import api from "./api";
import { toApiError } from "./errors";

import type { ChatResponse } from "@/types";

export async function askQuestion(
  question: string,
  conversationId: string | null = null,
  signal?: AbortSignal
): Promise<ChatResponse> {
  // Omit conversation_id entirely for a new conversation.
  const body = conversationId
    ? { question, conversation_id: conversationId }
    : { question };

  try {
    const response = await api.post<ChatResponse>("/chat/", body, { signal });

    return response.data;
  } catch (error) {
    throw toApiError(error);
  }
}
