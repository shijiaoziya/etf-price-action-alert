/**
 * Zero-dependency Cloudflare Workers Cron Trigger for GitHub Actions workflow_dispatch.
 *
 * Eliminates GitHub Actions `on.schedule` queue jitter by dispatching workflows
 * on exact Asia/Shanghai trading slots via GitHub REST API.
 *
 * Setup:
 * 1. Create a Cloudflare Worker with the following `wrangler.toml`:
 *
 *    name = "etf-pa-cron-dispatcher"
 *    main = "scripts/cloudflare_cron_worker.js"
 *    compatibility_date = "2026-01-01"
 *
 *    [vars]
 *    GITHUB_REPO = "shijiaoziya/etf-price-action-alert"
 *    GITHUB_REF = "main"
 *
 *    [triggers]
 *    crons = [
 *      "31 2 * * 1-5",  # 10:31 CST -> intraday_1h.yml
 *      "31 3 * * 1-5",  # 11:31 CST -> intraday_1h.yml
 *      "1 6 * * 1-5",   # 14:01 CST -> intraday_1h.yml
 *      "1 7 * * 1-5",   # 15:01 CST -> intraday_1h.yml
 *      "31 7 * * 1-5",  # 15:31 CST -> daily_1530.yml
 *    ]
 *
 * 2. Add a Worker Secret `GITHUB_TOKEN` (Fine-grained PAT with Actions: Read & write).
 * 3. Deploy with `npx wrangler deploy`.
 */

const DEFAULT_REPO = "shijiaoziya/etf-price-action-alert";
const DEFAULT_REF = "main";

const CRON_WORKFLOW_MAP = {
  "31 2 * * 1-5": "intraday_1h.yml",
  "31 3 * * 1-5": "intraday_1h.yml",
  "1 6 * * 1-5": "intraday_1h.yml",
  "1 7 * * 1-5": "intraday_1h.yml",
  "31 7 * * 1-5": "daily_1530.yml",
};

/**
 * Resolve which GitHub Actions workflow to dispatch for a cron trigger.
 * @param {ScheduledController} event
 * @returns {string}
 */
function resolveWorkflow(event) {
  if (event && event.cron && CRON_WORKFLOW_MAP[event.cron]) {
    return CRON_WORKFLOW_MAP[event.cron];
  }
  const scheduledAt = new Date(event?.scheduledTime || Date.now());
  const utcHour = scheduledAt.getUTCHours();
  const utcMinute = scheduledAt.getUTCMinutes();
  if (utcHour === 7 && utcMinute >= 25) {
    return "daily_1530.yml";
  }
  return "intraday_1h.yml";
}

/**
 * Trigger GitHub Actions `workflow_dispatch` for the given workflow file.
 * @param {string} repo
 * @param {string} workflowId
 * @param {string} ref
 * @param {string} token
 * @returns {Promise<void>}
 */
async function dispatchWorkflow(repo, workflowId, ref, token) {
  const url = `https://api.github.com/repos/${repo}/actions/workflows/${workflowId}/dispatches`;
  const resp = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "etf-price-action-alert-cron-worker",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({ ref }),
  });

  if (!resp.ok) {
    const body = await resp.text();
    throw new Error(
      `GitHub workflow_dispatch failed for ${workflowId} (${resp.status}): ${body}`
    );
  }
}

export default {
  /**
   * Cloudflare Workers scheduled handler.
   * @param {ScheduledController} event
   * @param {{ GITHUB_TOKEN?: string, GITHUB_REPO?: string, GITHUB_REF?: string }} env
   * @param {ExecutionContext} ctx
   */
  async scheduled(event, env, ctx) {
    const token = env?.GITHUB_TOKEN;
    if (!token) {
      throw new Error("Missing required secret: env.GITHUB_TOKEN");
    }

    const repo = env?.GITHUB_REPO || DEFAULT_REPO;
    const ref = env?.GITHUB_REF || DEFAULT_REF;
    const workflowId = resolveWorkflow(event);

    const task = dispatchWorkflow(repo, workflowId, ref, token);
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(task);
    }
    await task;
  },
};
