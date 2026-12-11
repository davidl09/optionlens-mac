// Stock group: chart, price action, dividends.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import type { Bar, ColumnDef, IntradayBar, IntradayBars, IntradayInterval, PriceAction, ReportRow, TimeSpan } from "../../api/types";
import { useApi } from "../../api/useApi";
import { type CandleSeries, CandlesVolume, ChartMarker, dailySeries, type PriceOverlays, SMA_LENGTHS, type SmaLength, smasWithData } from "../../components/charts/Candles";
import { LineChart, LineSeries } from "../../components/charts/Charts";
import { usePalette } from "../../components/charts/EChart";
import { DataTable } from "../../components/DataTable";
import { StatGrid } from "../../components/StatGrid";
import { Async, Card, EmptyNotice, InfoBox, Segmented, SourceBadge } from "../../components/ui";
import { desktop } from "../../desktop";
import type { IntradayResult } from "../../../electron/shared/api";
import { barLabel, barTitle, CHART_RANGES, chartView, INTERVAL_LABEL, INTERVAL_MS, RANGE_INTERVALS, smaOf, type ChartView } from "../../lib/chartRange";
import { todayNY } from "../../lib/dates";
import { fmt } from "../../lib/format";
import { isFlowing, liveStore, useLive, useLiveInterval, useLiveQuote, useLiveStatus, useThrottled } from "../../live";
import { nextCandle, vwapValues, withLiveCandle, type LiveCandle } from "../../live/candles";
import { withLiveBar } from "../../live/merge";
import { useQueryValue, useSym } from "./shared";
import { useMoney } from "../../components/Money";
import { gapText, layoutGaps, spread, type GapLayout } from "../../lib/chartGaps";
import { offHours, SESSION_LABEL, sessionBands, sessionsShown } from "../../lib/sessionBands";
import { loadPref, savePref } from "../../lib/storage";
import { levelLabels, profileOverlay, type ProfileOverlay } from "../../lib/volumeProfile";
import { useTabQuery, useTabState } from "../../state/tabState";
import { type ChartWindow, optionsHoursIndices, sameWindow } from "../../lib/chartWindow";
import { flipBand, flipZoneText, gammaLevels } from "../../lib/dealer";
import { gexFilterParts, gexPanel, gexSettings } from "../../lib/gex";
import { noChainCode } from "./ChainRefresh";
import { useLiveGex } from "./liveGex";

/** The candles with today's bar following the live price (at most once a second; only while quotes flow). */
function LiveDailyCandles({ sym, bars, smas, markers, overlays }: { sym: string; bars: Bar[]; smas: SmaLength[]; markers: ChartMarker[]; overlays: PriceOverlays }) {
  useLive({ symbols: [sym] });
  const flowing = isFlowing(useLiveStatus());
  const patch = useThrottled(useLiveQuote(sym), 1000);
  const shown = useMemo(() => (flowing ? withLiveBar(bars, patch, todayNY()) : bars), [bars, patch, flowing]);
  const series = useMemo(() => dailySeries(shown, smas, markers), [shown, smas, markers]);
  return <CandlesVolume series={series} live {...overlays} />;
}

function DailyChart({ sym, range, smas, overlays }: { sym: string; range: string; smas: SmaLength[]; overlays: PriceOverlays }) {
  const bars = useApi(() => api.bars(sym, range), [sym, range]);
  const events = useApi(() => api.events(sym), [sym]);
  const markers = useMemo<ChartMarker[]>(() => (events.data?.items ?? [])
    .filter((e) => e.past && (e.kind === "earnings" || e.kind === "ex_dividend"))
    .map((e) => ({ date: e.date, kind: e.kind === "earnings" ? "E" : "D", label: `${e.date}: ${e.label}` })), [events.data]);
  return (
    <Async state={bars}>{(b) => {
      if (!b.length) return <EmptyNotice>No daily price history stored for {sym} yet (it is collected from Nasdaq every evening).</EmptyNotice>;
      const missing = smas.filter((n) => !smasWithData(b, [n]).length);
      return (
        <>
          <LiveDailyCandles sym={sym} bars={b} smas={smas} markers={markers} overlays={overlays} />
          <div className="legend-note small muted">
            <span className="dot e" /> E = earnings · <span className="dot d" /> D = ex-dividend · SMAs use the full stored price history
            {missing.length > 0 && <> · {missing.map((n) => `SMA ${n}`).join(", ")}: not enough stored history yet</>}
          </div>
        </>
      );
    }}</Async>
  );
}

