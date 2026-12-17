import { act, renderHook } from '@testing-library/react';
import { parseHash, useRoute } from '../src/lib/route';

describe('parseHash', () => {
  it('defaults to the overview', () => {
    expect(parseHash('')).toEqual({ name: 'overview', param: null });
    expect(parseHash('#/')).toEqual({ name: 'overview', param: null });
  });
  it('reads a screen and an optional id', () => {
    expect(parseHash('#/sources')).toEqual({ name: 'sources', param: null });
    expect(parseHash('#/reports/12')).toEqual({ name: 'reports', param: '12' });
    expect(parseHash('#/forms/adr%20one')).toEqual({ name: 'forms', param: 'adr one' });
  });
  it('decodes an id that carries a colon, like an entry id', () => {
    expect(parseHash('#/graph/eng-wiki%3A101')).toEqual({ name: 'graph', param: 'eng-wiki:101' });
  });
});

describe('useRoute', () => {
  it('starts from the hash on the address bar', () => {
    window.location.hash = '#/reports/12';
    const { result } = renderHook(() => useRoute());
    expect(result.current[0]).toEqual({ name: 'reports', param: '12' });
  });

  it('navigate writes the hash and the route follows, with the id encoded', async () => {
    window.location.hash = '';
    const { result } = renderHook(() => useRoute());
    await act(async () => {
      result.current[1]('graph', 'eng-wiki:101');
    });
    expect(window.location.hash).toBe('#/graph/eng-wiki%3A101');
    expect(result.current[0]).toEqual({ name: 'graph', param: 'eng-wiki:101' });
  });

  it('navigating without an id clears the param', async () => {
    window.location.hash = '#/graph/eng-wiki%3A101';
    const { result } = renderHook(() => useRoute());
    expect(result.current[0].param).toBe('eng-wiki:101');
    await act(async () => {
      result.current[1]('overview');
    });
    expect(window.location.hash).toBe('#/overview');
    expect(result.current[0]).toEqual({ name: 'overview', param: null });
  });
});
