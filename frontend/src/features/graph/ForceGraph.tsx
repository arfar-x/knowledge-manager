// The one-hop view as a real graph: a centre node, its neighbours around it,
// edges carrying direction, and positions from a small deterministic force
// settle. No graph library: the console draws one node's neighbourhood at a
// time -- a dozen nodes at most -- where a simulation engine would be a
// dependency for a circle. The settle is bounded and repeatable, so the
// picture is the same on every render and every test.
//
// Readability rules this view lives by: node labels sit radially outside the
// ring -- never between a node and the centre, so no edge line crosses one --
// and are nudged apart when two land on top of each other; edge labels sit
// beside their own line at the far three-quarters, pushed away from the
// middle of the drawing; the centre label sits below the circle, haloed so
// the one line behind it stays legible; the viewBox fits the drawn content,
// so the card carries no dead
// half. Every drawn node is clickable (hit area larger than the circle,
// pointer cursor, hover and focus feedback), tooltips carry the full title,
// and arrowheads say which way the claim runs.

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
const CX = W / 2;
const CY = H / 2;

interface Placed {
  neighbor: GraphNeighbor;
  x: number;
  y: number;
  color: string;
}

/** A drawn string: where its box sits, so overlaps can be detected. */
interface Label {
  text: string;
  x: number;
  y: number;
  anchor: 'start' | 'middle' | 'end';
  half: number;
}

/** Even angles on an ellipse: the ring the view wants at any neighbour count.
 *  A force settle was here before; it equalised at a dozen neighbours but
 *  left six or eight on an uneven, clamped polygon, and a simulation buys
 *  nothing a clock does not: the order is the API's, the angles are even. */
function settle(neighbors: GraphNeighbor[]): Placed[] {
  const rx = 150;
  const ry = 112;
  return neighbors.map((neighbor, i) => {
    const angle = (2 * Math.PI * i) / neighbors.length - Math.PI / 2;
    return {
      neighbor,
      x: CX + rx * Math.cos(angle),
      y: CY + ry * Math.sin(angle),
      color: neighbor.direction === 'out' ? OUT : IN,
    };
  });
}

/** One entry per document. The API returns one neighbour per claim, and a
 *  pair of documents can carry several claims between them; drawing those as
 *  separate circles put the same document on the ring twice, under one React
 *  key. The kinds join into a single label; the first claim's direction draws
 *  the line (a same-pair in/out split this fine is not worth a second line). */
function mergedNeighbors(neighbors: GraphNeighbor[]): GraphNeighbor[] {
  const merged: GraphNeighbor[] = [];
  const at = new Map<string, number>();
  for (const neighbor of neighbors) {
    const seen = at.get(neighbor.other.id);
    if (seen === undefined) {
      at.set(neighbor.other.id, merged.length);
      merged.push({ ...neighbor });
    } else {
      const prev = merged[seen]!;
      if (!prev.kind.split(', ').includes(neighbor.kind)) prev.kind += `, ${neighbor.kind}`;
    }
  }
  return merged;
}

/** Rough text width: CJK glyphs run about twice as wide as latin ones. */
function textWidth(text: string): number {
  let w = 0;
  for (const ch of text) w += ch.charCodeAt(0) > 0x2e7f ? 9 : 4.8;
  return w;
}

function short(label: string, max = 26): string {
  return label.length > max ? `${label.slice(0, max - 1)}…` : label;
}

export interface GraphLayout {
  placed: Placed[];
  hidden: number;
  nodeLabels: Label[];
  edgeLabels: Label[];
  centreLabel: Label;
  viewBox: string;
}

/**
 * Everything the drawing needs, computed once: node positions, label boxes
 * (nudged apart where they would touch), the fitted viewBox. Exported so a
 * test can hold the layout to its no-overlap promise without a browser.
 */
