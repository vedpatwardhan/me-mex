import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

import type { DockTurn, JobHistoryRow } from '../utils/dockStreamReducer';
import {
  LayoutList,
  LoaderCircle,
  Sparkles,
  Undo2,
  User,
  Bot,
} from 'lucide-react';

import { ApprovalReviewPanel } from './ApprovalReviewPanel';
import { DockMarkdown } from './DockMarkdown';
import { JobActivityGraphPanel } from './jobGraph/JobActivityGraphPanel';

export type DockItem = {
  id: string;
  className: 'nudge' | 'approval' | 'informational' | 'job';
  title: string;
  detail?: string;
  approvalType?: string;
  reviewMarkdown?: string;
  payload?: Record<string, unknown>;
  linkedJobId?: string;
  approvalId?: string;
  jobStatus?: string;
  approvalResolution?: string;
  blockedByJobIds?: string[];
  editRevision?: number;
  jobProgress?: string;
  jobOutputSummary?: string;
};

type Props = {
  latestReply?: string;
  latestUserText?: string;
  turns?: DockTurn[];
  jobHistory?: JobHistoryRow[];
  items?: DockItem[];
  threadId?: string;
  onRevertTurn?: (turnId: string) => void;
  pendingApprovals?: Set<string>;
  pendingJobActions?: Set<string>;
  projectScope?: string;
  onApprove?: (id: string) => void;
  onDismiss?: (id: string) => void;
  onPauseJob?: (id: string) => void;
  onResumeJob?: (id: string) => void;
  onCancelJob?: (id: string) => void;
  onDeleteJob?: (id: string) => void;
  onRunJob?: (id: string) => void;
  onEditPendingJob?: (id: string, requestText: string, editRevision?: number) => void;
};

const ITEM_STYLES: Record<
  DockItem['className'],
  { badge: string; border: string; label: string }
> = {
  nudge: {
    label: 'Nudge',
    badge: 'tag-purple',
    border: 'border-purple-500/25',
  },
  job: {
    label: 'Job',
    badge: 'tag-yellow',
    border: 'border-amber-500/25',
  },
  approval: {
    label: 'Approval',
    badge: 'tag-cyan',
    border: 'border-cyan-500/30',
  },
  informational: {
    label: 'Info',
    badge: 'bg-slate-700/80 text-slate-300 border border-slate-600/60',
    border: 'border-slate-600/40',
  },
};

const TURN_THREAD_VISIBLE_DEFAULT = 2;
const TURN_THREAD_LOAD_STEP = 2;

