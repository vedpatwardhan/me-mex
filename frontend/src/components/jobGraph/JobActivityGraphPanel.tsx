import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ReactFlow,
  Background,
  BackgroundVariant,
  Controls,
  useNodesState,
  type Edge,
  type Node,
  MarkerType,
  type ReactFlowInstance,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Maximize2, Minimize2, RotateCcw, X } from 'lucide-react';

import type { DockItem } from '../RecommendationsDock';
import type { JobHistoryRow } from '../../utils/dockStreamReducer';
import { buildJobGraphEdges, buildJobGraphModel } from '../../utils/jobGraphModel';
import {
  computeCompactJobLayout,
  JOB_CARD_WIDTH,
  mergeLayoutWithSavedPositions,
  resolveJobGraphEdgeHandles,
} from '../../utils/jobGraphLayout';
import {
  clearJobGraphPositions,
  loadJobGraphPositions,
  positionsFromNodes,
  saveJobGraphPositions,
} from '../../utils/jobGraphPositions';
import { JobGraphProviders } from './jobGraphContexts';
import { JobDetailPanel } from './JobDetailPanel';
import { JobGraphNodeView, type JobGraphNodeCallbacks } from './JobGraphNode';

const nodeTypes = { jobGraph: JobGraphNodeView };

type Props = {
  threadId: string;
  jobItems: DockItem[];
  jobHistory: JobHistoryRow[];
  pendingJobActions?: Set<string>;
  onPauseJob?: (id: string) => void;
  onResumeJob?: (id: string) => void;
  onCancelJob?: (id: string) => void;
  onDeleteJob?: (id: string) => void;
  onEditPendingJob?: (id: string, requestText: string, editRevision?: number) => void;
  onRevertTurn?: (turnId: string) => void;
  revertTurnPending?: boolean;
};

