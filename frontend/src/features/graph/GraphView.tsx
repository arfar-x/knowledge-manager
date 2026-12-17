// The console's graph view: top nodes first, detail on selection. Read-only
// by design (FR-GRV-04) -- every call is a GET, and a correction is made in
// the source document and arrives at the next sync. The mini-graph is plain
// SVG: one centre node, its bounded neighbours around it, no graph library
// (D-9's shortcut: 10^3-10^4 nodes never need canvas here, the console shows
// one node at a time).

import { GitBranch } from 'lucide-react';

import { api } from '../../api/api';
import type { GraphNeighbor, GraphNodeResponse } from '../../api/types';
import { Badge } from '../../components/ui/Badge';
import { Empty, LoadError, Loading, Page } from '../../components/ui/Page';
import { card, sectionTitle } from '../../components/ui/styles';
import { useResource } from '../../lib/useResource';

export function GraphView({
  param,
  onNavigate,
}: {
  param: string | null;
  onNavigate: (name: string, param?: string | number | null) => void;
}) {
  const top = useResource(api.graphTop, [], 30000);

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
            {top.data.nodes.length ? (
              <ul className="divide-y divide-slate-800/80">
                {top.data.nodes.map((node) => (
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
              <NeighborGraph neighbors={relations.data.neighbors} onNavigate={onNavigate} />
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

/**
 * The bounded one-hop view: the entry at the centre, its neighbours around
 * it. Positions are plain trigonometry -- a library would be a dependency
 * for a circle. Clicking a neighbour opens it.
 */
function NeighborGraph({
  neighbors,
  onNavigate,
}: {
  neighbors: GraphNeighbor[];
  onNavigate: (name: string, param?: string | number | null) => void;
}) {
  const size = 320;
  const radius = 118;
  const centre = size / 2;
  const shown = neighbors.slice(0, 8);
  return (
    <div>
      <svg viewBox={`0 0 ${size} ${size}`} className="mx-auto block w-full max-w-sm" role="img" aria-label="one-hop relation graph">
        {shown.map((neighbor, index) => {
          const angle = (2 * Math.PI * index) / shown.length - Math.PI / 2;
          const x = centre + radius * Math.cos(angle);
          const y = centre + radius * Math.sin(angle);
          return (
            <g key={`${neighbor.other.id}:${index}`}>
              <line x1={centre} y1={centre} x2={x} y2={y} stroke={neighbor.direction === 'out' ? '#22d3ee' : '#818cf8'} strokeWidth="1.5" strokeOpacity="0.6" />
              <circle
                cx={x}
                cy={y}
                r="26"
                className="cursor-pointer fill-slate-800 stroke-slate-600 hover:stroke-indigo-400"
                onClick={() => onNavigate('graph', neighbor.other.id)}
              >
                <title>{`${neighbor.direction === 'out' ? '→' : '←'} ${neighbor.kind}: ${titleOf(neighbor.other.title) || neighbor.other.id}`}</title>
              </circle>
              <text x={x} y={y + 40} textAnchor="middle" className="fill-slate-500 text-[9px]">
                {neighbor.kind}
              </text>
            </g>
          );
        })}
        <circle cx={centre} cy={centre} r="30" className="fill-indigo-600/30 stroke-indigo-400" />
        <text x={centre} y={centre + 4} textAnchor="middle" className="fill-slate-200 text-[10px] font-semibold">
          this
        </text>
      </svg>
      <ul className="mt-3 divide-y divide-slate-800/80">
        {shown.map((neighbor, index) => (
          <li key={`row:${neighbor.other.id}:${index}`} className="py-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={neighbor.direction === 'out' ? 'cyan' : 'purple'}>
                {neighbor.direction === 'out' ? '→' : '←'} {neighbor.kind}
              </Badge>
              <button
                type="button"
                className="font-medium text-slate-200 hover:text-indigo-300"
                onClick={() => onNavigate('graph', neighbor.other.id)}
              >
                {titleOf(neighbor.other.title) || neighbor.other.id}
              </button>
            </div>
            {neighbor.prov_excerpt ? (
              <p className="mt-1 border-l-2 border-slate-700 pl-2 text-[11px] italic text-slate-500">
                “{neighbor.prov_excerpt}” <span className="not-italic">— from {neighbor.prov_entry_id}</span>
              </p>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}
