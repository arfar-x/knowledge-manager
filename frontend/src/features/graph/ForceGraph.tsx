// The one-hop view as a real graph: a centre node, its neighbours around it,
// edges carrying direction, and positions from a small deterministic force
// settle. No graph library: the console draws one node's neighbourhood at a
// time -- a dozen nodes at most -- where a simulation engine would be a
// dependency for a circle. The settle is bounded and repeatable, so the
// picture is the same on every render and every test.
//
// Readability rules this view lives by: every drawn node is clickable (hit
// area larger than the circle, pointer cursor, hover and focus feedback), the
// full title of a neighbour lives in its tooltip because the label under the
// circle truncates, edge labels carry a dark halo so they stay legible where
// they cross a line or a node, and arrowheads say which way the claim runs.

import { useId, useMemo } from 'react';

import type { GraphNeighbor } from '../../api/types';

const W = 480;
const H = 340;
/** The console draws at most this many neighbours; the rest are counted. */
const SHOWN = 12;
const OUT = '#22d3ee'; // cyan: this entry points at the neighbour
const IN = '#e879f9'; // fuchsia: the neighbour points here
const CENTRE = '#818cf8';
/** The card behind the graph, for the edge labels' halo. */
const HALO = '#0f172a';

interface Placed {
  neighbor: GraphNeighbor;
  x: number;
  y: number;
  color: string;
}

/** Circle start, then repulsion + spring + gravity until it stops moving. */
function settle(neighbors: GraphNeighbor[]): Placed[] {
  const cx = W / 2;
  const cy = H / 2;
  const pos = neighbors.map((_, i) => {
    const angle = (2 * Math.PI * i) / neighbors.length - Math.PI / 2;
    return { x: cx + 110 * Math.cos(angle), y: cy + 92 * Math.sin(angle) };
  });
  for (let round = 0; round < 200; round++) {
    for (let i = 0; i < pos.length; i++) {
      const a = pos[i]!;
      for (let j = i + 1; j < pos.length; j++) {
        const b = pos[j]!;
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        const d = Math.max(Math.hypot(dx, dy), 1);
        const push = 20000 / (d * d);
        dx = (dx / d) * push;
        dy = (dy / d) * push;
        a.x -= dx;
        a.y -= dy;
        b.x += dx;
        b.y += dy;
      }
    }
    for (const p of pos) {
      const dx = cx - p.x;
      const dy = cy - p.y;
      const d = Math.max(Math.hypot(dx, dy), 1);
      const pull = (d - 118) * 0.03;
      p.x += (dx / d) * pull;
      p.y += (dy / d) * pull;
      p.x = Math.min(W - 52, Math.max(52, p.x));
      p.y = Math.min(H - 30, Math.max(24, p.y));
    }
  }
  return neighbors.map((neighbor, i) => {
    const p = pos[i]!;
    return { neighbor, x: p.x, y: p.y, color: neighbor.direction === 'out' ? OUT : IN };
  });
}

function short(label: string, max = 22): string {
  return label.length > max ? `${label.slice(0, max - 1)}…` : label;
}

