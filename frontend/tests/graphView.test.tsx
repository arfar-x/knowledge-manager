import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ConsoleProvider } from '../src/components/ConsoleContext';
import { GraphView } from '../src/features/graph/GraphView';
import { mockFetch } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const GATEWAY = 'confluence-eng:10';
const LEDGER = 'confluence-eng:11';

const routes = () => ({
  'GET /api/overview': { body: { now: '2026-10-25T12:05:00Z', health: 'healthy', problems: [], queue: { queued: 0, running: 0 } } },
  'GET /api/config': { body: { languages: ['en'], entry_types: ['doc'], summarizer_configured: false } },
  'GET /api/graph/top': {
    body: {
      nodes: [
        { entry_id: GATEWAY, title: { en: 'Payments gateway' }, degree: 3 },
        { entry_id: LEDGER, title: { en: 'Refund ledger' }, degree: 1 },
      ],
    },
  },
  [`GET /api/graph/nodes/${encodeURIComponent(GATEWAY)}`]: {
    body: {
      entry: {
        id: GATEWAY,
        title: { en: 'Payments gateway' },
        source_id: 'confluence-eng',
        summary: { en: 'What the gateway is.' },
        location: { url: 'https://wiki/10' },
      },
      counts: { chunks: 1, edges: 1 },
      fetch: { tool: 'confluence_get_page', args: { page_id: '10' } },
    },
  },
  [`GET /api/graph/nodes/${encodeURIComponent(GATEWAY)}/relations`]: {
    body: {
      entry: { id: GATEWAY, title: { en: 'Payments gateway' } },
      fetch: null,
      neighbors: [
        {
          kind: 'depends_on',
          direction: 'out',
          other: { id: LEDGER, title: { en: 'Refund ledger' }, fetch: null },
          prov_entry_id: GATEWAY,
          prov_position: 1,
          prov_excerpt: 'The gateway runs payments.',
        },
      ],
      chunks: [{ position: 1, text: 'The gateway runs payments.' }],
    },
  },
});

function view(param: string | null = null) {
  const navigate = vi.fn();
  render(
    <ConsoleProvider>
      <GraphView param={param} onNavigate={navigate} />
    </ConsoleProvider>,
  );
  return { navigate };
}

describe('GraphView', () => {
  it('lists the top nodes, ranked, with their degree', async () => {
    const { calls } = mockFetch(routes());
    view();
    expect(await screen.findByText('Payments gateway')).toBeInTheDocument();
    expect(screen.getByText('Refund ledger')).toBeInTheDocument();
    expect(screen.getByText('3')).toBeInTheDocument();
    // Read-only: the view only ever issues GETs.
    expect(calls.every((c) => c.method === 'GET')).toBe(true);
  });

  it('opens the selected node: record, bounded relations and excerpts', async () => {
    mockFetch(routes());
    view(GATEWAY);
    expect(await screen.findByText('What the gateway is.')).toBeInTheDocument();
    expect(screen.getByText('1 relations')).toBeInTheDocument();
    expect(screen.getByText('1 chunks')).toBeInTheDocument();
    // The relation as a drawn graph: a glowing edge labelled with its kind,
    // the neighbour node named under it.
    const svg = await screen.findByRole('img', { name: 'one-hop relation graph' });
    expect(within(svg).getByText('→ depends_on')).toBeInTheDocument();
    expect(within(svg).getByText('Refund ledger')).toBeInTheDocument();
    // Once as the claim's provenance (the node's tooltip), once as the
    // entry's own excerpt.
    expect((await screen.findAllByText(/The gateway runs payments/)).length).toBe(2);
    expect(screen.getByText('open the document →')).toHaveAttribute('href', 'https://wiki/10');
  });

  it('clicking a neighbour navigates to it', async () => {
    mockFetch(routes());
    const { navigate } = view(GATEWAY);
    const svg = await screen.findByRole('img', { name: 'one-hop relation graph' });
    await userEvent.click(within(svg).getByRole('button', { name: /Open Refund ledger/ }));
    expect(navigate).toHaveBeenCalledWith('graph', LEDGER);
  });

  it('paginates the top nodes', async () => {
    const nodes = Array.from({ length: 12 }, (_, i) => ({
      entry_id: `confluence-eng:${i}`,
      title: { en: `Node ${i}` },
      degree: 12 - i,
    }));
    mockFetch({ ...routes(), 'GET /api/graph/top': { body: { nodes } } });
    view();
    expect(await screen.findByText('Node 0')).toBeInTheDocument();
    expect(screen.getByText('1–10 of 12')).toBeInTheDocument();
    expect(screen.queryByText('Node 10')).toBeNull();
    expect(screen.getByRole('button', { name: 'Previous page of top nodes' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: 'Next page of top nodes' }));
    expect(screen.getByText('Node 10')).toBeInTheDocument();
    expect(screen.getByText('11–12 of 12')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next page of top nodes' })).toBeDisabled();
  });

  it('says so when the graph holds nothing yet', async () => {
    mockFetch({
      'GET /api/overview': { body: { now: '2026-10-25T12:05:00Z', health: 'healthy', problems: [], queue: { queued: 0, running: 0 } } },
      'GET /api/config': { body: { languages: ['en'], entry_types: ['doc'], summarizer_configured: false } },
      'GET /api/graph/top': { body: { nodes: [] } },
    });
    view();
    expect(await screen.findByText(/No relations yet/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/Select a node/)).toBeInTheDocument());
  });
});
