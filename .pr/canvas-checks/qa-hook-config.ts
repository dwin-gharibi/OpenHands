import orig from "./vite.config.ts";
export default (env) => {
 const cfg = orig(env);
 return {
    ...cfg,
    test: {
      environment: "jsdom",
      setupFiles: ["./qa-setup.ts"],
      testTimeout: 30000,
      hookTimeout: 30000,
      pool: "threads",
      maxWorkers: 1,
      minWorkers: 1,
      fileParallelism:false,
      execArgv: [],
    },
 };
};
