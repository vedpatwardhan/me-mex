import { useCallback, useEffect, useRef, useState } from 'react';

import type { DockItem } from '../components/RecommendationsDock';
import {
  fetchApprovals,
  fetchJobHistory,
  fetchJobs,
  fetchNudges,
  fetchTurnJournal,
  revertTurn,
  resumeApproval,
  controlJob as controlJobRequest,
  patchPendingJob,
  runPendingJob,
} from '../services/dockStreamService';
import type { JobAction } from '../services/dockStreamService';
import { reconcileQueueItems } from '../utils/dockQueueSort';
import {
  applyStreamEvent,
  emptyDockStreamState,
  flattenDockEvents,
  isGraphWriteEvent,
  isScopeCommittedEvent,
  isTerminalJobStatus,
  isTerminalJobUpdate,
  resetTurnState,
} from '../utils/dockStreamReducer';

export function useDockState(
  projectId: string,
  threadId: string,
  onScopeCommitted?: () => void,
  onGraphCommitted?: () => void,
) {
  const [streamState, setStreamState] = useState(emptyDockStreamState);
  const [projectScope, setProjectScope] = useState('');
  const [pendingApprovals, setPendingApprovals] = useState<Set<string>>(() => new Set());
  const [pendingJobActions, setPendingJobActions] = useState<Set<string>>(() => new Set());

  const { latestReply, latestUserText, items, turns, jobHistory } = streamState;

  const refreshDebounce = useRef<ReturnType<typeof setTimeout> | null>(null);
  const tokenPendingRef = useRef('');
  const tokenRafRef = useRef<number | null>(null);

  const flushPendingStreamTokens = useCallback(() => {
    tokenRafRef.current = null;
    const content = tokenPendingRef.current;
    tokenPendingRef.current = '';
    if (!content) return;
    setStreamState((prev) => applyStreamEvent(prev, { type: 'token', content }));
  }, []);

  const flushPendingStreamTokensNow = useCallback(() => {
    if (tokenRafRef.current !== null) {
      cancelAnimationFrame(tokenRafRef.current);
      tokenRafRef.current = null;
    }
    flushPendingStreamTokens();
  }, [flushPendingStreamTokens]);

  useEffect(() => {
    return () => {
      if (tokenRafRef.current !== null) {
        cancelAnimationFrame(tokenRafRef.current);
      }
    };
  }, []);

  const refreshApprovals = useCallback(async () => {
    const [approvals, jobs, nudges, historyRows] = await Promise.all([
      fetchApprovals(projectId, threadId),
      fetchJobs(projectId, threadId),
      fetchNudges(projectId),
      fetchJobHistory(threadId),
    ]);
    setStreamState((s) => ({
      ...s,
      jobHistory: historyRows,
      items: reconcileQueueItems(
        [...approvals, ...jobs],
        nudges,
        s.items,
        historyRows,
      ),
    }));
    return approvals;
  }, [projectId, threadId]);

  const reconcilePendingApprovals = useCallback(async () => {
    try {
      const approvals = await refreshApprovals();
      const pendingIds = new Set(approvals.map((item) => item.id));
      setPendingApprovals((current) => {
        const next = new Set(current);
        for (const id of current) {
          if (!pendingIds.has(id)) next.delete(id);
        }
        return next;
      });
    } catch (error) {
      console.error('Failed to refresh approvals after approval action:', error);
      setPendingApprovals(new Set());
    }
  }, [refreshApprovals]);

  const refreshJobHistory = useCallback(async () => {
    const rows = await fetchJobHistory(threadId);
    setStreamState((s) => ({ ...s, jobHistory: rows }));
  }, [threadId]);

  useEffect(() => {
    void refreshApprovals();
    void refreshJobHistory();
  }, [refreshApprovals, refreshJobHistory]);

  useEffect(() => {
    let cancelled = false;
    void fetchTurnJournal(threadId).then((rows) => {
      if (cancelled || !rows.length) return;
      const turns = rows
        .filter((row) => row.turn_id)
        .map((row) => ({
          turnId: row.turn_id,
          userText: row.user_text || '',
          assistantText: row.assistant_text || '',
        }));
      if (!turns.length) return;
      setStreamState((s) => {
        if (s.turns.length > 0) return s;
        const last = turns[turns.length - 1];
        return {
          ...s,
          turns,
          latestUserText: last?.userText ?? '',
          latestReply: last?.assistantText ?? '',
        };
      });
    });
    return () => {
      cancelled = true;
    };
  }, [threadId]);

  const scheduleRefreshApprovals = useCallback(() => {
    if (refreshDebounce.current) clearTimeout(refreshDebounce.current);
    refreshDebounce.current = setTimeout(() => {
      void refreshApprovals();
    }, 300);
  }, [refreshApprovals]);

  const applyStreamEventToState = useCallback(
    (ev: Record<string, unknown>) => {
      for (const event of flattenDockEvents(ev)) {
        const type = event.type as string | undefined;
        if (type === 'token' && typeof event.content === 'string') {
          tokenPendingRef.current += event.content;
          if (tokenRafRef.current === null) {
            tokenRafRef.current = requestAnimationFrame(() => {
              flushPendingStreamTokens();
            });
          }
        } else {
          if (
            type === 'turn_end' ||
            type === 'turn_start' ||
            type === 'turn_aborted' ||
            type === 'turn_reverted' ||
            type === 'reply'
          ) {
            flushPendingStreamTokensNow();
          }
          setStreamState((prev) => applyStreamEvent(prev, event));
        }
        if (isScopeCommittedEvent(event)) onScopeCommitted?.();
        if (isGraphWriteEvent(event)) onGraphCommitted?.();
        const job = event.job as Record<string, unknown> | undefined;
        if (type === 'turn_end' || type === 'turn_reverted') {
          void reconcilePendingApprovals();
          void refreshJobHistory();
        }
        if (type === 'job_update' && isTerminalJobUpdate(event)) {
          void refreshJobHistory();
        }
        if (type === 'turn_reverted') onGraphCommitted?.();
        const shouldRefresh =
          type === 'turn_end' ||
          type === 'recommendation' ||
          type === 'approval' ||
          type === 'awaiting_approval' ||
          (type === 'job_update' &&
            (job?.status === 'awaiting_approval' || isTerminalJobStatus(job?.status)));
        if (shouldRefresh) scheduleRefreshApprovals();
      }
    },
    [
      scheduleRefreshApprovals,
      onScopeCommitted,
      onGraphCommitted,
      reconcilePendingApprovals,
      refreshJobHistory,
      flushPendingStreamTokens,
      flushPendingStreamTokensNow,
    ],
  );

  const beginTurn = useCallback((userText: string) => {
    setStreamState((prev) => resetTurnState(prev, userText));
  }, []);

  const approve = useCallback(
    async (approvalId: string, contextJson: Record<string, unknown>) => {
      setPendingApprovals((current) => new Set(current).add(approvalId));
      let result: Record<string, unknown> | undefined;
      try {
        result = await resumeApproval({
          thread_id: threadId,
          approval_id: approvalId,
          action: 'approve',
          context_json: {
            ...contextJson,
            turn_id: `turn_${Date.now().toString(36)}`,
          },
        });
        if (result?.scope_committed === true) onScopeCommitted?.();
        if (result?.graph_write === true) onGraphCommitted?.();
        const reply = typeof result?.reply === 'string' ? result.reply : '';
        setStreamState((s) => {
          let next = reply
            ? applyStreamEvent(s, {
                type: 'turn_end',
                reply,
                details: result,
              })
            : s;
          return {
            ...next,
            items: next.items.filter((i) => i.id !== approvalId),
          };
        });
        await refreshApprovals();
        setPendingApprovals((current) => {
          const next = new Set(current);
          next.delete(approvalId);
          return next;
        });
      } catch (error) {
        setPendingApprovals((current) => {
          const next = new Set(current);
          next.delete(approvalId);
          return next;
        });
        throw error;
      }
    },
    [threadId, refreshApprovals, onScopeCommitted, onGraphCommitted],
  );

  const dismiss = useCallback(
    async (approvalId: string, contextJson: Record<string, unknown>) => {
      await resumeApproval({
        thread_id: threadId,
        approval_id: approvalId,
        action: 'dismiss',
        context_json: contextJson,
      });
      setStreamState((s) => ({
        ...s,
        items: s.items.filter((i) => i.id !== approvalId),
      }));
    },
    [threadId],
  );

  const runJobAction = useCallback(
    async (jobId: string, action: JobAction) => {
      setPendingJobActions((current) => new Set(current).add(jobId));
      try {
        const job =
          action === 'run'
            ? await runPendingJob(projectId, threadId, jobId)
            : await controlJobRequest(projectId, threadId, jobId, action);
        if (action === 'delete') {
          setStreamState((state) => ({
            ...state,
            items: state.items.filter((item) => item.id !== jobId),
          }));
        } else {
          setStreamState((state) => applyStreamEvent(state, { type: 'job_update', job }));
        }
      } catch (error) {
        console.error(`Failed to ${action} job ${jobId}:`, error);
      } finally {
        setPendingJobActions((current) => {
          const next = new Set(current);
          next.delete(jobId);
          return next;
        });
      }
    },
    [projectId, threadId],
  );

  const pauseJob = useCallback((jobId: string) => runJobAction(jobId, 'pause'), [runJobAction]);
  const resumeJob = useCallback((jobId: string) => runJobAction(jobId, 'resume'), [runJobAction]);
  const cancelJob = useCallback((jobId: string) => runJobAction(jobId, 'cancel'), [runJobAction]);
  const deleteJob = useCallback((jobId: string) => runJobAction(jobId, 'delete'), [runJobAction]);
  const runJob = useCallback((jobId: string) => runJobAction(jobId, 'run'), [runJobAction]);

  const editPendingJob = useCallback(
    async (jobId: string, requestText: string, editRevision?: number) => {
      setPendingJobActions((current) => new Set(current).add(jobId));
      try {
        const job = await patchPendingJob(projectId, threadId, jobId, {
          request_text: requestText,
          label: requestText.slice(0, 80),
          edit_revision: editRevision,
        });
        setStreamState((state) =>
          applyStreamEvent(state, { type: 'job_update', job: job as Record<string, unknown> }),
        );
      } catch (error) {
        console.error(`Failed to edit pending job ${jobId}:`, error);
      } finally {
        setPendingJobActions((current) => {
          const next = new Set(current);
          next.delete(jobId);
          return next;
        });
      }
    },
    [projectId, threadId],
  );

  const revertUserTurn = useCallback(
    async (turnId: string) => {
      const result = await revertTurn(projectId, threadId, turnId);
      if (result.ok) {
        applyStreamEventToState({
          type: 'turn_reverted',
          turn_id: turnId,
          removed_turn_ids: result.removed_turn_ids || [],
        });
        await refreshApprovals();
        onGraphCommitted?.();
      }
    },
    [projectId, threadId, applyStreamEventToState, refreshApprovals, onGraphCommitted],
  );

  return {
    latestReply,
    latestUserText,
    items,
    turns,
    jobHistory,
    pendingApprovals,
    pendingJobActions,
    projectScope,
    setProjectScope,
    approve,
    dismiss,
    pauseJob,
    resumeJob,
    cancelJob,
    deleteJob,
    runJob,
    editPendingJob,
    refreshApprovals,
    refreshJobHistory,
    revertUserTurn,
    applyStreamEvent: applyStreamEventToState,
    beginTurn,
  };
}
