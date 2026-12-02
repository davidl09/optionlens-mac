// Generic table for any ColumnDef[] + rows: sort, per-column filters, column visibility,
// pagination, CSV export, symbol/contract links, model-price badges.
import { MouseEvent, ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { ColumnDef, ColumnFilter, ReportRow } from "../api/types";
import { toCsv, downloadText } from "../lib/csv";
import { badgeTone, displayScale, fmt, isMissing, isNumericFmt, signClass } from "../lib/format";
import { ivhvZClass } from "../lib/ivhv";
import { applyTable, emptyColumnKeys, filterActive, humanize } from "../lib/table";
import { Flash, isFlowing, useLive, useLiveCell, useLiveStatus } from "../live";
import { liveField, liveKeyOf, rowKeys } from "../live/merge";
import { useTabState } from "../state/tabState";
import { useViewTable, type DataRequest } from "../state/view";
import { MoneyScope, mixedCurrencies, rowMoney, useMoney } from "./Money";
import { HaltedBadge, isDataSource, ModelBadge, NullValue, Popover, SourceBadge } from "./ui";

export type { SortState, TableState } from "../lib/table";
import type { SortState, TableState } from "../lib/table";

export function initialTableState(columns: ColumnDef[], sort?: SortState | null): TableState {
  return { sort: sort ?? null, filters: {}, hidden: columns.filter((c) => c.default_hidden).map((c) => c.key) };
}

/** Where a row click goes: a path, or a path with navigation state and a row tooltip. */
export type RowTarget = string | { to: string; state?: unknown; title?: string };

/** The default row link: the row's symbol page. */
export const symbolRowLink = (r: ReportRow): RowTarget | null => (typeof r.symbol === "string" && r.symbol ? `/s/${encodeURIComponent(r.symbol)}` : null);

export interface DataTableProps {
  columns: ColumnDef[];
  rows: ReportRow[];
  state?: TableState;
  onStateChange?: (s: TableState) => void;
  /** Names the table within its symbol tab: its sort, filters and columns are then the tab's view state (useTabState). */
  stateKey?: string;
  defaultSort?: SortState | null;
  /** Where a row click goes; default `/s/:symbol` when the row has a symbol. `false` disables. */
  rowLink?: ((row: ReportRow) => RowTarget | null) | false;
  onRowClick?: (row: ReportRow) => void;
  renderCell?: (col: ColumnDef, row: ReportRow) => ReactNode | undefined;
  csvName?: string;
  toolbar?: ReactNode;
  /** Hide toolbar, filters and pagination (small embedded tables). */
  minimal?: boolean;
  pageSize?: number;
  maxHeight?: number | string;
  /** Shown when the filters hide every row. */
  emptyText?: string;
  /** Shown when there are no rows at all: say why (a reason, not a bare "No data"). */
  emptyState?: ReactNode;
  rowClass?: (row: ReportRow) => string | undefined;
  /**
   * Live-patch the quote columns (price, change, bid/ask/last, volume…) of the rows on the current page
   * (INTEGRATION.md §9). Rows keep their order until the data reloads, so sorting and scrolling stay put.
   */
  live?: boolean;
  /**
   * The engine requests these rows came from (useApi's `requests`): the table's state and visible rows are then part of
   * the current view reported for agents (INTEGRATION.md §10); `symbols`: a "Watchlist only" filter applied upstream.
   */
  view?: { requests: DataRequest[]; symbols?: string[] };
}

const LOW_CARDINALITY = 14;
/** Text cells longer than this wrap (a sentence, e.g. a job's detail) instead of widening the table. */
const LONG_TEXT = 60;
const PAGE_SIZES = [50, 100, 250, 500];

function filterSummary(col: ColumnDef, f: ColumnFilter): string {
  const sc = displayScale(col.fmt);
  const parts: string[] = [];
  if (f.min != null) parts.push(`≥ ${+(f.min * sc).toFixed(4)}`);
  if (f.max != null) parts.push(`≤ ${+(f.max * sc).toFixed(4)}`);
  if (f.text) parts.push(`contains “${f.text}”`);
  if (f.values?.length) parts.push(f.values.length <= 3 ? f.values.map((v) => v || "(empty)").join(" / ") : `${f.values.length} values`);
  return `${col.label} ${parts.join(" ")}`;
}

const SOURCE_COLUMN: ColumnDef = { key: "source", label: "Source", fmt: "text", description: "Where the row's data came from (IBKR, vendor, reconstructed from daily bars, model)." };

/** Rows that say where they came from get a Source column even when the report does not define one. */
export function withSourceColumn(columns: ColumnDef[], rows: ReportRow[]): ColumnDef[] {
  if (columns.some((c) => c.key === "source") || !rows.some((r) => isDataSource(r.source))) return columns;
  return [...columns, SOURCE_COLUMN];
}

/** A cell of a live table: the row's value, or the live one for its key (merge.liveKeyOf), flashing on change. */
function LiveCell({ col, row, flowing }: { col: ColumnDef; row: ReportRow; flowing: boolean }) {
  const key = liveKeyOf(row, col.key);
  const f = useLiveCell(key);
  const v = f ? liveField(f, col.key) : undefined;
  if (!key) return <Cell col={col} row={row} />;
  const live = v !== undefined;   // null: the engine cleared it (shown as missing, not the row's stale value)
  return <Flash value={live ? v : row[col.key]} active={flowing && live}><Cell col={col} row={live ? { ...row, [col.key]: v } : row} /></Flash>;
}

export function Cell({ col, row }: { col: ColumnDef; row: ReportRow }) {
  const money = rowMoney(useMoney(), row);
  const v = row[col.key];
  if (col.key === "source" && isDataSource(v)) return <SourceBadge source={v} delayed={row.delayed === true} />;
  if (isMissing(v)) return <NullValue hint={col.description ? `${col.label}: not available. ${col.description}` : undefined} />;
  switch (col.fmt) {
    case "symbol":
      return <Link className="sym-link" to={`/s/${encodeURIComponent(String(v))}`} onClick={(e) => e.stopPropagation()}>{String(v)}</Link>;
    case "osi": {
      const s = typeof row.symbol === "string" ? row.symbol : null;
      const text = fmt(v, "osi");
      return s ? <Link to={`/s/${encodeURIComponent(s)}/contract/${encodeURIComponent(String(v))}`} onClick={(e) => e.stopPropagation()}>{text}</Link> : <>{text}</>;
    }
    case "badge":
      return <span className={`badge ${badgeTone(v)}`}>{String(v)}</span>;
    case "halt":
      return <HaltedBadge halted={v === true} />;
    case "pct_signed":
      return <span className={signClass(v)}>{fmt(v, col.fmt)}</span>;
    case "zscore":
      return <span className={ivhvZClass(v)}>{fmt(v, col.fmt)}</span>;
    default:
      return <>{fmt(v, col.fmt, money)}</>;
  }
}

function FilterEditor({ col, rows, filter, onChange }: { col: ColumnDef; rows: ReportRow[]; filter: ColumnFilter | undefined; onChange: (f: ColumnFilter | null) => void }) {
  const numeric = isNumericFmt(col.fmt);
  const distinct = useMemo(() => {
    if (numeric) return null;
    const set = new Set<string>();
    for (const r of rows) {
      set.add(isMissing(r[col.key]) ? "" : String(r[col.key]));
      if (set.size > LOW_CARDINALITY) return null;
    }
    return [...set].sort();
  }, [rows, col.key, numeric]);
  const sc = displayScale(col.fmt);
  const f = filter ?? {};
  const num = (s: string): number | null => (s.trim() === "" || !Number.isFinite(Number(s)) ? null : Number(s) / sc);
  const shown = (n: number | null | undefined) => (n == null ? "" : String(+(n * sc).toFixed(6)));

  return (
    <div className="filter-editor">
      <div className="filter-title">{col.label}{sc !== 1 && <small> (in %)</small>}</div>
      {numeric && (
        <div className="filter-range">
          <input type="number" placeholder="min" aria-label={`${col.label} minimum`} defaultValue={shown(f.min)}
            onChange={(e) => onChange({ ...f, min: num(e.target.value) })} autoFocus />
          <span>to</span>
          <input type="number" placeholder="max" aria-label={`${col.label} maximum`} defaultValue={shown(f.max)}
            onChange={(e) => onChange({ ...f, max: num(e.target.value) })} />
        </div>
      )}
      {!numeric && distinct && (
        <div className="filter-values">
          {distinct.map((d) => {
            const on = f.values?.includes(d) ?? false;
            return (
              <label key={d}>
                <input type="checkbox" checked={on} onChange={() => {
                  const cur = new Set(f.values ?? []);
                  if (on) cur.delete(d); else cur.add(d);
                  onChange({ ...f, values: cur.size ? [...cur] : null });
                }} />
                {d === "" ? <em>(empty)</em> : col.fmt === "bool" ? fmt(d === "true", "bool") : d}
              </label>
            );
          })}
        </div>
      )}
      {!numeric && !distinct && (
        <input type="search" placeholder="contains…" aria-label={`${col.label} contains`} defaultValue={f.text ?? ""} autoFocus
          onChange={(e) => onChange({ ...f, text: e.target.value || null })} />
      )}
      <div className="filter-foot"><button className="btn btn-sm btn-ghost" onClick={() => onChange(null)}>Clear</button></div>
    </div>
  );
}

function ColumnsMenu({ columns, hidden, empty, onChange }: { columns: ColumnDef[]; hidden: string[]; empty: Set<string>; onChange: (h: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  const groups = useMemo(() => {
    const m = new Map<string, ColumnDef[]>();
    for (const c of columns) {
      const g = c.group ?? "General";
      m.set(g, [...(m.get(g) ?? []), c]);
    }
    return [...m.entries()];
  }, [columns]);
  const hiddenSet = new Set(hidden);
  const setGroup = (cols: ColumnDef[], visible: boolean) => {
    const next = new Set(hidden);
    for (const c of cols) { if (visible) next.delete(c.key); else next.add(c.key); }
    onChange([...next]);
  };
  return (
    <div className="pop-anchor">
      <button className="btn btn-sm" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        Columns{hidden.length ? ` (${columns.length - hidden.length}/${columns.length})` : ""}
      </button>
      <Popover open={open} onClose={close} align="right">
        <div className="columns-menu">
          {groups.map(([g, cols]) => {
            const vis = cols.filter((c) => !hiddenSet.has(c.key)).length;
            return (
              <fieldset key={g}>
                <legend>
                  <label>
                    <input type="checkbox" checked={vis === cols.length} ref={(el) => { if (el) el.indeterminate = vis > 0 && vis < cols.length; }}
                      onChange={() => setGroup(cols, vis < cols.length)} />
                    {g}
                  </label>
                </legend>
                {cols.map((c) => (
                  <label key={c.key} title={c.description}>
                    <input type="checkbox" checked={!hiddenSet.has(c.key)} onChange={() => setGroup([c], hiddenSet.has(c.key))} />
                    {c.label}{empty.has(c.key) && <small className="muted"> (no data)</small>}
                  </label>
                ))}
              </fieldset>
            );
          })}
          <div className="filter-foot"><button className="btn btn-sm btn-ghost" onClick={() => onChange([])}>Show all</button></div>
        </div>
      </Popover>
    </div>
  );
}

export function DataTable(props: DataTableProps) {
  const { rows, minimal = false, csvName, toolbar, maxHeight, emptyText = "No rows match the filters.", emptyState, renderCell, rowClass } = props;
  const navigate = useNavigate();
  const columns = useMemo(() => withSourceColumn(props.columns, rows), [props.columns, rows]);
  const [inner, setInner] = useTabState<TableState>(props.stateKey ? `table.${props.stateKey}` : null, () => initialTableState(columns, props.defaultSort));
  const state = props.state ?? inner;
  const setState = useCallback((s: TableState) => { if (props.onStateChange) props.onStateChange(s); else setInner(s); }, [props]);
  const [openFilter, setOpenFilter] = useState<string | null>(null);
  const closeFilter = useCallback(() => setOpenFilter(null), []);
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(props.pageSize ?? 100);

  const view = useMemo(() => applyTable(rows, state), [rows, state]);
  useEffect(() => setPage(0), [state.filters, state.sort]);
  // New rows (a re-run) keep the page unless it no longer exists.
  useEffect(() => setPage((p) => Math.min(p, Math.max(0, Math.ceil(view.length / pageSize) - 1))), [view.length, pageSize]);

  const hiddenSet = useMemo(() => new Set(state.hidden), [state.hidden]);
  // Columns without a value in any row are hidden by default (a toggle brings them back); never one with data.
  const empty = useMemo(() => emptyColumnKeys(columns, rows), [columns, rows]);
  const [showEmpty, setShowEmpty] = useState(false);
  const emptyShown = columns.filter((c) => empty.has(c.key) && !hiddenSet.has(c.key));
  const visible = useMemo(() => columns.filter((c) => !hiddenSet.has(c.key) && (showEmpty || !empty.has(c.key))), [columns, hiddenSet, showEmpty, empty]);
  const emptyLabels = emptyShown.map((c) => c.label).join(", ");
  const pages = Math.max(1, Math.ceil(view.length / pageSize));
  const pageRows = minimal ? view : view.slice(page * pageSize, page * pageSize + pageSize);
  useViewTable(props.view?.requests, { ...state, ...(props.view?.symbols ? { symbols: props.view.symbols } : {}) },
    minimal ? { offset: 0, limit: Math.min(5000, Math.max(1, view.length)), total: view.length } : { offset: page * pageSize, limit: pageSize, total: view.length });
  const activeFilters = columns.filter((c) => filterActive(state.filters[c.key]));
  const liveRows = useMemo(() => (props.live ? rowKeys(pageRows) : null), [props.live, pageRows]);
  useLive(liveRows);
  const flowing = isFlowing(useLiveStatus());
  const money = useMoney();
  const mixed = useMemo(() => mixedCurrencies(rows), [rows]);

  const rowLink = props.rowLink === false ? null : props.rowLink ?? symbolRowLink;

  const toggleSort = (key: string) => {
    const cur = state.sort;
    const sort: SortState | null = !cur || cur.key !== key ? { key, dir: "desc" } : cur.dir === "desc" ? { key, dir: "asc" } : null;
    setState({ ...state, sort });
  };
  const setFilter = (key: string, f: ColumnFilter | null) => {
    const filters = { ...state.filters };
    if (f && filterActive(f)) filters[key] = f; else delete filters[key];
    setState({ ...state, filters });
  };
  const exportCsv = () => downloadText(`${csvName ?? "table"}.csv`, toCsv(visible, view));

  const onRow = (r: ReportRow, e: MouseEvent) => {
    if ((e.target as HTMLElement).closest("a,button,input,select")) return;
    if (props.onRowClick) { props.onRowClick(r); return; }
    const to = rowLink?.(r);
    if (typeof to === "string") navigate(to);
    else if (to) navigate(to.to, { state: to.state });
  };
  /** A row is clickable when it has somewhere to go. */
  const rowTarget = (r: ReportRow): { clickable: boolean; title?: string } => {
    if (props.onRowClick) return { clickable: true };
    const t = rowLink?.(r);
    return { clickable: Boolean(t), title: t && typeof t === "object" ? t.title : undefined };
  };

  return (
    <MoneyScope currency={money.currency} explicit={money.explicit || mixed}>
    <div className="datatable">
      {!minimal && (
        <div className="dt-toolbar">
          <div className="dt-toolbar-left">
            {toolbar}
            <span className="dt-count">{view.length === rows.length ? `${rows.length.toLocaleString()} rows` : `${view.length.toLocaleString()} of ${rows.length.toLocaleString()} rows`}</span>
          </div>
          <div className="dt-toolbar-right">
            {emptyShown.length > 0 && (
              <label className="check-inline small" title={`No row has a value in: ${emptyLabels}`}>
                <input type="checkbox" checked={showEmpty} onChange={(e) => setShowEmpty(e.target.checked)} />
                Show empty columns ({emptyShown.length})
              </label>
            )}
            <ColumnsMenu columns={columns} hidden={state.hidden} empty={empty} onChange={(hidden) => setState({ ...state, hidden })} />
            <button className="btn btn-sm" onClick={exportCsv} disabled={!view.length} title="Download the filtered rows as CSV">CSV</button>
          </div>
        </div>
      )}
      {activeFilters.length > 0 && (
        <div className="dt-chips">
          {activeFilters.map((c) => (
            <button key={c.key} className="chip" onClick={() => setFilter(c.key, null)} title="Remove filter">{filterSummary(c, state.filters[c.key])} ×</button>
          ))}
          <button className="btn btn-sm btn-ghost" onClick={() => setState({ ...state, filters: {} })}>Clear filters</button>
        </div>
      )}
      <div className="dt-scroll" style={maxHeight !== undefined ? { maxHeight } : undefined}>
        <table className="dt">
          <thead>
            <tr>
              {visible.map((c) => {
                const sorted = state.sort?.key === c.key ? state.sort.dir : null;
                const numeric = isNumericFmt(c.fmt);
                return (
                  <th key={c.key} className={numeric ? "num" : undefined} title={c.description} aria-sort={sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : undefined}>
                    <div className="th-inner">
                      <button className="th-sort" onClick={() => toggleSort(c.key)}>
                        {c.label}<span className="sort-ind">{sorted === "asc" ? "▲" : sorted === "desc" ? "▼" : ""}</span>
                      </button>
                      {!minimal && (
                        <span className="pop-anchor">
                          <button className={`th-filter ${filterActive(state.filters[c.key]) ? "on" : ""}`} aria-label={`Filter ${c.label}`}
                            onClick={() => setOpenFilter(openFilter === c.key ? null : c.key)}>
                            <svg viewBox="0 0 16 16" width="11" height="11" aria-hidden="true"><path d="M1.5 2h13l-5 6.2V13l-3 1.5V8.2z" fill="currentColor" /></svg>
                          </button>
                          <Popover open={openFilter === c.key} onClose={closeFilter} align={numeric ? "right" : "left"}>
                            <FilterEditor col={c} rows={rows} filter={state.filters[c.key]} onChange={(f) => setFilter(c.key, f)} />
                          </Popover>
                        </span>
                      )}
                    </div>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {pageRows.map((r, i) => { const target = rowTarget(r); return (
              <tr key={i} className={`${target.clickable ? "clickable" : ""} ${rowClass?.(r) ?? ""}`} title={target.title} onClick={(e) => onRow(r, e)}>
                {visible.map((c, ci) => {
                  const custom = renderCell?.(c, r);
                  return (
                    <td key={c.key} className={isNumericFmt(c.fmt) ? "num" : c.fmt === "text" && String(r[c.key] ?? "").length > LONG_TEXT ? "wrap-cell" : undefined}>
                      {custom !== undefined ? custom : props.live ? <LiveCell col={c} row={r} flowing={flowing} /> : <Cell col={c} row={r} />}
                      {ci === 0 && r.pricing === "model" && <> <ModelBadge /></>}
                    </td>
                  );
                })}
              </tr>
            ); })}
            {!pageRows.length && (
              <tr><td colSpan={Math.max(1, visible.length)} className="dt-empty">{rows.length ? emptyText : emptyState ?? "No rows returned."}</td></tr>
            )}
          </tbody>
        </table>
      </div>
      {minimal && emptyShown.length > 0 && <div className="dt-foot muted small">No data yet: {emptyLabels}.</div>}
      {!minimal && view.length > pageSize && (
        <div className="dt-pager">
          <button className="btn btn-sm" disabled={page === 0} onClick={() => setPage(0)} aria-label="First page">«</button>
          <button className="btn btn-sm" disabled={page === 0} onClick={() => setPage(page - 1)} aria-label="Previous page">‹</button>
          <span>Page {page + 1} / {pages}</span>
          <button className="btn btn-sm" disabled={page >= pages - 1} onClick={() => setPage(page + 1)} aria-label="Next page">›</button>
          <button className="btn btn-sm" disabled={page >= pages - 1} onClick={() => setPage(pages - 1)} aria-label="Last page">»</button>
          <select value={pageSize} onChange={(e) => setPageSize(Number(e.target.value))} aria-label="Rows per page">
            {PAGE_SIZES.map((n) => <option key={n} value={n}>{n} / page</option>)}
          </select>
        </div>
      )}
    </div>
    </MoneyScope>
  );
}

/** Columns for ReportRow[] that arrive without ColumnDefs (types.ts gives none for some payloads). */
export function inferColumns(rows: ReportRow[], preferred?: ColumnDef[]): ColumnDef[] {
  if (!rows.length) return preferred ?? [];
  const keys = Object.keys(rows[0]).filter((k) => k !== "pricing");
  const byKey = new Map((preferred ?? []).map((c) => [c.key, c]));
  const sample = (k: string) => rows.find((r) => !isMissing(r[k]))?.[k] ?? null;
  return keys.map((k) => byKey.get(k) ?? { key: k, label: humanize(k), fmt: guessFmt(k, sample(k)) });
}


function guessFmt(key: string, v: unknown): ColumnDef["fmt"] {
  const k = key.toLowerCase();
  if (k === "symbol") return "symbol";
  if (k === "osi") return "osi";
  if (/date$|^date|expiry/.test(k)) return "date";
  if (typeof v === "boolean") return "bool";
  if (typeof v !== "number") return "text";
  if (/^iv|^hv|_iv$|_hv$|vol30|^atm_iv/.test(k) && !/rank|ratio|volume|percentile/.test(k)) return "vol";
  if (/chg|change|ret|return|move|drift|perf/.test(k)) return "pct_signed";
  if (/pct|rank|percentile|yield|_pct$/.test(k)) return "pct";
  if (/ratio/.test(k)) return "ratio";
  if (/market_cap|premium|mkt_cap/.test(k)) return "bigmoney";
  if (/price|close|open|high|low|bid|ask|mid|last|straddle|strike/.test(k)) return "money";
  if (/volume|oi|count|days|^n$/.test(k)) return "int";
  return "num";
}
