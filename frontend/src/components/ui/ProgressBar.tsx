/** A run's progress as a bar (FR-ADM-23, FR-ADM-26). Drawn only when a total
 * is known -- `total: null` has nothing honest to draw, and the callers say
 * so in words instead. */

/** The percentage a bar draws, so the text beside it never disagrees. */
export function percent(done: number, total: number): number {
  return Math.min(100, Math.round((done / total) * 100));
}

export function ProgressBar({ done, total, className = '' }: { done: number; total: number; className?: string }) {
  const pct = percent(done, total);
  return (
    <div
      className={`h-1.5 overflow-hidden rounded-full bg-slate-800 ${className}`}
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={pct}
    >
      <div className="h-full rounded-full bg-indigo-500" style={{ width: `${pct}%` }} />
    </div>
  );
}
