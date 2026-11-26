import { defineConfig } from "@neon/config/v1";

export default defineConfig({
  // Declare your Neon services here
  preview: {
    realtime: true,
  },
  auth: true,
  aiGateway: true,
  functions: {
    hello: { name: "Hello World", source: "./hello.ts" },
    purge: { name: "72h Retention Purge", source: "./functions/purge.ts" },
  },
  buckets: {
    // Private bucket served via short-lived authorized presigned URLs
    assets: { access: "private" },
  },
  triggers: {
    "hourly-72h-purge": {
      type: "schedule",
      function: "purge",
      cron: "0 * * * *",
      functionPath: "/cron",
    },
  },
  // Branch policy: per-branch tuning
  branch: (branch) => {
    if (branch.isDefault) {
      // Default branch: no overrides, uses project defaults
      return {};
    }
    if (!branch.exists) {
      // New non-default branches: auto-expire
      // Run `neon checkout <name>` to create a new branch with these settings
      return { ttl: "7d" };
    }
    // Existing branch: no changes
    return {};
  },
});