/** Bridge requests in flight, by symbol, interval and spans: the chart and the volume profile asking for the same
 * missing bars share one request. */
const bridgeAsks = new Map<string, Promise<IntradayResult>>();

function askBridge(symbol: string, interval: IntradayInterval, spans: TimeSpan[]): Promise<IntradayResult> {
  const key = `${symbol}|${interval}|${JSON.stringify(spans)}`;
  let ask = bridgeAsks.get(key);
  if (!ask) {
    ask = desktop!.intradayBars({ symbol, interval, spans }).finally(() => bridgeAsks.delete(key));
    bridgeAsks.set(key, ask);
  }
  return ask;
}

/**
 * The intraday bars' missing spans from the IBKR bridge (desktop app only): asked once per series shown, then the
 * bars are reloaded. Returns the bridge's answer (null: not asked).
 */
function useBridgeFill(sym: string, data: { interval: IntradayInterval | "1d"; range: string; missing: TimeSpan[] } | null, reload: () => void): IntradayResult | "fetching" | null {
  const [state, setState] = useState<IntradayResult | "fetching" | null>(null);
  const asked = useRef(new Set<string>());
  const key = data ? `${sym}|${data.interval}|${data.range}` : null;
  useEffect(() => { setState(null); }, [key]);
  useEffect(() => {
    if (!desktop || !data || data.interval === "1d" || !key || !data.missing.length || asked.current.has(key)) return undefined;
    asked.current.add(key);
    let alive = true;
    setState("fetching");
    askBridge(sym, data.interval, data.missing).then((r) => {
      if (!alive) return;
      setState(r);
      if (r.status === "fetched" && r.bars > 0) reload();
    }, (e: unknown) => { if (alive) setState({ status: "failed", message: (e as Error).message }); });
    return () => { alive = false; };
  }, [sym, key, data, reload]);
  return state;
}

/**
 * The last bar following the live price while quotes flow (at most once a second; every session), and the engine's
 * live VWAP of the trade date over every session (`vwap_extended`, the chart's line; null when not flowing or unknown).
 * The live candles are kept in the live store per series, so a reload of the bars or a remount continues them (merged
 * with the loaded bars by start, live/candles.ts).
 */
function useLiveCandle(sym: string, bars: IntradayBar[], intervalMs: number): { bars: IntradayBar[]; vwap: number | null } {
  useLive({ symbols: [sym] });
  const flowing = isFlowing(useLiveStatus());
  const patch = useThrottled(useLiveQuote(sym), 1000);
  const series = `${sym}|${intervalMs}`;
  const [candle, setCandle] = useState<LiveCandle | null>(() => liveStore.candle(series));
  useEffect(() => setCandle(liveStore.candle(series)), [series]);
  useEffect(() => {
    if (!flowing || patch?.price == null) return;
    const at = patch.ts ? Date.parse(patch.ts) : Date.now();
    const next = nextCandle(liveStore.candle(series), { price: patch.price, volume: patch.volume ?? null, at, session: patch.session }, intervalMs, bars[bars.length - 1]);
    liveStore.keepCandle(series, next);
    setCandle(next);
  }, [patch, flowing, intervalMs, bars, series]);
  const shown = useMemo(() => withLiveCandle(bars, flowing ? candle : null), [bars, candle, flowing]);
  return { bars: shown, vwap: flowing ? patch?.vwap_extended ?? null : null };
}

/** The source's newest bar lags this much (s) and live-built bars follow it: say so. */
const LAG_NOTE_S = 120;

