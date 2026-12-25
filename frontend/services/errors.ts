import axios from "axios";

import { ApiError } from "../lib/apiError.ts";

/** The backend's `detail`, when it is a plain string (422 details are lists). */
function detailFrom(data: unknown): string | null {
  if (typeof data === "object" && data !== null && "detail" in data) {
    const detail = (data as { detail: unknown }).detail;

    return typeof detail === "string" ? detail : null;
  }

  return null;
}

/** Converts anything axios throws into an ApiError carrying status and detail. */
export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;

  if (axios.isCancel(error)) {
    return new ApiError(null, "Request canceled", { kind: "canceled" });
  }

  if (axios.isAxiosError(error)) {
    if (error.response) {
      return new ApiError(error.response.status, error.message, {
        detail: detailFrom(error.response.data),
      });
    }

    if (error.code === "ECONNABORTED" || error.code === "ETIMEDOUT") {
      return new ApiError(null, error.message, { kind: "timeout" });
    }

    return new ApiError(null, error.message);
  }

  return new ApiError(null, error instanceof Error ? error.message : "Request failed");
}
