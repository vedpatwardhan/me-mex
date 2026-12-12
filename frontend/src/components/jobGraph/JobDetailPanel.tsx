import React from 'react';
import { Undo2, X } from 'lucide-react';

import type { JobGraphNode } from '../../utils/jobGraphModel';

type Props = {
  node: JobGraphNode | null;
  onClose: () => void;
  onRevertTurn?: (turnId: string) => void;
  revertPending?: boolean;
};

export const JobDetailPanel: React.FC<Props> = ({
  node,
  onClose,
  onRevertTurn,
  revertPending = false,
}) => {
  if (!node) return null;

  const output =
    node.outputSummary?.trim() ||
    node.progressText?.trim() ||
  '';
  const canRevert =
    Boolean(node.parentTurnId) &&
    node.status !== 'superseded_by_revert' &&
    Boolean(onRevertTurn);

  return (
    <div className="flex max-h-[min(280px,40vh)] shrink-0 flex-col border-t border-white/10 bg-[#0a0e14]/95">
      <div className="flex items-start justify-between gap-2 px-3 py-2">
        <div className="min-w-0">
          <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
            {node.worker || 'job'} · {node.status}
          </p>
          <p className="text-sm font-medium text-slate-100">{node.title}</p>
          {node.sourceTitle ? (
            <p className="text-[11px] text-slate-400">{node.sourceTitle}</p>
          ) : null}
          {node.sourceUrl ? (
            <p className="truncate text-[10px] text-slate-500" title={node.sourceUrl}>
              {node.sourceUrl}
            </p>
          ) : null}
        </div>
        <button
          type="button"
          aria-label="Close job details"
          className="rounded-md border border-slate-600/60 p-1 text-slate-400 hover:text-slate-200"
          onClick={onClose}
        >
          <X className="h-3.5 w-3.5" />
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-3 pb-2">
        {output ? (
          <pre className="whitespace-pre-wrap font-sans text-xs leading-relaxed text-slate-300">
            {output}
          </pre>
        ) : (
          <p className="text-xs text-slate-500">
            No output text yet{node.status === 'running' || node.status === 'paused'
              ? ' — still in progress.'
              : '.'}
          </p>
        )}
        {node.blockedByJobIds.length > 0 ? (
          <p className="mt-2 text-[10px] text-slate-500">
            Blocked by: {node.blockedByJobIds.join(', ')}
          </p>
        ) : null}
      </div>
      <div className="flex flex-wrap gap-2 border-t border-white/5 px-3 py-2">
        {canRevert ? (
          <button
            type="button"
            disabled={revertPending}
            className="inline-flex items-center gap-1 rounded-md border border-amber-600/50 bg-amber-950/30 px-2.5 py-1 text-[11px] font-medium text-amber-100 disabled:opacity-50"
            onClick={() => onRevertTurn!(node.parentTurnId!)}
          >
            <Undo2 className="h-3 w-3" />
            Revert turn
          </button>
        ) : node.parentTurnId ? null : (
          <p className="text-[10px] text-slate-500">Revert unavailable (no turn id on this job).</p>
        )}
      </div>
    </div>
  );
};
