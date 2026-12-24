"use client";

import { useState } from "react";
import { MessageSquarePlus, Trash2 } from "lucide-react";

import Dialog from "./ui/Dialog";

interface ConversationToolbarProps {
  hasConversation: boolean;
  canDelete: boolean;
  deleting: boolean;
  newChatDisabled: boolean;
  onNewChat: () => void;
  onDelete: () => Promise<boolean>;
}

const buttonClass = `
  flex items-center gap-2 rounded-lg border border-slate-300 bg-white
  px-3 py-2 text-sm font-medium text-slate-700 transition
  hover:border-slate-400 hover:bg-slate-50
  focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600
  disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-white
`;

export default function ConversationToolbar({
  hasConversation,
  canDelete,
  deleting,
  newChatDisabled,
  onNewChat,
  onDelete,
}: ConversationToolbarProps) {
  const [confirmOpen, setConfirmOpen] = useState(false);

  const confirmDelete = async () => {
    setConfirmOpen(false);

    await onDelete();
  };

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white px-6 py-3">
        <p className="text-sm font-medium text-slate-600">
          {hasConversation ? "Conversation" : "New conversation"}
        </p>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onNewChat}
            disabled={newChatDisabled}
            aria-label="Start a new chat"
            title="Start a new chat"
            className={buttonClass}
          >
            <MessageSquarePlus size={16} />
            <span className="hidden sm:inline">New chat</span>
          </button>

          <button
            type="button"
            onClick={() => setConfirmOpen(true)}
            disabled={!canDelete}
            aria-label="Delete this conversation"
            title={
              hasConversation
                ? "Delete this conversation"
                : "Nothing to delete yet"
            }
            className={`${buttonClass} hover:border-red-300 hover:text-red-700`}
          >
            <Trash2 size={16} />
            <span className="hidden sm:inline">
              {deleting ? "Deleting..." : "Delete"}
            </span>
          </button>
        </div>
      </div>

      <Dialog
        open={confirmOpen}
        title="Delete conversation"
        description={
          <>
            Are you sure you want to permanently delete this conversation?
            <br />
            <br />
            All of its messages will be removed. This cannot be undone.
          </>
        }
        confirmText="Delete"
        cancelText="Cancel"
        destructive
        onCancel={() => setConfirmOpen(false)}
        onConfirm={confirmDelete}
      />
    </>
  );
}
