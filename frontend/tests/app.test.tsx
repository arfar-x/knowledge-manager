import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import App from '../src/App';
import { consoleRoutes, mockFetch } from './helpers';

afterEach(() => vi.unstubAllGlobals());

const session = (authenticated: boolean) => ({ 'GET /api/session': { body: { authenticated, sso_live: false } } });

describe('App', () => {
  it('shows the login screen when nobody is signed in', async () => {
    mockFetch(session(false));
    render(<App />);
    expect(await screen.findByRole('heading', { name: /Knowledge Manager console/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Log in' })).toBeInTheDocument();
  });

  it('opens the console when a session exists', async () => {
    const { calls } = mockFetch({ ...consoleRoutes(), ...session(true) });
    render(<App />);
    // The header, the navigation, and the overview's own content.
    expect(await screen.findByRole('banner')).toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'Sections' })).toBeInTheDocument();
    expect(await screen.findByText('Catalog entries')).toBeInTheDocument();
    // The console footer states the one rule the whole app lives by.
    expect(screen.getByText(/never writes it directly/)).toBeInTheDocument();
    expect(calls.some((c) => c.path === '/api/session')).toBe(true);
  });

  it('navigates between sections through the header', async () => {
    mockFetch({ ...consoleRoutes(), ...session(true) });
    render(<App />);
    await screen.findByRole('banner');
    await userEvent.click(screen.getByRole('button', { name: 'Sources' }));
    expect(await screen.findByRole('heading', { name: 'Sources' })).toBeInTheDocument();
    // The Sources page asks for the list; Overview did not.
    expect(screen.getByLabelText('Search sources')).toBeInTheDocument();
  });

  it('logs out and falls back to the login screen', async () => {
    const { calls } = mockFetch({ ...consoleRoutes(), ...session(true), 'DELETE /api/session': { body: { authenticated: false } } });
    render(<App />);
    await screen.findByRole('banner');
    await userEvent.click(screen.getByRole('button', { name: 'Log out' }));
    expect(await screen.findByRole('heading', { name: /Knowledge Manager console/ })).toBeInTheDocument();
    expect(calls.some((c) => c.method === 'DELETE' && c.path === '/api/session')).toBe(true);
  });
});
