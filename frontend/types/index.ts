export interface Document {
  filename: string;
}

export interface ChatRequest {
  question: string;
}

export interface Source {
  source: string;
  text: string;
}

export interface ChatResponse {
  question: string;
  answer: string;
  context: Source[];
  conversation_id: string;
}

/** One stored message, as returned by GET /conversations/{id}. */
export interface ConversationMessage {
  role: "user" | "assistant";
  content: string;
  kind: "answer" | "no_answer" | null;
  sources: Source[] | null;
  created_at: string;
}

export interface ConversationResponse {
  id: string;
  created_at: string;
  updated_at: string;
  messages: ConversationMessage[]; // oldest first
}

export interface Message {
  key?: string; // stable React key, assigned by the conversation controller
  role: "user" | "assistant";
  message: string;
  sources?: Source[];
  loading?: boolean;
}