import type {
  AboutInfo,
  ChangeItem,
  ConnectionsResponse,
  CustomRuleItem,
  CustomRulesResponse,
  DirectServersResponse,
  DiscoveredApp,
  EmbeddedSettings,
  KernelLogsResponse,
  LanScope,
  NetTestIpResponse,
  NetTestLookupResponse,
  NetTestPrefs,
  NetTestSiteInput,
  NetTestSitesResponse,
  PanelState,
  PreviewResponse,
  ProxyMode,
  ProxyProviderItem,
  RulesResponse,
  SavedSceneItem,
  SubscriptionsResponse,
  TrackedAppsResponse,
  TrafficTotals,
} from './types';

export class ApiError extends Error {
  status: number;
  payload: unknown;

  constructor(message: string, status: number, payload?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.payload = payload;
  }
}

function normalizePath(path: string): string {
  if (path.startsWith('/api/')) return path;
  if (path.startsWith('api/')) return `/${path}`;
  return `/api/${path.replace(/^\/+/, '')}`;
}

export async function apiGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  const url = normalizePath(path);
  const res = await fetch(url, {
    method: 'GET',
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
    signal,
  });
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      if (res.ok) {
        throw new ApiError('服务端返回了非法的 JSON 响应。', res.status, text);
      }
      data = text;
    }
  } else if (res.ok) {
    throw new ApiError('服务端返回了空响应。', res.status, null);
  }
  if (!res.ok) {
    const msg =
      (data && typeof data === 'object' && 'error' in data && typeof (data as { error?: unknown }).error === 'string'
        ? (data as { error: string }).error
        : null) || `请求失败 (${res.status})`;
    throw new ApiError(msg, res.status, data);
  }
  return data as T;
}

export async function apiPost<T>(
  path: string,
  body: Record<string, unknown> = {},
  signal?: AbortSignal,
): Promise<T> {
  const url = normalizePath(path);
  const res = await fetch(url, {
    method: 'POST',
    credentials: 'same-origin',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
      'X-Panel-Request': '1',
    },
    body: JSON.stringify(body),
    signal,
  });
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      if (res.ok) {
        throw new ApiError('服务端返回了非法的 JSON 响应。', res.status, text);
      }
      data = text;
    }
  } else if (res.ok) {
    throw new ApiError('服务端返回了空响应。', res.status, null);
  }
  if (!res.ok) {
    const msg =
      (data && typeof data === 'object' && 'error' in data && typeof (data as { error?: unknown }).error === 'string'
        ? (data as { error: string }).error
        : null) || `操作失败 (${res.status})`;
    throw new ApiError(msg, res.status, data);
  }
  return data as T;
}

// 串行锁：保证 preview → apply 唯一令牌不会并发互相覆盖
let mutationQueue: Promise<unknown> = Promise.resolve();

function serializeMutation<T>(task: () => Promise<T>): Promise<T> {
  const next = mutationQueue.then(task, task);
  mutationQueue = next.then(
    () => undefined,
    () => undefined,
  );
  return next;
}

export function appIconUrl(appId: string): string {
  return `/api/app-icon?app=${encodeURIComponent(appId)}`;
}