/** "VWAP" (from the source's VWAPs, and the live quote's), "VWAP (computed)" (typical price × volume of the bars). */
function vwapLabel(d: IntradayBars): string {
  return d.vwap_source === "computed" ? "VWAP (computed)" : "VWAP";
}

/** A bar's tooltip title: its time, and its session when outside regular hours. */
function barHeading(b: IntradayBar): string {
  const off = offHours(b.session);
  return off ? `${barTitle(b.ts)} · ${SESSION_LABEL[off]}` : barTitle(b.ts);
}

/** The bars as chart categories, with the engine's gaps as marked empty slots (lib/chartGaps.ts) and the sessions
 * outside regular hours as shaded bands (lib/sessionBands.ts). */
function intradaySeries(bars: IntradayBar[], range: IntradayBars["range"], smas: readonly SmaLength[], vwap: { label: string; values: (number | null)[] } | null, layout: GapLayout): CandleSeries {
  const { slots, bands } = layout;
  return {
    labels: slots.map((s) => barLabel("bar" in s ? bars[s.bar].ts : s.ts, range)),
    titles: slots.map((s) => ("bar" in s ? barHeading(bars[s.bar]) : bands[s.gap].text)),
    times: slots.map((s) => ("bar" in s ? bars[s.bar].ts : s.ts)),
    bars: spread(slots, bars),
    smas: smas.filter((n) => bars.length >= n).map((n) => ({ label: `SMA ${n} (bars)`, length: n, values: spread(slots, smaOf(bars, n)) })),
    markers: [], lines: vwap && vwap.values.some((v) => v !== null) ? [{ ...vwap, values: spread(slots, vwap.values) }] : [],
    gaps: bands.map((b) => ({ from: b.from, to: b.to, label: b.short })),
    sessions: sessionBands(slots, bars),
  };
}

function IntradayBody({ sym, d, smas, vwap, fill, overlays, hours }: { sym: string; d: IntradayBars; smas: SmaLength[]; vwap: boolean; fill: IntradayResult | "fetching" | null; overlays: PriceOverlays; hours: OptionsHours }) {
  const live = useLiveCandle(sym, d.bars, INTERVAL_MS[d.interval]);
  const shown = live.bars;
  const liveBuilt = (d.lag_s ?? 0) > LAG_NOTE_S && (d.sources.includes("live") || shown.length > d.bars.length);
  const liveVwap = live.vwap;
  const layout = useMemo(() => {
    const ms = INTERVAL_MS[d.interval];
    return layoutGaps(shown, d.gaps ?? [], ms, (g) => gapText(g, d, ms));
  }, [shown, d]);
  const series = useMemo(() => intradaySeries(shown, d.range, smas, vwap ? { label: vwapLabel(d), values: vwapValues(shown, liveVwap, d.trade_date_end) } : null, layout), [shown, d, smas, vwap, liveVwap, layout]);
  const pinned = useMemo(() => (hours.on ? optionsHoursIndices(series.times) : null), [hours.on, series.times]);
  const short = smas.filter((n) => shown.length < n);
  const off = sessionsShown(shown);
  const bridge = fill === "fetching" ? "Fetching the missing bars from IBKR…"
    : fill && fill.status !== "fetched" ? `IBKR: ${fill.message}` : null;
  return (
    <>
      {d.bars.length > 0 ? <CandlesVolume series={series} live {...overlays} pinned={pinned} onUnpin={hours.off} key={`${d.range}|${d.interval}`} />
        : <EmptyNotice>{bridge ?? `No ${d.interval} bars stored for ${sym} in this range yet${d.problem ? ` (${d.problem})` : ""}. They come from Questrade (Settings → Data sources) or, in the desktop app, from the IBKR bridge.`}</EmptyNotice>}
      <div className="legend-note small muted">
        Times in New York (ET) · {off.length ? <span className="session-note">every session: {off.map((k) => SESSION_LABEL[k].toLowerCase()).join(", ")} shaded</span> : "regular hours (no bars outside them)"} · {off.includes("overnight") ? "closed hours and weekend gaps collapsed" : "overnight and weekend gaps collapsed"}
        {d.sources.length > 0 && <> · Source {d.sources.map((s) => <SourceBadge key={s} source={s} />)}{d.delayed && <SourceBadge source={null} delayed />}</>}
        {layout.bands.map((b) => <span key={b.from}> · <span className="gap-note">{b.text}</span></span>)}
        {liveBuilt && <> · <span className="live-built" title={`The source's newest bar ended ${Math.round((d.lag_s ?? 0) / 60)} min ago; the minutes since are built from live quotes until its own bars arrive`}>latest minutes built from live quotes</span></>}
        {smas.length > 0 && <> · SMAs over the loaded bars</>}
        {series.lines?.length ? <> · VWAP computed from the bars (typical price × volume) over every session of the trading day from its first</> : null}
        {short.length > 0 && <> · {short.map((n) => `SMA ${n}`).join(", ")}: fewer than {short[0]} bars loaded</>}
        {d.bars.length > 0 && bridge && <> · {bridge}</>}
        {d.bars.length > 0 && d.problem && !bridge && d.missing.length > 0 && <> · Some bars missing ({d.problem})</>}
      </div>
    </>
  );
}

