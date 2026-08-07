/**
 * A job from the run history, on `#`.
 *
 * This provider is the test of whether the registry is really a seam: it is a
 * new kind of result, and it is one file that touches nothing else. If adding
 * it had needed a change in `quick-search/palette.js`, the seam was decoration.
 *
 * Jobs are searched over what someone would actually remember about one — its
 * type, the file it ran against, the day it ran — rather than its id, which
 * nobody memorises. The id is still matched, because it is what a report link
 * or a colleague's message contains.
 */

import { fetchJobHistory } from "../../api.js";
import { openJobInJobsWorkspace } from "../../jobs.js";
import { registerProvider } from "../registry.js";

const LOOK_BACK = 200;

// The index is read once per palette session. It changes when a job runs, not
// between keystrokes, and re-fetching 200 rows per character would undo the
// point of the fast lookup next door.
let cached = null;

window.addEventListener("warden:quick-search-opened", () => {
  cached = null;
});

async function history() {
  if (cached) return cached;
  const data = await fetchJobHistory(LOOK_BACK, 0);
  cached = (data.jobs || []).map((job) => {
    const files = (job.source_files || []).join(" ");
    const when = String(job.created_at || "").slice(0, 16).replace("T", " ");
    return {
      job,
      when,
      haystack: [job.job_id, job.run_type, files, when, job.target_ou].join(" ").toLowerCase(),
    };
  });
  return cached;
}

function label(job) {
  const type = String(job.run_type || "job").replace(/_/g, " ");
  return job.dry_run ? `${type} (dry run)` : type;
}

function detail(entry) {
  const summary = entry.job.summary || {};
  const counts = Object.entries(summary)
    .filter(([, value]) => typeof value === "number" && value)
    .slice(0, 3)
    .map(([key, value]) => `${value} ${key.replace(/_/g, " ")}`);
  return [entry.when, (entry.job.source_files || [])[0], ...counts].filter(Boolean).join(" · ");
}

registerProvider({
  id: "jobs",
  kind: "Job",
  prefix: "#",
  order: 40,
  minQuery: 2,
  search: async (query) => {
    const needle = query.toLowerCase();
    const matched = (await history()).filter((entry) => entry.haystack.includes(needle));
    return {
      items: matched.slice(0, 8).map((entry) => ({
        label: label(entry.job),
        hint: String(entry.job.job_id || "").slice(0, 8),
        detail: detail(entry),
        data: { jobId: entry.job.job_id },
      })),
      note: matched.length > 8 ? `${matched.length} jobs matched` : "",
    };
  },
  // Opens the workspace that owns job history, the same way the Jobs list does.
  run: (item) => openJobInJobsWorkspace(item.data.jobId),
  actions: (item) => [
    { label: "Open in Jobs", hint: "Enter", run: (t) => openJobInJobsWorkspace(t.data.jobId) },
    {
      label: `Copy job id ${item.data.jobId}`,
      hint: "Job id",
      run: (t) => navigator.clipboard?.writeText(t.data.jobId).catch(() => {}),
    },
  ],
});
