import { render, screen } from '@testing-library/react';

import { Badge, StatusBadge, StatusDot, TriggerBadge, healthStyle, runTone } from '../src/components/ui/Badge';

describe('StatusBadge', () => {
  it('shows each run status in its own colour', () => {
    render(
      <>
        <StatusBadge status="running" />
        <StatusBadge status="success" />
        <StatusBadge status="warning" />
        <StatusBadge status="error" />
        <StatusBadge status="cancelled" />
        <StatusBadge status="interrupted" />
      </>,
    );
    expect(screen.getByText('running')).toHaveClass('text-blue-300');
    expect(screen.getByText('success')).toHaveClass('text-emerald-300');
    expect(screen.getByText('warning')).toHaveClass('text-amber-300');
    expect(screen.getByText('error')).toHaveClass('text-rose-300');
    // Not failures: neutral, like the trigger badges.
    expect(screen.getByText('cancelled')).toHaveClass('text-slate-300');
    expect(screen.getByText('interrupted')).toHaveClass('text-slate-300');
  });
});

describe('TriggerBadge', () => {
  it('shows who started a run', () => {
    render(
      <>
        <TriggerBadge trigger="scheduled" />
        <TriggerBadge trigger="manual" />
        <TriggerBadge trigger="webhook" />
        <TriggerBadge trigger="cli" />
      </>,
    );
    expect(screen.getByText('scheduled')).toBeInTheDocument();
    expect(screen.getByText('manual')).toHaveClass('text-indigo-300');
    expect(screen.getByText('webhook')).toHaveClass('text-cyan-300');
    expect(screen.getByText('cli')).toHaveClass('text-purple-300');
  });
});

describe('healthStyle', () => {
  it('names each health state, and says Connecting before data arrives', () => {
    expect(healthStyle(undefined)).toEqual({ dot: 'bg-slate-500', text: 'text-slate-400', label: 'Connecting' });
    expect(healthStyle('healthy').label).toBe('Healthy');
    expect(healthStyle('syncing').label).toBe('Sync in progress');
    expect(healthStyle('degraded').label).toBe('Degraded');
    expect(healthStyle('error').label).toBe('Needs attention');
  });
});

describe('runTone', () => {
  it('maps every run status, and anything else, to a dot colour', () => {
    expect(runTone('success')).toBe('ok');
    expect(runTone('warning')).toBe('warn');
    expect(runTone('error')).toBe('bad');
    expect(runTone('running')).toBe('busy');
    expect(runTone('cancelled')).toBe('idle');
    expect(runTone('interrupted')).toBe('idle');
    expect(runTone(undefined)).toBe('idle');
  });
});

describe('StatusDot', () => {
  it('picks its colour and stays hidden from readers', () => {
    const { container } = render(<StatusDot tone="busy" />);
    const dot = container.querySelector('span')!;
    expect(dot).toHaveAttribute('aria-hidden', 'true');
    expect(dot).toHaveClass('bg-blue-400');
  });
});

describe('Badge', () => {
  it('carries a title for the hover explanation', () => {
    render(<Badge tone="emerald" title="Declared in the configuration file">in file</Badge>);
    expect(screen.getByTitle('Declared in the configuration file')).toHaveTextContent('in file');
  });
});
