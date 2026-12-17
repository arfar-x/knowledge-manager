import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { RevisionsModal } from '../src/features/sources/RevisionsModal';
import { mockFetch } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const revision = {
  id: 3,
  action: 'create',
  source_id: 'wiki',
  actor: 'ops',
  at: '2026-10-14T09:00:00Z',
  diff: '@@ sources.yaml @@\n+  store_raw_content: true',
};

function view(body: unknown) {
  mockFetch({ 'GET /api/sources/revisions': { body } });
  render(<RevisionsModal onClose={vi.fn()} />);
}

describe('RevisionsModal', () => {
  it('lists changes and expands the diff of one', async () => {
    view({ revisions: [revision, { ...revision, id: 4, action: 'file', source_id: null, diff: '' }] });
    await screen.findByText('Change history');
    expect(screen.getByText('wiki')).toBeInTheDocument();
    expect(screen.getByText('edited by hand')).toBeInTheDocument();
    expect(screen.getByText('the whole file')).toBeInTheDocument();
    // The diff shows only once the revision is opened.
    expect(screen.queryByLabelText('Changes to the file')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /create/ }));
    expect(screen.getByLabelText('Changes to the file')).toHaveTextContent(/store_raw_content: true/);
  });

  it('says so when nothing has changed yet', async () => {
    view({ revisions: [] });
    expect(await screen.findByText('No changes recorded yet.')).toBeInTheDocument();
  });
});