/** How often the intraday bars are reloaded while live quotes flow and the window is visible. */
const BARS_RELOAD_MS = 60_000;

/** The 1D chart held on today's options hours (09:30–16:00 ET), following new bars; off once the user zooms. */
interface OptionsHours { on: boolean; off: () => void }

function IntradayChart({ sym, view, smas, vwap, overlays, hours }: {
  sym: string; view: Extract<ChartView, { kind: "intraday" }>; smas: SmaLength[]; vwap: boolean; overlays: PriceOverlays; hours: OptionsHours;
}) {
  const st = useApi(() => api.intradayBars(sym, view.interval, view.range), [sym, view.interval, view.range]);
  const fill = useBridgeFill(sym, st.data, st.reload);
  useLiveInterval(st.reload, BARS_RELOAD_MS);   // settled source bars replace the live-built ones
  return <Async state={st}>{(d) => <IntradayBody sym={sym} d={d} smas={smas} vwap={vwap} fill={fill} overlays={overlays} hours={hours} />}</Async>;
}

/** The volume profile of the range shown, or of its `window` in view (while `on`): reloaded with the bars' cadence,
 * its missing intraday spans asked from the IBKR bridge like the chart's. While a new window loads, the last profile
 * stays. */
function useVolumeProfile(sym: string, range: string, on: boolean, window: ChartWindow | null) {
  const { start = null, end = null } = window ?? {};
  const st = useApi(on ? () => api.volumeProfile(sym, range, { start, end }) : null, [sym, range, on, start, end]);
  const data = on && st.data?.range === range ? st.data : null;
  const fill = useBridgeFill(sym, data, st.reload);
  useLiveInterval(on ? st.reload : () => undefined, BARS_RELOAD_MS);
  return { data, error: on ? st.error : null, fill, windowed: window !== null };
}

/** A profile's first / last bar: a time (ET) for intraday bars, a date for daily ones. */
const profileEdge = (v: string | null, daily: boolean) => (v === null ? "…" : daily ? v.slice(0, 10) : barTitle(v));

/** What the profile is built from and its levels (the chart draws them; this says so in words). */
function ProfileNote({ data, error, fill, windowed, overlay: o }: ReturnType<typeof useVolumeProfile> & { overlay: ProfileOverlay | null }) {
  if (error) return <div className="legend-note small muted">Volume profile unavailable: {error.message}</div>;
  if (!data) return null;
  const from = data.approximate ? "daily bars (approximate: each day's volume spread over its range)" : `${data.interval} bars${data.extended ? " of every session" : ""}`;
  const inView = windowed ? ` in view (${profileEdge(data.start, data.approximate)} – ${profileEdge(data.end, data.approximate)})` : "";
  if (!o) {
    const why = fill === "fetching" ? "fetching the missing bars from IBKR…" : `no ${data.interval} bars with volume stored for this ${windowed ? "window" : "range"} yet`;
    return <div className="legend-note small muted profile-note">Volume profile: {why}</div>;
  }
  return (
    <div className="legend-note small muted profile-note">
      Volume profile from {from}{inView} · {levelLabels(o).poc} · value area {fmt(o.val, "num2")}–{fmt(o.vah, "num2")} ({fmt(data.value_area_share, "pct")} of volume) ·
      {" "}green/red = volume of bars closing up/down (a buy/sell proxy)
    </div>
  );
}

