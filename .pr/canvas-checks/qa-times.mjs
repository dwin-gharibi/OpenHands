import { chromium } from "/tmp/playwright-core/index.mjs";
import { readFileSync, writeFileSync } from "node:fs";
import { startStaticServer, parseArgs } from "./scripts/static-server.mjs";
import assert from "node:assert/strict";
const [tag = "red", mode = "probe", dir = "/tmp/oh/release/package/build"] =
  process.argv.slice(2);
// Adapters for the published 1.60.0 chunks. Use the checkout's implementations
// in both runs. The screenshot tag only chooses filenames.
import {stripTypeScriptTypes} from "node:module";
const source = (name) =>
  readFileSync((process.env.SOURCE_ROOT || ".") + "/src/" + name, "utf8");
const transform = (src) => stripTypeScriptTypes(src);
const section = (code, from, to) => {
  const start = code.indexOf(from),
    end = code.indexOf(to, start + from.length);
  if (start === -1 || end === -1) throw Error("Missing marker " + from);
  return code.slice(start, end);
};
function replaceDefinition(code, from, to, declaration) {
  const prev = section(code, from, to);
  return code.replace(prev, () => declaration + ";");
}
function loadSource(path) {
  const bundle = readFileSync(dir + path, "utf8");
  if (mode === "cron" && path.includes("automation-trigger-description-")) {
    const text = source("utils/automation-trigger-description.ts");
    const src =
      section(text, "const EVERY_N_MINUTES", "/**") +
      section(text, "function describeSubDailyCron", "function describeCron");
    return replaceDefinition(
      bundle,
      "function ce(t,n)",
      "function le(t,n,r)",
      "const ce=(()=>{const I18nKey=e;" +
        transform(src) +
        ";return describeSubDailyCron;})()",
    );
  }
  if (mode === "export" && path.includes("automation-detail-main-")) {
    const mapper = section(
      source("utils/automation-activity-log-export.ts"),
      "export function buildConversationUrl",
      "/**\n * Page",
    );
    const dates = section(
      source("utils/format-relative-time.ts"),
      "export function isInvalidTimestamp",
      "export function formatRelativeTime",
    );
    return replaceDefinition(
      bundle,
      "function Cn(e,t,n)",
      "async function wn(e,t)",
      "const Cn=(()=>{" +
        transform((dates + mapper).replaceAll("export function", "function")) +
        ";return mapAutomationRunToExportRow;})()",
    );
  }
  if (mode === "backend" && path.includes("activity-log-item-")) {
    const text = source(
      "components/features/automations/detail/activity-log-item.tsx",
    );
    const src = text
      .slice(text.indexOf("interface ActivityLogItemProps"))
      .replace("export function ActivityLogItem", "function ActivityLogItem");
    const compiled = transform(src, "tsx").replace(
      /import (\{[^}]+\}) from "react\/jsx-runtime";/,
      "const $1=W;",
    );
    if (compiled.includes("import ")) throw Error("Unmatched import");
    const code =
      "const ne=(()=>{const useTranslation=s,MessageSquare=g,I18nKey=l,TerminalIcon=w,AutomationRunStatus=E,isInvalidTimestamp=x,getAutomationRunDisplay=k,RunStatusBadge=m,RunPhase=h,shouldShowRunPhase=p,RunLogsModal=Z,buildAgentCanvasPath=c,useState=M.useState;" +
      compiled +
      ";return ActivityLogItem;})()";
    return (
      'import {t as useBackendScopedPath} from "./use-backend-scoped-path-yExFQ1hL.js";' +
      replaceDefinition(
        bundle,
        "function ne({run:e,automation:t})",
        "export{j as n,ne as t}",
        code,
      )
    );
  }
  throw Error("Unknown module " + path);
}
const server = await startStaticServer(
  parseArgs(["--dir", dir, "--port", "34809", "--host", "127.0.0.1"]),
);
const actual = "http://127.0.0.1:34809/";
const id = "a1000000-0000-0000-0000-000000000001";
const automation = {
  id,
  name: "Release notes",
  trigger: {
    type: "cron",
    schedule: mode === "cron" ? "*/45 * * * *" : "0 9 * * *",
  },
  timezone: "UTC",
  enabled: true,
  state: "enabled",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
  prompt: "Summarize merged pull requests by project.",
  tags: [],
  repositories: [],
};
const common = { automation_id: id, error_detail: null, bash_command_id: null };
const runs = [
  {
    ...common,
    id: "run-reversed", status:"COMPLETED", created_at:"2026-01-02T00:00:00Z", started_at:"2026-01-02T09:00:00Z",completed_at:"2026-01-02T08:59:59Z", conversation_id:null,
  }, { ...common, id:"run-zero", status:"COMPLETED",created_at:"2026-01-02T00:00:00Z",started_at:"2026-01-02T08:00:00Z",completed_at:"2026-01-02T08:00:00Z",conversation_id:null,
  }, { ...common,
    id: "run-pending",
    status: "PENDING",
    created_at: new Date().toISOString(),
    started_at: "1970-01-01T00:00:00Z",
    completed_at: null,
    conversation_id: null,
  },
  {
    ...common,
    id: "run-complete",
    status: "COMPLETED",
    created_at: "2026-01-01T09:00:00Z",
    started_at: "2026-01-01T09:00:00Z",
    completed_at: "2026-01-01T09:01:00Z",
    conversation_id: "conv-north",
  },
];
const log = console.log;
const browser = await chromium.launch({executablePath:"/usr/bin/chromium-headless-shell", args:["--disable-dev-shm-usage","--no-sandbox","--disable-gpu","--disable-background-networking"]});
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
    const entries = {
      cron: "automation-trigger-description-",
      export: "automation-detail-main-",
      backend: "activity-log-item-",
    };
    if (
      entries[mode] &&
      path.startsWith("/assets/" + entries[mode]) &&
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
      else if (path.endsWith("/runs")) json = { runs, total: runs.length };
      else if (path.endsWith("/" + id)) json = automation;
      else if (path.endsWith("/automation/v1"))
        json = { automations: [automation], total: 1 };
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

  page.setDefaultTimeout(60000);
  await page.goto(actual + "automations/" + id, {
    waitUntil: "domcontentloaded",
  });
  await page
    .getByTestId("automation-activity-log")
    .waitFor({ timeout: 250000 })
    .catch(() => {});
  await page
    .getByTestId("confirm-telemetry-preferences")
    .click({ timeout: 1200 })
    .catch(() => {});
  await page.waitForTimeout(650);
  log(
    [...calls].join(" "),
    page.url(),
    (await page.locator("body").innerText()).slice(0, 1250),
  );
  let result = "";
  if (mode === "cron") {
    const summary = page.getByTestId("automation-trigger-summary");
    await summary.scrollIntoViewIfNeeded({ timeout: 35000 });
    const description = await summary.innerText();
    result =
      "Cron: " +
      automation.trigger.schedule +
      "     Displayed summary: " +
      description;
    if (description !== automation.trigger.schedule) process.exitCode = 1;
  } else if (mode === "export") {
    const section = page.getByTestId("automation-activity-log");
    await section.scrollIntoViewIfNeeded({ timeout: 35000 });
    async function download(format) {
      const [dl] = await Promise.all([
        page.waitForEvent("download", { timeout: 6000 }),
        page
          .getByTestId("activity-log-export-" + format)
          .click({ timeout: 35000 }),
      ]);
      const data = readFileSync(await dl.path(), "utf8");
      writeFileSync("/tmp/runs-" + tag + "." + format, data);
      return data;
    }
    const json = JSON.parse(await download("json")),
      csv = await download("csv");
    const pending = json.runs.find((r) => r.run_id === "run-pending"),
      done = json.runs.find((r) => r.run_id === "run-complete");
    assert.equal(done.duration_seconds, 60);
    assert.equal(pending.duration_seconds, null);
    result =
      "Downloaded JSON: pending start_time = " +
      JSON.stringify(pending.start_time) +
      "     Completed run duration = " +
      done.duration_seconds +
      " seconds\nDownloaded CSV: pending start_time = " +
      (csv.includes("1970-01-01") ? "1970-01-01T00:00:00Z" : "empty field");
    log(csv);
    const rev = json.runs.find(r=>r.run_id==="run-reversed");
    const zero=json.runs.find(r=>r.run_id==="run-zero");
    assert.equal(zero.duration_seconds,0);
    assert.equal(rev.start_time,"2026-01-02T09:00:00Z");
    assert.equal(rev.end_time,"2026-01-02T08:59:59Z");
    result="End precedes start by 1 second. JSON duration_seconds = "+JSON.stringify(rev.duration_seconds)+"\nEqual timestamps = 0 seconds. Completed run = 60 seconds. Pending = null.";
    if(rev.duration_seconds!==null||!csv.includes("2026-01-02T08:59:59Z,,COMPLETED"))process.exitCode=1;
    if (pending.start_time !== null || csv.includes("1970-01-01"))
      process.exitCode = 1;
  } else if (mode === "backend") {
    const row = page
      .getByTestId("automation-activity-log")
      .locator('a[href*="conv-north"]');
    await row.scrollIntoViewIfNeeded({ timeout: 35000 });
    const href = await row.getAttribute("href");
    const fresh = await browser.newPage();
    const requests = [];
    await fresh.addInitScript(() => {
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
          {
            id: "south",
            name: "South",
            host: "http://127.0.0.1:34812",
            apiKey: "",
            kind: "local",
          },
        ]),
      );
      localStorage.setItem(
        "openhands-active-backend",
        JSON.stringify({ backendId: "south", orgId: null }),
      );
      localStorage.setItem("openhands-onboarded", "1");
    });
    await fresh.route("**/*", async (route) => {
      const url = new URL(route.request().url());
      if (
        url.pathname.includes("/conv-north") &&
        url.pathname.startsWith("/api/")
      )
        requests.push(url.href);
      if (
        url.origin === new URL(actual).origin &&
        !/^\/(api|server_info|ready|health|alive)/.test(url.pathname)
      )
        return route.continue();
      const path = url.pathname;
      if (url.hostname === "127.0.0.1") {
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
        else if (path.endsWith("/runs")) json = { runs, total: runs.length };
        else if (path.endsWith("/" + id)) json = automation;
        else if (path.endsWith("/automation/v1"))
          json = { automations: [automation], total: 1 };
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

        const headers = {
          "Access-Control-Allow-Origin": new URL(actual).origin,
          "Access-Control-Allow-Credentials": "true",
          "Access-Control-Allow-Headers":
            route.request().headers()["access-control-request-headers"] || "*",
        };
        if (route.request().method() === "OPTIONS")
          return route.fulfill({ status: 204, headers });
        if (path.endsWith("/conv-north"))
          return route.fulfill({
            status: 404,
            headers,
            json: { detail: "Test probe" },
          });
        return route.fulfill({ json, headers });
      }
      return route.abort();
    });
    await fresh.goto(new URL(href, actual).href, {
      waitUntil: "domcontentloaded",
    });
    await fresh
      .waitForRequest(
        (r) => r.url().includes("conv-north") && r.url().includes("/api/"),
        { timeout: 40000 },
      )
      .catch(() => {});
    await fresh.waitForTimeout(500);
    const backend = await fresh.evaluate(
      () =>
        JSON.parse(
          sessionStorage.getItem("openhands-active-backend") ||
            localStorage.getItem("openhands-active-backend") ||
            "null",
        )?.backendId,
    );
    const first = requests[0] && new URL(requests[0]).origin;
    result =
      "Link from North: " +
      href +
      "\nFresh tab with South saved: conversation lookup sent to " +
      first +
      " (" +
      (first === new URL(actual).origin ? "North" : "South") +
      ")";
    log({ href, backend, requests });
    log((await fresh.locator("body").innerText()).slice(0, 180));
    assert.ok(first, "no server probe");
    if (first !== new URL(actual).origin) process.exitCode = 1;
    await fresh.close();
  }
  log(result);
  if (mode !== "probe")
    assert.equal(sourceUsed, true, "source module not loaded");
  if (result)
    await page.evaluate((text) => {
      const el = document.createElement("pre");
      el.textContent = text;
      el.style.cssText =
        "position:fixed;z-index:2147483647;bottom:0;left:0;right:0;margin:0;background:#131925;color:#f4f6fa;border-top:1px solid #8292AA;padding:14px 22px;white-space:pre-wrap;font:16px/1.5 monospace;";
      if (text.startsWith("Link from North")) {
        el.style.bottom = "auto";
        el.style.top = "0";
      }
      document.body.appendChild(el);
    }, result);
  await page.screenshot({ path: "/tmp/" + mode + "-" + tag + ".png" });
} finally {
  await browser.close();
  server.close();
  server.closeAllConnections();
}
