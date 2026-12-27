import { chromium } from "playwright";
import { readFileSync, writeFileSync } from "node:fs";
import { startStaticServer, parseArgs } from "./scripts/static-server.mjs";
import assert from "node:assert/strict";
import { stripTypeScriptTypes } from "node:module";
const [tag = "red", dir = "/tmp/release/package/build"] = process.argv.slice(2);
const mode = "import";
// Run the same published Canvas 1.60.0 shell on both revisions, replacing
// just the two import helpers with their definitions in the checkout.
const section = (code, from, to) => {
  const start = code.indexOf(from),
    end = code.indexOf(to, start + from.length);
  if (start === -1 || end === -1) throw Error("Missing marker " + from);
  return code.slice(start, end);
};
const source = (name) => readFileSync("src/" + name, "utf8");
function loadSource(path) {
  const validator = source("utils/automation-export.ts");
  const helpers =
    section(validator, "const SUPPORTED_TRIGGER_TYPES", "type UnknownRecord") +
    section(validator, "function isRecord", "function decodesAsBase64");
  const builder = section(
    source("api/automation-service/automation-service.api.ts"),
    "function buildImportedTrigger",
    "function generatePendingImportEvent",
  );
  const bundle = readFileSync(dir + path, "utf8");
  return bundle
    .replace(
      section(bundle, "function Xe(e,t)", "function Ze(e)"),
      () =>
        "const Xe=(()=>{" +
        stripTypeScriptTypes(helpers) +
        ";return validateTrigger;})();",
    )
    .replace(
      section(bundle, "function bt(e)", "function xt()"),
      () =>
        "const bt=(()=>{" +
        stripTypeScriptTypes(builder) +
        ";return buildImportedTrigger;})();",
    );
}
const server = await startStaticServer(
  parseArgs(["--dir", dir, "--port", "34819", "--host", "127.0.0.1"]),
);
const actual = "http://127.0.0.1:34819/";
const id = "a1000000-0000-0000-0000-000000000001";
const copyId = "a1000000-0000-0000-0000-000000000002";
const automation = {
  id,
  name: "Issue follow-up",
  trigger: {
    type: "event",
    source: "github",
    on: "issues.opened",
    destination: "continue_conversation",
  },
  enabled: true,
  state: "ACTIVE",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
  prompt: "Follow up on the event.",
  tags: [],
  repositories: [],
};
let copy = null,
  patch = null;