export const panelApi = {
  // GET
  getState: () => apiGet<PanelState>('/api/state'),
  getTraffic: () => apiGet<TrafficTotals>('/api/traffic'),
  getConnections: () => apiGet<ConnectionsResponse>('/api/connections'),
  getRules: () => apiGet<RulesResponse>('/api/rules'),
  getProxyProviders: () => apiGet<ProxyProviderItem[]>('/api/proxy-providers'),
  getSubscriptions: () => apiGet<SubscriptionsResponse>('/api/subscriptions'),
  repairCustomRules: (token: string) =>
    apiPost<CustomRulesResponse>('/api/custom-rules', { action: 'repair', token, confirm: true }),
  getCustomRules: () => apiGet<CustomRulesResponse>('/api/custom-rules'),
  getDirectServers: () => apiGet<DirectServersResponse>('/api/direct-servers'),
  getSavedScenes: () => apiGet<SavedSceneItem[]>('/api/saved-scenes'),
  getTrackedApps: () => apiGet<TrackedAppsResponse>('/api/tracked-apps'),
  getAbout: () => apiGet<AboutInfo>('/api/about'),
  getKernelLogs: () => apiGet<KernelLogsResponse>('/api/kernel-logs'),
  exportBackup: () => apiGet<Record<string, unknown>>('/api/backup'),

  // Core routing & mode mutations
  switchProxyMode: (mode: ProxyMode, expected: ProxyMode, source?: string) =>
    apiPost<PanelState>('/api/proxy-mode', {
      confirm: true,
      mode,
      expected,
      ...(source ? { source } : {}),
    }),

  switchGlobalProxy: (name: string, expected: string, source: string) =>
    apiPost<PanelState>('/api/global-proxy', {
      confirm: true,
      source,
      name,
      expected,
    }),

  switchTun: (enabled: boolean, expected: boolean, source: string) =>
    apiPost<PanelState>('/api/tun', {
      confirm: true,
      source,
      enabled,
      expected,
    }),

  macProxyStatus: () => apiPost<{ enabled: string[] }>('/api/mac-proxy-status', {}),

  systemProxyTarget: (source: string) =>
    apiPost<{ host: string; port: number }>('/api/system-proxy-target', { source }),

  previewChoices: (choices: Record<string, string>, closeOld = false, source?: string, scene?: SavedSceneItem) =>
    serializeMutation(() => apiPost<PreviewResponse>('/api/preview', { choices, closeOld, source, scene })),

  applyToken: (token: string) =>
    serializeMutation(() => apiPost<PanelState>('/api/apply', { token, confirm: true })),

  applyChoices: (choices: Record<string, string>, closeOld = false, source?: string) =>
    serializeMutation(async () => {
      const preview = await apiPost<PreviewResponse>('/api/preview', { choices, closeOld, source });
      if (!preview.changes || preview.changes.length === 0) {
        return { preview, state: await apiGet<PanelState>('/api/state') };
      }
      const state = await apiPost<PanelState>('/api/apply', {
        token: preview.token,
        confirm: true,
      });
      return { preview, state };
    }),

  undo: (expected: ChangeItem[]) =>
    serializeMutation(() => apiPost<PanelState>('/api/undo', { confirm: true, expected })),

  closeAppConnections: (
    app: string,
    connections: Array<{ id: string; start: string }>,
    source: string | null,
    operation: string | null,
  ) =>
    apiPost<{ closed: number; failed: number; gone: number; state: PanelState }>('/api/close-connections', {
      confirm: true,
      app,
      connections: connections.map(({ id, start }) => ({ id, start })),
      source,
      operation,
    }),

  closeActiveConnections: (source: string, connections: Array<{ id: string; start: string }>) =>
    apiPost<{ closed: number; failed: number; gone: number }>('/api/close-active-connections', {
      confirm: true,
      source,
      connections: connections.slice(0, 24),
    }),

  // Apps & Scenes
  discoverApps: () => apiPost<DiscoveredApp[]>('/api/discover-apps', {}),

  routeAppOptions: (path: string, kind: 'app' | 'cli' = 'app') =>
    apiPost<Record<string, unknown>>('/api/route-app-options', { path, kind }),

  mutateTrackedApps: (payload: Record<string, unknown>) =>
    apiPost<{ state: PanelState; profiles: TrackedAppsResponse }>('/api/tracked-apps', payload),

  saveScene: (name: string, choices?: Record<string, string>) =>
    apiPost<SavedSceneItem[]>('/api/saved-scenes', choices ? { name, choices } : { name }),

  updateScene: (scene: SavedSceneItem, choices: Record<string, string>, source: string) =>
    serializeMutation(() => apiPost<SavedSceneItem[]>('/api/update-scene', {
      confirm: true, name: scene.name, expected: scene.choices, choices, source,
    })),

  deleteScene: (name: string) =>
    apiPost<SavedSceneItem[]>('/api/delete-scene', { confirm: true, name }),

  // Nodes & Delay testing
  testNodeDelay: (name: string) =>
    apiPost<{ name: string; delay: number; state: PanelState }>('/api/test-delay', {
      confirm: true,
      name,
    }),

  testNodesDelay: (names: string[], source: string) =>
    apiPost<{ delays: Record<string, number | null>; sampleTime: number; state: PanelState }>(
      '/api/test-nodes-delay',
      {
        confirm: true,
        source,
        names: names.slice(0, 24),
      },
    ),

  refreshProxyProvider: (name: string, source: string) =>
    apiPost<PanelState>('/api/refresh-proxy-provider', {
      confirm: true,
      source,
      name,
    }),

  // Subscriptions
  addSubscription: (url: string, name?: string, interval?: number) =>
    apiPost<SubscriptionsResponse>('/api/subscriptions', {
      action: 'add',
      url,
      ...(name ? { name } : {}),
      ...(interval ? { interval } : {}),
    }),

  updateSubscription: (
    id: string,
    patch: Partial<{ name: string; url: string; interval: number; enabled: boolean }>,
    impactToken?: string,
  ) =>
    apiPost<SubscriptionsResponse>('/api/subscriptions', {
      action: 'update',
      id,
      ...patch,
      impactToken,
    }),

  toggleSubscription: (id: string, impactToken?: string) =>
    apiPost<SubscriptionsResponse>('/api/subscriptions', { action: 'toggle', id, impactToken }),

  deleteSubscription: (id: string, impactToken?: string) =>
    apiPost<SubscriptionsResponse>('/api/subscriptions', { action: 'delete', id, confirm: true, impactToken }),

  subscriptionImpact: (id: string) =>
    apiPost<{ lines: string[] }>('/api/subscriptions', { action: 'impact', id }),

  refreshSubscriptions: (options?: { id?: string; source?: string; impactToken?: string }) =>
    apiPost<SubscriptionsResponse>('/api/subscriptions', {
      action: 'refresh',
      confirm: true,
      impactToken: options?.impactToken,
      ...(options?.id ? { id: options.id } : {}),
      ...(options?.source ? { source: options.source } : {}),
    }),

  // Custom Rules
  changeCustomRule: (revision: string, change:
    | ({ action: 'add' | 'edit'; id?: string } & Omit<CustomRuleItem, 'id' | 'enabled'>)
    | { action: 'move'; id: string; delta: -1 | 1 }
    | { action: 'toggle' | 'delete'; id: string }
    | { action: 'undo'; undoToken: string }) =>
    apiPost<CustomRulesResponse>('/api/custom-rules', { ...change, revision, confirm: true }),

  // Direct Servers
  manageDirectServers: (payload: Record<string, unknown>) =>
    apiPost<DirectServersResponse>('/api/direct-servers', payload),

  // Embedded kernel & maintenance
  previewLan: (mixedPort: number, lanCidr: string) =>
    apiPost<LanScope & { token: string }>('/api/embedded-lan-preview', { mixedPort, lanCidr }),
  embeddedSettings: (payload: Partial<EmbeddedSettings> & {
    lanCidr?: string; confirmLan?: true; lanToken?: string;
  }) =>
    apiPost<PanelState>('/api/embedded-settings', payload),

  embeddedConnect: (payload: Record<string, unknown> = {}) =>
    apiPost<PanelState>('/api/embedded-connect', payload),

  embeddedStop: (source?: string) =>
    apiPost<PanelState>('/api/embedded-stop', {
      confirm: true,
      ...(source ? { source } : {}),
    }),

  flushCache: (kind: 'fakeip' | 'dns', source?: string) =>
    apiPost<{ kind: 'fakeip' | 'dns'; state: PanelState }>('/api/flush-cache', {
      confirm: true,
      kind,
      ...(source ? { source } : {}),
    }),

  previewBackup: (backup: Record<string, unknown>) =>
    apiPost<{ token: string; lines: string[]; expiresIn: number }>('/api/preview-backup', { backup }),

  importBackup: (token: string) =>
    apiPost<{
      importedScenes: number;
      skippedScenes: number;
      importedApps: number;
      skippedApps: number;
      importedServers: number;
      skippedServers: number;
      importedRules: number;
      skippedRules: number;
      importedSites: number;
      changedSettings: number;
      state: PanelState;
    }>('/api/import-backup', { confirm: true, token }),

  importScenes: (backup: Record<string, unknown>) =>
    apiPost<{ imported: number; skipped: number; scenes: SavedSceneItem[] }>('/api/import-scenes', {
      confirm: true,
      backup,
    }),

  // Network testing
  getNettestPrefs: () => apiGet<NetTestPrefs>('/api/nettest/prefs'),
  saveNettestPrefs: (prefs: NetTestPrefs) =>
    apiPost<NetTestPrefs>('/api/nettest/prefs', { ...prefs }),
  validateNettestSite: (site: NetTestSiteInput) =>
    apiPost<NetTestSiteInput>('/api/nettest/validate', { ...site }),

  nettestIp: (payload: { channel?: string; node?: string; automatic?: boolean } = {}) =>
    apiPost<NetTestIpResponse>('/api/nettest/ip', payload),

  nettestLookup: (ip: string) =>
    apiPost<NetTestLookupResponse>('/api/nettest/lookup', { ip }),

  nettestSites: (payload: { sites?: NetTestSiteInput[]; channel?: string; automatic?: boolean } = {}) =>
    apiPost<NetTestSitesResponse>('/api/nettest/sites', payload),
};

// Expose window.api for macOS Swift --smoke-test compatibility (`api('rule-plan', ...)`)
if (typeof window !== 'undefined') {
  window.api = (path: string, body?: Record<string, unknown>) => apiPost(path, body ?? {});
}
