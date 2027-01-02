import { describe, expect, it } from 'vitest';

import {
  buildJobGraphEdges,
  buildJobGraphModel,
  statusToBand,
} from '../src/utils/jobGraphModel';
import {
  computeCompactJobLayout,
  layoutSatisfiesDepOrder,
  mergeLayoutWithSavedPositions,
  resolveJobGraphEdgeHandles,
} from '../src/utils/jobGraphLayout';

describe('jobGraphModel', () => {
  it('merges history and prefers live job fields', () => {
    const nodes = buildJobGraphModel(
      [
        {
          id: 'j1',
          className: 'job',
          title: 'Live title',
          jobStatus: 'running',
          blockedByJobIds: [],
        },
      ],
      [{ job_id: 'j1', label: 'Hist', status: 'done', blocked_by_job_ids: ['x'] }],
    );
    expect(nodes).toHaveLength(1);
    expect(nodes[0].title).toBe('Live title');
    expect(nodes[0].status).toBe('running');
    expect(nodes[0].source).toBe('live');
  });

  it('builds edges for done-done chains', () => {
    const nodes = buildJobGraphModel(
      [],
      [
        { job_id: 'g', status: 'done', blocked_by_job_ids: [] },
        { job_id: 'l', status: 'done', blocked_by_job_ids: ['g'] },
      ],
    );
    const edges = buildJobGraphEdges(nodes);
    expect(edges).toEqual([{ id: 'g->l', source: 'g', target: 'l' }]);
  });

  it('maps status bands', () => {
    expect(statusToBand('pending')).toBe('pending');
    expect(statusToBand('running')).toBe('active');
    expect(statusToBand('done')).toBe('terminalSuccess');
    expect(statusToBand('resolved')).toBe('terminalSuccess');
    expect(statusToBand('dismissed')).toBe('terminalSuccess');
    expect(statusToBand('cancelled')).toBe('terminalFail');
  });
});

describe('jobGraphLayout', () => {
  it('keeps dependent above blocker', () => {
    const nodes = buildJobGraphModel(
      [],
      [
        { job_id: 'g', status: 'done', blocked_by_job_ids: [] },
        { job_id: 'l', status: 'done', blocked_by_job_ids: ['g'] },
      ],
    );
    const edges = buildJobGraphEdges(nodes);
    const { positions } = computeCompactJobLayout(nodes, edges);
    expect(layoutSatisfiesDepOrder(positions, edges)).toBe(true);
  });

  it('layout stays reasonably compact for six unrelated jobs', () => {
    const nodes = buildJobGraphModel(
      [],
      Array.from({ length: 6 }, (_, i) => ({
        job_id: `j${i}`,
        status: 'done',
        blocked_by_job_ids: [],
      })),
    );
    const { width, height } = computeCompactJobLayout(nodes, []);
    expect(height).toBeLessThan(400);
    expect(width).toBeGreaterThan(0);
  });

  it('resolveJobGraphEdgeHandles uses top/bottom when dependent is above', () => {
    expect(
      resolveJobGraphEdgeHandles({ x: 10, y: 120 }, { x: 10, y: 0 }),
    ).toEqual({ sourceHandle: 'source-top', targetHandle: 'target-bottom' });
  });

  it('resolveJobGraphEdgeHandles uses left/right on same row', () => {
    expect(
      resolveJobGraphEdgeHandles({ x: 0, y: 50 }, { x: 200, y: 52 }),
    ).toEqual({ sourceHandle: 'source-right', targetHandle: 'target-left' });
  });

  it('mergeLayoutWithSavedPositions keeps saved coords', () => {
    const auto = [
      { id: 'a', x: 0, y: 0 },
      { id: 'b', x: 100, y: 0 },
    ];
    const merged = mergeLayoutWithSavedPositions(auto, { a: { x: 50, y: 80 } }, ['a', 'b']);
    expect(merged.find((p) => p.id === 'a')).toEqual({ id: 'a', x: 50, y: 80 });
    expect(merged.find((p) => p.id === 'b')).toEqual({ id: 'b', x: 100, y: 0 });
  });
});
