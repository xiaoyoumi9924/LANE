/**
 * Swift WKWebView 原生桥统一封装
 * 严格对齐 macOS/ProxyPanel.swift、SystemProxy.swift、ServiceManager.swift、AppUpdater.swift
 */

export type ThemePref = 'auto' | 'light' | 'dark';

export interface DesktopPreferences {
  theme: ThemePref;
  pinned: boolean;
  launchAtLogin: boolean;
}

export interface DesktopAppSummaryItem {
  label: string;
  selected: string;
  status: string;
}

export interface DesktopSummary {
  sampledAt?: number;
  runtimeState?: string;
  mock: boolean;
  stale: boolean;
  direct: boolean;
  embedded: boolean;
  embeddedService: boolean;
  mixedPort: number;
  tunEnabled: boolean;
  proxyMode: string;
  consistent: number;
  total: number;
  apps: DesktopAppSummaryItem[];
  scenes: string[];
}

export interface NativeUpdaterProgress {
  phase?: 'checking' | 'downloading' | 'verifying' | 'extracting' | 'installing' | 'error' | string;
  percent?: number;
  message?: string;
  error?: string;
}

export interface NativeReply {
  ok?: boolean;
  enabled?: boolean;
  service?: string;
  owned?: boolean;
  otherPending?: boolean;
  snapshot?: string;
  host?: string;
  port?: number;
  installed?: boolean;
  running?: boolean;
  outdated?: boolean;
  tokenPresent?: boolean;
  version?: string;
  currentVersion?: string;
  latestVersion?: string;
  hasUpdate?: boolean;
  noRelease?: boolean;
  missingAsset?: boolean;
  downloadURL?: string;
  assetName?: string;
  sha256URL?: string;
  releaseURL?: string;
  releaseNotes?: string;
  message?: string;
  error?: string;
  cancelled?: boolean;
  [key: string]: unknown;
}

interface WebKitHandler {
  postMessage: (payload: Record<string, unknown>) => Promise<unknown> | void;
}

interface WebKitBridge {
  messageHandlers?: {
    desktop?: WebKitHandler;
    systemProxy?: WebKitHandler;
    service?: WebKitHandler;
    updater?: WebKitHandler;
  };
}

declare global {
  interface Window {
    webkit?: WebKitBridge;
    __panelDesktop?: {
      switchProxyMode?: (mode: string) => void;
      setPreferences?: (prefs: Partial<DesktopPreferences>) => void;
      refresh?: () => void;
      selectScene?: (name: string) => void;
      clashResult?: (requestID: number, outcome: string) => void;
      updaterProgress?: (payload: NativeUpdaterProgress) => void;
    };
    api?: (path: string, body?: Record<string, unknown>) => Promise<unknown>;
  }
}

export function isDesktopApp(): boolean {
  return Boolean(window.webkit?.messageHandlers?.desktop);
}

export function usesPanelPort(status: NativeReply, ports: Array<number | null | undefined>) {
  return status.owned === true && typeof status.host === 'string'
    && ['127.0.0.1', 'localhost', '::1', '[::1]'].includes(status.host.trim().toLowerCase())
    && typeof status.port === 'number' && status.port > 0 && ports.includes(status.port);
}

export function postDesktop(payload: Record<string, unknown>): boolean {
  const handler = window.webkit?.messageHandlers?.desktop;
  if (!handler) return false;
  try {
    handler.postMessage(payload);
    return true;
  } catch {
    return false;
  }
}

async function callNativeHandler(
  name: 'systemProxy' | 'service' | 'updater',
  payload: Record<string, unknown>,
): Promise<NativeReply> {
  const handler = window.webkit?.messageHandlers?.[name];
  if (!handler) {
    return {
      ok: false,
      error: '仅在 macOS 桌面应用内支持此原生系统操作。',
    };
  }
  try {
    const res = await handler.postMessage(payload);
    if (res && typeof res === 'object') {
      return res as NativeReply;
    }
    return { ok: false, error: '未收到桌面原生桥的确认回包。' };
  } catch (err) {
    return {
      ok: false,
      error: err instanceof Error ? err.message : String(err),
    };
  }
}

export const nativeBridge = {
  isDesktop: isDesktopApp,

  setTheme(value: ThemePref) {
    return postDesktop({ type: 'setTheme', value });
  },

  setPinned(enabled: boolean) {
    return postDesktop({ type: 'setPinned', enabled });
  },

  togglePin() {
    return postDesktop({ type: 'togglePin' });
  },

  setLaunchAtLogin(enabled: boolean) {
    return postDesktop({ type: 'setLaunchAtLogin', enabled });
  },

  pasteProxySubscription() {
    return postDesktop({ type: 'pasteProxySubscription' });
  },

  openNetworkSettings() {
    return postDesktop({ type: 'openNetworkSettings' });
  },

  reportStatus(summary: DesktopSummary) {
    return postDesktop({ type: 'status', ...summary });
  },

  systemProxy(body: Record<string, unknown>) {
    return callNativeHandler('systemProxy', body);
  },

  service(body: Record<string, unknown>) {
    return callNativeHandler('service', body);
  },

  updater(body: Record<string, unknown>) {
    return callNativeHandler('updater', body);
  },
};

export interface DesktopCallbackHandlers {
  onSwitchProxyMode?: (mode: string) => void;
  onPreferences?: (prefs: Partial<DesktopPreferences>) => void;
  onRefresh?: () => void;
  onSelectScene?: (name: string) => void;
  onUpdaterProgress?: (payload: NativeUpdaterProgress) => void;
}

export function registerDesktopCallbacks(handlers: DesktopCallbackHandlers) {
  window.__panelDesktop = {
    switchProxyMode(mode: string) {
      handlers.onSwitchProxyMode?.(mode);
    },
    setPreferences(prefs: Partial<DesktopPreferences>) {
      handlers.onPreferences?.(prefs);
    },
    refresh() {
      handlers.onRefresh?.();
    },
    selectScene(name: string) {
      handlers.onSelectScene?.(name);
    },
    clashResult() {
      // Reserved for legacy Clash Verge callback compatibility
    },
    updaterProgress(payload: NativeUpdaterProgress) {
      handlers.onUpdaterProgress?.(payload);
    },
  };
}