const runs = [];
const log = console.log;
const browser = await chromium.launch();
try {
  const page = await browser.newPage({
    viewport: { width: 1320, height: 910 },
    deviceScaleFactor: 1,
  });
  page.on("pageerror", (err) =>
    log("browser error", err.message.slice(0, 125)),
  );
  const calls = new Set();
  let sourceUsed = false;
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url()),
      path = url.pathname;
    if (url.origin !== new URL(actual).origin) return route.abort();
    if (
      path.startsWith("/assets/automation-service.api-") &&
      path.endsWith(".js")
    ) {
      const body = loadSource(path);
      sourceUsed = true;
      return route.fulfill({ contentType: "application/javascript", body });
    }
    if (/^\/(api\/|health|server_info|alive|ready)/.test(path)) {
      calls.add(path);
      let json = {};
      if (path === "/server_info")
        json = {
          version: "1.73.1",
          uptime: 1,
          idle_time: 0,
          capabilities: [],
          usable_tools: [],
          agents: ["CodeActAgent"],
          default_agent: "CodeActAgent",
          models: [],
          security_analyzers: [],
        };
      else if (path === "/api/settings/experimental") json = [];
      else if (path === "/api/profiles")
        json = { profiles: [], active_profile: null };
      else if (path === "/api/meta-profiles")
        json = { meta_profiles: [], active_meta_profile: null };
      else if (path === "/api/agent-profiles")
        json = { profiles: [], active_agent_profile_id: null };
      else if (path === "/api/workspaces")
        json = { workspaces: [], workspaceParents: [] };
      else if (path === "/api/llm/models") json = { models: [] };
      else if (path === "/api/llm/models/verified") json = { models: {} };
      else if (path === "/api/settings") json = { analytics_consent: false };
      else if (
        path.endsWith("/v1/preset/prompt") &&
        route.request().method() === "POST"
      ) {
        const body = route.request().postDataJSON();
        log("POST", path, JSON.stringify(body));
        copy = { ...automation, ...body, id: copyId };
        json = copy;
      } else if (
        path.endsWith("/" + copyId) &&
        route.request().method() === "PATCH"
      ) {
        patch = route.request().postDataJSON();
        log("PATCH", path, JSON.stringify(patch));
        copy = { ...copy, ...patch, state: "INACTIVE" };
        json = copy;
      } else if (path.endsWith("/" + copyId)) json = copy;
      else if (path.endsWith("/runs")) json = { runs, total: runs.length };
      else if (path.endsWith("/" + id)) json = automation;
      else if (path.endsWith("/automation/v1"))
        json = {
          automations: patch ? [automation, copy] : [automation],
          total: patch ? 2 : 1,
        };
      else if (path.endsWith("/drafts")) json = { drafts: [], total: 0 };
      else if (path.endsWith("/factories")) json = { factories: [], total: 0 };
      else if (path.endsWith("/capabilities"))
        json = {
          features: [],
          eventSources: [],
          agents: [],
          triggers: [],
          actions: [],
        };
      else if (path.endsWith("/tags")) json = { tags: [] };
      else if (/health|alive|ready/.test(path)) json = { status: "ok" };
      else if (/conversations|events|repositories/.test(path))
        json = { items: [], next_page_id: null };
      else if (
        /models|providers|plugins|extensions|secrets|profiles|skills|agents/.test(
          path,
        )
      )
        json = [];
      return route.fulfill({ json });
    }
    return route.continue();
  });
  await page.addInitScript(() => {
    localStorage.setItem("analytics-consent", "false");
    localStorage.setItem("openhands-telemetry-consent", "denied");
    localStorage.setItem("openhands-telemetry-first-use", "true");
    localStorage.setItem("openhands-onboarded", "1");
    localStorage.setItem(
      "openhands-backends",
      JSON.stringify([
        {
          id: "north",
          name: "North",
          host: window.location.origin,
          apiKey: "",
          kind: "local",
        },
      ]),
    );
    localStorage.setItem(
      "openhands-active-backend",
      JSON.stringify({ backendId: "north", orgId: null }),
    );
  });

  const testId = (name) => page.getByTestId(name);
  page.setDefaultTimeout(6000);
  try {
    await page.goto(actual + "automations", {
      waitUntil: "domcontentloaded",
      timeout: 16000,
    });
    await testId("automations-add-automation")
      .waitFor({ timeout: 14000 })
      .catch(() => {});
    await testId("confirm-telemetry-preferences")
      .click({ timeout: 1000 })
      .catch(() => {});
    const row = page
      .locator(
        '[data-testid="automation-card-' +
          id +
          '"],[data-testid="automation-list-row-' +
          id +
          '"]',
      )
      .first();
    await row.hover();
    await row.locator('button[aria-haspopup="menu"]').last().click();
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page
        .getByText(/^Export\b/i)
        .first()
        .click(),
    ]);
    const contents = readFileSync(await download.path());
    const exported = JSON.parse(contents.toString("utf8"));
    log("Export", download.suggestedFilename(), JSON.stringify(exported));
    assert.deepEqual(exported.spec.trigger, automation.trigger);
    await testId("automations-add-automation").click();
    await testId("automations-import-automation").click();
    await testId("automations-import-file").setInputFiles({
      name: download.suggestedFilename(),
      mimeType: "application/json",
      buffer: contents,
    });
    await testId("import-automation-confirm").click();
    await testId("import-automation-modal").waitFor({ state: "hidden" });
    assert.ok(
      sourceUsed && patch,
      "check the source adapters and the final PATCH",
    );
    assert.equal(patch.enabled, false);
    assert.equal(patch.trigger.on, automation.trigger.on);
    const result =
      "Exported file    trigger.destination = " +
      exported.spec.trigger.destination +
      "\nImport PATCH     trigger.destination = " +
      (patch.trigger.destination ?? "(missing)") +
      "     enabled = " +
      patch.enabled;
    writeFileSync(
      "/tmp/import-" + tag + ".json",
      JSON.stringify({ exported, patch }, null, 2),
    );
    if (patch.trigger.destination !== automation.trigger.destination)
      process.exitCode = 1;
    await page.waitForTimeout(350);
    log(result);
    if (mode !== "probe")
      assert.equal(sourceUsed, true, "source module not loaded");
    if (result)
      await page.evaluate((text) => {
        const el = document.createElement("pre");
        el.textContent = text;
        el.style.cssText =
          "position:fixed;z-index:2147483647;bottom:0;left:0;right:0;margin:0;background:#131925;color:#f4f6fa;border-top:1px solid #8292AA;padding:14px 22px;white-space:pre-wrap;font:16px/1.5 monospace;";
        document.body.appendChild(el);
      }, result);
    await page.screenshot({ path: "/tmp/" + mode + "-" + tag + ".png" });
  } catch (err) {
    log([...calls], (await page.locator("body").innerText()).slice(0, 1200));
    await page.screenshot({ path: "/tmp/import-debug.png" });
    throw err;
  }
} finally {
  await browser.close();
  server.close();
  server.closeAllConnections();
}
