const STORAGE_PREFIX = 'memex-job-graph-pos:';

export type SavedJobPositions = Record<string, { x: number; y: number }>;

export function loadJobGraphPositions(threadId: string): SavedJobPositions {
  if (typeof sessionStorage === 'undefined' || !threadId) return {};
  try {
    const raw = sessionStorage.getItem(`${STORAGE_PREFIX}${threadId}`);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as SavedJobPositions;
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

export function saveJobGraphPositions(threadId: string, positions: SavedJobPositions): void {
  if (typeof sessionStorage === 'undefined' || !threadId) return;
  try {
    sessionStorage.setItem(`${STORAGE_PREFIX}${threadId}`, JSON.stringify(positions));
  } catch {
    /* quota / private mode */
  }
}

export function clearJobGraphPositions(threadId: string): void {
  if (typeof sessionStorage === 'undefined' || !threadId) return;
  try {
    sessionStorage.removeItem(`${STORAGE_PREFIX}${threadId}`);
  } catch {
    /* ignore */
  }
}

export function positionsFromNodes(
  nodes: { id: string; position: { x: number; y: number } }[],
): SavedJobPositions {
  const out: SavedJobPositions = {};
  for (const n of nodes) {
    out[n.id] = { x: n.position.x, y: n.position.y };
  }
  return out;
}