export function layoutGraph(neighbors: GraphNeighbor[], centerTitle: string): GraphLayout {
  const merged = mergedNeighbors(neighbors);
  const shown = merged.slice(0, SHOWN);
  const placed = settle(shown);
  const hidden = merged.length - shown.length;

  // Node labels: radially outside the circle, anchored by which side they sit
  // on, so the edge line from the centre never runs through the text.
  const nodeLabels: Label[] = placed.map(({ neighbor, x, y }) => {
    const title = short(Object.values(neighbor.other.title)[0] ?? neighbor.other.id);
    const dx = x - CX;
    const dy = y - CY;
    const d = Math.max(Math.hypot(dx, dy), 1);
    const ux = dx / d;
    const uy = dy / d;
    const half = textWidth(title) / 2;
    if (Math.abs(ux) < 0.35) {
      return { text: title, x, y: y + (uy > 0 ? 27 : -19), anchor: 'middle' as const, half };
    }
    return {
      text: title,
      x: x + ux * 21,
      y: y + 3,
      anchor: ux > 0 ? ('start' as const) : ('end' as const),
      half,
    };
  });

  // Centre label: below the centre circle, haloed like the edge labels.
  // At a dozen neighbours every angular gap is narrow, and a label reaching
  // sideways from the circle runs into the edge-label ring -- the end-to-end
  // run caught exactly that. Below the circle it clears every spoke's edge
  // label at any neighbour count, and the halo keeps the one line behind it
  // legible.
  const centreText = short(centerTitle, 30);
  const centreLabel: Label = {
    text: centreText,
    x: CX,
    y: CY + 42,
    anchor: 'middle',
    half: textWidth(centreText) / 2,
  };

  // Nudge node labels (and the centre label) apart where their boxes touch.
  // The box depends on the anchor: a start-anchored label begins at x and
  // a end-anchored one ends at it, so measuring both as centred would leave
  // the side labels' true overlap invisible.
  const span = (l: Label): [number, number] =>
    l.anchor === 'start' ? [l.x, l.x + l.half * 2]
    : l.anchor === 'end' ? [l.x - l.half * 2, l.x]
    : [l.x - l.half, l.x + l.half];
  const boxes = [...nodeLabels, centreLabel].sort((a, b) => a.y - b.y);
  for (let i = 1; i < boxes.length; i++) {
    for (let j = 0; j < i; j++) {
      const a = boxes[j]!;
      const b = boxes[i]!;
      const [alo, ahi] = span(a);
      const [blo, bhi] = span(b);
      if (alo < bhi && blo < ahi && Math.abs(a.y - b.y) < 10) b.y = a.y + 10;
    }
  }

  // Edge labels: at the far three-quarters of the line, beside it, pushed
  // away from the middle of the drawing so they never stack on each other.
  const edgeLabels = placed.map(({ neighbor, x, y }) => {
    const out = neighbor.direction === 'out';
    const dx = x - CX;
    const dy = y - CY;
    const d = Math.max(Math.hypot(dx, dy), 1);
    const ux = dx / d;
    const uy = dy / d;
    const x1 = CX + ux * 29;
    const y1 = CY + uy * 29;
    const x2 = x - ux * 17;
    const y2 = y - uy * 17;
    const mx = x1 + (x2 - x1) * 0.75;
    const my = y1 + (y2 - y1) * 0.75;
    const side = -uy * (mx - CX) + ux * (my - CY) >= 0 ? 1 : -1;
    const text = `${out ? '→' : '←'} ${neighbor.kind}`;
    return {
      text,
      x: mx - uy * side * 9,
      y: my + ux * side * 9 + 3,
      anchor: 'middle' as const,
      half: textWidth(text) / 2,
    };
  });

  // The centre label hangs below the circle, into the band the lower
  // spokes' edge labels ride through at some neighbour counts. Push it
  // below whichever it touches, in y order so one pass is enough: the edge
  // labels belong to their lines and do not move, and node labels sit far
  // enough out on the ellipse that the push cannot reach them.
  const edgeOrdered = [...edgeLabels].sort((a, b) => a.y - b.y);
  for (const l of edgeOrdered) {
    const touching =
      l.x - l.half < centreLabel.x + centreLabel.half &&
      centreLabel.x - centreLabel.half < l.x + l.half;
    if (touching && Math.abs(l.y - centreLabel.y) < 10) centreLabel.y = l.y + 10;
  }

  // Fit the viewBox to what is drawn, hit circles included.
  const xs: number[] = [CX - 30, CX + 30];
  const ys: number[] = [CY - 30, CY + 30];
  for (const p of placed) xs.push(p.x - 20, p.x + 20), ys.push(p.y - 20, p.y + 20);
  for (const l of [...nodeLabels, centreLabel]) {
    const lo = l.anchor === 'start' ? l.x : l.anchor === 'end' ? l.x - l.half * 2 : l.x - l.half;
    xs.push(lo - 4, lo + l.half * 2 + 4);
    ys.push(l.y - 8, l.y + 4);
  }
  for (const l of edgeLabels) xs.push(l.x - l.half - 4, l.x + l.half + 4), ys.push(l.y - 8, l.y + 4);
  const minX = Math.min(...xs) - 8;
  const minY = Math.min(...ys) - 8;
  const maxX = Math.max(...xs) + 8;
  const maxY = Math.max(...ys) + 8;

  return {
    placed,
    hidden,
    nodeLabels,
    edgeLabels,
    centreLabel,
    viewBox: `${minX.toFixed(1)} ${minY.toFixed(1)} ${(maxX - minX).toFixed(1)} ${(maxY - minY).toFixed(1)}`,
  };
}