/** The gamma overlays' data (while either is on): the Gamma exposure tab's settings for this symbol if it has been
 * opened (its remembered query), else that tab's defaults; live like the tab. */
function useChartGex(sym: string, on: boolean) {
  const query = useTabQuery("gex");
  const settings = useMemo(() => gexSettings(query), [query]);
  return { st: useLiveGex(sym, on ? settings : null), settings };
}

/** What the gamma overlays show, or why they show nothing (no chain: a short note in place of the tab's notice). */
function GammaNote({ sym, st, settings }: { sym: string } & ReturnType<typeof useChartGex>) {
  if (st.error) {
    const code = noChainCode(st.error);
    const why = code === "no_options" ? `no listed options for ${sym}` : code === "no_chain" ? `no option chain stored for ${sym} yet` : `unavailable (${st.error.message})`;
    return <div className="legend-note small muted gamma-note">Gamma exposure: {why}</div>;
  }
  const g = st.data;
  if (!g) return null;
  const [expiries, strikes, walls, model] = gexFilterParts(settings, g.selected_expiries);
  const zone = flipZoneText(flipBand(g.transition_zone));
  return (
    <div className="legend-note small muted gamma-note">
      Gamma exposure ({[expiries, strikes, walls, ...(settings.sign_model === "naive" ? [] : [model])].join(" · ")}, as on the Gamma exposure tab)
      {g.strikes.length ? " · bars right = call GEX, left = put GEX, the longest = the largest in view" : " · no open interest within this strike range"}
      {" "}· {gammaLevels(g).map((l) => l.label).join(" · ") || "no walls or flip"}{zone ? ` · ${zone.toLowerCase()} (shaded)` : ""}
    </div>
  );
}

const PROFILE_PREF = "chart.volumeProfile";

