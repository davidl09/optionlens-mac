// IPC handlers for the preload API (electron/shared/api.ts). Only frames served from app://optionlens may
// call them; every argument from the renderer is validated here.
import { ipcMain, type IpcMainInvokeEvent } from "electron";
import { parseIntradayRequest } from "../bridge/intraday";
import { IPC, JOB_KINDS, type AppSettings, type BridgeStatus, type EngineStatus, type ExpiryRefresh, type IntradayRequest, type IntradayResult, type JobKind, type LoginItemStatus, type McpSetup, type RefreshResult, type Result, type UpdateStatus } from "../shared/api";
import { APP_ORIGIN } from "./protocol";

export interface IpcBackend {
  engine(): EngineStatus;
  restartEngine(): Promise<void>;
  importData(): Promise<Result | { ok: false; cancelled: true }>;
  settings(): AppSettings;
  saveSettings(s: unknown): Result;
  loginItemStatus(): LoginItemStatus;
  bridgeStatus(): BridgeStatus;
  refreshSymbol(symbol: string, expiry?: ExpiryRefresh): Promise<RefreshResult>;
  cancelRefresh(symbol: string, expiry?: string): void;
  intradayBars(req: IntradayRequest): Promise<IntradayResult>;
  cancelJobs(kind?: JobKind): void;
  updateStatus(): UpdateStatus;
  checkForUpdates(): Promise<void>;
  installUpdate(): Promise<Result>;
  dismissUpdateNotice(): void;
  mcpSetup(): McpSetup;
}

const SYMBOL_RE = /^[A-Za-z0-9.^_-]{1,15}$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

/** An optional expiry argument: undefined, a YYYY-MM-DD, or (refreshSymbol) {expiry, moneyness in (0, 1)}; null = invalid. */
function expiryArg(v: unknown): string | undefined | null {
  return v === undefined ? undefined : typeof v === "string" && DATE_RE.test(v) ? v : null;
}
export function expiryRefreshArg(v: unknown): ExpiryRefresh | undefined | null {
  if (v === undefined) return undefined;
  if (typeof v !== "object" || v === null) return null;
  const { expiry, moneyness } = v as Record<string, unknown>;
  return typeof expiry === "string" && DATE_RE.test(expiry) && typeof moneyness === "number" && moneyness > 0 && moneyness < 1
    ? { expiry, moneyness } : null;
}

function trusted(e: IpcMainInvokeEvent): boolean {
  return (e.senderFrame?.url ?? "").startsWith(`${APP_ORIGIN}/`);
}

export function registerIpc(b: IpcBackend): void {
  const handle = (channel: string, fn: (...args: unknown[]) => unknown) => {
    ipcMain.handle(channel, (e, ...args: unknown[]) => {
      if (!trusted(e)) throw new Error("untrusted sender");
      return fn(...args);
    });
  };
  handle(IPC.engine, () => b.engine());
  handle(IPC.restartEngine, () => b.restartEngine());
  handle(IPC.importData, () => b.importData());
  handle(IPC.settings, () => b.settings());
  handle(IPC.saveSettings, (s) => b.saveSettings(s));
  handle(IPC.loginItemStatus, () => b.loginItemStatus());
  handle(IPC.bridgeStatus, () => b.bridgeStatus());
  handle(IPC.refreshSymbol, (sym, exp) => {
    if (typeof sym !== "string" || !SYMBOL_RE.test(sym)) return { status: "failed", message: "invalid symbol" } satisfies RefreshResult;
    const expiry = expiryRefreshArg(exp);
    if (expiry === null) return { status: "failed", message: "invalid expiry" } satisfies RefreshResult;
    return b.refreshSymbol(sym, expiry);
  });
  handle(IPC.cancelRefresh, (sym, exp) => {
    const expiry = expiryArg(exp);
    if (typeof sym !== "string" || !SYMBOL_RE.test(sym) || expiry === null) throw new Error("invalid symbol");
    b.cancelRefresh(sym, expiry);
  });
  handle(IPC.intradayBars, (req) => {
    const r = parseIntradayRequest(req);
    return r ? b.intradayBars(r) : ({ status: "failed", message: "invalid request" } satisfies IntradayResult);
  });
  handle(IPC.updateStatus, () => b.updateStatus());
  handle(IPC.checkForUpdates, () => b.checkForUpdates());
  handle(IPC.installUpdate, () => b.installUpdate());
  handle(IPC.dismissUpdateNotice, () => b.dismissUpdateNotice());
  handle(IPC.mcpSetup, () => b.mcpSetup());
  handle(IPC.cancelJobs, (kind) => {
    if (kind !== undefined && !(JOB_KINDS as readonly unknown[]).includes(kind)) throw new Error("invalid job kind");
    b.cancelJobs(kind as JobKind | undefined);
  });
}
