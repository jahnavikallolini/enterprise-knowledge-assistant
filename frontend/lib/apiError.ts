/**
 * Error thrown by the API services. Framework-free (no imports) so the
 * conversation controller and its tests can use it without axios.
 */
import { CONVERSATION_FULL_DETAIL, CONVERSATION_NOT_FOUND_DETAIL } from "../constants/chat.ts";

export type ApiErrorKind =
  | "http" // the server answered with an error status
  | "network" // no response arrived
  | "timeout" // the client gave up waiting
  | "canceled"; // the client aborted the request

export interface ApiErrorOptions {
  /** The backend's `detail` string, when the response body had one. */
  detail?: string | null;
  kind?: ApiErrorKind;
}

export class ApiError extends Error {
  readonly status: number | null; // HTTP status, or null when no response arrived
  readonly detail: string | null; // backend `detail` (strings only), else null
  readonly kind: ApiErrorKind;

  constructor(status: number | null, message: string, options: ApiErrorOptions = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = typeof options.detail === "string" ? options.detail : null;
    this.kind = options.kind ?? (status === null ? "network" : "http");
  }

  get isNetworkError(): boolean {
    return this.kind === "network";
  }

  get isTimeout(): boolean {
    return this.kind === "timeout";
  }
}

/** The HTTP status carried by any thrown value (null: network error/unknown). */
export function statusOf(error: unknown): number | null {
  if (
    typeof error === "object" &&
    error !== null &&
    "status" in error &&
    typeof (error as { status: unknown }).status === "number"
  ) {
    return (error as { status: number }).status;
  }

  return null;
}

function detailOf(error: unknown): string | null {
  if (
    typeof error === "object" &&
    error !== null &&
    "detail" in error &&
    typeof (error as { detail: unknown }).detail === "string"
  ) {
    return (error as { detail: string }).detail;
  }

  return null;
}

export function isTimeout(error: unknown): boolean {
  return error instanceof ApiError && error.kind === "timeout";
}

/**
 * True only for the backend's own "no such conversation" answer: 404 with its
 * fixed detail. Any other 404 (a proxy, a wrong URL, an older backend without
 * the route) says nothing about the conversation and must not clear it.
 */
export function isConversationNotFound(error: unknown): boolean {
  return statusOf(error) === 404 && detailOf(error) === CONVERSATION_NOT_FOUND_DETAIL;
}

/** True only for the backend's "conversation reached its limit" 409. */
export function isConversationFull(error: unknown): boolean {
  return statusOf(error) === 409 && detailOf(error) === CONVERSATION_FULL_DETAIL;
}
