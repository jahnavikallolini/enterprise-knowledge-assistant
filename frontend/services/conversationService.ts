import api from "./api";
import { toApiError } from "./errors";

import type { ConversationResponse } from "@/types";

export async function getConversation(
  conversationId: string,
  signal?: AbortSignal
): Promise<ConversationResponse> {
  try {
    const response = await api.get<ConversationResponse>(
      `/conversations/${encodeURIComponent(conversationId)}`,
      { signal }
    );

    return response.data;
  } catch (error) {
    throw toApiError(error);
  }
}

export async function deleteConversation(
  conversationId: string,
  signal?: AbortSignal
): Promise<void> {
  try {
    await api.delete(
      `/conversations/${encodeURIComponent(conversationId)}`,
      { signal }
    );
  } catch (error) {
    throw toApiError(error);
  }
}
