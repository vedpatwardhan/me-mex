import React, { createContext, useContext } from 'react';

import type { JobGraphNodeCallbacks } from './JobGraphNode';

export const JobGraphActionsContext = createContext<JobGraphNodeCallbacks>({
  pendingJobActions: new Set(),
});

export const JobGraphHoverContext = createContext<{
  hoverId: string | null;
  highlightIds: Set<string> | null;
}>({ hoverId: null, highlightIds: null });

export function useJobGraphActions() {
  return useContext(JobGraphActionsContext);
}

export function useJobGraphHover() {
  return useContext(JobGraphHoverContext);
}

export function JobGraphProviders({
  actions,
  hoverId,
  highlightIds,
  children,
}: {
  actions: JobGraphNodeCallbacks;
  hoverId: string | null;
  highlightIds: Set<string> | null;
  children: React.ReactNode;
}) {
  const hoverValue = React.useMemo(
    () => ({ hoverId, highlightIds }),
    [hoverId, highlightIds],
  );
  return (
    <JobGraphActionsContext.Provider value={actions}>
      <JobGraphHoverContext.Provider value={hoverValue}>{children}</JobGraphHoverContext.Provider>
    </JobGraphActionsContext.Provider>
  );
}
