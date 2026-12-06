import type { JobGraphEdge, JobGraphNode, JobStatusBand } from './jobGraphModel';

export const JOB_CARD_WIDTH = 174;
export const JOB_CARD_HEIGHT = 104;
const GAP_X = 22;
const GAP_Y = 18;
const BAND_HEIGHT = 116;

const BAND_ORDER: Record<JobStatusBand, number> = {
  pending: 0,
  active: 1,
  terminalSuccess: 2,
  terminalFail: 2,
};

export type JobLayoutPosition = { id: string; x: number; y: number };

export type JobLayoutResult = {
  positions: JobLayoutPosition[];
  width: number;
  height: number;
};

function bandBaseY(band: JobStatusBand): number {
  return BAND_ORDER[band] * BAND_HEIGHT;
}

/** Edge source=blocker → target=dependent; larger rank = lower on canvas (blocker below dependent). */
function computeDepRanks(nodeIds: string[], edges: JobGraphEdge[]): Map<string, number> {
  const idSet = new Set(nodeIds);
  const rank = new Map<string, number>();
  for (const id of nodeIds) rank.set(id, 0);

  let changed = true;
  let guard = 0;
  while (changed && guard < nodeIds.length + 2) {
    changed = false;
    guard += 1;
    for (const e of edges) {
      if (!idSet.has(e.source) || !idSet.has(e.target)) continue;
      const need = (rank.get(e.target) ?? 0) + 1;
      const cur = rank.get(e.source) ?? 0;
      if (need > cur) {
        rank.set(e.source, need);
        changed = true;
      }
    }
  }
  return rank;
}

function connectedComponents(
  nodes: JobGraphNode[],
  edges: JobGraphEdge[],
): JobGraphNode[][] {
  const idToNode = new Map(nodes.map((n) => [n.id, n]));
  const adj = new Map<string, Set<string>>();
  for (const n of nodes) adj.set(n.id, new Set());
  for (const e of edges) {
    adj.get(e.source)?.add(e.target);
    adj.get(e.target)?.add(e.source);
  }
  const seen = new Set<string>();
  const comps: JobGraphNode[][] = [];
  for (const n of nodes) {
    if (seen.has(n.id)) continue;
    const stack = [n.id];
    const comp: JobGraphNode[] = [];
    seen.add(n.id);
    while (stack.length) {
      const cur = stack.pop()!;
      const node = idToNode.get(cur);
      if (node) comp.push(node);
      for (const nb of adj.get(cur) || []) {
        if (!seen.has(nb)) {
          seen.add(nb);
          stack.push(nb);
        }
      }
    }
    comps.push(comp);
  }
  return comps;
}

export function computeCompactJobLayout(
  nodes: JobGraphNode[],
  edges: JobGraphEdge[],
): JobLayoutResult {
  if (!nodes.length) {
    return { positions: [], width: 0, height: 0 };
  }

  const comps = connectedComponents(nodes, edges);
  const positions: JobLayoutPosition[] = [];
  let cursorX = 0;
  let maxH = 0;

  for (const comp of comps) {
    const ids = comp.map((n) => n.id);
    const compEdges = edges.filter(
      (e) => ids.includes(e.source) && ids.includes(e.target),
    );
    const depRank = computeDepRanks(ids, compEdges);

    type RowKey = string;
    const rows = new Map<RowKey, JobGraphNode[]>();
    for (const node of comp) {
      const band = node.band;
      const dr = depRank.get(node.id) ?? 0;
      const key = `${band}:${dr}`;
      if (!rows.has(key)) rows.set(key, []);
      rows.get(key)!.push(node);
    }

    const sortedKeys = Array.from(rows.keys()).sort((a, b) => {
      const [ba, ra] = a.split(':');
      const [bb, rb] = b.split(':');
      const bo = BAND_ORDER[ba as JobStatusBand] - BAND_ORDER[bb as JobStatusBand];
      if (bo !== 0) return bo;
      return Number(ra) - Number(rb);
    });

    let compMaxY = 0;
    for (const key of sortedKeys) {
      const rowNodes = rows.get(key)!;
      rowNodes.sort((a, b) => a.id.localeCompare(b.id));
      const [bandStr, rankStr] = key.split(':');
      const band = bandStr as JobStatusBand;
      const dr = Number(rankStr);
      const y = bandBaseY(band) + (dr as number) * (JOB_CARD_HEIGHT + GAP_Y);
      let x = cursorX;
      for (const node of rowNodes) {
        positions.push({ id: node.id, x, y });
        x += JOB_CARD_WIDTH + GAP_X;
      }
      compMaxY = Math.max(compMaxY, y + JOB_CARD_HEIGHT);
    }

    const compWidth =
      Math.max(
        ...Array.from(rows.values()).map(
          (row) => row.length * (JOB_CARD_WIDTH + GAP_X) - GAP_X,
        ),
        JOB_CARD_WIDTH,
      ) + GAP_X;
    cursorX += compWidth;
    maxH = Math.max(maxH, compMaxY);
  }

  return {
    positions,
    width: Math.max(cursorX - GAP_X, JOB_CARD_WIDTH),
    height: Math.max(maxH, BAND_HEIGHT * 3),
  };
}

export function mergeLayoutWithSavedPositions(
  auto: JobLayoutPosition[],
  saved: Record<string, { x: number; y: number }>,
  allIds: string[],
): JobLayoutPosition[] {
  const autoById = new Map(auto.map((p) => [p.id, p]));
  return allIds.map((id) => {
    if (saved[id]) return { id, x: saved[id].x, y: saved[id].y };
    const fallback = autoById.get(id);
    return fallback ?? { id, x: 0, y: 0 };
  });
}

const HANDLE_AXIS_EPS = 10;

/** Pick handles for blocker → dependent given node positions (dependent is usually above). */
export function resolveJobGraphEdgeHandles(
  source: { x: number; y: number },
  target: { x: number; y: number },
): { sourceHandle: string; targetHandle: string } {
  const dy = target.y - source.y;
  const dx = target.x - source.x;
  if (dy < -HANDLE_AXIS_EPS) {
    return { sourceHandle: 'source-top', targetHandle: 'target-bottom' };
  }
  if (dy > HANDLE_AXIS_EPS) {
    return { sourceHandle: 'source-bottom', targetHandle: 'target-top' };
  }
  if (dx >= 0) {
    return { sourceHandle: 'source-right', targetHandle: 'target-left' };
  }
  return { sourceHandle: 'source-left', targetHandle: 'target-right' };
}

/** For tests: dependent must be above blocker (smaller y). */
export function layoutSatisfiesDepOrder(
  positions: JobLayoutPosition[],
  edges: JobGraphEdge[],
): boolean {
  const byId = new Map(positions.map((p) => [p.id, p]));
  for (const e of edges) {
    const a = byId.get(e.source);
    const b = byId.get(e.target);
    if (!a || !b) continue;
    if (b.y >= a.y) return false;
  }
  return true;
}
