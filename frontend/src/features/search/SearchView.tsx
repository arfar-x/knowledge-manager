// The console's copy of the search tool (FR-ADM-24): the same arguments and
// the same payload back, so an operator can see exactly what an agent's
// `kb_search` returns for a question -- ranked hits carrying the read-the-
// document fetch hint, the normalized queries searched, the notes, and the
// raw tool response underneath.

import { useState } from 'react';

import { Search } from 'lucide-react';

import { api } from '../../api/api';
import type { SearchResponse } from '../../api/types';
import { Badge } from '../../components/ui/Badge';
import { ErrorNotice } from '../../components/ui/ConfirmDialog';
import { Empty, Page } from '../../components/ui/Page';
import { button, card, input, label, sectionTitle } from '../../components/ui/styles';

/** One phrasing per line, as the tool takes a list; blanks dropped. */
const lines = (text: string) =>
  text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);

const commaList = (text: string) =>
  text
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean);

export function SearchView() {
  const [queries, setQueries] = useState('');
  const [catalogQueries, setCatalogQueries] = useState('');
  const [types, setTypes] = useState('');
  const [tags, setTags] = useState('');
  const [limit, setLimit] = useState('');
  const [result, setResult] = useState<SearchResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (event: React.FormEvent) => {
    event.preventDefault();
    const typeList = commaList(types);
    const tagList = commaList(tags);
    setBusy(true);
    setError(null);
    try {
      setResult(
        await api.search({
          queries: lines(queries),
          catalog_queries: lines(catalogQueries),
          ...(typeList.length ? { types: typeList } : {}),
          ...(tagList.length ? { tags: tagList } : {}),
          ...(limit.trim() ? { limit: Number(limit) } : {}),
        }),
      );
    } catch (err) {
      setResult(null);
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Page
      title="Search"
      badge={
        <Badge tone="indigo">
          <Search className="mr-1 h-3 w-3" />
          the tools' search
        </Badge>
      }
      description="The catalog search the model-facing doors expose, asked here on purpose: the same arguments, the same payload back. Use it to see exactly what a tool call returns for a question -- before an agent asks it."
    >
      <form className={`${card} space-y-4 p-4`} onSubmit={run}>
        <div className="grid gap-4 md:grid-cols-2">
          <div>
            <label className={label} htmlFor="search-queries">
              queries -- the question as the user wrote it (one per line)
            </label>
            <textarea
              id="search-queries"
              className={input}
              rows={2}
              value={queries}
              onChange={(event) => setQueries(event.target.value)}
              placeholder="how are credits returned?"
            />
          </div>
          <div>
            <label className={label} htmlFor="search-catalog-queries">
              catalog_queries -- the same question in the catalog's language, required
            </label>
            <textarea
              id="search-catalog-queries"
              className={input}
              rows={2}
              value={catalogQueries}
              onChange={(event) => setCatalogQueries(event.target.value)}
              placeholder="refund ledger"
            />
          </div>
        </div>
        <div className="grid gap-4 md:grid-cols-3">
          <div>
            <label className={label} htmlFor="search-types">
              types (optional)
            </label>
            <input
              id="search-types"
              className={input}
              value={types}
              onChange={(event) => setTypes(event.target.value)}
              placeholder="doc, spec, system"
            />
          </div>
          <div>
            <label className={label} htmlFor="search-tags">
              tags (optional)
            </label>
            <input
              id="search-tags"
              className={input}
              value={tags}
              onChange={(event) => setTags(event.target.value)}
              placeholder="payments"
            />
          </div>
          <div>
            <label className={label} htmlFor="search-limit">
              limit (optional)
            </label>
            <input
              id="search-limit"
              className={input}
              type="number"
              min={1}
              value={limit}
              onChange={(event) => setLimit(event.target.value)}
              placeholder="8"
            />
          </div>
        </div>
        <button type="submit" className={button.primary} disabled={busy}>
          {busy ? 'Searching…' : 'Search'}
        </button>
      </form>

      {error ? <ErrorNotice message={error} /> : null}

      {result ? (
        <div className="space-y-4">
          {result.notes.length ? (
            <p className="text-xs text-amber-400/90">{result.notes.join(' · ')}</p>
          ) : null}
          <p className="text-xs text-slate-500">searched as: {result.queries.join(' | ')}</p>
          {result.hits.length === 0 ? (
            <Empty>Nothing in the catalog matched.</Empty>
          ) : (
            <ul className="space-y-3">
              {result.hits.map((hit) => (
                <li key={hit.id} className={`${card} p-4`}>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium text-slate-100">
                      {Object.values(hit.title)[0] ?? hit.id}
                    </span>
                    <Badge tone="slate">{hit.type}</Badge>
                    {hit.stale ? <Badge tone="amber">stale summary</Badge> : null}
                    {hit.owner_team ? <Badge tone="slate">{hit.owner_team}</Badge> : null}
                  </div>
                  <p className="mt-1 text-xs text-slate-400">{Object.values(hit.summary)[0] ?? ''}</p>
                  <p className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-500">
                    <a
                      className="text-indigo-400 hover:underline"
                      href={hit.url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      open the document →
                    </a>
                    <span>{hit.id}</span>
                    {hit.tags.length ? <span>tags: {hit.tags.join(', ')}</span> : null}
                    {hit.fetch ? (
                      <code className="rounded bg-slate-800 px-1 py-0.5">{JSON.stringify(hit.fetch)}</code>
                    ) : null}
                  </p>
                </li>
              ))}
            </ul>
          )}
          <details className={`${card} p-4`}>
            <summary className={`cursor-pointer ${sectionTitle}`}>tool response, raw</summary>
            <pre className="mt-3 overflow-x-auto text-[11px] leading-relaxed text-slate-400">
              {JSON.stringify(result, null, 2)}
            </pre>
          </details>
        </div>
      ) : null}
    </Page>
  );
}
