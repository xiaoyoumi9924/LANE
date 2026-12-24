import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { apiPost, panelApi } from '@/shared/api/client';
import { nodeLabels, routeVerdict, runtimeUnavailable } from '@/shared/routeEvidence';
import type {
  NetTestIpResponse,
  NetTestPrefs,
  NetTestSiteInput,
  PanelState,
  ProxyMode,
  SubscriptionInfo,
} from '@/shared/api/types';
import {
  nativeBridge,
  usesPanelPort,
  registerDesktopCallbacks,
  type DesktopPreferences,
  type DesktopSummary,
  type NativeUpdaterProgress,
  type ThemePref,
} from '@/shared/native/bridge';
import { useToast } from '@/shared/ui/ToastContext';

export type PageId = 'home' | 'routing' | 'proxies' | 'nettest' | 'subs' | 'settings';
export type ProxiesSubTab = 'nodes' | 'connections' | 'rules';

export interface NavigationIntent {
  backupFile?: File;
  proxiesTab?: ProxiesSubTab;
  proxiesSource?: string;
  highlightRuleIndex?: number | null;
  routingFocusApp?: string | null;
  pendingSceneName?: string | null;
  nettestChannel?: string | null;
  fromPage?: PageId | null;
}

export interface TrafficLiveState {
  downSpeed: number;
  upSpeed: number;
  uploadTotal: number;
  downloadTotal: number;
  active: number;
}

export interface TrafficPoint {
  at: number;
  down: number;
  up: number;
}

type SitePrefs = { auto: boolean; sites: NetTestSiteInput[] };

interface AppContextValue {
  page: PageId;
  intent: NavigationIntent;
  navigate: (next: PageId, intent?: NavigationIntent) => void;
  clearIntent: () => void;

  state: PanelState | null;
  loading: boolean;
  error: string | null;
  refreshState: () => Promise<PanelState | null>;
  setStateDirect: (next: PanelState) => void;

  traffic: TrafficLiveState;
  trafficHistory: TrafficPoint[];

  subscriptions: SubscriptionInfo[];
  refreshSubscriptions: () => Promise<void>;
  refreshScenes: () => Promise<string[]>;

  delayMap: Record<string, number | null>;
  mergeDelays: (next: Record<string, number | null>) => void;

  exitIpInfo: NetTestIpResponse | null;
  exitKey: string;
  refreshExitIp: (channel?: string, manual?: boolean) => Promise<NetTestIpResponse | null>;
  nettestPrefs: SitePrefs | null;
  nettestSaving: boolean;
  refreshNettestPrefs: () => Promise<void>;
  saveNettestPrefs: (prefs: SitePrefs) => Promise<void>;
  sessionSites: NetTestSiteInput[];
  setSessionSites: (sites: NetTestSiteInput[]) => void;

  themePref: ThemePref;
  resolvedTheme: 'light' | 'dark';
  setThemePref: (pref: ThemePref) => void;
  toggleTheme: () => void;

  desktopPrefs: DesktopPreferences;
  setPinned: (enabled: boolean) => void;
  setLaunchAtLogin: (enabled: boolean) => void;
  updaterProgress: NativeUpdaterProgress | null;

  systemProxyEnabled: boolean;
  systemProxyKnown: boolean;
  otherSystemProxy: boolean;
  setSystemProxyEnabled: (enabled: boolean) => void;
  refreshSystemProxy: () => Promise<void>;

  lastObservedAt: number;
}

const AppContext = createContext<AppContextValue | null>(null);

const THEME_STORAGE_KEY = 'lane_theme_pref_v4';

function getInitialThemePref(): ThemePref {
  try {
    const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === 'light' || saved === 'dark' || saved === 'auto') return saved;
  } catch {
    // ignore
  }
  return 'light';
}

function resolveTheme(pref: ThemePref): 'light' | 'dark' {
  if (pref === 'light' || pref === 'dark') return pref;
  if (typeof window !== 'undefined' && window.matchMedia?.('(prefers-color-scheme: dark)').matches) {
    return 'dark';
  }
  return 'light';
}

function makeEmptyHistory(): TrafficPoint[] {
  return [];
}