export function ChartTab() {
  const sym = useSym();
  const [rangeQ, setRange] = useQueryValue("range", "1y");
  const [intervalQ, setIntervalQ] = useQueryValue("interval", null);
  const view = chartView(rangeQ, intervalQ);
  const [smas, setSmas] = useTabState<SmaLength[]>("smas", [50, 200]);
  const [vwapOn, setVwapOn] = useTabState("vwap", true);
  const [gexOn, setGexOn] = useTabState("gex", false);
  const [levelsOn, setLevelsOn] = useTabState("gammaLevels", false);
  const [hoursOn, setHoursOn] = useTabState("optionsHours", false);
  const hours = useMemo<OptionsHours>(() => ({ on: hoursOn, off: () => setHoursOn(false) }), [hoursOn, setHoursOn]);
  const [profileOn, setProfileOn] = useState(() => loadPref(PROFILE_PREF) === "1");
  const toggleProfile = () => setProfileOn((on) => { savePref(PROFILE_PREF, on ? "0" : "1"); return !on; });
  const offered = RANGE_INTERVALS[view.range];
  const interval = view.kind === "daily" ? "1d" : view.interval;
  // the window in view, for the chart it was reported by (a new range / interval starts unzoomed)
  const chartKey = `${view.range}|${interval}`;
  const [inView, setInView] = useState<{ key: string; w: ChartWindow | null }>({ key: chartKey, w: null });
  const shownWindow = inView.key === chartKey ? inView.w : null;
  const onWindow = useCallback((w: ChartWindow | null) => setInView((v) => (v.key === chartKey && sameWindow(v.w, w) ? v : { key: chartKey, w })), [chartKey]);
  const prof = useVolumeProfile(sym, view.range, profileOn, shownWindow);
  const overlay = useMemo(() => (prof.data ? profileOverlay(prof.data) : null), [prof.data]);
  const gamma = useChartGex(sym, gexOn || levelsOn);
  const g = gamma.st.error ? null : gamma.st.data;
  const gex = useMemo(() => (gexOn && g ? gexPanel(g) : null), [gexOn, g]);
  const levels = useMemo(() => (levelsOn && g ? gammaLevels(g) : []), [levelsOn, g]);
  const band = useMemo(() => (levelsOn && g ? flipBand(g.transition_zone) : null), [levelsOn, g]);
  const overlays: PriceOverlays = { profile: overlay, gex, levels, flipBand: band, onWindow: profileOn ? onWindow : undefined };
  return (
    <Card title="Price chart" actions={
      <div className="toolbar">
        <Segmented label="Range" value={view.range} onChange={setRange} options={CHART_RANGES.map((r) => ({ value: r, label: r.toUpperCase() }))} />
        {offered.length > 1 && (
          <Segmented label="Interval" value={interval} onChange={(i) => setIntervalQ(i === offered[0] ? null : i)}
            options={offered.map((i) => ({ value: i, label: INTERVAL_LABEL[i], title: i === "1d" ? "Daily bars" : `${i} bars` }))} />
        )}
        <div className="toggle-chips">
          {SMA_LENGTHS.map((n) => (
            <label key={n} className={`chip ${smas.includes(n) ? "on" : ""}`}>
              <input type="checkbox" checked={smas.includes(n)} onChange={() => setSmas((s) => (s.includes(n) ? s.filter((x) => x !== n) : [...s, n].sort((a, b) => a - b)))} />
              SMA {n}{view.kind === "intraday" ? " (bars)" : ""}
            </label>
          ))}
          {view.kind === "intraday" && (
            <label className={`chip ${vwapOn ? "on" : ""}`} title="The trading day's volume-weighted average price over every session (overnight, pre-market, regular hours and after-hours), counted from its first session, as a dashed line. The header's VWAP (regular) is the regular session's only.">
              <input type="checkbox" checked={vwapOn} onChange={() => setVwapOn((on) => !on)} />VWAP
            </label>
          )}
          {view.kind === "intraday" && view.range === "1d" && (
            <label className={`chip ${hoursOn ? "on" : ""}`} title="Zoom to the options trading hours (09:30–16:00 ET) of the latest trading day and stay there as new bars arrive. Zooming or panning the chart turns it off.">
              <input type="checkbox" checked={hoursOn} onChange={() => setHoursOn((on) => !on)} />Options hours
            </label>
          )}
          <label className={`chip ${profileOn ? "on" : ""}`} title="Traded volume at each price over the part of the range in view, in a panel beside the price axis: point of control (POC, most volume) and the value area (VAH–VAL, 70% of the volume)">
            <input type="checkbox" checked={profileOn} onChange={toggleProfile} />Volume profile
          </label>
          <label className={`chip ${gexOn ? "on" : ""}`} title="Dealer gamma exposure by strike in a panel beside the price axis (call GEX right, put GEX left), with the Gamma exposure tab's settings">
            <input type="checkbox" checked={gexOn} onChange={() => setGexOn((on) => !on)} />Gamma exposure
          </label>
          <label className={`chip ${levelsOn ? "on" : ""}`} title="The call wall, put wall and gamma flip as lines across the price chart (when in its price range; tags at its edge otherwise), each wall labelled with its status and what lies beyond it, and the flips' transition zone shaded">
            <input type="checkbox" checked={levelsOn} onChange={() => setLevelsOn((on) => !on)} />Gamma levels
          </label>
        </div>
      </div>
    }>
      {view.kind === "daily" ? <DailyChart sym={sym} range={view.range} smas={smas} overlays={overlays} />
        : <IntradayChart sym={sym} view={view} smas={smas} vwap={vwapOn} overlays={overlays} hours={hours} />}
      {profileOn && <ProfileNote {...prof} overlay={overlay} />}
      {(gexOn || levelsOn) && <GammaNote sym={sym} {...gamma} />}
    </Card>
  );
}

