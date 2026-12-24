/**
 * Error thrown by the API services. Framework-free (no imports) so the
 * conversation controller and its tests can use it without axios.
 */
export class ApiError extends Error {
  readonly status: number | null; // HTTP status, or null when no response arrived

  constructor(status: number | null, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }

  get isNetworkError(): boolean {
    return this.status === null;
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
