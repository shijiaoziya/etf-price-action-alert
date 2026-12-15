import { defineConfig, triggers } from "cf/config";
import * as entrypoint from "../../scripts/cloudflare_cron_worker.js" with { type: "cf-worker" };

export default defineConfig({
  accountId: "e54ee7b1c81af5010ed27c69ab4a41dd",
  worker: {
    name: "etf-pa-cron-dispatcher",
    compatibilityDate: "2026-12-15",
    workersDev: false,
    previewUrls: false,
    entrypoint,
    triggers: [
      triggers.scheduled({ schedule: "31 2 * * 1-5" }),
      triggers.scheduled({ schedule: "31 3 * * 1-5" }),
      triggers.scheduled({ schedule: "1 6 * * 1-5" }),
      triggers.scheduled({ schedule: "1 7 * * 1-5" }),
      triggers.scheduled({ schedule: "31 7 * * 1-5" }),
    ],
  },
});