export const JobActivityGraphPanel: React.FC<Props> = ({
  threadId,
  jobItems,
  jobHistory,
  pendingJobActions = new Set(),
  onPauseJob,
  onResumeJob,
  onCancelJob,
  onDeleteJob,
  onEditPendingJob,
  onRevertTurn,
  revertTurnPending = false,
}) => {
  const [expanded, setExpanded] = useState(false);
  const [hoverId, setHoverId] = useState<string | null>(null);
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [layoutEpoch, setLayoutEpoch] = useState(0);
  const rfRef = useRef<ReactFlowInstance | null>(null);
  const hoverClearTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const setHover = useCallback((id: string | null) => {
    if (hoverClearTimerRef.current) {
      clearTimeout(hoverClearTimerRef.current);
      hoverClearTimerRef.current = null;
    }
    if (id) {
      setHoverId(id);
      return;
    }
    hoverClearTimerRef.current = setTimeout(() => setHoverId(null), 120);
  }, []);

  useEffect(
    () => () => {
      if (hoverClearTimerRef.current) clearTimeout(hoverClearTimerRef.current);
    },
    [],
  );

  const callbacks: JobGraphNodeCallbacks = useMemo(
    () => ({
      pendingJobActions,
      selectedJobId,
      onOpenDetails: (id: string) => setSelectedJobId((cur) => (cur === id ? null : id)),
      onPauseJob,
      onResumeJob,
      onCancelJob,
      onDeleteJob,
      onEditPendingJob,
    }),
    [
      pendingJobActions,
      selectedJobId,
      onPauseJob,
      onResumeJob,
      onCancelJob,
      onDeleteJob,
      onEditPendingJob,
    ],
  );

  const graphNodes = useMemo(
    () => buildJobGraphModel(jobItems, jobHistory),
    [jobItems, jobHistory],
  );

  const selectedNode = useMemo(
    () => graphNodes.find((n) => n.id === selectedJobId) ?? null,
    [graphNodes, selectedJobId],
  );

  const graphEdges = useMemo(() => buildJobGraphEdges(graphNodes), [graphNodes]);

  const autoLayout = useMemo(() => {
    void layoutEpoch;
    return computeCompactJobLayout(graphNodes, graphEdges);
  }, [graphNodes, graphEdges, layoutEpoch]);

  const saved = useMemo(() => loadJobGraphPositions(threadId), [threadId, layoutEpoch]);

  const mergedPositions = useMemo(
    () =>
      mergeLayoutWithSavedPositions(
        autoLayout.positions,
        saved,
        graphNodes.map((n) => n.id),
      ),
    [autoLayout.positions, saved, graphNodes],
  );

  const highlightIds = useMemo(() => {
    if (!hoverId) return null;
    const set = new Set<string>([hoverId]);
    for (const e of graphEdges) {
      if (e.source === hoverId) set.add(e.target);
      if (e.target === hoverId) set.add(e.source);
    }
    return set;
  }, [hoverId, graphEdges]);

  const layoutNodes: Node[] = useMemo(
    () =>
      graphNodes.map((n) => {
        const pos = mergedPositions.find((p) => p.id === n.id) ?? { x: 0, y: 0 };
        return {
          id: n.id,
          type: 'jobGraph',
          position: { x: pos.x, y: pos.y },
          draggable: true,
          data: { ...n },
          style: { width: JOB_CARD_WIDTH },
        };
      }),
    [graphNodes, mergedPositions, layoutEpoch],
  );

  const [rfNodes, setRfNodes, onNodesChange] = useNodesState(layoutNodes);
  const layoutEpochRef = useRef(layoutEpoch);

  useEffect(() => {
    const layoutJustReset = layoutEpochRef.current !== layoutEpoch;
    layoutEpochRef.current = layoutEpoch;
    setRfNodes((prev) => {
      const prevById = new Map(prev.map((node) => [node.id, node]));
      return layoutNodes.map((node) => {
        const existing = prevById.get(node.id);
        if (layoutJustReset || !existing) {
          return node;
        }
        return { ...node, position: existing.position };
      });
    });
  }, [layoutNodes, layoutEpoch, setRfNodes]);

  const flowEdges: Edge[] = useMemo(() => {
    const posById = new Map(rfNodes.map((n) => [n.id, n.position]));
    return graphEdges.map((e) => {
      const lit = !hoverId || e.source === hoverId || e.target === hoverId;
      const srcPos = posById.get(e.source) ?? { x: 0, y: 0 };
      const tgtPos = posById.get(e.target) ?? { x: 0, y: 0 };
      const { sourceHandle, targetHandle } = resolveJobGraphEdgeHandles(srcPos, tgtPos);
      return {
        id: e.id,
        source: e.source,
        target: e.target,
        sourceHandle,
        targetHandle,
        type: 'smoothstep',
        animated: false,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: lit ? '#64748b' : '#334155',
          width: 16,
          height: 16,
        },
        style: {
          stroke: lit ? '#64748b' : '#334155',
          strokeWidth: lit ? 2 : 1,
          opacity: hoverId && !lit ? 0.2 : 0.85,
        },
      };
    });
  }, [graphEdges, hoverId, rfNodes]);

  const onNodeDragStop = useCallback(() => {
    const inst = rfRef.current;
    if (!inst || !threadId) return;
    const all = inst.getNodes();
    saveJobGraphPositions(threadId, positionsFromNodes(all));
  }, [threadId]);

  const resetLayout = useCallback(() => {
    clearJobGraphPositions(threadId);
    setLayoutEpoch((e) => e + 1);
  }, [threadId]);

  useEffect(() => {
    const t = window.setTimeout(() => {
      rfRef.current?.fitView({
        padding: expanded ? 0.22 : 0.4,
        duration: 200,
        maxZoom: expanded ? 1.15 : 0.78,
      });
    }, 50);
    return () => window.clearTimeout(t);
  }, [rfNodes.length, layoutEpoch, expanded]);

  const panelClass = expanded
    ? 'fixed inset-4 z-50 flex flex-col rounded-xl border border-white/15 bg-[#0c1018] shadow-2xl'
    : 'relative flex min-h-[240px] flex-col rounded-xl border border-slate-700/50 bg-slate-950/40';

  if (!graphNodes.length) {
    return (
      <div className="rounded-xl border border-dashed border-slate-700/70 px-3 py-6 text-center text-xs text-slate-500">
        No jobs yet — running, pending, and completed work appears here.
      </div>
    );
  }

  return (
    <>
      {expanded ? (
        <button
          type="button"
          aria-label="Close expanded job graph"
          className="fixed inset-0 z-40 bg-black/85"
          onClick={() => setExpanded(false)}
        />
      ) : null}
      <div className={panelClass}>
        <div className="flex shrink-0 items-center justify-between gap-2 border-b border-white/5 px-2 py-1.5">
          <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
            Job activity ({graphNodes.length})
          </span>
          <div className="flex gap-1">
            <button
              type="button"
              title="Reset layout"
              className="rounded-md border border-slate-600/60 p-1 text-slate-400 hover:text-slate-200"
              onClick={resetLayout}
            >
              <RotateCcw className="h-3.5 w-3.5" />
            </button>
            {expanded ? (
              <button
                type="button"
                title="Close"
                aria-label="Close expanded job graph"
                className="rounded-md border border-slate-600/60 p-1 text-slate-400 hover:text-slate-200"
                onClick={() => setExpanded(false)}
              >
                <X className="h-3.5 w-3.5" />
              </button>
            ) : null}
            <button
              type="button"
              title={expanded ? 'Collapse' : 'Expand'}
              className="rounded-md border border-slate-600/60 p-1 text-slate-400 hover:text-slate-200"
              onClick={() => setExpanded((v) => !v)}
            >
              {expanded ? (
                <Minimize2 className="h-3.5 w-3.5" />
              ) : (
                <Maximize2 className="h-3.5 w-3.5" />
              )}
            </button>
          </div>
        </div>
        <div className={expanded ? 'min-h-0 flex-1' : 'h-[260px]'}>
          <JobGraphProviders
            actions={callbacks}
            hoverId={hoverId}
            highlightIds={highlightIds}
          >
            <ReactFlow
              nodes={rfNodes}
              edges={flowEdges}
              nodeTypes={nodeTypes}
              onInit={(inst) => {
                rfRef.current = inst;
              }}
              onNodesChange={onNodesChange}
              onNodeDragStop={onNodeDragStop}
              nodesDraggable
              panOnDrag
              onNodeMouseEnter={(_, node) => setHover(node.id)}
              onNodeMouseLeave={() => setHover(null)}
              onNodeClick={(_, node) => setSelectedJobId(node.id)}
              minZoom={0.25}
              maxZoom={1.5}
              proOptions={{ hideAttribution: true }}
              nodesConnectable={false}
              elementsSelectable={false}
              panOnScroll
            >
              <Background variant={BackgroundVariant.Lines} gap={20} size={0.5} color="#1e293b" />
              <Controls showInteractive={false} className="!shadow-none" />
            </ReactFlow>
          </JobGraphProviders>
        </div>
        <JobDetailPanel
          node={selectedNode}
          onClose={() => setSelectedJobId(null)}
          onRevertTurn={onRevertTurn}
          revertPending={revertTurnPending}
        />
      </div>
    </>
  );
};
