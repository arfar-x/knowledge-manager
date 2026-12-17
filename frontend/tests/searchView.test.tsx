// The console's copy of the search tool: the payload the tool hands back is
// the payload the operator sees, hit for hit (FR-ADM-24).

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ConsoleProvider } from '../src/components/ConsoleContext';
import { SearchView } from '../src/features/search/SearchView';
import { consoleRoutes, mockFetch } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const RESPONSE = {
  hits: [
    {
      id: 'confluence-eng:7',
      type: 'doc',
      title: { en: 'Refund ledger design notes' },
      summary: { en: 'How credits are returned to a payer.' },
      owner_team: null,
      tags: ['payments'],
      url: 'https://wiki/7',
      fetch: { tool: 'confluence_get_page', args: { page_id: '7' } },
      stale: false,
    },
  ],
  queries: ['how are credits returned', 'refund ledger'],
  notes: [],
};

function view() {
  render(
    <ConsoleProvider>
      <SearchView />
    </ConsoleProvider>,
  );
}

async function search(user: ReturnType<typeof userEvent.setup>, query: string) {
  await user.type(screen.getByLabelText(/^queries/), query);
  await user.type(screen.getByLabelText(/catalog_queries/), 'refund ledger');
  await user.click(screen.getByRole('button', { name: 'Search' }));
}

it('asks the tool’s search with the same arguments and shows what it returns', async () => {
  const { calls } = mockFetch({ ...consoleRoutes(), 'POST /api/search': { body: RESPONSE } });
  const user = userEvent.setup();
  view();
  await search(user, 'how are credits returned?');
  expect(await screen.findByText('Refund ledger design notes')).toBeInTheDocument();
  expect(screen.getByText('searched as: how are credits returned | refund ledger')).toBeInTheDocument();
  expect(screen.getByText('open the document →')).toHaveAttribute('href', 'https://wiki/7');
  // The fetch hint the tool hands the agent, on the hit itself (compact, so
  // it cannot be confused with the raw response's pretty-printed copy).
  expect(screen.getByText(/"tool":"confluence_get_page"/)).toBeInTheDocument();
  const call = calls.find((c) => c.path === '/api/search');
  expect(call?.body).toEqual({
    queries: ['how are credits returned?'],
    catalog_queries: ['refund ledger'],
  });
});

it('shows the raw tool response underneath', async () => {
  mockFetch({ ...consoleRoutes(), 'POST /api/search': { body: RESPONSE } });
  const user = userEvent.setup();
  view();
  await search(user, 'refund');
  await screen.findByText('Refund ledger design notes');
  await user.click(screen.getByText('tool response, raw'));
  expect(screen.getByText(/"fetch"/)).toBeInTheDocument();
  expect(screen.getByText(/"id": "confluence-eng:7"/)).toBeInTheDocument();
});

it('shows the tool’s refusal when the catalog rewrite is missing', async () => {
  mockFetch({
    ...consoleRoutes(),
    'POST /api/search': {
      status: 400,
      body: { error: { type: 'invalid_request', message: 'catalog_queries is required: pass the same question rewritten in the catalog’s language (en), then search again.' } },
    },
  });
  const user = userEvent.setup();
  view();
  await user.type(screen.getByLabelText(/^queries/), 'refund');
  await user.click(screen.getByRole('button', { name: 'Search' }));
  expect(await screen.findByText(/catalog_queries is required/)).toBeInTheDocument();
});
