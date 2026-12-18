// The console's review queue: doubtful inferred facts waiting for a human
// decision. The console never writes generated data -- Accept, Reject and
// Correct each queue one sync request, and the scheduler is the only process
// that carries the decision out (FR-COR-02). Pending rows come first; a row
// with an applied decision shows what was decided and when.

import { Check, X } from 'lucide-react';
import { useState } from 'react';

import { api } from '../../api/api';
import type { ReviewAction, ReviewRow } from '../../api/types';
import { Badge } from '../../components/ui/Badge';
import { Empty, LoadError, Loading, Page } from '../../components/ui/Page';
import { Pagination } from '../../components/ui/Pagination';
import { useToast } from '../../components/ui/Toast';
import { button, card, input } from '../../components/ui/styles';
import { formatDateTime } from '../../lib/format';
import { useResource } from '../../lib/useResource';

export function ReviewView() {
  const [pageSize, setPageSize] = useState(20);
  const first = useResource(() => api.review(null, pageSize), [pageSize], 30000);
  const [more, setMore] = useState<ReviewRow[]>([]);
  const [extraCursor, setExtraCursor] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);

  const rows = [...(first.data?.rows ?? []), ...more];

  const loadMore = async () => {
    if (!cursor) return;
    setLoadingMore(true);
    try {
      const page = await api.review(cursor, pageSize);
      setMore((current) => {
        const seen = new Set(current.map((r) => r.fact_key));
        return [...current, ...page.rows.filter((r) => !seen.has(r.fact_key))];
      });
      setExtraCursor(page.next_cursor);
    } finally {
      setLoadingMore(false);
    }
  };

  // A decision changes what the queue shows, so the accumulated pages go and
  // the head is fetched again -- the scheduler may already have moved a row.
  const onDecided = () => {
    setMore([]);
    setExtraCursor(null);
    first.reload();
  };

  // The head page carries its own cursor; only a load-more replaces it.
  const cursor = extraCursor ?? first.data?.next_cursor ?? null;

  if (first.error) return <LoadError error={first.error} onRetry={first.reload} />;
  if (!first.data) return first.loading ? <Loading /> : null;

  return (
    <Page
      title="Review"
      description="Doubtful facts extracted from code, waiting for a decision. Accept, reject or correct; the scheduler applies the decision on the next sync -- this console never writes generated data."
      onRefresh={first.reload}
    >
      {rows.length === 0 ? (
        <Empty>
          Nothing is waiting for review. Inferred facts appear here when the extraction is doubtful
          about them; explicit facts are live without review.
        </Empty>
      ) : (
        <div className="space-y-3">
          {rows.map((row) => (
            <FactRow key={row.fact_key} row={row} onDecided={onDecided} />
          ))}
          <div className={`${card} p-3`}>
            <Pagination
              from={1}
              to={rows.length}
              total={null}
              pageSize={pageSize}
              onPageSize={(size) => {
                setPageSize(size);
                setMore([]);
                setExtraCursor(null);
              }}
              page={null}
              pages={null}
              onNext={loadMore}
              nextDisabled={!cursor || loadingMore}
            />
          </div>
        </div>
      )}
    </Page>
  );
}

function FactRow({ row, onDecided }: { row: ReviewRow; onDecided: () => void }) {
  const toast = useToast();
  const [correcting, setCorrecting] = useState(false);
  const [instructions, setInstructions] = useState('');
  const [busy, setBusy] = useState(false);

  const decide = async (action: ReviewAction, text?: string) => {
    setBusy(true);
    try {
      await api.reviewDecision(row.fact_key, {
        action,
        ...(action === 'correct' ? { instructions: text } : {}),
      });
      toast('Decision queued -- the scheduler carries it out on the next sync.');
      setCorrecting(false);
      setInstructions('');
      onDecided();
    } catch (err) {
      toast(err instanceof Error ? err.message : 'The decision could not be queued.', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`${card} p-4`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-xs text-slate-100">
          {row.subject} <span className="text-slate-500">→</span> {row.object}
        </span>
        <Badge tone="cyan">{row.kind}</Badge>
        <Badge tone={row.confidence < 0.6 ? 'amber' : 'slate'} title="the pipeline's own doubt tag">
          {Math.round(row.confidence * 100)}% confident
        </Badge>
        {row.decision ? (
          <Badge tone={row.decision.action === 'reject' ? 'rose' : 'emerald'}>
            {row.decision.action} · {formatDateTime(row.decision.decided_at)}
          </Badge>
        ) : null}
      </div>
      <p className="mt-1.5 font-mono text-[11px] text-slate-500">
        {row.evidence.file}
        {row.evidence.line ? `:${row.evidence.line}` : ''} · blob {row.evidence.blob.slice(0, 8)}
        {row.repos.length ? ` · ${row.repos.join(', ')}` : ''}
      </p>
      {row.conditions.length ? (
        <ul className="mt-1.5 space-y-0.5">
          {row.conditions.map((condition) => (
            <li key={condition} className="text-xs text-slate-400">
              {condition}
            </li>
          ))}
        </ul>
      ) : null}

      {correcting ? (
        <div className="mt-3">
          <label className="mb-1 block text-xs font-medium text-slate-300" htmlFor={`instructions-${row.fact_key}`}>
            What should the fact say? The instructions ride one re-extraction round, then are discarded.
          </label>
          <textarea
            id={`instructions-${row.fact_key}`}
            value={instructions}
            onChange={(event) => setInstructions(event.target.value)}
            rows={3}
            className={input}
            placeholder="e.g. it redirects, not relays"
          />
          <div className="mt-2 flex gap-2">
            <button
              type="button"
              className={button.primary}
              disabled={busy || !instructions.trim()}
              onClick={() => void decide('correct', instructions)}
            >
              Queue the correction
            </button>
            <button type="button" className={button.ghost} disabled={busy} onClick={() => setCorrecting(false)}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <div className="mt-3 flex gap-2">
          <button
            type="button"
            className={button.primary}
            disabled={busy}
            onClick={() => void decide('accept')}
            title="Store the decision: the fact goes live."
          >
            <Check className="h-3.5 w-3.5" /> Accept
          </button>
          <button
            type="button"
            className={button.danger}
            disabled={busy}
            onClick={() => void decide('reject')}
            title="Store the decision: the fact stays on disk, excluded from answers."
          >
            <X className="h-3.5 w-3.5" /> Reject
          </button>
          <button type="button" className={button.secondary} disabled={busy} onClick={() => setCorrecting(true)}>
            Correct…
          </button>
        </div>
      )}
    </div>
  );
}