export function ForceGraph({
  neighbors,
  centerTitle,
  onOpen,
}: {
  neighbors: GraphNeighbor[];
  /** The entry the centre circle stands for; named under it. */
  centerTitle: string;
  onOpen: (entryId: string) => void;
}) {
  const glow = useId();
  const { placed, hidden } = useMemo(() => {
    const shown = neighbors.slice(0, SHOWN);
    return { placed: settle(shown), hidden: neighbors.length - shown.length };
  }, [neighbors]);
  const cx = W / 2;
  const cy = H / 2;

  return (
    <div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="mx-auto block w-full"
        role="img"
        aria-label="one-hop relation graph"
      >
        <defs>
          <filter id={glow} x="-60%" y="-60%" width="220%" height="220%">
            <feGaussianBlur stdDeviation="4.5" result="blur" />
            <feMerge>
              <feMergeNode in="blur" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
          {/* auto-start-reverse: the same glyph points along the line at its
              end, and back down it at its start -- so an incoming claim gets
              its arrowhead at the centre, an outgoing one at the neighbour. */}
          <marker
            id={`${glow}out`}
            viewBox="0 0 8 8"
            refX="7"
            refY="4"
            markerWidth="6.5"
            markerHeight="6.5"
            orient="auto-start-reverse"
          >
            <path d="M0,0 L8,4 L0,8 z" fill={OUT} />
          </marker>
          <marker
            id={`${glow}in`}
            viewBox="0 0 8 8"
            refX="7"
            refY="4"
            markerWidth="6.5"
            markerHeight="6.5"
            orient="auto-start-reverse"
          >
            <path d="M0,0 L8,4 L0,8 z" fill={IN} />
          </marker>
        </defs>

        {placed.map(({ neighbor, x, y, color }) => {
          const title = Object.values(neighbor.other.title)[0] ?? neighbor.other.id;
          const out = neighbor.direction === 'out';
          const dx = x - cx;
          const dy = y - cy;
          const d = Math.max(Math.hypot(dx, dy), 1);
          const ux = dx / d;
          const uy = dy / d;
          // Stop the line at the circles' rims, not their centres: the
          // arrowhead then sits in open space instead of under the paint.
          const x1 = cx + ux * 29;
          const y1 = cy + uy * 29;
          const x2 = x - ux * 17;
          const y2 = y - uy * 17;
          const mx = (x1 + x2) / 2;
          const my = (y1 + y2) / 2 - 5;
          return (
            <g key={`${neighbor.other.id}:${neighbor.kind}`}>
              <line
                x1={x1}
                y1={y1}
                x2={x2}
                y2={y2}
                stroke={color}
                strokeWidth="1.4"
                strokeOpacity="0.55"
                filter={`url(#${glow})`}
                markerEnd={out ? `url(#${glow}out)` : undefined}
                markerStart={out ? undefined : `url(#${glow}in)`}
              />
              <text
                x={mx}
                y={my}
                textAnchor="middle"
                className="text-[8px]"
                fill={color}
                opacity="0.9"
                stroke={HALO}
                strokeWidth={3}
                paintOrder="stroke"
                strokeLinejoin="round"
              >
                {out ? '→ ' : '← '}
                {neighbor.kind}
              </text>
              <g
                role="button"
                tabIndex={0}
                aria-label={`Open ${title}, ${out ? 'outgoing' : 'incoming'} ${neighbor.kind}`}
                onClick={() => onOpen(neighbor.other.id)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') onOpen(neighbor.other.id);
                }}
                className="group cursor-pointer outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-400"
              >
                {/* The label under a circle truncates; the tooltip carries the
                    whole title, so near-twin pages stay tellable apart. */}
                <title>
                  {`${title} — ${out ? '→' : '←'} ${neighbor.kind}${
                    neighbor.prov_excerpt ? ` — “${neighbor.prov_excerpt}”` : ''
                  }`}
                </title>
                <circle cx={x} cy={y} r="20" fill="transparent" />
                <circle
                  cx={x}
                  cy={y}
                  r="13"
                  fill="#020617"
                  stroke={color}
                  strokeWidth="2.5"
                  filter={`url(#${glow})`}
                  className="transition-[stroke-width] duration-150 motion-reduce:transition-none group-hover:[stroke-width:3.5]"
                />
                <text
                  x={x}
                  y={y + 26}
                  textAnchor="middle"
                  className="fill-slate-400 text-[9px] transition-colors duration-150 motion-reduce:transition-none group-hover:fill-slate-100"
                >
                  {short(title)}
                </text>
              </g>
            </g>
          );
        })}

        <circle cx={cx} cy={cy} r="26" fill="#312e81" stroke={CENTRE} strokeWidth="2" filter={`url(#${glow})`}>
          <title>{centerTitle}</title>
        </circle>
        <text x={cx} y={cy + 40} textAnchor="middle" className="fill-slate-300 text-[9px] font-medium">
          {short(centerTitle, 26)}
        </text>
      </svg>
      {hidden > 0 ? (
        <p className="mt-1 text-center text-[11px] text-slate-500">
          +{hidden} more relation{hidden === 1 ? '' : 's'} not drawn.
        </p>
      ) : null}
    </div>
  );
}
