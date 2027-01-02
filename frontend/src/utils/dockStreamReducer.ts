import type { DockItem } from '../components/RecommendationsDock';
import { formatApprovalReview } from './approvalPreview';
import {
  dedupeApprovalJobs,
  isOpenJobStatus,
  isTerminalJobStatus,
  sortQueueItems,
} from './dockQueueSort';

export { isTerminalJobStatus } from './dockQueueSort';

export type DockTurn = {
  turnId: string;
  userText: string;
  assistantText: string;
};

export type JobHistoryRow = {
  job_id: string;
  worker?: string;
  status?: string;
  label?: string;
  source_url?: string;
  source_title?: string;
  output_summary?: string;
  parent_turn_id?: string;
  reverted_at?: number;
  updated_at?: number;
  blocked_by_job_ids?: string[];
};

export type DockStreamState = {
  latestReply: string;
  latestUserText: string;
  items: DockItem[];
  turns: DockTurn[];
  jobHistory: JobHistoryRow[];
};

export const emptyDockStreamState = (): DockStreamState => ({
  latestReply: '',
  latestUserText: '',
  items: [],
  turns: [],
  jobHistory: [],
});

function logDockReducerStream(
  label: string,
  detail: Record<string, unknown>,
): void {
  if (!import.meta.env.DEV) return;
  console.info('[dockTurn] reducer', label, detail);
}

/** Approval acks and assistant_followup replace the latest assistant bubble (no new turn_id). */
function replaceLastAssistantTurn(turns: DockTurn[], reply: string): DockTurn[] {
  if (!reply.trim()) return turns;
  if (turns.length === 0) {
    return [{ turnId: `ack_${Date.now()}`, userText: '', assistantText: reply }];
  }
  const next = [...turns];
  const last = next.length - 1;
  next[last] = { ...next[last], assistantText: reply };
  return next;
}

export function flattenDockEvents(ev: Record<string, unknown>): Record<string, unknown>[] {
  if (ev.type === 'dock_event') {
    const inner = ev.event as Record<string, unknown> | undefined;
    return inner ? flattenDockEvents(inner) : [];
  }
  if (ev.type === 'dock_events' && Array.isArray(ev.events)) {
    return (ev.events as Record<string, unknown>[]).flatMap(flattenDockEvents);
  }
  return [ev];
}

export function isTerminalJobUpdate(ev: Record<string, unknown>): boolean {
  if (ev.type !== 'job_update') return false;
  const job = ev.job as Record<string, unknown> | undefined;
  return Boolean(job && isTerminalJobStatus(job.status));
}

function jobFromEvent(ev: Record<string, unknown>): Record<string, unknown> | undefined {
  return ev.job as Record<string, unknown> | undefined;
}

function jobOutputFromEvent(ev: Record<string, unknown>): Record<string, unknown> | undefined {
  const job = jobFromEvent(ev);
  return job?.output as Record<string, unknown> | undefined;
}

export function isScopeCommittedEvent(ev: Record<string, unknown>): boolean {
  const details = ev.details as Record<string, unknown> | undefined;
  if (
    ev.type === 'turn_end' &&
    (details?.scope_committed === true ||
      (details?.status === 'approved' && details?.approval_type === 'project_scope'))
  ) {
    return true;
  }
  if (ev.type !== 'job_update') return false;
  const job = jobFromEvent(ev);
  const output = jobOutputFromEvent(ev);
  if (!job || job.status !== 'done') return false;
  if (output?.scope_committed === true) return true;
  return job.worker === 'project_scope' && output?.graph_write === true;
}

export function isGraphWriteEvent(ev: Record<string, unknown>): boolean {
  const details = ev.details as Record<string, unknown> | undefined;
  const job = ev.job as Record<string, unknown> | undefined;
  const output = job?.output as Record<string, unknown> | undefined;
  return (
    ev.graph_write === true ||
    details?.graph_write === true ||
    (ev.type === 'turn_end' && details?.status === 'approved') ||
    (ev.type === 'job_update' && job?.status === 'done' && output?.graph_write === true)
  );
}

function finalizeItems(items: DockItem[]): DockItem[] {
  return sortQueueItems(dedupeApprovalJobs(items));
}

function upsertApproval(items: DockItem[], ev: Record<string, unknown>): DockItem[] {
  const approvalId = (ev.approval_id as string) || (ev.id as string);
  if (!approvalId) return items;
  const approvalType =
    (ev.approval_type as string) || (ev.approvalType as string) || undefined;
  const payload = ev.payload as Record<string, unknown> | undefined;
  const title =
    (ev.title as string) ||
    (typeof ev.content === 'string' ? ev.content : 'Pending approval');
  const reviewMarkdown =
    (ev.reviewMarkdown as string) ||
    (approvalType && payload ? formatApprovalReview(approvalType, payload) : undefined);
  const existing = items.find((i) => i.id === approvalId && i.className === 'approval');
  const row: DockItem = {
    id: approvalId,
    className: 'approval',
    title,
    detail: approvalType || existing?.detail || 'approval',
    approvalType,
    payload: payload ?? existing?.payload,
    reviewMarkdown: reviewMarkdown ?? existing?.reviewMarkdown,
    linkedJobId: (ev.linkedJobId as string) || existing?.linkedJobId,
  };
  return finalizeItems([row, ...items.filter((i) => !(i.id === approvalId && i.className === 'approval'))]);
}