export const RecommendationsDock: React.FC<Props> = ({
  latestReply = '',
  latestUserText = '',
  turns = [],
  jobHistory = [],
  items = [],
  threadId = '',
  onRevertTurn,
  pendingApprovals = new Set(),
  pendingJobActions = new Set(),
  projectScope = '',
  onApprove,
  onDismiss,
  onPauseJob,
  onResumeJob,
  onCancelJob,
  onDeleteJob,
  onRunJob,
  onEditPendingJob,
}) => {
  const [reviewId, setReviewId] = useState<string | null>(null);

  const nonJobItems = useMemo(
    () => items.filter((item) => item.className !== 'job'),
    [items],
  );
  const jobItems = useMemo(
    () => items.filter((item) => item.className === 'job'),
    [items],
  );
  const [visibleTurnCount, setVisibleTurnCount] = useState(TURN_THREAD_VISIBLE_DEFAULT);
  const [turnThreadAtTop, setTurnThreadAtTop] = useState(false);
  const turnThreadScrollRef = useRef<HTMLDivElement>(null);
  const turnScrollPreserveRef = useRef<number | null>(null);
  const prevTurnCountRef = useRef(0);

  const syncTurnThreadScrollTop = useCallback(() => {
    const el = turnThreadScrollRef.current;
    if (!el) return;
    setTurnThreadAtTop(el.scrollTop <= 2);
  }, []);

  const allTurns = useMemo((): DockTurn[] => {
    if (turns.length) return turns;
    if (latestUserText) {
      return [{ turnId: 'latest', userText: latestUserText, assistantText: latestReply }];
    }
    return [];
  }, [turns, latestUserText, latestReply]);

  const visibleTurns = useMemo(() => {
    if (allTurns.length <= visibleTurnCount) return allTurns;
    return allTurns.slice(-visibleTurnCount);
  }, [allTurns, visibleTurnCount]);

  const hiddenTurnCount = Math.max(0, allTurns.length - visibleTurns.length);

  const lastTurn = allTurns[allTurns.length - 1];
  const lastTurnUserText = lastTurn?.userText ?? '';
  const lastTurnAssistantText = lastTurn?.assistantText ?? '';

  useEffect(() => {
    if (allTurns.length > prevTurnCountRef.current) {
      setVisibleTurnCount(TURN_THREAD_VISIBLE_DEFAULT);
    } else if (allTurns.length < prevTurnCountRef.current) {
      setVisibleTurnCount((c) =>
        Math.min(Math.max(c, TURN_THREAD_VISIBLE_DEFAULT), allTurns.length || TURN_THREAD_VISIBLE_DEFAULT),
      );
    }
    prevTurnCountRef.current = allTurns.length;
  }, [allTurns.length]);

  useLayoutEffect(() => {
    const el = turnThreadScrollRef.current;
    if (!el) return;
    if (turnScrollPreserveRef.current !== null) {
      const before = turnScrollPreserveRef.current;
      turnScrollPreserveRef.current = null;
      el.scrollTop += el.scrollHeight - before;
      return;
    }
    el.scrollTop = el.scrollHeight;
    syncTurnThreadScrollTop();
  }, [allTurns.length, lastTurnUserText, lastTurnAssistantText, visibleTurnCount, syncTurnThreadScrollTop]);

  useEffect(() => {
    const el = turnThreadScrollRef.current;
    if (!el) return;
    const onScroll = () => syncTurnThreadScrollTop();
    el.addEventListener('scroll', onScroll, { passive: true });
    syncTurnThreadScrollTop();
    return () => el.removeEventListener('scroll', onScroll);
  }, [syncTurnThreadScrollTop, visibleTurns.length, hiddenTurnCount]);

  const loadOlderTurns = () => {
    const el = turnThreadScrollRef.current;
    turnScrollPreserveRef.current = el?.scrollHeight ?? null;
    setVisibleTurnCount((c) =>
      Math.min(allTurns.length, c + TURN_THREAD_LOAD_STEP),
    );
  };

  return (
    <aside className="flex w-[22rem] shrink-0 flex-col border-l border-white/10 bg-[#0c1018]/95 overflow-hidden">
      <header className="shrink-0 border-b border-white/5 px-4 py-4">
        <div className="flex items-center gap-2">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg border border-violet-500/30 bg-violet-500/10">
            <LayoutList className="h-4 w-4 text-violet-400" />
          </span>
          <div>
            <h2 className="text-sm font-semibold tracking-tight text-slate-100">
              Recommendations
            </h2>
            <p className="text-[11px] text-slate-500">Project scope, jobs &amp; turns</p>
          </div>
        </div>
      </header>

      <div className="flex flex-1 flex-col gap-4 overflow-y-auto px-4 py-4">
        {projectScope ? (
          <section className="glass-panel rounded-xl p-3 pb-4">
            <div className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
              Committed project scope
            </div>
            <DockMarkdown>{projectScope}</DockMarkdown>
          </section>
        ) : (
          <section className="rounded-xl border border-dashed border-slate-700/80 px-3 py-3 text-xs text-slate-500">
            No committed scope yet. Describe your project in chat and scope updates automatically.
          </section>
        )}

        {nonJobItems.length > 0 ? (
        <section className="flex flex-col gap-2">
          <h3 className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
            Recommendations ({nonJobItems.length})
          </h3>
          <ul className="space-y-2.5">
              {nonJobItems.map((item) => {
                const style = ITEM_STYLES[item.className];
                const reviewOpen = reviewId === item.id;
                const reviewBody = item.reviewMarkdown || '_Loading preview…_';
                const isApproving = pendingApprovals.has(item.id);
                return (
                  <li
                    key={item.id}
                    className={`glass-panel rounded-xl border px-3 py-2.5 ${style.border}`}
                  >
                    <div className="flex flex-wrap items-start gap-2">
                      <span
                        className={`provenance-highlight shrink-0 px-2 py-0.5 text-[10px] uppercase tracking-wide ${style.badge}`}
                      >
                        {item.jobStatus === 'pending' ? 'Pending' : style.label}
                      </span>
                      <p className="flex-1 text-sm font-medium leading-snug text-slate-100">
                        {item.title}
                      </p>
                    </div>
                    {item.detail ? (
                      <p className="mt-2 text-xs leading-relaxed text-slate-400">{item.detail}</p>
                    ) : null}
                    {item.className === 'approval' &&
                    (item.approvalType === 'reorg' || item.approvalType === 'placement') &&
                    onApprove &&
                    onDismiss ? (
                      <>
                        <div className="mt-3 flex flex-wrap gap-2">
                          <button
                            type="button"
                            disabled={isApproving}
                            className="rounded-lg border border-cyan-600/50 bg-cyan-950/40 px-3 py-1 text-xs font-medium text-cyan-200 hover:bg-cyan-900/40 disabled:cursor-not-allowed disabled:opacity-50"
                            onClick={() => setReviewId(reviewOpen ? null : item.id)}
                          >
                            Preview
                          </button>
                          <button
                            type="button"
                            disabled={isApproving}
                            aria-busy={isApproving}
                            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1 text-xs font-semibold text-white hover:bg-emerald-500 disabled:cursor-wait disabled:opacity-75"
                            onClick={() => onApprove(item.id)}
                          >
                            {isApproving ? (
                              <>
                                <LoaderCircle className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                                Confirming…
                              </>
                            ) : item.approvalType === 'placement' ? (
                              'Confirm placement'
                            ) : (
                              'Confirm reorg'
                            )}
                          </button>
                          <button
                            type="button"
                            disabled={isApproving}
                            className="rounded-lg border border-slate-600 bg-slate-800/80 px-3 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50"
                            onClick={() => onDismiss(item.id)}
                          >
                            Dismiss
                          </button>
                        </div>
                        <ApprovalReviewPanel
                          reviewMarkdown={reviewBody}
                          open={reviewOpen}
                          onClose={() => setReviewId(null)}
                        />
                      </>
                    ) : null}
                  </li>
                );
              })}
          </ul>
        </section>
        ) : null}

        <JobActivityGraphPanel
          threadId={threadId}
          jobItems={jobItems}
          jobHistory={jobHistory}
          pendingJobActions={pendingJobActions}
          onPauseJob={onPauseJob}
          onResumeJob={onResumeJob}
          onCancelJob={onCancelJob}
          onDeleteJob={onDeleteJob}
          onEditPendingJob={onEditPendingJob}
          onRevertTurn={onRevertTurn}
        />

        <section className="glass-panel-elevated space-y-3 rounded-xl p-3">
          <h3 className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
            Turn thread ({turns.length || (latestUserText ? 1 : 0)})
          </h3>
          <div
            ref={turnThreadScrollRef}
            className="max-h-64 space-y-2 overflow-y-auto pr-2.5"
          >
            {hiddenTurnCount > 0 && turnThreadAtTop ? (
              <button
                type="button"
                className="w-full rounded-lg border border-slate-600/60 bg-slate-900/95 px-2.5 py-1.5 text-[11px] font-medium text-slate-300 transition hover:border-sky-500/40 hover:text-sky-200"
                onClick={loadOlderTurns}
              >
                Load previous turns ({hiddenTurnCount} older)
              </button>
            ) : null}
            <ul className="space-y-3">
            {visibleTurns.map(
              (turn) => (
                <li key={turn.turnId} className="space-y-1.5 pb-2 border-b border-white/5 last:border-0">
                  <span className="text-[10px] text-slate-500 flex items-center gap-1">
                    <User className="h-3 w-3" /> You
                  </span>
                  <div className="relative">
                    <p className="rounded-lg border border-slate-700/60 bg-slate-900/60 px-2.5 py-2 pr-10 text-sm text-slate-300 whitespace-pre-wrap">
                      {turn.userText}
                    </p>
                    {onRevertTurn && turn.turnId !== 'latest' && turn.turnId.startsWith('turn_') ? (
                      <button
                        type="button"
                        title="Revert this turn (your message, assistant reply, and effects)"
                        aria-label="Revert this turn"
                        className="absolute bottom-1.5 right-1.5 flex h-7 w-7 items-center justify-center rounded-md border border-slate-600/80 bg-slate-900/90 text-slate-300 transition hover:border-rose-500/50 hover:bg-rose-950/50 hover:text-rose-200"
                        onClick={() => {
                          if (
                            window.confirm(
                              'Revert this turn? Your message, the assistant reply, and any later turns will be removed.',
                            )
                          ) {
                            onRevertTurn(turn.turnId);
                          }
                        }}
                      >
                        <Undo2 className="h-3.5 w-3.5" />
                      </button>
                    ) : null}
                  </div>
                  {turn.assistantText ? (
                    <>
                      <span className="text-[10px] text-slate-500 flex items-center gap-1">
                        <Bot className="h-3 w-3" /> Assistant
                      </span>
                      <div className="rounded-lg border border-sky-500/20 bg-sky-500/5 px-2.5 py-2 text-sm">
                        <DockMarkdown>{turn.assistantText}</DockMarkdown>
                      </div>
                    </>
                  ) : null}
                </li>
              ),
            )}
            {!allTurns.length ? (
              <li className="text-xs text-slate-500">No turns yet.</li>
            ) : null}
            </ul>
          </div>
        </section>

      </div>
    </aside>
  );
};
