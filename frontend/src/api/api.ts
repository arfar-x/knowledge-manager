import { del, get, post, request } from './client';
import type {
  ChangePreview,
  CheckResponse,
  DraftSummaryResponse,
  FormContent,
  FormInput,
  FormRecord,
  FormsResponse,
  ConfigResponse,
  IssuesResponse,
  Overview,
  RequestStatus,
  Revision,
  RunDetail,
  RunLines,
  RunsResponse,
  SchedulesResponse,
  SearchRequest,
  SearchResponse,
  SourceChange,
  SourcesResponse,
  SyncMode,
  SyncRequestView,
  ToolPayload,
  Gap,
  GraphTopResponse,
  GraphNodeResponse,
  GraphRelationsResponse,
  GraphChunksResponse,
  ReviewAction,
  ReviewResponse,
} from './types';

export interface RunFilters {
  source?: string;
  status?: string;
  mode?: string;
  before?: number | null;
  limit?: number;
}

function query(params: Record<string, string | number | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

export const api = {
  session: () => get<{ authenticated: boolean; sso_live: boolean }>('/api/session'),
  login: (token: string) => post<{ authenticated: boolean }>('/api/session', { token }),
  logout: () => del<{ authenticated: boolean }>('/api/session'),

  config: () => get<ConfigResponse>('/api/config'),
  overview: () => get<Overview>('/api/overview'),
  sources: () => get<SourcesResponse>('/api/sources'),
  schedules: () => get<SchedulesResponse>('/api/schedules'),
  runs: (filters: RunFilters = {}) =>
    get<RunsResponse>(
      `/api/runs${query({
        source: filters.source,
        status: filters.status,
        mode: filters.mode,
        before: filters.before ?? undefined,
        limit: filters.limit,
      })}`,
    ),
  run: (id: number) => get<RunDetail>(`/api/runs/${id}`),
  runLines: (id: number) => get<RunLines>(`/api/runs/${id}/lines`),
  issues: () => get<IssuesResponse>('/api/issues'),
  gaps: (limit = 50) => get<{ gaps: Gap[] }>(`/api/gaps${query({ limit })}`),
  search: (body: SearchRequest) => post<SearchResponse>('/api/search', body),
  // The search page's copies of the other phrase-applicable tools
  // (FR-ADM-24): the page shows each tool's own payload back.
  entity: (body: { name: string }) => post<ToolPayload>('/api/entity', body),
  impact: (body: { target: string }) => post<ToolPayload>('/api/impact', body),
  trace: (body: { start: string }) => post<ToolPayload>('/api/trace', body),
  check: () => post<CheckResponse>('/api/check'),

  requestSync: (body: { source_id: string; mode: SyncMode; dry_run: boolean; force: boolean }) =>
    post<{ request_id: number }>('/api/sync', body),
  previewSource: (change: SourceChange) => post<ChangePreview>('/api/sources/preview', { change }),
  applySource: (change: SourceChange, etag: string) =>
    post<{ changed: boolean; etag: string; revision_id: number | null }>('/api/sources/apply', {
      change,
      etag,
      confirm: true,
    }),
  revisions: (limit = 50) => get<{ revisions: Revision[] }>(`/api/sources/revisions${query({ limit })}`),
  retireSource: (sourceId: string) =>
    post<{ request_id: number }>(`/api/sources/${encodeURIComponent(sourceId)}/retire`),
  purgeContent: (sourceId: string) =>
    post<{ request_id: number }>(`/api/sources/${encodeURIComponent(sourceId)}/purge-content`),
  forms: () => get<FormsResponse>('/api/forms'),
  createForm: (record: FormInput) => post<{ record: FormRecord }>('/api/forms', record as unknown as Record<string, unknown>),
  /** `expectedRevision` is the revision the editor opened: the server refuses (409) if the record has moved on. */
  updateForm: (slug: string, record: FormInput, expectedRevision?: number) =>
    request<{ record: FormRecord }>('PUT', `/api/forms/${encodeURIComponent(slug)}`, {
      ...(record as unknown as Record<string, unknown>),
      ...(expectedRevision === undefined ? {} : { expected_revision: expectedRevision }),
    }),
  deleteForm: (slug: string) => del<{ deleted: string }>(`/api/forms/${encodeURIComponent(slug)}`),
  draftSummary: (body: { title: Record<string, string>; body: string; type: string }) =>
    post<DraftSummaryResponse>('/api/forms/draft-summary', body),
  formContent: (slug: string, offset = 0) =>
    get<FormContent>(`/api/forms/${encodeURIComponent(slug)}/content${query({ offset: offset || undefined })}`),
  syncRequests: (statuses?: RequestStatus[]) =>
    get<{ requests: SyncRequestView[] }>(
      `/api/sync/requests${query({ status: statuses?.join(',') })}`,
    ),
  cancelRequest: (id: number) => del<{ cancelled: number }>(`/api/sync/requests/${id}`),

  // The graph view is read-only: top nodes first, detail on selection.
  graphTop: (limit = 20, q?: string) =>
    get<GraphTopResponse>(`/api/graph/top${query({ limit, q: q || undefined })}`),
  graphNode: (entryId: string) =>
    get<GraphNodeResponse>(`/api/graph/nodes/${encodeURIComponent(entryId)}`),
  graphRelations: (entryId: string, kinds?: string[], limit = 20) =>
    get<GraphRelationsResponse>(
      `/api/graph/nodes/${encodeURIComponent(entryId)}/relations${query({
        kinds: kinds?.join(',') || undefined,
        limit,
      })}`,
    ),
  graphChunks: (entryId: string, limit = 100) =>
    get<GraphChunksResponse>(`/api/graph/nodes/${encodeURIComponent(entryId)}/chunks${query({ limit })}`),

  // The review queue: the read end of the correction pipeline. A decision is
  // a queued request, never a write to generated data (FR-COR-02).
  review: (cursor?: string | null, limit = 50) =>
    get<ReviewResponse>(`/api/review${query({ limit, cursor: cursor || undefined })}`),
  reviewDecision: (factKey: string, body: { action: ReviewAction; instructions?: string }) =>
    post<{ request_id: number }>(`/api/review/${encodeURIComponent(factKey)}/decision`, body),
};
