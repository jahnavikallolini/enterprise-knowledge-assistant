import type { Banner, Status } from "./conversationController.ts";

export interface BannerActions {
  /** Offer "Retry": the conversation could not be loaded and may still exist. */
  retry: boolean;
  /** Offer "Start new chat" (the conversation reached its limit). */
  newChat: boolean;
}

/** Which actions a banner offers besides dismissing it. */
export function bannerActions(banner: Banner, status: Status): BannerActions {
  return {
    retry: status === "restore_failed",
    newChat: banner.action === "new_chat",
  };
}
