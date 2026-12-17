// The console's graph view: top nodes first, detail on selection. Read-only
// by design (FR-GRV-04) -- every call is a GET, and a correction is made in
// the source document and arrives at the next sync. The one-hop view is a
// force-settled SVG graph (ForceGraph): no graph library, because the console
// shows one node at a time and a dozen nodes never need an engine.

import { useState } from 'react';

import { ChevronLeft, ChevronRight, GitBranch } from 'lucide-react';

import { api } from '../../api/api';
import type { GraphNodeResponse } from '../../api/types';
import { Badge } from '../../components/ui/Badge';
import { Empty, LoadError, Loading, Page } from '../../components/ui/Page';
import { button, card, sectionTitle } from '../../components/ui/styles';
import { useResource } from '../../lib/useResource';
import { ForceGraph } from './ForceGraph';

/** Top nodes per page; the endpoint caps at 100, the list paginates what it gets. */
const PAGE = 10;

export function GraphView({
  param,
  onNavigate,
}: {
  param: string | null;
  onNavigate: (name: string, param?: string | number | null) => void;
}) {
  const top = useResource(() => api.graphTop(100), [], 30000);
  const [page, setPage] = useState(0);
  const total = top.data?.nodes.length ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE));
  const current = Math.min(page, pages - 1);
  const from = current * PAGE;
  const pageNodes = (top.data?.nodes ?? []).slice(from, from + PAGE);

  return (
    <Page
      title="Graph"
      badge={<Badge tone="purple"><GitBranch className="mr-1 h-3 w-3" />derived</Badge>}
      description="What relates to what, as extracted from the catalogued documents. Read-only: fix a relation in the source document and it arrives at the next sync."
      onRefresh={top.reload}
    >
      {top.error ? <LoadError error={top.error} onRetry={top.reload} /> : null}
      {top.data ? (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <div className={`${card} p-5`}>
            <h2 className={`${sectionTitle} mb-3`}>Top nodes</h2>
            {total ? (
              <>
                <ul className="divide-y divide-slate-800/80">
                  {pageNodes.map((node) => (
                    <li key={node.entry_id}>
                      <button
                        type="button"
                        onClick={() => onNavigate('graph', node.entry_id)}
                        className={`flex w-full items-center justify-between gap-3 py-2.5 text-left text-xs ${
                          param === node.entry_id ? 'text-indigo-300' : 'text-slate-200 hover:text-indigo-300'
                        }`}
                      >
                        <span className="truncate">{titleOf(node.title) || node.entry_id}</span>
                        <Badge tone="cyan" title="relations touching this entry">{node.degree}</Badge>
                      </button>
                    </li>
                  ))}
                </ul>
                <div className="mt-3 flex items-center justify-between">
                  <button
                    type="button"
                    aria-label="Previous page of top nodes"
                    className={button.icon}
                    disabled={current === 0}
                    onClick={() => setPage(current - 1)}
                  >
                    <ChevronLeft className="h-4 w-4" />
                  </button>
                  <span className="text-[11px] text-slate-500">
                    {from + 1}–{Math.min(from + PAGE, total)} of {total}
                  </span>
                  <button
                    type="button"
                    aria-label="Next page of top nodes"
                    className={button.icon}
                    disabled={current === pages - 1}
                    onClick={() => setPage(current + 1)}
                  >
                    <ChevronRight className="h-4 w-4" />
                  </button>
                </div>
              </>
            ) : (
              <p className="py-4 text-center text-xs text-slate-500">
                No relations yet. They are extracted during sync, from sources that configure a vocabulary.
              </p>
            )}
          </div>
          {param ? (
            <NodeDetail entryId={param} onNavigate={onNavigate} />
          ) : (
            <Empty>Select a node to see its record, relations and excerpts.</Empty>
          )}
        </div>
      ) : top.loading ? (
        <Loading />
      ) : null}
    </Page>
  );
}

function titleOf(title: Record<string, string>): string {
  return Object.values(title)[0] ?? '';
}

function NodeDetail({
  entryId,
  onNavigate,
}: {
  entryId: string;
  onNavigate: (name: string, param?: string | number | null) => void;
}) {
  const node = useResource(() => api.graphNode(entryId), [entryId]);
  const relations = useResource(() => api.graphRelations(entryId), [entryId]);

  if (node.error) return <LoadError error={node.error} onRetry={node.reload} />;
  if (!node.data) return <Loading />;
  const data: GraphNodeResponse = node.data;
  const entry = data.entry;
  const summary = entry.summary ? titleOf(entry.summary) : '';
  const url = entry.location?.url;

  return (
    <div className="space-y-6">
      <div className={`${card} p-5`}>
        <h2 className={`${sectionTitle} mb-1 truncate`}>{titleOf(entry.title) || entry.id}</h2>
        <p className="font-mono text-[11px] text-slate-500">{entry.id}</p>
        <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
          <Badge tone="slate">{entry.source_id}</Badge>
          {data.counts ? (
            <>
              <Badge tone="cyan">{data.counts.edges} relations</Badge>
              <Badge tone="cyan">{data.counts.chunks} chunks</Badge>
            </>
          ) : null}
          {url ? (
            <a href={url} target="_blank" rel="noreferrer" className="text-indigo-400 hover:text-indigo-300">
              open the document →
            </a>
          ) : null}
        </div>
        {summary ? <p className="mt-2 text-xs text-slate-400">{summary}</p> : null}
      </div>

      {relations.error ? (
        <LoadError error={relations.error} onRetry={relations.reload} />
      ) : relations.data ? (
        <>
          <div className={`${card} p-5`}>
            <h2 className={`${sectionTitle} mb-3`}>Relations</h2>
            {relations.data.neighbors.length ? (
              <ForceGraph neighbors={relations.data.neighbors} onOpen={(id) => onNavigate('graph', id)} />
            ) : (
              <p className="py-2 text-xs text-slate-500">No relations recorded for this entry.</p>
            )}
          </div>
          {relations.data.chunks.length ? (
            <div className={`${card} p-5`}>
              <h2 className={`${sectionTitle} mb-3`}>Excerpts</h2>
              <ul className="space-y-2">
                {relations.data.chunks.map((chunk) => (
                  <li key={chunk.position} className="rounded-lg bg-slate-950/60 p-3 text-xs text-slate-300">
                    <span className="mr-2 font-mono text-[11px] text-slate-500">#{chunk.position}</span>
                    {chunk.text}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </>
      ) : (
        <Loading />
      )}
    </div>
  );
}
