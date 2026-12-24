import assert from "node:assert/strict";
import { describe, it } from "node:test";

import axios, { AxiosError } from "axios";

import { ApiError, statusOf } from "../lib/apiError.ts";
import { toApiError } from "../services/errors.ts";

describe("toApiError", () => {
  it("keeps the HTTP status of an axios error", () => {
    const error = new AxiosError("bad", "ERR_BAD_REQUEST", undefined, undefined, {
      status: 422,
      statusText: "",
      data: {},
      headers: {},
      config: {} as never,
    });
    assert.ok(axios.isAxiosError(error));
    const converted = toApiError(error);
    assert.equal(converted.status, 422);
    assert.equal(converted.isNetworkError, false);
  });

  it("a request that got no response is a network error", () => {
    const converted = toApiError(new AxiosError("Network Error", "ERR_NETWORK"));
    assert.equal(converted.status, null);
    assert.equal(converted.isNetworkError, true);
  });

  it("passes ApiErrors through and wraps anything else", () => {
    const original = new ApiError(404, "x");
    assert.equal(toApiError(original), original);
    assert.equal(toApiError(new Error("boom")).status, null);
    assert.equal(toApiError("weird").status, null);
  });
});

describe("statusOf", () => {
  it("reads a numeric status from any object, else null", () => {
    assert.equal(statusOf({ status: 404 }), 404);
    assert.equal(statusOf(new ApiError(503, "x")), 503);
    assert.equal(statusOf({ status: "404" }), null);
    assert.equal(statusOf(null), null);
    assert.equal(statusOf(undefined), null);
    assert.equal(statusOf(new Error("x")), null);
  });
});
