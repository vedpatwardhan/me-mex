import React, { memo } from 'react';
import { Handle, Position, type NodeProps } from '@xyflow/react';
import { LoaderCircle, Pause, Play, Trash2, X } from 'lucide-react';

import type { JobGraphNode as JobGraphNodeData } from '../../utils/jobGraphModel';
import { JOB_CARD_WIDTH } from '../../utils/jobGraphLayout';
import { useJobGraphActions, useJobGraphHover } from './jobGraphContexts';

export type JobGraphNodeCallbacks = {
  pendingJobActions: Set<string>;
  selectedJobId?: string | null;
  onOpenDetails?: (id: string) => void;
  onEditPendingJob?: (id: string, requestText: string, editRevision?: number) => void;
  onPauseJob?: (id: string) => void;
  onResumeJob?: (id: string) => void;
  onCancelJob?: (id: string) => void;
  onDeleteJob?: (id: string) => void;
};

export type JobGraphNodeFlowData = JobGraphNodeData;

const bandStyles: Record<string, { border: string; badge: string }> = {
  pending: { border: 'border-sky-500/30', badge: 'bg-sky-950/60 text-sky-200 border-sky-600/40' },
  active: { border: 'border-amber-500/30', badge: 'bg-amber-950/50 text-amber-100 border-amber-600/40' },
  terminalSuccess: {
    border: 'border-emerald-500/35',
    badge: 'bg-emerald-950/50 text-emerald-100 border-emerald-600/40',
  },
  terminalFail: {
    border: 'border-rose-500/30',
    badge: 'bg-rose-950/40 text-rose-100 border-rose-600/40',
  },
};

function statusLabel(status: string): string {
  if (status === 'pending') return 'Pending';
  if (status === 'awaiting_approval') return 'Awaiting approval';
  return status;
}

export const JobGraphNodeView = memo(function JobGraphNodeView({
  data,
}: NodeProps & { data: JobGraphNodeFlowData }) {
  const style = bandStyles[data.band] || bandStyles.active;
  const callbacks = useJobGraphActions();
  const { highlightIds } = useJobGraphHover();
  const dimmed = highlightIds !== null && !highlightIds.has(data.id);
  const busy = callbacks.pendingJobActions.has(data.id);
  const selected = callbacks.selectedJobId === data.id;

  return (
    <div
      className={`rounded-lg border bg-[#0f141c]/95 px-2.5 py-2 shadow-md backdrop-blur-sm ${style.border} ${selected ? 'ring-1 ring-sky-500/60' : ''} ${dimmed ? 'opacity-35' : 'opacity-100'}`}
      style={{ width: JOB_CARD_WIDTH }}
    >
      {(
        [
          ['target', Position.Top, 'target-top'],
          ['target', Position.Bottom, 'target-bottom'],
          ['target', Position.Left, 'target-left'],
          ['target', Position.Right, 'target-right'],
          ['source', Position.Top, 'source-top'],
          ['source', Position.Bottom, 'source-bottom'],
          ['source', Position.Left, 'source-left'],
          ['source', Position.Right, 'source-right'],
        ] as const
      ).map(([handleType, position, id]) => (
        <Handle
          key={id}
          id={id}
          type={handleType}
          position={position}
          className="!h-2 !w-2 !border-slate-500 !bg-slate-600"
        />
      ))}
      <div className="flex flex-wrap items-start gap-1.5">
        <span
          className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${style.badge}`}
        >
          {statusLabel(data.status)}
        </span>
        <p className="flex-1 text-[11px] font-medium leading-snug text-slate-100 line-clamp-2">
          {data.title}
        </p>
      </div>
      {data.outputSummary ? (
        <p className="mt-0.5 line-clamp-1 text-[10px] leading-relaxed text-slate-500">
          {data.outputSummary}
        </p>
      ) : data.detail ? (
        <p className="mt-0.5 line-clamp-1 text-[10px] text-slate-500">{data.detail}</p>
      ) : null}
      <div className="mt-1.5 flex flex-nowrap gap-1">
        {callbacks.onOpenDetails ? (
          <button
            type="button"
            className="rounded-md border border-sky-600/50 px-2 py-0.5 text-[10px] text-sky-100"
            onClick={() => callbacks.onOpenDetails!(data.id)}
          >
            Details
          </button>
        ) : null}
        {data.status === 'pending' && callbacks.onEditPendingJob ? (
          <button
            type="button"
            disabled={busy}
            className="rounded-md border border-slate-600 bg-slate-800/80 px-2 py-0.5 text-[10px] text-slate-200 disabled:opacity-50"
            onClick={() => {
              const next = window.prompt('Edit pending job instructions:', data.title);
              if (next != null && next.trim()) {
                callbacks.onEditPendingJob!(data.id, next.trim(), data.editRevision);
              }
            }}
          >
            Edit
          </button>
        ) : null}
        {data.status === 'pending' && callbacks.onCancelJob ? (
          <button
            type="button"
            disabled={busy}
            className="inline-flex items-center gap-0.5 rounded-md border border-rose-600/50 px-2 py-0.5 text-[10px] text-rose-100 disabled:opacity-50"
            onClick={() => callbacks.onCancelJob!(data.id)}
          >
            <X className="h-2.5 w-2.5" /> Cancel
          </button>
        ) : null}
        {data.status === 'running' && callbacks.onPauseJob ? (
          <button
            type="button"
            disabled={busy}
            className="inline-flex items-center gap-0.5 rounded-md border border-amber-600/50 px-2 py-0.5 text-[10px] text-amber-100 disabled:opacity-50"
            onClick={() => callbacks.onPauseJob!(data.id)}
          >
            <Pause className="h-2.5 w-2.5" /> Pause
          </button>
        ) : null}
        {data.status === 'paused' && callbacks.onResumeJob ? (
          <button
            type="button"
            disabled={busy}
            className="inline-flex items-center gap-0.5 rounded-md border border-emerald-600/50 px-2 py-0.5 text-[10px] text-emerald-100 disabled:opacity-50"
            onClick={() => callbacks.onResumeJob!(data.id)}
          >
            <Play className="h-2.5 w-2.5" /> Resume
          </button>
        ) : null}
        {['running', 'paused'].includes(data.status) && callbacks.onCancelJob ? (
          <button
            type="button"
            disabled={busy}
            className="inline-flex items-center gap-0.5 rounded-md border border-rose-600/50 px-2 py-0.5 text-[10px] text-rose-100 disabled:opacity-50"
            onClick={() => callbacks.onCancelJob!(data.id)}
          >
            <X className="h-2.5 w-2.5" /> Cancel
          </button>
        ) : null}
        {['done', 'cancelled', 'dismissed', 'error'].includes(data.status) && callbacks.onDeleteJob ? (
          <button
            type="button"
            disabled={busy}
            className="inline-flex items-center gap-0.5 rounded-md border border-slate-600 px-2 py-0.5 text-[10px] text-slate-200 disabled:opacity-50"
            onClick={() => callbacks.onDeleteJob!(data.id)}
          >
            <Trash2 className="h-2.5 w-2.5" /> Remove
          </button>
        ) : null}
        {busy ? (
          <LoaderCircle className="h-3 w-3 animate-spin text-slate-400" aria-hidden />
        ) : null}
      </div>
    </div>
  );
});
