// @vitest-environment node

import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const repoRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../..",
);
const entrypoint = readFileSync(
  path.join(repoRoot, "docker/entrypoint.sh"),
  "utf-8",
);
const blockStart = "# >>> docker-api-key";
const blockEnd = "# <<< docker-api-key";

function apiKeyBlock(): string {
  const start = entrypoint.indexOf(blockStart);
  const end = entrypoint.indexOf(blockEnd);
  if (start === -1 || end === -1) {
    throw new Error("Docker API key markers are missing");
  }
  return entrypoint.slice(start, end);
}

function resolveSessionKey(
  stateDir: string,
  env: Record<string, string> = {},
): { sessionKey: string; status: number | null } {
  const script = [
    "set -uo pipefail",
    `STATE_DIR=${JSON.stringify(stateDir)}`,
    "log() { printf '%s\\n' \"$*\" >&2; }",
    "log_error() { printf '%s\\n' \"$*\" >&2; }",
    apiKeyBlock(),
    "printf '%s' \"${OH_SESSION_API_KEYS_0:-}\"",
  ].join("\n");
  const result = spawnSync("bash", ["-c", script], {
    encoding: "utf-8",
    env: { PATH: process.env.PATH ?? "", ...env },
  });
  return { sessionKey: result.stdout, status: result.status };
}

describe("Docker API key", () => {
  it("enforces LOCAL_BACKEND_API_KEY on the agent server", () => {
    const stateDir = mkdtempSync(path.join(tmpdir(), "oh-api-key-"));

    const { sessionKey, status } = resolveSessionKey(stateDir, {
      LOCAL_BACKEND_API_KEY: "a-strong-user-chosen-key",
    });

    expect(status).toBe(0);
    expect(sessionKey).toBe("a-strong-user-chosen-key");
  });

  it("keeps an explicit OH_SESSION_API_KEYS_0", () => {
    const stateDir = mkdtempSync(path.join(tmpdir(), "oh-api-key-"));

    const { sessionKey } = resolveSessionKey(stateDir, {
      OH_SESSION_API_KEYS_0: "explicit-key",
      LOCAL_BACKEND_API_KEY: "other-key",
    });

    expect(sessionKey).toBe("explicit-key");
  });

  it("generates, persists and reuses a key when none is given", () => {
    const stateDir = mkdtempSync(path.join(tmpdir(), "oh-api-key-"));

    const first = resolveSessionKey(stateDir);
    const second = resolveSessionKey(stateDir);

    expect(first.sessionKey).toMatch(/^[0-9a-f]{64}$/);
    expect(second.sessionKey).toBe(first.sessionKey);
    expect(readFileSync(path.join(stateDir, "api-key.txt"), "utf-8")).toBe(
      first.sessionKey,
    );
  });

  it("reuses a previously persisted key", () => {
    const stateDir = mkdtempSync(path.join(tmpdir(), "oh-api-key-"));
    writeFileSync(path.join(stateDir, "api-key.txt"), "persisted-key");

    expect(resolveSessionKey(stateDir).sessionKey).toBe("persisted-key");
  });
});
