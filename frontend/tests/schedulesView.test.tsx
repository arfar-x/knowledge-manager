import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ConsoleProvider } from '../src/components/ConsoleContext';
import { SchedulesView } from '../src/features/schedules/SchedulesView';
import { consoleRoutes, mockFetch, runFixture } from './helpers';
import type { ScheduleRow } from '../src/api/types';

afterEach(() => vi.unstubAllGlobals());

const row = (over: Partial<ScheduleRow>): ScheduleRow => ({
  kind: 'incremental',
  source_id: 'wiki',
  enabled: true,
  reason: null,
  cadence: 'every 30 min',
  last_run: null,
  due_at: null,
  running: false,
  last_result: null,
  ...over,
});

const routes = (rows: ScheduleRow[], over: Record<string, { status?: number; body?: unknown }> = {}) =>
  consoleRoutes({ 'GET /api/schedules': { body: { now: '2026-10-14T12:00:00Z', config_error: null, rows } }, ...over });

function view() {
  const onNavigate = vi.fn();
  render(
    <ConsoleProvider>
      <SchedulesView onNavigate={onNavigate} />
    </ConsoleProvider>,
  );
  return { onNavigate };
}

describe('SchedulesView', () => {
  it('groups rows by source and computes when each is due', async () => {
    mockFetch(
      routes([
        row({ due_at: '2026-10-14T12:30:00Z' }),
        row({ kind: 'full_scrape', enabled: false, reason: 'off in config', cadence: 'monthly', due_at: null }),
        row({ kind: 'lazy_refresh', cadence: 'on read', due_at: null }),
        row({ source_id: null, due_at: '2026-10-14T11:00:00Z' }),
        row({ running: true, due_at: '2026-10-14T13:00:00Z' }),
      ]),
    );
    view();
    // Grouped under the source, and the source-less rows under "(all sources)".
    expect(await screen.findByRole('heading', { name: 'wiki' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '(all sources)' })).toBeInTheDocument();
    // Due in half an hour; a running mechanism says so; the disabled one is
    // off; a stale read waits for its entry; a due time in the past waits for
    // the scheduler's next tick.
    expect(screen.getByText('in 30 min')).toBeInTheDocument();
    expect(screen.getByText('running now')).toBeInTheDocument();
    expect(screen.getByText('off in config')).toBeInTheDocument();
    expect(screen.getByText('when a stale entry is read')).toBeInTheDocument();
    expect(screen.getByText('on the next tick')).toBeInTheDocument();
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('links to the source editor and to the last report', async () => {
    mockFetch(routes([row({ due_at: '2026-10-14T12:30:00Z', last_result: runFixture({ id: 5 }) })]));
    const { onNavigate } = view();
    expect(await screen.findByText('Change cadence →')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Change cadence →' }));
    expect(onNavigate).toHaveBeenCalledWith('sources', 'wiki');
    await userEvent.click(screen.getByRole('button', { name: /success/ }));
    expect(onNavigate).toHaveBeenCalledWith('reports', 5);
  });

  it('says no run happened yet, and offers no due time before the first run', async () => {
    mockFetch(routes([row({ due_at: null })]));
    view();
    expect(await screen.findByText('no run yet')).toBeInTheDocument();
    expect(screen.getByText('after its first run')).toBeInTheDocument();
  });

  it('announces when syncing is switched off', async () => {
    mockFetch(
      consoleRoutes({
        'GET /api/schedules': {
          body: { now: '2026-10-14T12:00:00Z', config_error: null, approved: { value: false, from: 'environment' }, rows: [row({})] },
        },
      }),
    );
    view();
    expect(await screen.findByText(/Syncing is switched off/)).toBeInTheDocument();
    expect(screen.getByText(/SOURCES_APPROVED=false/)).toBeInTheDocument();
  });

  it('says so when there is nothing to schedule', async () => {
    mockFetch(routes([]));
    view();
    expect(await screen.findByText(/No sources are configured/)).toBeInTheDocument();
  });
});
