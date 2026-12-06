import type { DockItem } from '../components/RecommendationsDock';

export const OPEN_JOB_STATUSES = new Set(['running', 'paused', 'awaiting_approval', 'pending']);
const TERMINAL_JOB_STATUSES = new Set(['done', 'error', 'cancelled']);

export function isTerminalJobStatus(status: unknown): boolean {
  return TERMINAL_JOB_STATUSES.has(String(status || ''));
}

export function isOpenJobStatus(status: unknown): boolean {
  return OPEN_JOB_STATUSES.has(String(status || 'running'));
}

const CLASS_ORDER: Record<DockItem['className'], number> = {
  approval: 0,
  job: 1,
  nudge: 2,
  informational: 3,
};

/** Hide job rows when an approval row already covers the same approval_id. */
export function dedupeApprovalJobs(items: DockItem[]): DockItem[] {
  const approvalIds = new Set(
    items.filter((i) => i.className === 'approval').map((i) => i.id),
  );
  return items.filter((i) => {
    if (i.className !== 'job') return true;
    const aid = i.approvalId;
    if (!aid) return true;
    return !approvalIds.has(aid);
  });
}

export function sortQueueItems(items: DockItem[]): DockItem[] {
  return [...items].sort((a, b) => {
    const ca = CLASS_ORDER[a.className] ?? 9;
    const cb = CLASS_ORDER[b.className] ?? 9;
    if (ca !== cb) return ca - cb;
    return a.title.localeCompare(b.title);
  });
}

type JobHistoryRef = { job_id: string; status?: string };

export function reconcileQueueItems(
  apiItems: DockItem[],
  nudges: DockItem[],
  streamItems: DockItem[],
  jobHistory: JobHistoryRef[] = [],
): DockItem[] {
  const terminalHistoryIds = new Set(
    jobHistory.filter((row) => isTerminalJobStatus(row.status)).map((row) => row.job_id),
  );
  const apiJobIds = new Set(
    apiItems.filter((i) => i.className === 'job').map((item) => item.id),
  );
  const streamJobs = streamItems.filter((i) => {
    if (i.className !== 'job') return false;
    if (i.approvalResolution === 'approve' || i.approvalResolution === 'dismiss') return false;
    if (isTerminalJobStatus(i.jobStatus)) return false;
    if (terminalHistoryIds.has(i.id)) return false;
    if (apiJobIds.has(i.id)) return false;
    return isOpenJobStatus(i.jobStatus);
  });
  const other = streamItems.filter((i) => i.className !== 'job' && i.className !== 'approval');
  const byId = new Map<string, DockItem>();
  for (const list of [apiItems, nudges, other, streamJobs]) {
    for (const item of list) {
      const key = `${item.className}:${item.id}`;
      byId.set(key, { ...(byId.get(key) || {}), ...item });
    }
  }
  const merged = Array.from(byId.values());
  return sortQueueItems(dedupeApprovalJobs(merged));
}
