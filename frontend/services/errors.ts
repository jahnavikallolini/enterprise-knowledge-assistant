import axios from "axios";

import { ApiError } from "../lib/apiError.ts";

/** Converts anything axios throws into an ApiError carrying the HTTP status. */
export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;

  if (axios.isAxiosError(error)) {
    return new ApiError(
      error.response ? error.response.status : null,
      error.message
    );
  }

  return new ApiError(null, error instanceof Error ? error.message : "Request failed");
}
