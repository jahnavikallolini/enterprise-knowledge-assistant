"use client";

import { useState } from "react";

export interface InputDraft {
  id: number;
  text: string;
}

interface UseDraftInputOptions {
  /** Offers the text to the chat; `accepted` says whether it was taken. */
  onSubmit: (message: string) => { accepted: boolean };
  disabled: boolean;
  // A question whose request failed; put back so it can be edited and resent.
  draft: InputDraft | null;
}

/**
 * The text-box logic of the chat input: what is typed, what a failed send puts
 * back, and when the box empties. The box is cleared only when the controller
 * accepted the question; a rejected one (busy, blank) stays for another try.
 */
export function useDraftInput({ onSubmit, disabled, draft }: UseDraftInputOptions) {
  const [message, setMessage] = useState("");
  const [appliedDraftId, setAppliedDraftId] = useState<number | null>(null);

  // Adjusting state while rendering (not in an effect): applies each failed
  // draft once, and never overwrites something the user has typed since.
  if (draft && draft.id !== appliedDraftId) {
    setAppliedDraftId(draft.id);

    if (!message.trim()) setMessage(draft.text);
  }

  const submit = (): boolean => {
    if (!message.trim() || disabled) return false;

    if (!onSubmit(message).accepted) return false;

    setMessage("");

    return true;
  };

  return { message, setMessage, submit };
}