const PA_COLUMNS: ColumnDef[] = [
  { key: "date", label: "Date", fmt: "date" },
  { key: "open", label: "Open", fmt: "money" },
  { key: "high", label: "High", fmt: "money" },
  { key: "low", label: "Low", fmt: "money" },
  { key: "close", label: "Close", fmt: "money" },
  { key: "change_pct", label: "% Chg", fmt: "pct_signed" },
  { key: "gap_pct", label: "Gap", fmt: "pct_signed" },
  { key: "range_pct", label: "Range", fmt: "pct" },
  { key: "volume", label: "Volume", fmt: "int" },
  { key: "rel_volume", label: "Rel vol", fmt: "ratio" },
];

function PriceActionBody({ pa, sym }: { pa: PriceAction; sym: string }) {
  const p = usePalette();
  const io = pa.intraday_overnight;
  const series = useMemo<LineSeries[]>(() => [
    { name: "Overnight (cum.)", data: io.series.map((x) => [x.date, x.cum_overnight]), color: p.series[6] },
    { name: "Intraday (cum.)", data: io.series.map((x) => [x.date, x.cum_intraday]), color: p.series[1] },
  ], [io.series, p]);
  const st = pa.stats;
  return (
    <div className="stack">
      <div className="grid-2">
        <Card title="Daily stats" subtitle={`${st.days} sessions`}>
          <StatGrid cols={3} items={[
            { label: "Avg |move|", value: st.avg_abs_move, fmt: "pct" },
            { label: "Daily stdev", value: st.stdev_daily, fmt: "pct" },
            { label: "Up days", value: st.up_day_pct, fmt: "pct" },
            { label: "Avg |gap|", value: st.avg_gap_abs, fmt: "pct" },
            { label: "Largest up", value: st.largest_up?.change_pct, fmt: "pct_signed", sub: st.largest_up?.date },
            { label: "Largest down", value: st.largest_down?.change_pct, fmt: "pct_signed", sub: st.largest_down?.date },
          ]} />
        </Card>
        <Card title="Intraday vs overnight">
          <StatGrid cols={3} items={[
            { label: "Avg overnight", value: io.avg_overnight, fmt: "pct_signed" },
            { label: "Avg intraday", value: io.avg_intraday, fmt: "pct_signed" },
            { label: "Overnight up", value: io.overnight_up_pct, fmt: "pct" },
            { label: "Cum. overnight", value: io.cum_overnight, fmt: "pct_signed" },
            { label: "Cum. intraday", value: io.cum_intraday, fmt: "pct_signed" },
            { label: "Intraday up", value: io.intraday_up_pct, fmt: "pct" },
          ]} />
        </Card>
      </div>
      <Card title="Cumulative overnight vs intraday return"><LineChart series={series} yFmt="pct_signed" height={240} /></Card>
      <Card title="Daily history">
        <DataTable stateKey="history" columns={PA_COLUMNS} rows={pa.rows as unknown as ReportRow[]} csvName={`${sym}-price-action`} rowLink={false} maxHeight={520} />
      </Card>
    </div>
  );
}

export function PriceActionTab() {
  const sym = useSym();
  const [range, setRange] = useQueryValue("range", "1y");
  const st = useApi(() => api.priceAction(sym, range ?? "1y"), [sym, range]);
  return (
    <div className="stack">
      <div className="toolbar"><Segmented label="Range" value={range ?? "1y"} onChange={setRange} options={["3m", "6m", "1y", "3y", "5y"].map((r) => ({ value: r, label: r.toUpperCase() }))} /></div>
      <Async state={st}>{(pa) => <PriceActionBody pa={pa} sym={sym} />}</Async>
    </div>
  );
}

