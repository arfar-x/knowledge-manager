// The console's list pagination in one place: how many rows per page, where
// the window sits, and the two buttons that move it. Views whose pages are
// known up front (a client-side slice) number them and pass `page`/`pages`;
// cursor-driven views -- the server only ever walks older -- pass both as
// null and supply `onNext` themselves.

import { ChevronLeft, ChevronRight } from 'lucide-react';

import { button } from './styles';

export const PAGE_SIZES = [10, 20, 50, 100];

export function Pagination({
  from,
  to,
  total,
  pageSize,
  pageSizes = PAGE_SIZES,
  onPageSize,
  page,
  pages,
  onPage,
  onNext,
  nextDisabled,
}: {
  /** 1-based first row of the window; 0 when there is nothing to show. */
  from: number;
  /** 1-based last row of the window. */
  to: number;
  /** Null when the total is unknown (cursor mode). */
  total: number | null;
  pageSize: number;
  pageSizes?: number[];
  onPageSize: (size: number) => void;
  /** 0-based current page, null in cursor mode. */
  page: number | null;
  /** Total page count, null in cursor mode. */
  pages: number | null;
  onPage?: (page: number) => void;
  /** Cursor mode: fetch the next older window. */
  onNext?: () => void;
  nextDisabled?: boolean;
}) {
  const atEnd = page != null && pages != null ? page >= pages - 1 : (nextDisabled ?? false);
  return (
    <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
      <label className="flex items-center gap-1.5 text-[11px] text-slate-500">
        per page
        <select
          value={pageSize}
          onChange={(event) => onPageSize(Number(event.target.value))}
          aria-label="Rows per page"
          className="rounded-lg border border-slate-800 bg-slate-950 px-1.5 py-1 text-[11px] text-slate-300"
        >
          {pageSizes.map((size) => (
            <option key={size} value={size}>
              {size}
            </option>
          ))}
        </select>
      </label>
      <div className="flex items-center gap-2">
        <button
          type="button"
          aria-label="Previous page"
          className={button.icon}
          disabled={page == null || page === 0}
          onClick={() => onPage?.((page ?? 0) - 1)}
        >
          <ChevronLeft className="h-4 w-4" />
        </button>
        <span className="text-[11px] text-slate-500">
          {from}–{to}
          {total != null ? ` of ${total}` : ''}
        </span>
        <button
          type="button"
          aria-label="Next page"
          className={button.icon}
          disabled={atEnd}
          onClick={() => (onNext ? onNext() : onPage?.((page ?? 0) + 1))}
        >
          <ChevronRight className="h-4 w-4" />
        </button>
      </div>
    </div>
  );
}