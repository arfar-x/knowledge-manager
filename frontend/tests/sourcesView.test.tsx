import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ConsoleProvider } from '../src/components/ConsoleContext';
import { ToastProvider } from '../src/components/ui/Toast';
import { SourcesView } from '../src/features/sources/SourcesView';
import { consoleRoutes, mockFetch, runFixture, sourceFixture } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const wiki = sourceFixture({
  entries: 30,
  store_raw_content: true,
  content: { documents: 5, text_bytes: 2048 },
  last_run: runFixture(),
});
const jira = sourceFixture({ id: 'jira', kind: 'jira', enabled: false, entries: 4 });

const routes = (over: Record<string, { status?: number; body?: unknown }> = {}) =>
  consoleRoutes({
    'GET /api/sources': {
      body: {
        config_error: null,
        editable: true,
        orphans: [{ source_id: 'old-blog', entries: 7 }],
        manual: { id: 'form', records: 3, pending: 1, entries: 2, last_run: null },
        sources: [wiki, jira],
      },
    },
    ...over,
  });

function view(props: { onNavigate?: (name: string, param?: string | number | null) => void } = {}) {
  const onNavigate = props.onNavigate ?? vi.fn();
  render(
    <ConsoleProvider>
      <ToastProvider>
        <SourcesView onNavigate={onNavigate} />
      </ToastProvider>
    </ConsoleProvider>,
  );
  return { onNavigate };
}

describe('SourcesView', () => {
  it('shows a card per source, with its state', async () => {
    mockFetch(routes());
    view();
    expect(await screen.findByRole('heading', { name: 'wiki' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'jira' })).toBeInTheDocument();
    expect(screen.getByText('2 total')).toBeInTheDocument();
    // Enabled vs disabled, and the text policy of each.
    expect(screen.getByText('enabled')).toBeInTheDocument();
    expect(screen.getByText('disabled')).toBeInTheDocument();
    expect(screen.getByText('Stored')).toBeInTheDocument();
    expect(screen.getByText('Summary only')).toBeInTheDocument();
    // The last run links to its report.
    expect(screen.getByRole('button', { name: /success/ })).toBeInTheDocument();
  });

  it('warns when the file cannot be written', async () => {
    mockFetch(routes({ 'GET /api/sources': { body: { config_error: null, editable: false, orphans: [], sources: [wiki] } } }));
    view();
    expect(await screen.findByText(/cannot write/)).toBeInTheDocument();
    // Without write access, the edit buttons are inert.
    expect(screen.getByLabelText('Edit wiki')).toBeDisabled();
    expect(screen.getByRole('button', { name: /Add a source/ })).toBeDisabled();
  });

  it('searches by name and kind', async () => {
    mockFetch(routes());
    view();
    await screen.findByRole('heading', { name: 'wiki' });
    await userEvent.type(screen.getByLabelText('Search sources'), 'jira');
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'wiki' })).not.toBeInTheDocument());
    expect(screen.getByRole('heading', { name: 'jira' })).toBeInTheDocument();
  });

  it('filters by state', async () => {
    mockFetch(routes());
    view();
    await screen.findByRole('heading', { name: 'wiki' });
    await userEvent.click(screen.getByRole('button', { name: 'Disabled' }));
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'wiki' })).not.toBeInTheDocument());
    expect(screen.getByRole('heading', { name: 'jira' })).toBeInTheDocument();
  });

  it('shows the built-in manual records card and links to managing it', async () => {
    mockFetch(routes());
    const { onNavigate } = view();
    expect(await screen.findByText('Manual records')).toBeInTheDocument();
    expect(screen.getByText(/3 written here · 2 in the catalog/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Manage records' }));
    expect(onNavigate).toHaveBeenCalledWith('forms');
  });

  it('queues a purge of stored text after asking', async () => {
    const { calls } = mockFetch(routes({ 'POST /api/sources/wiki/purge-content': { body: { request_id: 11 } } }));
    view();
    await screen.findByRole('heading', { name: 'wiki' });
    await userEvent.click(screen.getByRole('button', { name: /Purge text/ }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/Purge stored text\?/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Queue the purge' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.path === '/api/sources/wiki/purge-content')).toBe(true));
    expect(await screen.findByRole('status')).toHaveTextContent(/queued/);
  });

  it('retires an orphan source after confirming', async () => {
    const { calls } = mockFetch(routes({ 'POST /api/sources/old-blog/retire': { body: { request_id: 12 } } }));
    view();
    expect(await screen.findByText('old-blog')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /Remove from the catalog/ }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/stop appearing in search/i)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole('button', { name: 'Remove from search' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.path === '/api/sources/old-blog/retire')).toBe(true));
    expect(await screen.findByRole('status')).toHaveTextContent(/Removing 7 entries/);
  });

  it('says so when no source matches', async () => {
    mockFetch(routes({ 'GET /api/sources': { body: { config_error: null, editable: true, orphans: [], sources: [] } } }));
    view();
    expect(await screen.findByText(/No source matches/)).toBeInTheDocument();
  });
});
