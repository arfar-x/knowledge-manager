import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ConsoleProvider } from '../src/components/ConsoleContext';
import { ToastProvider } from '../src/components/ui/Toast';
import { OverviewView } from '../src/features/overview/OverviewView';
import { consoleRoutes, mockFetch, overviewFixture, runFixture, sourceFixture } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const routes = (over: Record<string, { status?: number; body?: unknown }> = {}) =>
  consoleRoutes({
    'GET /api/overview': {
      body: overviewFixture({
        health: 'degraded',
        problems: ['Scheduler has not reported for 10 min'],
        scheduler: { alive: false, beat_at: '2026-10-14T11:50:00Z', working_on: null, summarizer: 'failing', summarizer_error: null },
        approved: { value: false, from: 'environment' },
        entries: { live: 40, soft_deleted: 2, searchable: 38 },
        overrides: 5,
        gaps: 3,
        raw_content: { documents: 7, truncated: 1, text_bytes: 2048, disk_bytes: 4096 },
        runs_24h: { runs: 10, succeeded: 8, warned: 1, failed: 1, running: 0, success_rate: 0.8 },
        sources: { configured: 2, enabled: 1 },
        last_run: runFixture(),
      }),
    },
    'GET /api/sources': {
      body: {
        config_error: null,
        editable: true,
        orphans: [],
        sources: [
          sourceFixture({
            entries: 30,
            store_raw_content: true,
            content: { documents: 5, text_bytes: 1024 },
            last_run: runFixture(),
          }),
        ],
      },
    },
    'GET /api/runs': { body: { runs: [runFixture({ id: 9, source_id: 'jira', status: 'error', dry_run: true })], next_before: null } },
    ...over,
  });

function view() {
  const onNavigate = vi.fn();
  render(
    <ConsoleProvider>
      <ToastProvider>
        <OverviewView onNavigate={onNavigate} />
      </ToastProvider>
    </ConsoleProvider>,
  );
  return { onNavigate };
}

describe('OverviewView', () => {
  it('reports health, the scheduler, and why syncs are off', async () => {
    mockFetch(routes());
    view();
    expect(await screen.findByText('Degraded')).toBeInTheDocument();
    expect(screen.getByText(/Scheduler silent since/)).toBeInTheDocument();
    expect(screen.getByText('Scheduler has not reported for 10 min')).toBeInTheDocument();
    expect(screen.getByText(/Syncing is switched off/)).toBeInTheDocument();
    expect(screen.getByText(/SOURCES_APPROVED=false/)).toBeInTheDocument();
    // The failing summarizer is named in the health panel.
    expect(screen.getByText('failing')).toBeInTheDocument();
  });

  it('counts the catalog in its KPI cards', async () => {
    mockFetch(routes());
    view();
    expect(await screen.findByText('Catalog entries')).toBeInTheDocument();
    expect(screen.getByText('40')).toBeInTheDocument();
    expect(screen.getByText('2 removed at the source · 5 overrides')).toBeInTheDocument();
    expect(screen.getByText('2 KB')).toBeInTheDocument();
    expect(screen.getByText('80%')).toBeInTheDocument();
    expect(screen.getByText('7 documents · 1 truncated')).toBeInTheDocument();
  });

  it('links the failed-run count to the reports, filtered to errors', async () => {
    mockFetch(routes());
    const { onNavigate } = view();
    const link = await screen.findByRole('button', { name: /1 failed/ });
    await userEvent.click(link);
    expect(onNavigate).toHaveBeenCalledWith('reports', 'error');
  });

  it('offers no failed-run link when nothing failed', async () => {
    mockFetch(
      routes({
        'GET /api/overview': {
          body: overviewFixture({ runs_24h: { runs: 3, succeeded: 3, warned: 0, failed: 0, running: 0, success_rate: 1 } }),
        },
      }),
    );
    view();
    await screen.findByText('Last 24 hours');
    expect(screen.getByText(/0 failed/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /0 failed/ })).not.toBeInTheDocument();
  });

  it('lists each source with its last run, and opens the run on click', async () => {
    mockFetch(routes());
    const { onNavigate } = view();
    expect(await screen.findByText('wiki')).toBeInTheDocument();
    expect(screen.getByText('stores text')).toBeInTheDocument();
    // The last-run button on the source line.
    const lastRun = await screen.findByRole('button', { name: /success/ });
    await userEvent.click(lastRun);
    expect(onNavigate).toHaveBeenCalledWith('reports', 1);
    // "View all" and "All reports" lead to their pages.
    await userEvent.click(screen.getByRole('button', { name: /View all/ }));
    expect(onNavigate).toHaveBeenCalledWith('sources');
    await userEvent.click(screen.getByRole('button', { name: /All reports/ }));
    expect(onNavigate).toHaveBeenCalledWith('reports');
  });

  it('shows the recent runs, dry runs marked', async () => {
    mockFetch(routes());
    view();
    expect(await screen.findByText('#9')).toBeInTheDocument();
    expect(screen.getByText('incremental · dry run')).toBeInTheDocument();
    expect(screen.getByText('error')).toBeInTheDocument();
  });

  it('says so when nothing has run yet', async () => {
    mockFetch(routes({ 'GET /api/runs': { body: { runs: [], next_before: null } } }));
    view();
    expect(await screen.findByText('Nothing has run yet.')).toBeInTheDocument();
  });

  it('explains recent failures behind a healthy verdict, and shows the summarizer error', async () => {
    mockFetch(
      routes({
        'GET /api/overview': {
          body: overviewFixture({
            health: 'healthy',
            problems: [],
            scheduler: {
              alive: true, beat_at: '2026-10-14T11:59:00Z', working_on: null,
              summarizer: 'failing', summarizer_error: 'Read timed out. (read timeout=60.0)',
            },
            runs_24h: { runs: 5, succeeded: 3, warned: 0, failed: 2, running: 0, success_rate: 0.6 },
          }),
        },
      }),
    );
    view();
    // Covers: FR-ADM-29
    expect(await screen.findByText(/Nothing is open/)).toBeInTheDocument();
    expect(screen.getByText(/2 runs failed in the last 24 hours/)).toBeInTheDocument();
    expect(screen.getByText(/superseded by a later run or aged out/)).toBeInTheDocument();
    expect(screen.getByText(/Read timed out/)).toBeInTheDocument();
  });

  it('Run check asks the server and shows the report', async () => {
    const { calls } = mockFetch(
      routes({
        'POST /api/check': {
          body: { ready: false, checks: { database: { ok: true }, model_endpoint: { ok: false, error: 'no endpoint reachable' } } },
        },
      }),
    );
    view();
    await screen.findByText('Degraded');
    await userEvent.click(screen.getByRole('button', { name: /Run check/ }));
    expect(await screen.findByText('Dependency check')).toBeInTheDocument();
    expect(screen.getByText('Database')).toBeInTheDocument();
    expect(screen.getByText('Model endpoint')).toBeInTheDocument();
    expect(screen.getByText('no endpoint reachable')).toBeInTheDocument();
    expect(calls.some((c) => c.method === 'POST' && c.path === '/api/check')).toBe(true);
  });
});
