// The console's copy of the model-facing tools (FR-ADM-24): one phrase in, and
// what each phrase-applicable tool hands back for it -- kb_search, kb_entity,
// kb_impact, kb_trace -- the tools' own payloads, structured not-found
// included, so an operator can inspect exactly what data an agent is given for
// a question, and optimize the tools and the catalog's knowledge against it.

import { useState } from 'react';

import { Search } from 'lucide-react';

import { api } from '../../api/api';
import type { SearchResponse, ToolPayload } from '../../api/types';
import { Badge } from '../../components/ui/Badge';
import { Empty, Page } from '../../components/ui/Page';
import { button, card, input, label } from '../../components/ui/styles';

/** One tool's answer: its payload, or the failure to get one. */
type Answer<T> = { ok: true; data: T } | { ok: false; message: string };

async function settle<T>(call: () => Promise<T>): Promise<Answer<T>> {
  try {
    return { ok: true, data: await call() };
  } catch (err) {
    return { ok: false, message: (err as Error).message };
  }
}

interface Answers {
  search: Answer<SearchResponse>;
  entity: Answer<ToolPayload>;
  impact: Answer<ToolPayload>;
  trace: Answer<ToolPayload>;
}

const count = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;

function ToolHeading({ tool, about }: { tool: string; about: string }) {
  return (
    <div className="flex flex-wrap items-baseline gap-2">
      <h3 className="font-mono text-sm font-medium text-slate-100">{tool}</h3>
      <span className="text-xs text-slate-500">{about}</span>
    </div>
  );
}

function RawResponse({ payload }: { payload: unknown }) {
  return (
    <details className="mt-4">
      <summary className="cursor-pointer text-xs text-slate-500">raw response</summary>
      <pre className="mt-2 overflow-x-auto text-[11px] leading-relaxed text-slate-400">
        {JSON.stringify(payload, null, 2)}
      </pre>
    </details>
  );
}

/** One phrase-applicable tool's card: a line of orientation, then the payload. */
function ToolAnswer({
  tool,
  about,
  answer,
  summarize,
}: {
  tool: string;
  about: string;
  answer: Answer<ToolPayload>;
  summarize: (payload: ToolPayload) => string;
}) {
  return (
    <section aria-label={tool} className={`${card} p-4`}>
      <ToolHeading tool={tool} about={about} />
      {!answer.ok ? (
        <p className="mt-2 text-xs text-rose-300">{answer.message}</p>
      ) : answer.data.error ? (
        // The tool's own structured answer -- a not-found IS what it returns
        // for a phrase nothing knows, not a failure to ask.
        <p className="mt-2 text-xs text-amber-400/90">{answer.data.error.message}</p>
      ) : (
        <p className="mt-2 text-xs text-slate-300">{summarize(answer.data)}</p>
      )}
      {answer.ok ? <RawResponse payload={answer.data} /> : null}
    </section>
  );
}

/** The search card: the hits are the answer, so they get the rich rendering. */
function SearchAnswer({ answer }: { answer: Answer<SearchResponse> }) {
  return (
    <section aria-label="kb_search" className={`${card} p-4`}>
      <ToolHeading tool="kb_search" about="which documents answer the phrase, and where they live" />
      {!answer.ok ? (
        <p className="mt-2 text-xs text-rose-300">{answer.message}</p>
      ) : (
        <>
          {answer.data.notes.length ? (
            <p className="mt-2 text-xs text-amber-400/90">{answer.data.notes.join(' · ')}</p>
          ) : null}
          <p className="mt-1 text-xs text-slate-500">searched as: {answer.data.queries.join(' | ')}</p>
          {answer.data.hits.length === 0 ? (
            <Empty>Nothing in the catalog matched.</Empty>
          ) : (
            <ul className="mt-3 space-y-3">
              {answer.data.hits.map((hit) => (
                <li key={hit.id} className="rounded-lg border border-slate-800 p-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium text-slate-100">
                      {Object.values(hit.title)[0] ?? hit.id}
                    </span>
                    <Badge tone="slate">{hit.type}</Badge>
                    {hit.stale ? <Badge tone="amber">stale summary</Badge> : null}
                    {hit.owner_team ? <Badge tone="slate">{hit.owner_team}</Badge> : null}
                  </div>
                  {hit.summary ? (
                    <p className="mt-1 text-xs text-slate-400">{Object.values(hit.summary)[0] ?? ''}</p>
                  ) : null}
                  <p className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-500">
                    <a className="text-indigo-400 hover:underline" href={hit.url} target="_blank" rel="noreferrer">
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
          <RawResponse payload={answer.data} />
        </>
      )}
    </section>
  );
}

export function SearchView() {
  const [text, setText] = useState('');
  const [answers, setAnswers] = useState<Answers | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (event: React.FormEvent) => {
    event.preventDefault();
    const phrase = text.trim();
    if (!phrase) return;
    setBusy(true);
    // All four at once, each on its own: one tool failing must not blank the
    // others -- the page shows what each returns, refusals included.
    const [search, entity, impact, trace] = await Promise.all([
      // The phrase is both the user's words and the catalog query: the page
      // has no room for the rewrite an agent would write, and a phrase already
      // in the catalog's language is its own rewrite. The store de-duplicates
      // the two, so one phrase is searched once.
      settle(() => api.search({ queries: [phrase], catalog_queries: [phrase] })),
      settle(() => api.entity({ name: phrase })),
      settle(() => api.impact({ target: phrase })),
      settle(() => api.trace({ start: phrase })),
    ]);
    setAnswers({ search, entity, impact, trace });
    setBusy(false);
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
      description="One phrase in, and what each model-facing tool hands back for it -- the tools' own payloads, not-found included. Use it to see exactly what data an agent is given for a question, before an agent asks it."
    >
      <form className={`${card} space-y-3 p-4`} onSubmit={run}>
        <div>
          <label className={label} htmlFor="search-phrase">
            the phrase or term
          </label>
          <input
            id="search-phrase"
            className={input}
            value={text}
            onChange={(event) => setText(event.target.value)}
            placeholder="how are credits returned?"
            autoComplete="off"
          />
        </div>
        <button type="submit" className={button.primary} disabled={busy || !text.trim()}>
          {busy ? 'Asking the tools…' : 'Search'}
        </button>
      </form>

      {answers ? (
        <div className="space-y-4">
          <SearchAnswer answer={answers.search} />
          <ToolAnswer
            tool="kb_entity"
            about="what the catalog holds about one named thing"
            answer={answers.entity}
            summarize={(p) =>
              `"${p.name}" — ${count(p.entry_count ?? 0, 'entry')} across ${count(p.source_count ?? 0, 'source')}`
            }
          />
          <ToolAnswer
            tool="kb_impact"
            about="what breaks if you change it, over the code graph"
            answer={answers.impact}
            summarize={(p) => `${count(p.targets?.length ?? 0, 'target')}, ${count(p.hops?.length ?? 0, 'hop')}`}
          />
          <ToolAnswer
            tool="kb_trace"
            about="what happens when it fires, through services, topics and teams"
            answer={answers.trace}
            summarize={(p) => `${count(p.hops?.length ?? 0, 'hop')} ${p.direction ?? 'downstream'}`}
          />
        </div>
      ) : null}
    </Page>
  );
}