function upsertJob(items: DockItem[], job: Record<string, unknown>): DockItem[] {
  if (isTerminalJobStatus(job.status)) {
    return removeJobFromQueue(items, job);
  }
  const jobId = (job.job_id as string) || `job-${job.worker || 'task'}`;
  const approvalId =
    (job.approval_id as string) ||
    (job.recommendation_id as string) ||
    undefined;
  const row: DockItem = {
    id: jobId,
    className: 'job',
    title: (job.label as string) || String(job.worker || 'Job'),
    detail: `${job.worker || 'worker'} · ${job.status || 'running'}`,
    jobStatus: String(job.status || 'running'),
    approvalResolution: (job.approval_resolution as string) || undefined,
    approvalId,
    linkedJobId: jobId,
    blockedByJobIds: Array.isArray(job.blocked_by_job_ids)
      ? (job.blocked_by_job_ids as string[])
      : undefined,
    editRevision:
      typeof job.edit_revision === 'number' ? job.edit_revision : undefined,
  };
  let next = [row, ...items.filter((i) => !(i.id === jobId && i.className === 'job'))];
  if (job.status === 'awaiting_approval' && approvalId) {
    const output = (job.output as Record<string, unknown> | undefined) || {};
    const approvalType =
      (output.approval_type as string) ||
      (job.approval_type as string) ||
      String(job.worker || 'approval');
    const payload = (output.payload as Record<string, unknown> | undefined) ?? output;
    next = upsertApproval(next, {
      approval_id: approvalId,
      title: row.title,
      approval_type: approvalType,
      payload,
      linkedJobId: jobId,
    });
  }
  return finalizeItems(next);
}

function removeJobFromQueue(items: DockItem[], job: Record<string, unknown>): DockItem[] {
  const jobId = String(job.job_id || '');
  const approvalId = String(job.approval_id || job.recommendation_id || '');
  return finalizeItems(
    items.filter((item) => {
      if (jobId && item.id === jobId && item.className === 'job') return false;
      if (jobId && item.linkedJobId === jobId) return false;
      if (approvalId && item.id === approvalId && item.className === 'approval') return false;
      if (approvalId && item.approvalId === approvalId) return false;
      return true;
    }),
  );
}

export function resetTurnState(state: DockStreamState, userText?: string): DockStreamState {
  return {
    ...state,
    latestReply: '',
    latestUserText: userText ?? state.latestUserText,
  };
}

