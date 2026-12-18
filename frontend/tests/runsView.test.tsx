import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ConsoleProvider } from '../src/components/ConsoleContext';
import { RunsView, type RunStatusFilter } from '../src/features/runs/RunsView';
import { consoleRoutes, mockFetch, runFixture, sourceFixture } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const detail = { ...runFixture({ id: 7, status: 'error', dry_run: true, rejected_count: 2, error: 'token expired' }), rejected: ['page with no title', 'page 404'], checkpoint: '42' };

const routes = (over: Record<string, { status?: number; body?: unknown }> = {}) =>
  consoleRoutes({
    'GET /api/runs': { body: { runs: [runFixture({ id: 7 }), runFixture({ id: 6, source_id: 'jira', status: 'running', mechanism: 'full_scrape' })], next_before: null } },
    'GET /api/sources': { body: { config_error: null, editable: true, orphans: [], sources: [sourceFixture({ id: 'wiki' }), sourceFixture({ id: 'jira', kind: 'jira' })] } },
    'GET /api/runs/7': { body: detail },
    ...over,
  });

function view(props: { openRunId?: number | null; initialStatus?: RunStatusFilter } = {}) {
  const onOpenRun = vi.fn();
  const onCloseRun = vi.fn();
  render(
    <ConsoleProvider>
      <RunsView
        openRunId={props.openRunId ?? null}
        initialStatus={props.initialStatus}
        onOpenRun={onOpenRun}
        onCloseRun={onCloseRun}
      />
    </ConsoleProvider>,
  );
  return { onOpenRun, onCloseRun };
}

describe('RunsView', () => {
  it('lists runs with their badges and counts', async () => {
    mockFetch(routes());
    view();
    await screen.findByText('#7');
    const rowOf = (id: string) => screen.getByText(id).closest('tr')!;
    const row7 = rowOf('#7');
    const row6 = rowOf('#6');
    expect(screen.getByText('full scrape')).toBeInTheDocument();
    // The running run keeps its status badge; the filter button of the same
    // name lives outside the row.
    expect(within(row6).getByText('running')).toBeInTheDocument();
    // Each row shows what the run did to the catalog.
    expect(within(row7).getByText('+1')).toBeInTheDocument();
    expect(within(row7).getByText('−0')).toBeInTheDocument();
    expect(within(row7).getByText('5.0 s')).toBeInTheDocument();
  });

  it('opens a run when its row is clicked', async () => {
    mockFetch(routes());
    const { onOpenRun } = view();
    await screen.findByText('#7');
    await userEvent.click(screen.getByRole('button', { name: /wiki/ }));
    expect(onOpenRun).toHaveBeenCalledWith(7);
  });

  it('asks the server for the chosen page size', async () => {
    const { calls } = mockFetch(routes());
    view();
    await screen.findByText('#7');
    expect(calls.some((c) => c.path.includes('limit=50'))).toBe(true);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Rows per page' }), '10');
    await waitFor(() => expect(calls.some((c) => c.path.includes('limit=10'))).toBe(true));
  });

  it('filters by status and asks the server with the filter', async () => {
    const { calls } = mockFetch(routes({ 'GET /api/runs': { body: { runs: [runFixture({ id: 7, status: 'error' })], next_before: null } } }));
    view();
    await screen.findByText('#7');
    await userEvent.click(screen.getByRole('button', { name: 'error' }));
    await waitFor(() => expect(calls.some((c) => c.path.includes('status=error'))).toBe(true));
  });

  it('opens with the status filter a deep link asks for', async () => {
    const { calls } = mockFetch(routes({ 'GET /api/runs': { body: { runs: [runFixture({ id: 7, status: 'error' })], next_before: null } } }));
    view({ initialStatus: 'error' });
    await screen.findByText('#7');
    // The first fetch already carries the filter -- no click needed.
    expect(calls.some((c) => c.path.includes('status=error'))).toBe(true);
    expect(screen.getByRole('button', { name: 'error' })).toHaveClass('bg-indigo-600');
  });

  it('filters by source and by mechanism', async () => {
    const { calls } = mockFetch(routes());
    view();
    await screen.findByText('#7');
    await userEvent.selectOptions(screen.getByLabelText('Source'), 'jira');
    await waitFor(() => expect(calls.some((c) => c.path.includes('source=jira'))).toBe(true));
    await userEvent.selectOptions(screen.getByLabelText('Kind of run'), 'full_scrape');
    await waitFor(() => expect(calls.some((c) => c.path.includes('mode=full_scrape'))).toBe(true));
  });

  it('says so when no run matches', async () => {
    mockFetch(routes({ 'GET /api/runs': { body: { runs: [], next_before: null } } }));
    view();
    expect(await screen.findByText('No run matches.')).toBeInTheDocument();
  });

  it('draws a progress bar for a running run with a known total, and none without', async () => {
    // Covers: FR-ADM-26
    mockFetch(
      routes({
        'GET /api/runs': {
          body: {
            runs: [
              runFixture({ id: 8, status: 'running', progress: { done: 30, total: 60 } }),
              runFixture({ id: 9, status: 'running' }),
            ],
            next_before: null,
          },
        },
      }),
    );
    view();
    await screen.findByText('#8');
    const bars = screen.getAllByRole('progressbar');
    expect(bars).toHaveLength(1);
    expect(bars[0]).toHaveAttribute('aria-valuenow', '50');
    expect(screen.getByText('50% · 30/60')).toBeInTheDocument();
  });

  it('shows the open run in a detail modal, with its rejected pages', async () => {
    mockFetch(routes());
    const { onCloseRun } = view({ openRunId: 7 });
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Run #7')).toBeInTheDocument();
    expect(await within(dialog).findByText('token expired')).toBeInTheDocument();
    expect(within(dialog).getByText('page with no title')).toBeInTheDocument();
    expect(within(dialog).getByText(/Ended at checkpoint/)).toBeInTheDocument();
    // Closing asks the parent, which drops the id from the route. Escape works too.
    await userEvent.keyboard('{Escape}');
    expect(onCloseRun).toHaveBeenCalled();
  });
});
