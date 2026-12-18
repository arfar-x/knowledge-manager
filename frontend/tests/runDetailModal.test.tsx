// The run detail's Logs section: the run's own lines, and how far it has got
// (FR-ADM-23).

import { render, screen } from '@testing-library/react';

import { RunDetailModal } from '../src/features/runs/RunDetailModal';
import { mockFetch } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const RUN = {
  id: 7,
  source_id: 'confluence-lifeweb',
  mechanism: 'full_scrape',
  mode: 'full',
  status: 'running',
  triggered_by: 'cli',
  dry_run: false,
  forced: false,
  started_at: '2026-12-17T09:54:04Z',
  finished_at: null,
  duration_ms: null,
  seen: 0,
  created: 0,
  updated: 0,
  unchanged: 0,
  revived: 0,
  missing: 0,
  summarized: 0,
  content_stored: 0,
  content_purged: 0,
  rejected_count: 0,
  error: null,
  rejected: [],
  checkpoint: null,
};

function routes(lines: string[], done: number, total: number | null) {
  return {
    'GET /api/runs/7': { body: RUN },
    'GET /api/runs/7/lines': { body: { lines, progress: { done, total } } },
  };
}

describe('RunDetailModal logs', () => {
  it('shows the recorded lines and the progress against the last total', async () => {
    mockFetch(
      routes(
        ['start: full_scrape of confluence-lifeweb', '#1 -- a page', '#2 -- another page'],
        2,
        5,
      ),
    );
    render(<RunDetailModal runId={7} onClose={() => {}} />);

    expect(await screen.findByText('start: full_scrape of confluence-lifeweb')).toBeInTheDocument();
    expect(screen.getByText('#2 -- another page')).toBeInTheDocument();
    expect(screen.getByText(/progress: 2 of ~5 · ~3 left/)).toBeInTheDocument();
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '40');
  });

  it('says so when a run recorded no lines', async () => {
    mockFetch(routes([], 0, null));
    render(<RunDetailModal runId={7} onClose={() => {}} />);

    expect(await screen.findByText(/recorded no lines/)).toBeInTheDocument();
    expect(screen.queryByRole('progressbar')).toBeNull();
  });
});