const DIV_COLUMNS: ColumnDef[] = [
  { key: "ex_date", label: "Ex-date", fmt: "date" },
  { key: "amount", label: "Amount", fmt: "money" },
  { key: "kind", label: "Type", fmt: "badge" },
  { key: "declared_date", label: "Declared", fmt: "date" },
  { key: "record_date", label: "Record", fmt: "date" },
  { key: "pay_date", label: "Pay date", fmt: "date" },
  { key: "source", label: "Source", fmt: "text", description: "Nasdaq; IBKR adj. = derived from IBKR's dividend-adjusted closes (amounts in today's shares); Questrade = its current dividend" },
  { key: "discrepancy", label: "Sources differ", fmt: "bool", description: "Another source's amount for this ex-date differs by more than $0.01" },
];
const CAPTURE_COLUMNS: ColumnDef[] = [
  { key: "ex_date", label: "Ex-date", fmt: "date" },
  { key: "amount", label: "Dividend", fmt: "money" },
  { key: "pre_close", label: "Close before ex", fmt: "money" },
  { key: "ex_close", label: "Close on ex", fmt: "money" },
  { key: "price_return", label: "Price return", fmt: "pct_signed" },
  { key: "total_return", label: "Total return", fmt: "pct_signed" },
  { key: "recovery_days", label: "Recovery days", fmt: "int", description: "Trading days until close ≥ pre-ex close" },
];

export function DividendsTab() {
  const sym = useSym();
  const money = useMoney();
  const st = useApi(() => api.dividends(sym), [sym]);
  return (
    <Async state={st}>{(d) => (
      <div className="stack">
        {d.unavailable && <InfoBox title="Not available:">{d.unavailable}</InfoBox>}
        {!d.history.length && !d.unavailable && <InfoBox>No dividends stored for {sym} yet. They come from Nasdaq (US listings), from TMX Money (Canadian listings), from IBKR's dividend-adjusted price history (collected by the IBKR bridge in the desktop app) and from Questrade's daily symbol info; a symbol that pays none stays empty.</InfoBox>}
        {d.history.some((h) => h.discrepancy) && <InfoBox>Some ex-dates have amounts that differ between sources by more than $0.01 (marked below); the amount shown is Nasdaq's or TMX Money's, else IBKR's, else Questrade's.</InfoBox>}
        <Card title="Dividend profile">
          <StatGrid items={[
            { label: "Annual rate", value: d.annual_rate, fmt: "money" },
            { label: "Yield", value: d.yield, fmt: "pct" },
            { label: "Payments / yr", value: d.frequency, fmt: "int" },
            { label: "Growth 1y", value: d.growth_1y, fmt: "pct_signed" },
            { label: "CAGR 3y", value: d.growth_3y, fmt: "pct_signed" },
            { label: "CAGR 5y", value: d.growth_5y, fmt: "pct_signed" },
            { label: "Next ex-date", value: d.next?.ex_date, fmt: "date", sub: d.next ? `${fmt(d.next.amount, "money", money)} · in ${d.next.days}d` : undefined, hint: "No announced ex-date." },
          ]} />
        </Card>
        <Card title="Dividend capture" subtitle="Buy at close before ex-date, sell at close on ex-date">
          <StatGrid cols={4} items={[
            { label: "Ex-dates measured", value: d.capture_stats.count, fmt: "int", title: "Ex-dates in the capture table: those with a close on the day before and on the ex-date (the history below lists every payment)" },
            { label: "Avg total return", value: d.capture_stats.avg_total_return, fmt: "pct_signed" },
            { label: "Win rate", value: d.capture_stats.win_rate, fmt: "pct" },
            { label: "Avg recovery (days)", value: d.capture_stats.avg_recovery_days, fmt: "num" },
          ]} />
          <DataTable stateKey="capture" columns={CAPTURE_COLUMNS} rows={d.capture as unknown as ReportRow[]} csvName={`${sym}-dividend-capture`} rowLink={false} maxHeight={360} />
        </Card>
        <Card title="History">
          <DataTable stateKey="dividends" columns={DIV_COLUMNS} rows={d.history as unknown as ReportRow[]} csvName={`${sym}-dividends`} rowLink={false} maxHeight={420} />
        </Card>
      </div>
    )}</Async>
  );
}