// The same core can switch mode or resolve a different node without a new trafficSource.
function exitIdentity(state: PanelState | null) {
  if (!state || runtimeUnavailable(state) || state.direct?.active) return '';
  const mode = state.kernel?.mode || state.embedded?.mode || 'rule';
  const selection = mode === 'global' ? state.kernel?.globalProxy?.selected
    : mode === 'direct' ? 'DIRECT' : state.apps.find(row => row.system)?.selected;
  const groups = new Map(state.resources.filter(r => r.group).map(r => [r.name, r.current]));
  const path = new Set<string>();
  let node = selection;
  while (node && !path.has(node)) {
    path.add(node);
    node = groups.get(node) ?? undefined;
  }
  return JSON.stringify([state.trafficSource, mode, state.kernel?.mixedPort, state.kernel?.httpPort, ...path]);
}

export function AppProvider({ children }: { children: ReactNode }) {
  const { showToast } = useToast();

  const [page, setPage] = useState<PageId>('home');
  const [intent, setIntent] = useState<NavigationIntent>({});

  const [state, setState] = useState<PanelState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastObservedAt, setLastObservedAt] = useState<number>(() => Date.now());

  const [traffic, setTraffic] = useState<TrafficLiveState>({
    downSpeed: 0,
    upSpeed: 0,
    uploadTotal: 0,
    downloadTotal: 0,
    active: 0,
  });
  const prevTotalsRef = useRef<{ source: string; upload: number; download: number; ts: number } | null>(null);
  const [trafficHistory, setTrafficHistory] = useState<TrafficPoint[]>(makeEmptyHistory);

  const [subscriptions, setSubscriptions] = useState<SubscriptionInfo[]>([]);
  const sceneNamesRef = useRef<string[]>([]);

  const [delayMap, setDelayMap] = useState<Record<string, number | null>>({});
  const delaySourceRef = useRef<string>('');

  const [exitIpInfo, setExitIpInfoState] = useState<NetTestIpResponse | null>(null);
  const exitIpSourceRef = useRef<string>('');
  const exitIpSeqRef = useRef(0);
  const [nettestPrefs, setNettestPrefs] = useState<SitePrefs | null>(null);
  const [nettestSaving, setNettestSaving] = useState(false);
  const [sessionSites, setSessionSites] = useState<NetTestSiteInput[]>([]);
  const prefsSeq = useRef(0);
  const automaticAllowed = useRef(false);

  const [themePref, setThemePrefState] = useState<ThemePref>(getInitialThemePref);
  const [resolvedTheme, setResolvedTheme] = useState<'light' | 'dark'>(() => resolveTheme(getInitialThemePref()));
  const [desktopPrefs, setDesktopPrefs] = useState<DesktopPreferences>({
    theme: getInitialThemePref(),
    pinned: false,
    launchAtLogin: false,
  });
  const [updaterProgress, setUpdaterProgress] = useState<NativeUpdaterProgress | null>(null);

  // P0-02: Separate simulated toggle from real macOS system proxy state
  const [mockSystemProxy, setMockSystemProxy] = useState(false);
  const [realSystemProxy, setRealSystemProxy] = useState<boolean | null>(null);
  const [otherProxy, setOtherProxy] = useState(false);
  const proxySeq = useRef(0);

  const staleRef = useRef(false);
  const stateRef = useRef<PanelState | null>(null);
  stateRef.current = state;

  // Monotonic generation counter to prevent stale GET /api/state from overwriting newer mutations
  const stateGenRef = useRef(0);
  const stateInFlightRef = useRef<Promise<PanelState | null> | null>(null);
  const subscriptionSeq = useRef(0);
  const exitKey = useMemo(() => exitIdentity(state), [state]);

  const navigate = useCallback((next: PageId, nextIntent?: NavigationIntent) => {
    setPage(next);
    setIntent(nextIntent ?? {});
  }, []);

  const clearIntent = useCallback(() => {
    setIntent({});
  }, []);

  const delaySamples = useRef(new Map<string, string>());
  const delaySource = state?.trafficSource;
  const mergeDelays = useCallback((next: Record<string, number | null>) => {
    if (delaySource !== stateRef.current?.trafficSource) return;
    setDelayMap((prev) => ({ ...prev, ...next }));
  }, [delaySource]);

  const syncDelaysFromState = useCallback((nextState: PanelState) => {
    const src = nextState.trafficSource || '';
    const sourceChanged = delaySourceRef.current !== '' && delaySourceRef.current !== src;
    delaySourceRef.current = src;

    const incoming: Record<string, number | null> = {};
    const samples = new Map<string, string>();
    for (const res of nextState.resources || []) {
      if (typeof res.lastDelay?.ms === 'number') {
        const { ms, time } = res.lastDelay;
        samples.set(res.name, time);
        // A repeated snapshot must not overwrite a manual test (including timeout).
        if (sourceChanged || delaySamples.current.get(res.name) !== time) {
          incoming[res.name] = ms > 0 ? ms : null;
        }
      }
    }
    delaySamples.current = samples;
    setDelayMap((prev) => (sourceChanged ? incoming : { ...prev, ...incoming }));
  }, []);

  const buildDesktopSummary = useCallback((nextState: PanelState | null, stale: boolean): DesktopSummary => {
    if (!nextState) {
      return {
        mock: true,
        stale,
        direct: false,
        embedded: false,
        embeddedService: false,
        mixedPort: 0,
        tunEnabled: false,
        proxyMode: 'rule',
        consistent: 0,
        total: 0,
        apps: [],
        scenes: sceneNamesRef.current,
      };
    }
    const apps = nextState.apps || [];
    const consistent = apps.filter((r) => routeVerdict(r) === '一致').length;
    const label = nodeLabels(nextState.resources);
    const isDirect = Boolean(nextState.direct?.active);
    const isEmbedded = Boolean(nextState.embedded?.active);
    const mixedPort = Number(
      nextState.kernel?.mixedPort ?? (isEmbedded ? nextState.embedded?.mixedPort : 0) ?? 0,
    );
    return {
      mock: Boolean(nextState.mock),
      stale: stale || runtimeUnavailable(nextState),
      sampledAt: nextState.sampleTime,
      runtimeState: nextState.embedded?.runtimeState,
      direct: isDirect,
      embedded: isEmbedded,
      embeddedService: isEmbedded && nextState.embedded?.runner === 'service',
      mixedPort: Number.isFinite(mixedPort) ? mixedPort : 0,
      tunEnabled: Boolean(nextState.kernel?.tunEnable),
      proxyMode: String(nextState.kernel?.mode || nextState.embedded?.mode || 'rule').toLowerCase(),
      consistent,
      total: apps.length,
      apps: apps.slice(0, 12).map((row) => ({
        label: row.label || row.app,
        selected: label(row.selected || '未绑定'),
        status: routeVerdict(row),
      })),
      scenes: sceneNamesRef.current,
    };
  }, []);

  const pushDesktopSummary = useCallback(
    (nextState: PanelState | null, stale = false) => {
      nativeBridge.reportStatus(buildDesktopSummary(nextState, stale));
    },
    [buildDesktopSummary],
  );

  const refreshScenes = useCallback(async () => {
    try {
      const scenes = await panelApi.getSavedScenes();
      const names = (Array.isArray(scenes) ? scenes : [])
        .map((s) => s.name)
        .filter((n): n is string => typeof n === 'string' && n.length > 0);
      sceneNamesRef.current = names;
      if (stateRef.current) {
        pushDesktopSummary(stateRef.current, staleRef.current);
      }
      return names;
    } catch {
      return sceneNamesRef.current;
    }
  }, [pushDesktopSummary]);

  const setStateDirect = useCallback(
    (next: PanelState) => {
      stateGenRef.current += 1;
      const prevSrc = stateRef.current?.trafficSource ?? '';
      const nextSrc = next.trafficSource ?? '';

      // Keep existing embedded summary if a POST response omits it
      const merged: PanelState =
        prevSrc === nextSrc && next.embedded === undefined && stateRef.current?.embedded
          ? { ...next, embedded: stateRef.current.embedded }
          : next;

      if (exitIdentity(stateRef.current) !== exitIdentity(merged)) {
        exitIpSeqRef.current += 1;
        exitIpSourceRef.current = '';
        setExitIpInfoState(null);
      }
      const latest = merged.history?.[0];
      if (latest && latest.outcome === 'ok' && (latest.action === 'apply' || latest.action === 'undo')
          && latest.when !== stateRef.current?.history?.[0]?.when && prevSrc === nextSrc && !runtimeUnavailable(merged)) {
        // Keep traffic polling as a fallback if the short-lived stream is unavailable.
        void apiPost('/api/watch', { active: true, source: nextSrc }).catch(() => {});
      }
      if ((prevSrc && prevSrc !== nextSrc) || runtimeUnavailable(merged) !== runtimeUnavailable(stateRef.current)) {
        subscriptionSeq.current += 1;
        setSubscriptions(items => items.map(item => ({
          ...item, subscriptionInfo: null, nodeCount: null, updatedAt: null,
        })));
      }
      staleRef.current = false;
      stateRef.current = merged;
      setState(merged);
      setError(null);
      setLastObservedAt(merged.sampleTime || Date.now());
      syncDelaysFromState(merged);
      pushDesktopSummary(merged, false);

      if ((prevSrc && prevSrc !== nextSrc) || runtimeUnavailable(merged)) {
        // Source switched: reset traffic baseline, history, and stale exit IP cache
        prevTotalsRef.current = null;
        setTraffic({ downSpeed: 0, upSpeed: 0, uploadTotal: 0, downloadTotal: 0, active: 0 });
        setTrafficHistory(makeEmptyHistory());
      }
    },
    [pushDesktopSummary, syncDelaysFromState],
  );

  const readState = useCallback(async () => {
    const reqGen = ++stateGenRef.current;
    try {
      const next = await panelApi.getState();
      if (reqGen !== stateGenRef.current) return stateRef.current;
      setStateDirect(next);
      return next;
    } catch (err) {
      if (reqGen !== stateGenRef.current) return stateRef.current;
      setError(err instanceof Error ? err.message : '无法读取本地代理状态');
      staleRef.current = true;
      pushDesktopSummary(stateRef.current, true);
      return null;
    } finally {
      setLoading(false);
    }
  }, [pushDesktopSummary, setStateDirect]);

  const refreshState = useCallback(() => {
    // Explicit reads after a mutation must not reuse a poll started before it.
    const request = readState().finally(() => {
      if (stateInFlightRef.current === request) stateInFlightRef.current = null;
    });
    stateInFlightRef.current = request;
    return request;
  }, [readState]);

  const refreshSubscriptions = useCallback(async () => {
    const seq = ++subscriptionSeq.current;
    try {
      const res = await panelApi.getSubscriptions();
      if (seq === subscriptionSeq.current) setSubscriptions(res.subscriptions || []);
    } catch {
      // keep existing
    }
  }, []);

  const acceptNettestPrefs = useCallback((data: NetTestPrefs, known: NetTestSiteInput[] = []) => {
    const sites = data.sites.map((site, i) => ({
      ...site,
      id: known.find(s => s.url === site.url)?.id ?? `saved-${prefsSeq.current}-${i}`,
    }));
    automaticAllowed.current = data.auto === true;
    setNettestPrefs({ auto: automaticAllowed.current, sites });
    setSessionSites(prev => prev.filter(s => !sites.some(p => p.url === s.url)).slice(0, 6 - sites.length));
  }, []);

  const refreshNettestPrefs = useCallback(async () => {
    const seq = ++prefsSeq.current;
    automaticAllowed.current = false;
    try {
      const data = await panelApi.getNettestPrefs();
      if (seq === prefsSeq.current) acceptNettestPrefs(data);
    } catch (err) {
      if (seq !== prefsSeq.current) return;
      setNettestPrefs(null);
      showToast(err instanceof Error ? err.message : '读取偏好失败，已暂停自动探测');
    }
  }, [acceptNettestPrefs, showToast]);

  const saveNettestPrefs = useCallback(async (next: SitePrefs) => {
    const seq = ++prefsSeq.current;
    setNettestSaving(true);
    if (!next.auto) automaticAllowed.current = false;
    try {
      const data = await panelApi.saveNettestPrefs({
        auto: next.auto, sites: next.sites.map(({ name, url }) => ({ name, url })),
      });
      if (seq === prefsSeq.current) acceptNettestPrefs(data, next.sites);
    } catch (err) {
      // A lost response may have followed a successful atomic write.
      if (seq === prefsSeq.current) await refreshNettestPrefs();
      throw err;
    } finally {
      setNettestSaving(false);
    }
  }, [acceptNettestPrefs, refreshNettestPrefs]);

  const refreshExitIp = useCallback(async (channel = 'system', manual = false) => {
    // Includes implicit refreshes after routing, scene, node and home actions.
    if (!manual && !automaticAllowed.current) return null;
    const seq = ++exitIpSeqRef.current;
    const key = exitIdentity(stateRef.current);
    if (channel === 'system') exitIpSourceRef.current = key;
    try {
      const res = await panelApi.nettestIp({ channel, automatic: !manual });
      if (seq !== exitIpSeqRef.current || key !== exitIdentity(stateRef.current)
          || (!manual && !automaticAllowed.current)) return null;
      if (channel === 'system') setExitIpInfoState(res);
      return res;
    } catch {
      if (channel === 'system' && seq === exitIpSeqRef.current) setExitIpInfoState(null);
      return null;
    }
  }, []);

  // P0-02: Strictly split mock vs real system proxy reading
  const refreshSystemProxy = useCallback(async () => {
    const seq = ++proxySeq.current;
    const curState = stateRef.current;
    if (!curState || curState.mock) {
      setOtherProxy(false);
      setRealSystemProxy(null);
      return;
    }
    try {
      if (nativeBridge.isDesktop()) {
        const res = await nativeBridge.systemProxy({ action: 'status' });
        if (seq !== proxySeq.current) return;
        const other = res.enabled === true && !usesPanelPort(res, [
          curState.kernel?.mixedPort, curState.kernel?.httpPort,
          curState.embedded?.active ? curState.embedded.mixedPort : null,
        ]);
        setOtherProxy(other);
        setRealSystemProxy(typeof res.enabled === 'boolean' ? res.enabled && !other : null);
        return;
      }
      const res = await panelApi.macProxyStatus();
      if (seq !== proxySeq.current) return;
      setRealSystemProxy(Array.isArray(res.enabled) && res.enabled.length > 0);
    } catch {
      if (seq !== proxySeq.current) return;
      setOtherProxy(false);
      setRealSystemProxy(null);
    }
  }, []);

  const setSystemProxyEnabled = useCallback((enabled: boolean) => {
    proxySeq.current += 1;
    setOtherProxy(false);
    if (stateRef.current?.mock) {
      setMockSystemProxy(enabled);
    } else {
      setRealSystemProxy(enabled);
    }
  }, []);

  const setThemePref = useCallback((pref: ThemePref) => {
    setThemePrefState(pref);
    setResolvedTheme(resolveTheme(pref));
    setDesktopPrefs((prev) => ({ ...prev, theme: pref }));
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, pref);
    } catch {
      // ignore
    }
    nativeBridge.setTheme(pref);
  }, []);

  const toggleTheme = useCallback(() => {
    const next: ThemePref = resolvedTheme === 'dark' ? 'light' : 'dark';
    setThemePref(next);
  }, [resolvedTheme, setThemePref]);

  const setPinned = useCallback((enabled: boolean) => {
    setDesktopPrefs((prev) => ({ ...prev, pinned: enabled }));
    nativeBridge.setPinned(enabled);
  }, []);

  const setLaunchAtLogin = useCallback((enabled: boolean) => {
    setDesktopPrefs((prev) => ({ ...prev, launchAtLogin: enabled }));
    nativeBridge.setLaunchAtLogin(enabled);
  }, []);

  // Listen to system dark mode changes when themePref === 'auto'
  useEffect(() => {
    const mql = window.matchMedia?.('(prefers-color-scheme: dark)');
    if (!mql) return;
    const onChange = () => {
      if (themePref === 'auto') {
        setResolvedTheme(mql.matches ? 'dark' : 'light');
      }
    };
    mql.addEventListener?.('change', onChange);
    return () => mql.removeEventListener?.('change', onChange);
  }, [themePref]);

  // Register Swift WKWebView reverse callbacks
  useEffect(() => {
    registerDesktopCallbacks({
      onPreferences(prefs) {
        setDesktopPrefs((prev) => ({
          theme: prefs.theme ?? prev.theme,
          pinned: typeof prefs.pinned === 'boolean' ? prefs.pinned : prev.pinned,
          launchAtLogin: typeof prefs.launchAtLogin === 'boolean' ? prefs.launchAtLogin : prev.launchAtLogin,
        }));
        if (prefs.theme === 'auto' || prefs.theme === 'light' || prefs.theme === 'dark') {
          setThemePrefState(prefs.theme);
          setResolvedTheme(resolveTheme(prefs.theme));
        }
      },
      onRefresh() {
        void refreshState();
        void refreshSubscriptions();
        void refreshScenes();
        void refreshSystemProxy();
      },
      async onSwitchProxyMode(mode) {
        const normalized = mode.toLowerCase();
        if (normalized !== 'rule' && normalized !== 'global' && normalized !== 'direct') return;
        const curState = stateRef.current;
        if (!curState) return;
        const current = (String(curState.kernel?.mode || 'rule').toLowerCase() || 'rule') as ProxyMode;
        if (current === normalized) return;
        try {
          const next = await panelApi.switchProxyMode(
            normalized as ProxyMode,
            current,
            curState.trafficSource,
          );
          setStateDirect(next);
          showToast(`已切换为${normalized === 'rule' ? '规则' : normalized === 'global' ? '全局' : '直连'}模式`);
        } catch (err) {
          showToast(err instanceof Error ? err.message : '切换代理模式失败');
          void refreshState();
        }
      },
      onSelectScene(name) {
        // P0-08: Never silently apply from menu bar; navigate to routing page and open confirmation modal
        navigate('routing', { pendingSceneName: name });
      },
      onUpdaterProgress(payload) {
        setUpdaterProgress(payload);
      },
    });
  }, [navigate, refreshScenes, refreshState, refreshSubscriptions, refreshSystemProxy, setStateDirect, showToast]);

  useEffect(() => {
    void refreshNettestPrefs();
  }, [refreshNettestPrefs]);

  useEffect(() => {
    void refreshScenes();
    void refreshState();
  }, [refreshScenes, refreshState]);

  useEffect(() => {
    if (state?.trafficSource) void refreshSubscriptions();
  }, [state?.trafficSource, state?.embedded?.runtimeState, refreshSubscriptions]);

  useEffect(() => {
    if (state) void refreshSystemProxy();
  }, [state, refreshSystemProxy]);

  useEffect(() => {
    if (nettestPrefs?.auto && exitKey && page !== 'nettest' && exitIpSourceRef.current !== exitKey) {
      void refreshExitIp('system');
    }
  }, [exitKey, page, refreshExitIp, nettestPrefs?.auto]);

  useEffect(() => {
    const onFocus = () => {
      if (!stateRef.current?.mock) {
        void refreshSystemProxy();
      }
    };
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [refreshSystemProxy]);

  // Single-flight chained polling for state (4s) and traffic (1.6s) — prevents overlapping requests & cross-source spikes
  useEffect(() => {
    let alive = true;
    let stateTimer: number | null = null;
    let trafficTimer: number | null = null;

    const pollState = async () => {
      if (!alive) return;
      if (document.visibilityState === 'visible') {
        await (stateInFlightRef.current ?? refreshState());
      }
      if (alive) {
        stateTimer = window.setTimeout(() => void pollState(), 4000);
      }
    };

    const pollTraffic = async () => {
      if (!alive) return;
      if (document.visibilityState === 'visible' && !runtimeUnavailable(stateRef.current)) {
        try {
          const snap = await panelApi.getTraffic();
          if (!alive) return;
          const now = snap.sampleTime || Date.now();
          const src = snap.source || '';
          if (src !== stateRef.current?.trafficSource || runtimeUnavailable(stateRef.current) ||
              (prevTotalsRef.current?.source === src && prevTotalsRef.current.ts >= now)) return;
          const hasDown = typeof snap.download === 'number' && Number.isFinite(snap.download);
          const hasUp = typeof snap.upload === 'number' && Number.isFinite(snap.upload);
          const prev = prevTotalsRef.current;

          if (!hasDown || !hasUp) {
            prevTotalsRef.current = null;
            setTraffic((t) => ({ ...t, downSpeed: 0, upSpeed: 0, active: Number(snap.active ?? 0) }));
          } else {
            const curDown = snap.download as number;
            const curUp = snap.upload as number;
            if (!prev || prev.source !== src || curDown < prev.download || curUp < prev.upload) {
              // Source switched or counter reset: establish clean baseline without spike
              const switched = Boolean(prev && prev.source !== src);
              prevTotalsRef.current = { source: src, upload: curUp, download: curDown, ts: now };
              setTraffic({
                downSpeed: 0,
                upSpeed: 0,
                uploadTotal: curUp,
                downloadTotal: curDown,
                active: Number(snap.active ?? 0),
              });
              if (switched) {
                setTrafficHistory(makeEmptyHistory());
              }
            } else {
              const dt = Math.max(0.25, (now - prev.ts) / 1000);
              const downSpeed = (curDown - prev.download) / dt;
              const upSpeed = (curUp - prev.upload) / dt;
              prevTotalsRef.current = { source: src, upload: curUp, download: curDown, ts: now };
              setTraffic({
                downSpeed,
                upSpeed,
                uploadTotal: curUp,
                downloadTotal: curDown,
                active: Number(snap.active ?? 0),
              });
              setTrafficHistory((hist) => [...hist.filter(point => now - point.at <= 600000).slice(-399), { at: now, down: downSpeed, up: upSpeed }]);
            }
          }
        } catch {
          // ignore transient traffic poll failures
        }
      }
    };
    const scheduleTraffic = async () => {
      try {
        await pollTraffic();
      } finally {
        if (alive) trafficTimer = window.setTimeout(() => void scheduleTraffic(), 1600);
      }
    };

    stateTimer = window.setTimeout(() => void pollState(), 4000);
    trafficTimer = window.setTimeout(() => void scheduleTraffic(), 1200);

    return () => {
      alive = false;
      if (stateTimer !== null) window.clearTimeout(stateTimer);
      if (trafficTimer !== null) window.clearTimeout(trafficTimer);
    };
  }, [refreshState]);

  const systemProxyEnabled = state?.mock ? mockSystemProxy : Boolean(realSystemProxy);
  const systemProxyKnown = state?.mock ? true : realSystemProxy !== null;

  const value = useMemo<AppContextValue>(
    () => ({
      page,
      intent,
      navigate,
      clearIntent,
      state,
      loading,
      error,
      refreshState,
      setStateDirect,
      traffic,
      trafficHistory,
      subscriptions,
      refreshSubscriptions,
      refreshScenes,
      delayMap,
      mergeDelays,
      exitIpInfo,
      exitKey,
      nettestPrefs,
      nettestSaving,
      refreshNettestPrefs,
      saveNettestPrefs,
      sessionSites,
      setSessionSites,
      refreshExitIp,
      themePref,
      resolvedTheme,
      setThemePref,
      toggleTheme,
      desktopPrefs,
      setPinned,
      setLaunchAtLogin,
      updaterProgress,
      systemProxyEnabled,
      systemProxyKnown,
      otherSystemProxy: !state?.mock && otherProxy,
      setSystemProxyEnabled,
      refreshSystemProxy,
      lastObservedAt,
    }),
    [
      clearIntent,
      delayMap,
      desktopPrefs,
      error,
      exitIpInfo,
      nettestPrefs,
      nettestSaving,
      refreshNettestPrefs,
      saveNettestPrefs,
      sessionSites,
      intent,
      lastObservedAt,
      loading,
      mergeDelays,
      navigate,
      page,
      refreshExitIp,
      refreshScenes,
      refreshState,
      refreshSubscriptions,
      refreshSystemProxy,
      resolvedTheme,
      exitKey,
      setLaunchAtLogin,
      setPinned,
      setStateDirect,
      setSystemProxyEnabled,
      setThemePref,
      state,
      subscriptions,
      systemProxyEnabled,
      systemProxyKnown,
      otherProxy,
      themePref,
      toggleTheme,
      traffic,
      trafficHistory,
      updaterProgress,
    ],
  );

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

export function useApp(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error('useApp must be used within AppProvider');
  return ctx;
}
