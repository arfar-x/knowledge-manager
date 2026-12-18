import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ToastProvider } from '../src/components/ui/Toast';
import { QueuePanel, describeRequest } from '../src/features/sync/QueuePanel';
import { consoleRoutes, mockFetch } from './helpers';
import type { SyncRequestView } from '../src/api/types';

afterEach(() => vi.unstubAllGlobals());

const request = (over: Partial<SyncRequestView> = {}): SyncRequestView => ({
  id: 5,
  kind: 'sync',
  source_id: 'wiki',
  mode: 'incremental',
  dry_run: false,
  forced: false,
  status: 'queued',
  requested_at: '2026-10-14T11:58:00Z',
  started_at: null,
  finished_at: null,
  run_ids: [],
  error: null,
  position: 1,
  ...over,
});

describe('describeRequest', () => {
  it('names what was asked, with its flags', () => {
    expect(describeRequest(request())).toBe('Sync wiki (incremental)');
    expect(describeRequest(request({ source_id: '*', mode: 'full', dry_run: true }))).toBe('Sync all enabled sources (full, dry run)');
    expect(describeRequest(request({ forced: true }))).toBe('Sync wiki (incremental, forced)');
    expect(describeRequest(request({ kind: 'purge_content', mode: null }))).toBe('Purge stored text · wiki');
  });
});

describe('QueuePanel', () => {
  it('says so when nothing is waiting', async () => {
    mockFetch(consoleRoutes());
    render(<ToastProvider><QueuePanel /></ToastProvider>);
    expect(await screen.findByText('Waiting for the scheduler')).toBeInTheDocument();
    expect(screen.getByText('Nothing is waiting.')).toBeInTheDocument();
  });

  it('lists queued requests with their place, and cancels one', async () => {
    const { calls } = mockFetch(
      consoleRoutes({
        'GET /api/sync/requests': { body: { requests: [request(), request({ id: 6, kind: 'purge_content', mode: null, status: 'running', position: null })] } },
        'DELETE /api/sync/requests/5': { body: { cancelled: 5 } },
        'DELETE /api/sync/requests/6': { body: { cancelled: 6 } },
      }),
    );
    render(<ToastProvider><QueuePanel /></ToastProvider>);
    expect(await screen.findByText('Sync wiki (incremental)')).toBeInTheDocument();
    expect(screen.getByText('#1 in line')).toBeInTheDocument();
    // A running request can be cancelled too: the scheduler stops its run.
    expect(screen.getByText('Purge stored text · wiki')).toBeInTheDocument();
    expect(screen.getByText('running')).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText('Cancel request 5'));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.path === '/api/sync/requests/5')).toBe(true));
    expect(await screen.findByRole('status')).toHaveTextContent('Request cancelled.');
    await userEvent.click(screen.getByLabelText('Cancel request 6'));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.path === '/api/sync/requests/6')).toBe(true));
  });

  it('draws a progress bar for the run a request carries', async () => {
    // Covers: FR-ADM-26
    mockFetch(
      consoleRoutes({
        'GET /api/sync/requests': {
          body: {
            requests: [
              request({ status: 'running', position: null, progress: { done: 2, total: 8 } }),
              request({ id: 6, source_id: 'jira', status: 'queued' }),
            ],
          },
        },
      }),
    );
    render(<ToastProvider><QueuePanel /></ToastProvider>);
    expect(await screen.findByText('Sync wiki (incremental)')).toBeInTheDocument();
    const bars = screen.getAllByRole('progressbar');
    expect(bars).toHaveLength(1);
    expect(bars[0]).toHaveAttribute('aria-valuenow', '25');
  });
});