export function applyStreamEvent(
  state: DockStreamState,
  ev: Record<string, unknown>,
): DockStreamState {
  const type = ev.type as string | undefined;
  if (!type) return state;

  if (type === 'token' && typeof ev.content === 'string') {
    const latestReply = state.latestReply + ev.content;
    const prevLen = state.turns[state.turns.length - 1]?.assistantText?.length ?? 0;
    const turns = replaceLastAssistantTurn(state.turns, latestReply);
    const last = turns[turns.length - 1];
    logDockReducerStream('token', {
      chunkLen: ev.content.length,
      latestReplyLen: latestReply.length,
      turnsCount: turns.length,
      lastTurnId: last?.turnId,
      assistantWasLen: prevLen,
      assistantNowLen: last?.assistantText?.length ?? 0,
    });
    return {
      ...state,
      latestReply,
      turns,
    };
  }
  if (type === 'reply' && typeof ev.content === 'string') {
    return {
      ...state,
      latestReply: ev.content,
      turns: replaceLastAssistantTurn(state.turns, ev.content),
    };
  }
  if (type === 'approval' || type === 'awaiting_approval') {
    return { ...state, items: upsertApproval(state.items, ev) };
  }
  if (type === 'custom') {
    const jobPatch = ev.job as Record<string, unknown> | undefined;
    if (!jobPatch) return state;
    if (isTerminalJobStatus(jobPatch.status)) {
      return { ...state, items: removeJobFromQueue(state.items, jobPatch) };
    }
    if (!isOpenJobStatus(jobPatch.status)) return state;
    return { ...state, items: upsertJob(state.items, jobPatch) };
  }
  // Proactive notices (e.g. an approval is ready) are status updates, not
  // assistant transcript content for the latest conversational turn.
  if (type === 'proactive_reply') return state;
  if (type === 'assistant_followup' && typeof ev.text === 'string') {
    const streaming = Boolean((ev as { stream?: boolean }).stream);
    if (streaming) {
      const prev = state.latestReply || '';
      const next = prev + ev.text;
      return {
        ...state,
        latestReply: next,
        turns: replaceLastAssistantTurn(state.turns, next),
      };
    }
    return {
      ...state,
      latestReply: ev.text,
      turns: replaceLastAssistantTurn(state.turns, ev.text),
    };
  }
  if (type === 'job_update') {
    const jobPatch = ev.job as Record<string, unknown> | undefined;
    if (!jobPatch) return state;
    if (isTerminalJobStatus(jobPatch.status)) {
      return { ...state, items: removeJobFromQueue(state.items, jobPatch) };
    }
    return { ...state, items: upsertJob(state.items, jobPatch) };
  }
  if (type === 'job_delete') {
    const jobId = String(ev.job_id || '');
    return { ...state, items: state.items.filter((item) => item.id !== jobId) };
  }
  if (type === 'recommendation') {
    const cards = (ev.cards as Array<Record<string, unknown>>) || [];
    let items = state.items;
    for (const card of cards) {
      const className = (card.className as DockItem['className']) || 'nudge';
      if (className === 'approval') {
        items = upsertApproval(items, {
          approval_id: card.id,
          title: card.title,
          approval_type: card.approval_type || card.detail,
          payload: card.payload,
        });
        continue;
      }
      const row: DockItem = {
        id: String(card.id ?? `rec-${items.length}`),
        className,
        title: String(card.title ?? 'Recommendation'),
        detail: String(card.detail ?? ''),
      };
      items = [row, ...items.filter((i) => i.id !== row.id)];
    }
    return { ...state, items: finalizeItems(items) };
  }
  if (type === 'worker_progress') {
    return state;
  }
  if (type === 'turn_reverted') {
    const removed = (ev.removed_turn_ids as string[]) || [];
    const turnId = ev.turn_id as string | undefined;
    const cutId = turnId || removed[0];
    let turns = state.turns;
    if (cutId) {
      const idx = turns.findIndex((t) => t.turnId === cutId);
      turns = idx >= 0 ? turns.slice(0, idx) : turns;
    }
    const last = turns[turns.length - 1];
    return {
      ...state,
      turns,
      latestUserText: last?.userText || '',
      latestReply: last?.assistantText || '',
    };
  }
  if (type === 'turn_end') {
    let next = { ...state };
    const reply = ev.reply as string | undefined;
    const turnId = String(ev.turn_id || '');
    logDockReducerStream('turn_end', {
      turnId: turnId || undefined,
      replyLen: reply?.length ?? 0,
      turnsCountBefore: state.turns.length,
      lastAssistantLenBefore: state.turns[state.turns.length - 1]?.assistantText?.length ?? 0,
      latestReplyLenBefore: state.latestReply.length,
    });
    if (turnId) {
      const turns = [...state.turns];
      const idx = turns.findIndex((t) => t.turnId === turnId);
      const userText = state.latestUserText;
      if (idx >= 0) {
        turns[idx] = {
          ...turns[idx],
          assistantText: reply || turns[idx].assistantText,
        };
      } else {
        turns.push({
          turnId,
          userText,
          assistantText: reply || '',
        });
      }
      next = { ...next, turns };
    } else if (reply) {
      next = {
        ...next,
        turns: replaceLastAssistantTurn(next.turns, reply),
      };
    }
    if (reply) next = { ...next, latestReply: reply };
    let items = next.items;
    for (const job of (ev.jobs as Record<string, unknown>[]) || []) {
      if (!isOpenJobStatus(job.status)) continue;
      items = upsertJob(items, job);
    }
    const details = ev.details as
      | { approval_id?: string; status?: string }
      | undefined;
    const approvalId = details?.approval_id;
    if (approvalId && (details?.status === 'approved' || details?.status === 'dismissed')) {
      const resolvedApproval = items.find((item) => item.id === approvalId);
      items = items.filter(
        (item) =>
          item.id !== approvalId &&
          item.id !== resolvedApproval?.linkedJobId &&
          item.approvalId !== approvalId,
      );
    } else if (approvalId) {
      items = upsertApproval(items, {
        approval_id: approvalId,
        title: reply || 'Pending approval',
      });
    }
    return { ...next, items };
  }
  if (type === 'turn_start' && typeof ev.text === 'string') {
    const turnId = String(ev.turn_id || `local_${Date.now()}`);
    const existing = state.turns.find((t) => t.turnId === turnId);
    if (existing && existing.userText === ev.text && !existing.assistantText) {
      logDockReducerStream('turn_start', { turnId, turnsCount: state.turns.length, deduped: true });
      return state;
    }
    const turns = [
      ...state.turns.filter((t) => t.turnId !== turnId),
      { turnId, userText: ev.text, assistantText: '' },
    ].slice(-20);
    logDockReducerStream('turn_start', { turnId, turnsCount: turns.length });
    return {
      ...resetTurnState(state, ev.text),
      turns,
    };
  }
  if (type === 'dock_events' && Array.isArray(ev.events)) {
    return (ev.events as Record<string, unknown>[]).reduce<DockStreamState>(
      (acc, chunk) => applyStreamEvent(acc, chunk),
      state,
    );
  }
  if (type === 'dock_event') {
    const inner = ev.event as Record<string, unknown> | undefined;
    if (inner) return applyStreamEvent(state, inner);
  }
  return state;
}
