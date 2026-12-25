import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";

/**
 * The tests run on Node's built-in TypeScript support (type stripping) and on
 * jsdom. Both limit which Node versions can run them. package.json must say so
 * with `engines`, and the running Node must be inside that range.
 */
const readJson = (url: URL) => JSON.parse(readFileSync(url, "utf8")) as {
  engines?: { node?: string };
  scripts?: Record<string, string>;
};

const pkg = readJson(new URL("../package.json", import.meta.url));
const jsdomPkg = readJson(new URL("../node_modules/jsdom/package.json", import.meta.url));

// Type stripping is on by default from these versions (22.18 / 23.6).
const MINIMUM_FOR_TYPE_STRIPPING = [22, 18, 0];

type Version = [number, number, number];

function parseVersion(text: string): Version {
  const [major = 0, minor = 0, patch = 0] = text
    .replace(/^[^\d]*/, "")
    .split(".")
    .map((part) => Number.parseInt(part, 10) || 0);

  return [major, minor, patch];
}

function compare(a: Version, b: Version): number {
  for (let i = 0; i < 3; i += 1) if (a[i] !== b[i]) return a[i] - b[i];

  return 0;
}

/** One comparator of an npm range: ">=X.Y.Z" or "^X.Y.Z". */
function satisfiesComparator(version: Version, comparator: string): boolean {
  const bound = parseVersion(comparator);

  if (comparator.startsWith(">=")) return compare(version, bound) >= 0;

  if (comparator.startsWith("^")) {
    return version[0] === bound[0] && compare(version, bound) >= 0;
  }

  throw new Error(`Unsupported engines comparator: ${comparator}`);
}

/** A range of alternatives joined by "||" (the only form used here). */
function satisfies(version: string, range: string): boolean {
  const parsed = parseVersion(version);

  return range.split("||").some((part) => satisfiesComparator(parsed, part.trim()));
}

const alternatives = (range: string) => range.split("||").map((part) => part.trim());

describe("Node requirement for the test tooling", () => {
  it("package.json declares the supported Node range with `engines`", () => {
    assert.match(
      pkg.engines?.node ?? "",
      /^(?:(?:\^|>=)\d+\.\d+\.\d+)(?: \|\| (?:\^|>=)\d+\.\d+\.\d+)*$/
    );
  });

  it("the declared range is exactly the actual supported versions", () => {
    assert.equal(pkg.engines!.node, "^22.22.2 || ^24.15.0 || >=26.0.0");
  });

  it("no supported version is older than what type stripping needs", () => {
    for (const part of alternatives(pkg.engines!.node!)) {
      assert.ok(
        compare(parseVersion(part), MINIMUM_FOR_TYPE_STRIPPING as Version) >= 0,
        `${part} allows Node older than ${MINIMUM_FOR_TYPE_STRIPPING.join(".")}`
      );
    }
  });

  it("accepts and rejects the right versions (boundaries of the range)", () => {
    const range = pkg.engines!.node!;
    const accepted = ["22.22.2", "22.23.0", "24.15.0", "24.17.0", "26.0.0", "27.1.0"];
    const rejected = ["20.19.0", "22.18.0", "22.22.1", "23.11.0", "24.14.9", "25.0.0", "25.9.0"];

    for (const v of accepted) assert.ok(satisfies(v, range), `${v} should be supported`);
    for (const v of rejected) assert.ok(!satisfies(v, range), `${v} should not be supported`);
  });

  it("is no wider than what the installed jsdom supports", () => {
    const jsdomRange = jsdomPkg.engines?.node;

    assert.ok(jsdomRange, "jsdom declares no engines.node");

    const sample = [
      "20.19.0", "22.18.0", "22.22.1", "22.22.2", "23.11.0", "24.14.9",
      "24.15.0", "24.17.0", "25.0.0", "25.9.0", "26.0.0", "27.0.0",
    ];

    for (const v of sample) {
      if (satisfies(v, pkg.engines!.node!)) {
        assert.ok(satisfies(v, jsdomRange), `engines allows Node ${v}, which jsdom (${jsdomRange}) does not`);
      }
    }
  });

  it("the running Node is inside the supported range", () => {
    assert.ok(
      satisfies(process.versions.node, pkg.engines!.node!),
      `Node ${process.versions.node} is outside engines.node ${pkg.engines!.node}`
    );
  });

  it("TypeScript stripping is actually enabled in this process", () => {
    const feature = (process.features as { typescript?: unknown }).typescript;
    assert.ok(feature, "process.features.typescript is off; run with a newer Node");
  });

  it("the test script runs the built-in runner on every *.test.ts file", () => {
    assert.equal(pkg.scripts?.test, 'node --test "tests/**/*.test.ts"');
  });
});
