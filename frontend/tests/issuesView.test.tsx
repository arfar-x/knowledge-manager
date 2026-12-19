import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ConsoleProvider } from '../src/components/ConsoleContext';
import { IssuesView } from '../src/features/issues/IssuesView';
import type { Overview } from '../src/api/types';
import { consoleRoutes, mockFetch, overviewFixture, runFixture } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const issuesFixture = (over: Record<string, unknown> = {}) => ({
  config_error: null,
  summarizer: null,
  runs: [],
  missing_credentials: [],
  refresh_queue: { pending: 0, gave_up: 0, failures: [] },
  gaps: [],
  ...over,
});

function view(
  issues: Record<string, unknown>,
  props: { onWriteRecord?: (query: string) => void } = {},
  overviewOver: Partial<Overview> = {},
) {
  const onOpenRun = vi.fn();
  mockFetch(
    consoleRoutes({
      'GET /api/issues': { body: issuesFixture(issues) },
      'GET /api/overview': { body: overviewFixture(overviewOver) },
    }),
  );
  render(
    <ConsoleProvider>
      <IssuesView onOpenRun={onOpenRun} onWriteRecord={props.onWriteRecord} />
    </ConsoleProvider>,
  );
  return { onOpenRun };
}

describe('IssuesView', () => {
  it('says all is quiet when nothing needs attention', async () => {
    view({});
    expect(await screen.findByText(/No failed runs, rejected documents or missing credentials/)).toBeInTheDocument();
    expect(screen.getByText('Every search so far found something.')).toBeInTheDocument();
  });

  it('names the variables a source is missing', async () => {
    view({ missing_credentials: [{ source_id: 'jira', kind: 'jira', variables: { JIRA_BASE_URL: true, JIRA_PAT: false } }] });
    expect(await screen.findByText('Enabled sources the scheduler cannot authenticate')).toBeInTheDocument();
    expect(screen.getByText('✓ JIRA_BASE_URL')).toBeInTheDocument();
    expect(screen.getByText('✗ JIRA_PAT')).toBeInTheDocument();
    expect(screen.getByText(/restart/)).toBeInTheDocument();
  });

  it('lists failed runs, with their error and rejected pages, and opens them', async () => {
    const { onOpenRun } = view({
      runs: [{ ...runFixture({ id: 3, status: 'error' }), error: 'token expired', rejected: ['page a', 'page b', 'page c', 'page d'] }],
    });
    const button = await screen.findByRole('button', { name: /#3/ });
    expect(screen.getByText('token expired')).toBeInTheDocument();
    expect(screen.getByText('page a · page b · page c · and 1 more')).toBeInTheDocument();
    await userEvent.click(button);
    expect(onOpenRun).toHaveBeenCalledWith(3);
  });

  it('lists refreshes that keep failing', async () => {
    view({
      refresh_queue: {
        pending: 0,
        gave_up: 1,
        failures: [{ entry_id: 'entry-1', attempts: 3, last_error: '404 from the source', requested_at: '2026-10-14T10:00:00Z' }],
      },
    });
    expect(await screen.findByText('entry-1')).toBeInTheDocument();
    expect(screen.getByText(/3 attempts/)).toBeInTheDocument();
    expect(screen.getByText('404 from the source')).toBeInTheDocument();
  });

  it('lists searches that found nothing, and offers to write a record', async () => {
    const onWriteRecord = vi.fn();
    view({ gaps: [{ query: 'how to deploy', times: 4, last_seen: '2026-10-14T11:00:00Z' }] }, { onWriteRecord });
    expect(await screen.findByText('how to deploy')).toBeInTheDocument();
    expect(screen.getByText('4×')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /Write a record/ }));
    expect(onWriteRecord).toHaveBeenCalledWith('how to deploy');
  });

  it('shouts about a failing summarizer and an unreadable configuration', async () => {
    view({ config_error: 'bad yaml on line 3', summarizer: { state: 'failing', error: 'timeout' } });
    expect(await screen.findByText(/The source configuration cannot be read/)).toBeInTheDocument();
    expect(screen.getByText(/The summarizer is failing its check/)).toBeInTheDocument();
    expect(screen.getByText(/timeout/)).toBeInTheDocument();
  });

  it('marks listed failures as historical records while the verdict counts none open', async () => {
    view({ runs: [{ ...runFixture({ id: 9, status: 'error' }), error: '502 from the model gateway', rejected: [] }] });
    // Covers: FR-ADM-27
    expect(await screen.findByText(/These are historical records, not open problems/)).toBeInTheDocument();
    expect(screen.getByText(/nothing here needs action/)).toBeInTheDocument();
  });

  it('names the open failures when the verdict counts some', async () => {
    view(
      { runs: [{ ...runFixture({ id: 9, status: 'error' }), error: '502 from the model gateway', rejected: [] }] },
      {},
      { health: 'degraded', problems: ['The latest run failed: wiki.'] },
    );
    // Covers: FR-ADM-27
    expect(await screen.findByText(/Some of these failures are open, not history/)).toBeInTheDocument();
    expect(screen.getByText('• The latest run failed: wiki.')).toBeInTheDocument();
  });
});
