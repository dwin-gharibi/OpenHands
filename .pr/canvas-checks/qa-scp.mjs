const { chromium } = await import(process.env.PW_MODULE || "playwright");
import { readFileSync, writeFileSync } from "node:fs";
import { startStaticServer, parseArgs } from "./scripts/static-server.mjs";
import assert from "node:assert/strict";
import { stripTypeScriptTypes } from "node:module";
const [tag = "red", dir = "/tmp/oh/release/package/build"] = process.argv.slice(2);
const mode = "provider";
const unmodified = process.env.PUBLISHED_ONLY === "1";
const scenario = process.env.SCENARIO || "connected";
const expectedProvider = scenario === "connected" ? "gitlab" : undefined;
const section = (code, from, to) => {
  const start = code.indexOf(from),
    end = code.indexOf(to, start + from.length);
  if (start === -1 || end === -1) throw Error("Missing marker " + from);
  return code.slice(start, end);
};

const source = (name) =>
  readFileSync((process.env.SOURCE_ROOT || ".") + "/src/" + name, "utf8");
// The two adapters bind checkout code to imports in the 1.60.0 release.
// They change no API input or output fields.
function loadSource(path) {
  const bundle = readFileSync(dir + path, "utf8");
  if (path.includes("use-automations-")) {
    const hook = section(
      source("hooks/query/use-automations.ts"),
      "export function useImportAutomation",
      "export function useDeleteAutomation",
    ).replace(/^export /gm, "");
    const repo = source("utils/automation-repo-sources.ts");
    const helpers =
      section(
        source("utils/utils.ts"),
        "export const getGitProviderBaseUrl",
        "export const getProviderName",
      ) +
      section(
        repo,
        "export const DEFAULT_CLONE_PROVIDERS",
        "const HOST_REQUIRED_PROVIDERS",
      ) +
      section(
        repo,
        "export function providerForAddress",
        "export function buildAutomationRepoSources",
      );
    return (
      'import{r as useSettings}from"./use-settings-DeNCASiI.js";\n' +
      bundle.replace(
        section(bundle, "function R({factoryId:", "function z()"),
        () =>
          "const R=((useQueryClient,useActiveBackend,useTracking,useDeploymentCapabilities,useMutation,AutomationService,invalidateAutomationLists)=>{" +
          stripTypeScriptTypes(
            helpers.replace(/^export /gm, "") + "\n" + hook,
          ) +
          ";return useImportAutomation;})(n,u,d,c,t,i,L);",
      )
    );
  }
  const service = source("api/automation-service/automation-service.api.ts");
  const builder = section(
    service,
    "function buildCreateAutomationRequest",
    "function buildCreateScriptAutomationBody",
  );
  const create = section(
    service,
    "static async createAutomation(",
    "private static async createScriptAutomation(",
  );
  return bundle
    .replace(
      section(bundle, "function St(e,t)", "function Ct(e,t,n,r)"),
      () =>
        "const St=((getImportExportSpec,getAutomationEndpoint,AUTOMATION_BASE_PATH,generatePendingImportEvent)=>{" +
        stripTypeScriptTypes(builder) +
        ";return buildCreateAutomationRequest;})(_,v,W,xt);",
    )
    .replace(
      section(
        bundle,
        "static async createAutomation(e,n)",
        "static async createScriptAutomation(",
      ),
      () =>
        "static async createAutomation(...args){const AutomationService=this,getActiveBackend=d,buildCreateAutomationRequest=St,localAutomationAxios=q,callCloudProxy=y,buildPinnedCloudHeaders=$,buildPinnedLocalConfig=Q,AUTOMATION_BASE_PATH=W,getAutomationIdEndpoint=g,buildImportedTrigger=bt;" +
        stripTypeScriptTypes("class ImportCheck{" + create + "}") +
        ";return ImportCheck.createAutomation(...args);}",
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
  name: "GitLab release notes",
  trigger: {
    type: "event",
    source: "github",
    on: "issues.opened",
  },
  enabled: true,
  state: "ACTIVE",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
  prompt: "Follow up on the event.",
  tags: [],
  preset_metadata: {
    repos: [
      {
        url: process.env.REPOSITORY || "git@gitlab.example.com:acme/tools.git",
        ref: "release",
        provider: "gitlab",
      },
    ],
  },
};
let created = null,
  copy = null,
  patch = null;
const runs = [];
const log = console.log;
const browser = await chromium.launch({ executablePath:process.env.CHROME, args:["--disable-gpu","--disable-dev-shm-usage","--renderer-process-limit=1"] });
try {
  const page = await browser.newPage({
    viewport: { width: 1320, height: 910 },
    deviceScaleFactor: 1,
  });
  page.on("console", (msg) => {
    if (msg.type() === "error") log("console-error", msg.text().slice(0, 850));
  });
  page.on("pageerror", (err) =>
    log("browser error", err.message.slice(0, 125)),
  );
  const calls = new Set();
  let sourceUsed = false;
  const loaded = new Set();
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url()),
      path = url.pathname;
    if (url.origin !== new URL(actual).origin) return route.abort();
    if (
      !unmodified &&
      (path.startsWith("/assets/automation-service.api-") ||
        path.startsWith("/assets/use-automations-")) &&
      path.endsWith(".js")
    ) {
      const body = loadSource(path);
      loaded.add(path);
      sourceUsed = loaded.size === 2;
      return route.fulfill({ contentType: "application/javascript", body });
    }
    if (/^\/(api\/|health|server_info|alive|ready)/.test(path)) {
      calls.add(path);
      log("request", path);
      let json = {
        items: [],
        results: [],
        profiles: [],
        organizations: [],
        next_page_id: null,
      };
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
      else if (path === "/api/v1/web-client/config")
        json = { feature_flags: {}, oauth_client_id: null };
      else if (path === "/api/automation/sdk-version")
        json = { sdk_version: "1.73.1" };
      else if (path.endsWith("/profiles") || path.endsWith("/meta-profiles"))
        json = {
          items: [],
          profiles: [],
          meta_profiles: [],
          active_profile_id: null,
        };
      else if (path === "/api/organizations")
        json = {
          items: [{ id: "org-fixture", name: "QA", is_personal: true }],
          current_org_id: "org-fixture",
        };
      else if (path === "/api/organizations/org-fixture/me")
        json = { org_id: "org-fixture", user_id: "org-fixture", role: "owner" };
      else if (path === "/api/keys/current")
        json = {
          id: "fixture",
          name: "QA",
          org_id: "org-fixture",
          user_id: "org-fixture",
          auth_type: "api_key",
        };
      else if (path === "/api/v1/user")
        json = { id: "user1", current_org_id: "org-fixture" };
      else if (path === "/api/v1/organizations")
        json = { items: [{ id: "org-fixture", name: "QA", role: "owner" }] };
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
      else if (path === "/api/v1/settings" || path === "/api/settings")
        json = {
          analytics_consent: false,
          provider_tokens_set:
            scenario === "unconnected"
              ? {}
              : { gitlab: "https://gitlab.example.com" },
        };
      else if (
        path.endsWith("/v1/preset/prompt") &&
        route.request().method() === "POST"
      ) {
        const body = route.request().postDataJSON();
        created = body;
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
          repoProviders:
            scenario === "unsupported" ? ["github"] : ["github", "gitlab"],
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
          apiKey: "fixture-only",
          kind: "cloud",
        },
      ]),
    );
    localStorage.setItem(
      "openhands-active-backend",
      JSON.stringify({ backendId: "north", orgId: "org-fixture" }),
    );
  });

  const testId = (name) => page.getByTestId(name);
  page.setDefaultTimeout(30000);
  try {
    await page.goto(actual + "automations", {
      waitUntil: "domcontentloaded",
      timeout: 60000,
    });
    await testId("automations-add-automation")
      .waitFor({ timeout: 35000 })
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
      (unmodified || sourceUsed) && patch,
      "check the source adapters and the final PATCH",
    );
    assert.equal(patch.enabled, false);
    assert.equal(patch.trigger.on, automation.trigger.on);
    const repository = automation.preset_metadata.repos[0];
    const imported = created.repos[0];
    assert.equal(imported.url, repository.url);
    assert.equal(imported.ref, repository.ref);
    const result =
      "Original repository    " +
      repository.url +
      "    provider = " +
      repository.provider +
      "\nImport POST            repos[0].provider = " +
      (imported.provider ?? "(missing)") +
      "     ref = " +
      imported.ref +
      "     enabled after PATCH = " +
      patch.enabled;
    writeFileSync(
      "/tmp/oh/provider-" + tag + ".json",
      JSON.stringify(
        { original: repository, exported, created, patch },
        null,
        2,
      ),
    );
    if (imported.provider !== expectedProvider) process.exitCode = 1;
    assert.ok(calls.has("/api/v1/settings"));
    assert.ok(calls.has("/api/automation/v1/capabilities"));
    await page.waitForTimeout(350);
    log("scenario", scenario);
    log(result);
    if (!unmodified) assert.equal(sourceUsed, true, "source module not loaded");
    if (result)
      await page.evaluate((text) => {
        const el = document.createElement("pre");
        el.textContent = text;
        el.style.cssText =
          "position:fixed;z-index:2147483647;bottom:0;left:0;right:0;margin:0;background:#131925;color:#f4f6fa;border-top:1px solid #8292AA;padding:14px 22px;white-space:pre-wrap;font:16px/1.5 monospace;";
        document.body.appendChild(el);
      }, result);
    await page.screenshot({ path: "/tmp/oh/" + mode + "-" + tag + ".png" });
  } catch (err) {
    log([...calls], (await page.locator("body").innerText()).slice(0, 1200));
    await page.screenshot({ path: "/tmp/oh/provider-debug.png" });
    throw err;
  }
} finally {
  await browser.close();
  server.close();
  server.closeAllConnections();
}
