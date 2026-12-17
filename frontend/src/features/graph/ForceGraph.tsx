// The one-hop view as a real graph: a centre node, its neighbours around it,
// edges carrying direction, and positions from a small deterministic force
// settle. No graph library: the console draws one node's neighbourhood at a
// time -- a dozen nodes at most -- where a simulation engine would be a
// dependency for a circle. The settle is bounded and repeatable, so the
// picture is the same on every render and every test.

import { useId, useMemo } from 'react';

import type { GraphNeighbor } from '../../api/types';

const W = 480;
const H = 340;
/** The console draws at most this many neighbours; the rest are counted. */
const SHOWN = 12;
const OUT = '#22d3ee'; // cyan: this entry points at the neighbour
const IN = '#e879f9'; // fuchsia: the neighbour points here
const CENTRE = '#818cf8';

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

function short(label: string): string {
  return label.length > 22 ? `${label.slice(0, 21)}…` : label;
}

export function ForceGraph({
  neighbors,
  onOpen,
}: {
  neighbors: GraphNeighbor[];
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
        </defs>

        {placed.map(({ neighbor, x, y, color }) => {
          const title = Object.values(neighbor.other.title)[0] ?? neighbor.other.id;
          const mx = (cx + x) / 2;
          const my = (cy + y) / 2;
          return (
            <g key={`${neighbor.other.id}:${neighbor.kind}`}>
              <line
                x1={cx}
                y1={cy}
                x2={x}
                y2={y}
                stroke={color}
                strokeWidth="1.4"
                strokeOpacity="0.55"
                filter={`url(#${glow})`}
              />
              <text x={mx} y={my - 4} textAnchor="middle" className="text-[8px]" fill={color} opacity="0.85">
                {neighbor.direction === 'out' ? '→ ' : '← '}
                {neighbor.kind}
              </text>
              <g
                role="button"
                tabIndex={0}
                aria-label={`Open ${title}, ${neighbor.direction === 'out' ? 'outgoing' : 'incoming'} ${neighbor.kind}`}
                onClick={() => onOpen(neighbor.other.id)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') onOpen(neighbor.other.id);
                }}
              >
                <title>
                  {`${neighbor.direction === 'out' ? '→' : '←'} ${neighbor.kind}`}
                  {neighbor.prov_excerpt ? ` — “${neighbor.prov_excerpt}”` : ''}
                </title>
                <circle cx={x} cy={y} r="13" fill="#020617" stroke={color} strokeWidth="2.5" filter={`url(#${glow})`} />
                <text x={x} y={y + 26} textAnchor="middle" className="fill-slate-400 text-[9px]">
                  {short(title)}
                </text>
              </g>
            </g>
          );
        })}

        <circle cx={cx} cy={cy} r="26" fill="#312e81" stroke={CENTRE} strokeWidth="2" filter={`url(#${glow})`} />
        <text x={cx} y={cy + 4} textAnchor="middle" className="fill-slate-100 text-[10px] font-semibold">
          this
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