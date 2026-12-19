// The search page: one phrase in, and what each phrase-applicable tool hands
// back for it -- the tools' own payloads, not-found and refusals included
// (FR-ADM-24).

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ConsoleProvider } from '../src/components/ConsoleContext';
import { SearchView } from '../src/features/search/SearchView';
import { consoleRoutes, mockFetch } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const PHRASE = 'how are credits returned?';

const SEARCH_RESPONSE = {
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
  queries: ['how are credits returned'],
  notes: [],
};

const ENTITY_RESPONSE = {
  name: 'refund',
  normalized: 'refund',
  aliases: [],
  entry_count: 1,
  source_count: 1,
  facets: [],
};

const IMPACT_NOT_FOUND = {
  error: { type: 'not_found', message: 'nothing in the code graph matches, or nothing you can see' },
};

const TRACE_RESPONSE = {
  status: 'ok',
  direction: 'downstream',
  start: { label: 'order.created' },
  hops: [{ node_key: 'orders' }],
};

function routes(over: Record<string, { status?: number; body?: unknown }> = {}) {
  return consoleRoutes({
    'POST /api/search': { body: SEARCH_RESPONSE },
    'POST /api/entity': { body: ENTITY_RESPONSE },
    'POST /api/impact': { body: IMPACT_NOT_FOUND },
    'POST /api/trace': { body: TRACE_RESPONSE },
    ...over,
  });
}

function view() {
  render(
    <ConsoleProvider>
      <SearchView />
    </ConsoleProvider>,
  );
}

async function search(user: ReturnType<typeof userEvent.setup>, phrase = PHRASE) {
  await user.type(screen.getByLabelText(/phrase or term/), phrase);
  await user.click(screen.getByRole('button', { name: 'Search' }));
}

it('asks every phrase-applicable tool with the phrase, and shows what each returns', async () => {
  const { calls } = mockFetch(routes());
  const user = userEvent.setup();
  view();
  await search(user);

  // One phrase, asked of all four: the search takes it as both the user's
  // words and the catalog query; the others get it as their one argument.
  const byPath = Object.fromEntries(calls.map((call) => [call.path, call.body]));
  expect(byPath['/api/search']).toEqual({ queries: [PHRASE], catalog_queries: [PHRASE] });
  expect(byPath['/api/entity']).toEqual({ name: PHRASE });
  expect(byPath['/api/impact']).toEqual({ target: PHRASE });
  expect(byPath['/api/trace']).toEqual({ start: PHRASE });

  // The search card: the hits, as the tool returned them.
  expect(await screen.findByText('Refund ledger design notes')).toBeInTheDocument();
  expect(screen.getByText('searched as: how are credits returned')).toBeInTheDocument();
  expect(screen.getByText('open the document →')).toHaveAttribute('href', 'https://wiki/7');

  // The other three: a line of orientation, the tool's own answer. Exact
  // strings, so the raw JSON inside the closed <details> cannot match too.
  expect(screen.getByText('"refund" — 1 entry across 1 source')).toBeInTheDocument();
  expect(
    screen.getByText('nothing in the code graph matches, or nothing you can see'),
  ).toBeInTheDocument();
  expect(screen.getByText('1 hop downstream')).toBeInTheDocument();
});

it("shows each tool's raw payload on demand", async () => {
  mockFetch(routes());
  const user = userEvent.setup();
  view();
  await search(user, 'refund');
  const entityCard = await screen.findByRole('region', { name: 'kb_entity' });
  await user.click(within(entityCard).getByText('raw response'));
  expect(within(entityCard).getByText(/"entry_count": 1/)).toBeInTheDocument();
  const searchCard = screen.getByRole('region', { name: 'kb_search' });
  await user.click(within(searchCard).getByText('raw response'));
  expect(within(searchCard).getByText(/"fetch"/)).toBeInTheDocument();
});

it("shows one tool's refusal without blanking the others", async () => {
  mockFetch(
    routes({
      'POST /api/trace': {
        status: 500,
        body: { error: { type: 'internal', message: 'the console hit an unexpected error; see its log' } },
      },
    }),
  );
  const user = userEvent.setup();
  view();
  await search(user);
  const traceCard = await screen.findByRole('region', { name: 'kb_trace' });
  expect(within(traceCard).getByText(/unexpected error/)).toBeInTheDocument();
  // The other three still answered: one tool failing is one card's story.
  expect(screen.getByText('Refund ledger design notes')).toBeInTheDocument();
  expect(screen.getByText('"refund" — 1 entry across 1 source')).toBeInTheDocument();
});
