// The graph layout's promise: labels never sit on top of each other and the
// viewBox always carries everything drawn, for any neighbourhood shape.

import { describe, expect, it } from 'vitest';

import type { GraphNeighbor } from '../src/api/types';
import { layoutGraph } from '../src/features/graph/ForceGraph';

const neighbour = (i: number, title: string, direction: 'in' | 'out' = 'out'): GraphNeighbor => ({
  kind: i % 2 ? 'related_to' : 'depends_on',
  direction,
  other: { id: `src:${i}`, title: { en: title }, fetch: null },
  prov_entry_id: 'src:0',
  prov_position: null,
  prov_excerpt: null,
});

// Near-twin titles: the truncation that made them indistinguishable in the
// console is exactly the case that makes label boxes collide.
const twins = (n: number) =>
  Array.from({ length: n }, (_, i) =>
    neighbour(i, `Feature Specification: page ${i + 1} of the identity work`, i % 2 ? 'in' : 'out'),
  );

const CENTRE = { x: 240, y: 170 };

function labelBox(l: { text: string; x: number; y: number; anchor: string; half: number }) {
  const lo = l.anchor === 'start' ? l.x : l.anchor === 'end' ? l.x - l.half * 2 : l.x - l.half;
  return { text: l.text, lo, hi: lo + l.half * 2, y: l.y, yTop: l.y - 8, yBottom: l.y + 4 };
}

function viewBoxOf(v: string) {
  const [x, y, w, h] = v.split(' ').map(Number) as [number, number, number, number];
  return { x, y, right: x + w, bottom: y + h };
}

describe('graph layout', () => {
  for (const [name, neighbors] of [
    ['one neighbour', [neighbour(0, 'Refund ledger')]],
    ['three neighbours', twins(3)],
    ['a full dozen', twins(12)],
  ] as [string, GraphNeighbor[]][]) {
    it(`keeps every label clear of the others: ${name}`, () => {
      const layout = layoutGraph(neighbors, 'Cognitive Project - Backend change');
      const boxes = [...layout.nodeLabels, layout.centreLabel].map(labelBox);
      for (let i = 0; i < boxes.length; i++) {
        for (let j = i + 1; j < boxes.length; j++) {
          const a = boxes[i]!;
          const b = boxes[j]!;
          const touching = a.lo < b.hi && b.lo < a.hi;
          // Boxes may share a column only when they are a line apart.
          if (touching) expect(Math.abs(a.y - b.y)).toBeGreaterThanOrEqual(10);
        }
      }
      // And the centre label stays outside the centre circle's reach.
      const c = layout.centreLabel;
      expect(Math.hypot(c.x - CENTRE.x, c.y - CENTRE.y)).toBeGreaterThanOrEqual(40);
    });

    it(`fits the drawing in its viewBox: ${name}`, () => {
      const layout = layoutGraph(neighbors, 'Cognitive Project - Backend change');
      const box = viewBoxOf(layout.viewBox);
      for (const l of [...layout.nodeLabels, layout.centreLabel, ...layout.edgeLabels].map(labelBox)) {
        expect(l.lo).toBeGreaterThanOrEqual(box.x);
        expect(l.hi).toBeLessThanOrEqual(box.right);
        expect(l.y - 8).toBeGreaterThanOrEqual(box.y);
        expect(l.y + 4).toBeLessThanOrEqual(box.bottom);
      }
      for (const p of layout.placed) {
        expect(p.x - 20).toBeGreaterThanOrEqual(box.x);
        expect(p.x + 20).toBeLessThanOrEqual(box.right);
        expect(p.y - 20).toBeGreaterThanOrEqual(box.y);
        expect(p.y + 20).toBeLessThanOrEqual(box.bottom);
      }
    });
  }

  // The end-to-end overlap check's promise at the layout level, for every
  // neighbour count the console can draw: no two labels' boxes overlap by
  // more than a few pixels on both axes -- the browser check's own
  // tolerance, since glyph boxes touch by design where lines are nudged
  // apart. Edge labels ride the spokes, so they join the sweep too.
  it('draws every label clear of the others at every count', () => {
    for (let n = 1; n <= 12; n++) {
      const layout = layoutGraph(twins(n), 'Cognitive Project - Backend change');
      const boxes = [...layout.nodeLabels, layout.centreLabel, ...layout.edgeLabels].map(labelBox);
      for (let i = 0; i < boxes.length; i++) {
        for (let j = i + 1; j < boxes.length; j++) {
          const a = boxes[i]!;
          const b = boxes[j]!;
          const ox = Math.min(a.hi, b.hi) - Math.max(a.lo, b.lo);
          const oy = Math.min(a.yBottom, b.yBottom) - Math.max(a.yTop, b.yTop);
          expect(
            !(ox > 4 && oy > 4),
            `n=${n}: "${a.text}" overlaps "${b.text}" by ${ox.toFixed(1)}x${oy.toFixed(1)}px`,
          ).toBe(true);
        }
      }
    }
  });
});
