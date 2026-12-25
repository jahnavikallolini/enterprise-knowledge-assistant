"use client";

import { Send } from "lucide-react";

import Button from "./ui/Button";
import Input from "./ui/Input";

import { useDraftInput, type InputDraft } from "@/hooks/useDraftInput";

interface ChatInputProps {
  onSubmit: (message: string) => { accepted: boolean };
  disabled?: boolean;
  // A question whose request failed; put back so it can be edited and resent.
  draft?: InputDraft | null;
}

export default function ChatInput({
  onSubmit,
  disabled = false,
  draft = null,
}: ChatInputProps) {
  const { message, setMessage, submit } = useDraftInput({
    onSubmit,
    disabled,
    draft,
  });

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
              submit();
            }
          }}
        />

        <Button
          onClick={submit}
          disabled={disabled}
          aria-label="Send message"
        >
          <Send size={18} />
        </Button>
      </div>
    </div>
  );
}
