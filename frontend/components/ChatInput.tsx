"use client";

import { useState } from "react";
import { Send } from "lucide-react";

import Button from "./ui/Button";
import Input from "./ui/Input";

interface ChatInputProps {
  onSend: (message: string) => void;
  disabled?: boolean;
  // A question whose request failed; put back so it can be edited and resent.
  draft?: { id: number; text: string } | null;
}

export default function ChatInput({
  onSend,
  disabled = false,
  draft = null,
}: ChatInputProps) {
  const [message, setMessage] = useState("");
  const [appliedDraftId, setAppliedDraftId] = useState<number | null>(null);

  // Adjusting state while rendering (not in an effect): applies each failed
  // draft once, and never overwrites something the user has typed since.
  if (draft && draft.id !== appliedDraftId) {
    setAppliedDraftId(draft.id);

    if (!message.trim()) setMessage(draft.text);
  }

  const handleSend = () => {
    if (!message.trim() || disabled) return;

    onSend(message);

    setMessage("");
  };

  return (
    <div className="border-t bg-white p-6">
      <div className="flex gap-3">
        <Input
          placeholder="Ask anything about your documents..."
          value={message}
          disabled={disabled}
          onChange={(e) => setMessage(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              handleSend();
            }
          }}
        />

        <Button
          onClick={handleSend}
          disabled={disabled}
          aria-label="Send message"
        >
          <Send size={18} />
        </Button>
      </div>
    </div>
  );
}