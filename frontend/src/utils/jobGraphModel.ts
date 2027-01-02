import type { DockItem } from '../components/RecommendationsDock';

export type JobStatusBand = 'pending' | 'active' | 'terminalSuccess' | 'terminalFail';

export type JobGraphNode = {
  id: string;
  title: string;
  worker: string;
  status: string;
  band: JobStatusBand;
  detail?: string;
  outputSummary?: string;
  progressText?: string;
  sourceTitle?: string;
  sourceUrl?: string;
  parentTurnId?: string;
  blockedByJobIds: string[];
  editRevision?: number;
  source: 'live' | 'history';
  updatedAt?: number;
};

export type JobGraphEdge = {
  id: string;
  source: string;
  target: string;
};

export type JobHistoryRef = {
  job_id: string;
  worker?: string;
  status?: string;
  label?: string;
  output_summary?: string;
  source_title?: string;
  source_url?: string;
  parent_turn_id?: string;
  reverted_at?: number;
  updated_at?: number;
  blocked_by_job_ids?: string[];
};

export function statusToBand(status: string | undefined): JobStatusBand {
  const s = String(status || 'running');
  if (s === 'pending') return 'pending';
  if (s === 'running' || s === 'paused' || s === 'awaiting_approval') return 'active';
  if (
    s === 'done' ||
    s === 'resolved' ||
    s === 'dismissed' ||
    s === 'approved'
  ) {
    return 'terminalSuccess';
  }
  return 'terminalFail';
}

export function buildJobGraphModel(
  jobItems: DockItem[],
  history: JobHistoryRef[] = [],
): JobGraphNode[] {
  const byId = new Map<string, JobGraphNode>();

  for (const row of history) {
    if (!row.job_id) continue;
    const status = String(row.status || 'done');
    byId.set(row.job_id, {
      id: row.job_id,
      title: row.label || row.worker || row.job_id,
      worker: row.worker || '',
      status,
      band: statusToBand(status),
      outputSummary: row.output_summary,
      sourceTitle: row.source_title,
      sourceUrl: row.source_url,
      parentTurnId: row.parent_turn_id,
      blockedByJobIds: Array.isArray(row.blocked_by_job_ids)
        ? row.blocked_by_job_ids.filter(Boolean)
        : [],
      source: 'history',
      updatedAt: row.updated_at,
    });
  }

  for (const item of jobItems) {
    if (item.className !== 'job') continue;
    const status = item.jobStatus || 'running';
    const prev = byId.get(item.id);
    byId.set(item.id, {
      id: item.id,
      title: item.title,
      worker: item.detail?.split(' · ')[0] || '',
      status,
      band: statusToBand(status),
      detail: item.detail,
      progressText: item.jobProgress,
      outputSummary: prev?.outputSummary ?? item.jobOutputSummary,
      sourceTitle: prev?.sourceTitle,
      sourceUrl: prev?.sourceUrl,
      parentTurnId: prev?.parentTurnId,
      blockedByJobIds: item.blockedByJobIds || [],
      editRevision: item.editRevision,
      source: 'live',
      updatedAt: prev?.updatedAt,
    });
  }

  return Array.from(byId.values());
}

export function buildJobGraphEdges(nodes: JobGraphNode[]): JobGraphEdge[] {
  const ids = new Set(nodes.map((n) => n.id));
  const edges: JobGraphEdge[] = [];
  for (const node of nodes) {
    for (const blockerId of node.blockedByJobIds) {
      if (!ids.has(blockerId)) continue;
      edges.push({
        id: `${blockerId}->${node.id}`,
        source: blockerId,
        target: node.id,
      });
    }
  }
  return edges;
}
