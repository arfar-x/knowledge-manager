import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { ConsoleProvider } from '../src/components/ConsoleContext';
import { ToastProvider } from '../src/components/ui/Toast';
import { ReviewView } from '../src/features/review/ReviewView';
import { consoleRoutes, mockFetch } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const row = (over: Record<string, unknown> = {}) => ({
  fact_key: 'k1',
  kind: 'consumes',
  subject: 'fn_x',
  object: '/v1/x',
  grade: 'inferred',
  confidence: 0.55,
  evidence: { file: 'srv.py', line: 12, blob: 'b'.repeat(40) },
  repos: ['git-src'],
  conditions: [],
  pending: true,
  decision: null,
  ...over,
});

function view(rows: unknown[], extra: Record<string, unknown> = {}) {
  const { calls } = mockFetch({
    ...consoleRoutes(),
    'GET /api/review': { body: { rows, next_cursor: null } },
    'POST /api/review/k1/decision': { status: 202, body: { request_id: 7 } },
    ...(extra as Record<string, { status?: number; body?: unknown }>),
  });
  render(
    <ToastProvider>
      <ConsoleProvider>
        <ReviewView />
      </ConsoleProvider>
    </ToastProvider>,
  );
  return { calls };
}

describe('ReviewView', () => {
  it('says the queue is quiet when nothing waits', async () => {
    view([]);
    expect(await screen.findByText(/Nothing is waiting for review/)).toBeInTheDocument();
  });

  it('shows a doubtful fact with its evidence, repos and confidence', async () => {
    view([row({ conditions: ['only when the flag is on'] })]);
    expect(await screen.findByText(/fn_x/)).toBeInTheDocument();
    expect(screen.getByText(/srv\.py:12/)).toBeInTheDocument();
    expect(screen.getByText(/55% confident/)).toBeInTheDocument();
    expect(screen.getByText(/git-src/)).toBeInTheDocument();
    expect(screen.getByText('only when the flag is on')).toBeInTheDocument();
  });

  it('queues an accept and says the scheduler will carry it out', async () => {
    const { calls } = view([row()]);
    await screen.findByText(/fn_x/);
    await userEvent.click(screen.getByRole('button', { name: /Accept/ }));
    const post = calls.find((c) => c.method === 'POST');
    expect(post?.path).toBe('/api/review/k1/decision');
    expect(post?.body).toEqual({ action: 'accept' });
    expect(await screen.findByText(/Decision queued/)).toBeInTheDocument();
  });

  it('queues a reject', async () => {
    const { calls } = view([row()]);
    await screen.findByText(/fn_x/);
    await userEvent.click(screen.getByRole('button', { name: /Reject/ }));
    const post = calls.find((c) => c.method === 'POST');
    expect(post?.body).toEqual({ action: 'reject' });
  });

  it('corrects with instructions, and refuses to queue empty ones', async () => {
    const { calls } = view([row()]);
    await screen.findByText(/fn_x/);
    await userEvent.click(screen.getByRole('button', { name: /Correct/ }));
    const box = screen.getByLabelText(/What should the fact say/);
    const submit = screen.getByRole('button', { name: /Queue the correction/ });
    expect(submit).toBeDisabled();
    await userEvent.type(box, 'it redirects, not relays');
    await userEvent.click(submit);
    const post = calls.find((c) => c.method === 'POST');
    expect(post?.body).toEqual({ action: 'correct', instructions: 'it redirects, not relays' });
  });

  it('shows the decision that still applies', async () => {
    view([
      row({
        pending: false,
        decision: { action: 'reject', decided_at: '2026-10-25T12:00:00+00:00' },
      }),
    ]);
    expect(await screen.findByText(/reject ·/)).toBeInTheDocument();
  });

  it('walks the queue with the opaque cursor', async () => {
    const { calls } = view([row()], {
      'GET /api/review': (call: { path: string }) =>
        call.path.includes('cursor=50')
          ? { body: { rows: [row({ fact_key: 'k2', subject: 'fn_y' })], next_cursor: null } }
          : { body: { rows: [row()], next_cursor: '50' } },
    });
    await screen.findByText(/fn_x/);
    await userEvent.click(screen.getByRole('button', { name: 'Next page' }));
    expect(await screen.findByText(/fn_y/)).toBeInTheDocument();
    expect(calls.some((c) => c.path.includes('cursor=50'))).toBe(true);
  });
});