export function ForceGraph({
  neighbors,
  centerTitle,
  onOpen,
}: {
  neighbors: GraphNeighbor[];
  /** The entry the centre circle stands for; named beside it. */
  centerTitle: string;
  onOpen: (entryId: string) => void;
}) {
  const glow = useId();
  const layout = useMemo(() => layoutGraph(neighbors, centerTitle), [neighbors, centerTitle]);

  return (
    <div>
      <svg viewBox={layout.viewBox} className="mx-auto block w-full" role="img" aria-label="one-hop relation graph">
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

        {layout.placed.map(({ neighbor, x, y, color }) => {
          const out = neighbor.direction === 'out';
          const dx = x - CX;
          const dy = y - CY;
          const d = Math.max(Math.hypot(dx, dy), 1);
          const ux = dx / d;
          const uy = dy / d;
          // Stop the line at the circles' rims, not their centres: the
          // arrowhead then sits in open space instead of under the paint.
          return (
            <g key={`${neighbor.other.id}:${neighbor.kind}`}>
              <line
                x1={CX + ux * 29}
                y1={CY + uy * 29}
                x2={x - ux * 17}
                y2={y - uy * 17}
                stroke={color}
                strokeWidth="1.4"
                strokeOpacity="0.55"
                filter={`url(#${glow})`}
                markerEnd={out ? `url(#${glow}out)` : undefined}
                markerStart={out ? undefined : `url(#${glow}in)`}
              />
            </g>
          );
        })}

        {layout.edgeLabels.map((l, i) => (
          <text
            key={i}
            x={l.x}
            y={l.y}
            textAnchor="middle"
            className="text-[8px]"
            fill={layout.placed[i]!.color}
            opacity="0.9"
            stroke={HALO}
            strokeWidth={3}
            paintOrder="stroke"
            strokeLinejoin="round"
          >
            {l.text}
          </text>
        ))}

        {layout.placed.map(({ neighbor, x, y, color }, i) => {
          const title = Object.values(neighbor.other.title)[0] ?? neighbor.other.id;
          const out = neighbor.direction === 'out';
          const label = layout.nodeLabels[i]!;
          return (
            <g
              key={neighbor.other.id}
              role="button"
              tabIndex={0}
              aria-label={`Open ${title}, ${out ? 'outgoing' : 'incoming'} ${neighbor.kind}`}
              onClick={() => onOpen(neighbor.other.id)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' || event.key === ' ') onOpen(neighbor.other.id);
              }}
              className="group cursor-pointer outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-400"
            >
              {/* The label truncates; the tooltip carries the whole title, so
                  near-twin pages stay tellable apart. */}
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
              {label ? (
                <text
                  x={label.x}
                  y={label.y}
                  textAnchor={label.anchor}
                  className="fill-slate-400 text-[9px] transition-colors duration-150 motion-reduce:transition-none group-hover:fill-slate-100"
                >
                  {label.text}
                </text>
              ) : null}
            </g>
          );
        })}

        <circle
          cx={CX}
          cy={CY}
          r="26"
          fill="#312e81"
          stroke={CENTRE}
          strokeWidth="2"
          filter={`url(#${glow})`}
        >
          <title>{centerTitle}</title>
        </circle>
        <text
          x={layout.centreLabel.x}
          y={layout.centreLabel.y}
          textAnchor={layout.centreLabel.anchor}
          className="fill-slate-300 text-[9px] font-medium"
          stroke={HALO}
          strokeWidth={3}
          paintOrder="stroke"
          strokeLinejoin="round"
        >
          {layout.centreLabel.text}
        </text>
      </svg>
      {layout.hidden > 0 ? (
        <p className="mt-1 text-center text-[11px] text-slate-500">
          +{layout.hidden} more document{layout.hidden === 1 ? '' : 's'} not drawn.
        </p>
      ) : null}
    </div>
  );
}
