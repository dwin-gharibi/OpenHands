import svgr from "vite-plugin-svgr";
import { defineConfig } from "vitest/config";
import { fileURLToPath } from "node:url";
export default defineConfig({
  plugins: [svgr()], resolve: { alias: { "#": fileURLToPath(new URL("./src", import.meta.url)) } },
  test: { environment: "jsdom", testTimeout: 30000, hookTimeout: 30000, setupFiles:["./qa-extra-setup.ts"] }
});
