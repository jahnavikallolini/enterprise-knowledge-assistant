"use client";

import { AlertCircle, Info, X } from "lucide-react";

import { NEW_CHAT_ACTION_LABEL } from "@/constants/chat";
import type { Banner, Status } from "@/lib/conversationController";
import { bannerActions } from "@/lib/bannerModel";

interface ConversationBannerProps {
  banner: Banner;
  status: Status;
  onDismiss: () => void;
  onRetry: () => void;
  onNewChat: () => void;
}

export default function ConversationBanner({
  banner,
  status,
  onDismiss,
  onRetry,
  onNewChat,
}: ConversationBannerProps) {
  const isError = banner.tone === "error";
  const actions = bannerActions(banner, status);

  return (
    <div
      role={isError ? "alert" : "status"}
      className={`mx-6 mb-3 flex items-start gap-3 rounded-xl border px-4 py-3 text-sm ${
        isError
          ? "border-red-200 bg-red-50 text-red-800"
          : "border-blue-200 bg-blue-50 text-blue-800"
      }`}
    >
      {isError ? (
        <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
      ) : (
        <Info className="mt-0.5 h-4 w-4 shrink-0" />
      )}

      <p className="flex-1 leading-6">{banner.message}</p>

      {actions.retry && (
        <button
          type="button"
          onClick={onRetry}
          className="rounded-md px-2 py-1 font-medium underline hover:bg-red-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-red-400"
        >
          Retry
        </button>
      )}

      {actions.newChat && (
        <button
          type="button"
          onClick={onNewChat}
          className="rounded-md px-2 py-1 font-medium underline hover:bg-red-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-red-400"
        >
          {NEW_CHAT_ACTION_LABEL}
        </button>
      )}

      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss message"
        className="rounded-md p-1 hover:bg-black/5"
      >
        <X size={16} />
      </button>
    </div>
  );
}
