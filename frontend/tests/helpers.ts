import { vi } from 'vitest';

import type { Overview, RunSummary, SourceCard } from '../src/api/types';

export interface Call {
  method: string;
  path: string;
  headers: Record<string, string>;
  body: unknown;
}

type Handler = (call: Call) => { status?: number; body?: unknown } | undefined;

/** A fetch that answers from a table of handlers and records every call. */
export function mockFetch(routes: Record<string, Handler | { status?: number; body?: unknown }>) {
  const calls: Call[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const method = init?.method ?? 'GET';
    const call: Call = {
      method,
      path,
      headers: Object.fromEntries(Object.entries((init?.headers ?? {}) as Record<string, string>)),
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
    };
    calls.push(call);
    const key = `${method} ${path.split('?')[0]}`;
    const route = routes[key];
    const answer = typeof route === 'function' ? route(call) : route;
    if (!answer) return new Response(JSON.stringify({ error: { type: 'not_found', message: `no route ${key}` } }), { status: 404 });
    return new Response(JSON.stringify(answer.body ?? {}), { status: answer.status ?? 200 });
  });
  vi.stubGlobal('fetch', fetchMock);
  return { calls, fetchMock };
}

/** A run with sane, finished defaults; override what the test is about. */
export function runFixture(over: Partial<RunSummary> = {}): RunSummary {
  return {
    id: 1,
    source_id: 'wiki',
    mechanism: 'incremental',
    mode: null,
    status: 'success',
    triggered_by: 'scheduled',
    dry_run: false,
    forced: false,
    started_at: '2026-10-14T09:00:00Z',
    finished_at: '2026-10-14T09:00:05Z',
    duration_ms: 5000,
    seen: 3,
    created: 1,
    updated: 1,
    unchanged: 1,
    revived: 0,
    missing: 0,
    summarized: 0,
    content_stored: 0,
    content_purged: 0,
    rejected_count: 0,
    error: null,
    ...over,
  };
}

/** A source card with sane defaults; the console never shows one without these fields. */
export function sourceFixture(over: Partial<SourceCard> = {}): SourceCard {
  return {
    id: 'wiki',
    kind: 'confluence',
    enabled: true,
    mechanisms: {},
    own_mechanisms: {},
    store_raw_content: false,
    raw_content_max_bytes: 1_000_000,
    own_raw_content_max_bytes: null,
    settings: {},
    entries: 0,
    content: { documents: 0, text_bytes: 0 },
    last_run: null,
    credentials: {},
    origin: 'yaml',
    ...over,
  };
}

/** An overview from a quiet, healthy deployment. */
export function overviewFixture(over: Partial<Overview> = {}): Overview {
  return {
    now: '2026-10-14T12:00:00Z',
    health: 'healthy',
    problems: [],
    scheduler: null,
    approved: { value: true, from: 'default' },
    config_error: null,
    entries: { live: 12, soft_deleted: 0, searchable: 12 },
    by_type: [{ type: 'doc', entries: 12 }],
    overrides: 0,
    gaps: 0,
    raw_content: { documents: 0, truncated: 0, text_bytes: 0, disk_bytes: 0 },
    runs_24h: { runs: 0, succeeded: 0, warned: 0, failed: 0, running: 0, success_rate: null },
    queue: { queued: 0, running: 0 },
    refresh_queue: { pending: 0, gave_up: 0, failures: [] },
    sources: { configured: 0, enabled: 0 },
    last_run: null,
    ...over,
  };
}

/** The routes every console view needs: the context's own fetches plus the
 *  list and queue the views share. Override a key to change one answer. */
export function consoleRoutes(over: Record<string, { status?: number; body?: unknown }> = {}) {
  return {
    'GET /api/overview': { body: overviewFixture() },
    'GET /api/config': {
      body: {
        languages: ['en'],
        summarizer_configured: true,
        entry_types: ['doc'],
        sources_file: 'config/sources.yaml',
        config_error: null,
        kinds: ['confluence', 'jira', 'gitlab'],
      },
    },
    'GET /api/sources': { body: { config_error: null, editable: true, orphans: [], sources: [] } },
    'GET /api/sync/requests': { body: { requests: [] } },
    ...over,
  };
}
