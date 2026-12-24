/**
 * LANE 前端与 server.py / core.py 100% 对齐的强类型 API 契约
 * 对照：backend-api-contract.md（Codex 实核 14 GET + 42 POST）
 */

export type ProxyMode = 'rule' | 'global' | 'direct';
export type RouteStatus = '一致' | '不一致' | '未验证';

export interface PreemptInfo {
  index: number;
  rule: string;
  payload: string;
  proxy: string;
  beforeIndex: number;
}

export interface FlowInfo {
  id: string;
  start: string;
  process: string;
  processPath: string;
  network: string;
}

export interface RoutedFlow extends FlowInfo {
  provider?: string;
  providerUncertain?: boolean;
  processRole?: string;
  ruleIndex?: number;
  chains: string[];
  rule: string;
  rulePayload: string;
  preemptedBy?: PreemptInfo;
}

export interface AppRuleEvidence extends RoutedFlow {
  group: string;
  inboundName: string;
  destination?: string;
  note: string;
}

export interface AppSample extends RoutedFlow {
  node: string | null;
  destination: string;
  status: RouteStatus;
  note: string;
}

export interface AppCheckInfo {
  firstRule: number | null;
  ruleCount: number;
  earlierMatch: number | null;
  preemptedBy: PreemptInfo | null;
  identifiedPaths: number;
  coveredPaths: number;
  inNameCount: number;
  processMode: string | null;
  sampleCount: number;
  inconsistentSamples: number;
  mixedSamples: boolean;
  uncertainSamples?: number;
  tunEnable: boolean | null;
}

export interface AppTrafficSummary {
  activeCount: number;
  uploadBytes: number;
  downloadBytes: number;
  topHosts: Array<{ host: string; count: number; nodes: string[] }>;
}

export interface StaleConnection extends FlowInfo {
  destination: string;
}

export interface AppRow {
  app: string;
  label: string;
  system: boolean;
  group: string;
  selected: string | null;
  options: string[];
  node: string | null;
  status: RouteStatus;
  valid: boolean;
  reason: string;
  evidence: AppRuleEvidence | null;
  evidenceReason: 'binding' | 'waiting' | 'unknown' | 'observed';
  samples: AppSample[];
  staleCount: number;
  staleOperation: string | null;
  staleSource: string | null;
  processSamples?: AppSample[];
  observedSince?: number;
  staleConnections: StaleConnection[];
  check: AppCheckInfo;
  traffic: AppTrafficSummary;
}

export interface ProxyResource {
  name: string;
  type: string;
  group: boolean;
  memberCount?: number;
  scopeLabel?: string;
  current?: string | null;
  udp?: boolean;
  alive?: boolean;
  provider?: string;
  providerSources?: string[];
  lastDelay?: { ms: number; time: string };
}

export interface KernelInfo {
  mode: string;
  processMode: string | null;
  tunEnable: boolean | null;
  tunStack: string;
  mixedPort: number | null;
  httpPort?: number | null;
  dnsMode: string | null;
  transport: 'mock' | 'http' | 'unix' | 'direct' | 'offline';
  globalProxy?: { selected: string; options: string[] };
  credentialStore?: string;
  credentialPersistent?: boolean;
  listenerCount?: number;
}

export interface EmbeddedSettings {
  mixedPort: number;
  tunStack: 'mixed' | 'system' | 'gvisor';
  dnsMode: 'fake-ip' | 'redir-host';
  allowLan: boolean;
  lanDirect: boolean;
  chinaDirect: boolean;
}

export interface EmbeddedServiceStatus {
  installed: boolean;
  running: boolean;
  outdated: boolean;
  tokenPresent: boolean;
  mihomoRunning: boolean;
  tunEnabled: boolean;
  version: string;
  ctrlSocket: string;
}

export interface LanScope {
  address: string;
  interface: string;
  port: number;
  cidr: string;
}

export interface EmbeddedSummary extends EmbeddedSettings {
  lanShare?: LanScope | null;
  runtimeState?: 'demo' | 'running' | 'external' | 'direct' | 'failed' | 'stopped' | 'disconnected';
  available: boolean;
  active: boolean;
  runner: 'none' | 'user' | 'service';
  mode: ProxyMode;
  bootError: string;
  saveError?: string;
  selectionWarnings?: string[];
  subscriptionCount: number;
  customRuleCount: number;
  shellCommand: string;
  service: EmbeddedServiceStatus;
}

export interface ChangeItem {
  fromSource?: string;
  toSource?: string;
  closeCount?: number;
  app: string;
  label: string;
  group: string;
  from: string;
  to: string;
  activeConnections?: number;
}

export interface PanelState {
  apps: AppRow[];
  resources: ProxyResource[];
  canUndo: boolean;
  undoChanges: ChangeItem[];
  history: Array<{
    action: string;
    outcome: string;
    changes: ChangeItem[];
    when: string;
    detail: string;
  }>;
  mock: boolean;
  kernel: KernelInfo;
  direct: DirectInfo | null;
  embedded?: EmbeddedSummary;
  trafficSource: string;
  activeConnectionCount: number;
  sampleTime?: number;
  unattributed: Array<{
    processPath: string;
    process: string;
    count: number;
    lastStart: string;
    lastRule: string;
    lastProxy: string;
    sampleDestination: string;
  }>;
}

export interface TrafficTotals {
  sampleTime?: number;
  source: string;
  upload: number | null;
  download: number | null;
  active: number;
}

export interface ActiveConnectionItem extends RoutedFlow {
  upload: number | null;
  download: number | null;
  app: string | null;
  host: string;
  destinationIP: string;
  protocol: string;
  port: string;
}

export interface ConnectionsResponse {
  source: string;
  items: ActiveConnectionItem[];
  sampleTime: number;
  totals: { upload: number | null; download: number | null; active?: number };
  apps: Array<{ id: string; label: string }>;
}

export interface RuleItem {
  index: number;
  type: string;
  payload: string;
  proxy: string;
  disabled: boolean;
}

export interface RulesResponse {
  available: boolean;
  items: RuleItem[];
}

export interface QuotaInfo {
  upload: number | null;
  download: number | null;
  total: number | null;
  expire: number | null;
}

export interface ProxyProviderItem {
  name: string;
  remote: boolean;
  count: number;
  nodes: string[];
  subscriptionInfo: QuotaInfo | null;
  updatedAt: string | null;
  nodeCount: number | null;
}

export interface SubscriptionInfo {
  id: string;
  name: string;
  url: string;
  interval: number;
  enabled: boolean;
  subscriptionInfo: QuotaInfo | null;
  updatedAt: string | null;
  nodeCount: number | null;
}

export interface SubscriptionsResponse {
  subscriptions: SubscriptionInfo[];
  mock: boolean;
  embedded: EmbeddedSummary;
  state?: PanelState;
  refreshed?: string[];
  failed?: string[];
}

export type CustomRuleType =
  | 'DOMAIN'
  | 'DOMAIN-SUFFIX'
  | 'DOMAIN-KEYWORD'
  | 'IP-CIDR'
  | 'IP-CIDR6'
  | 'PROCESS-NAME';

export interface CustomRuleItem {
  id: string;
  scope?: string;
  enabled: boolean;
  type: CustomRuleType;
  payload: string;
  policy: string;
}

export interface CustomRulesResponse {
  scopes: { id: string; label: string; paths: string[]; group: string; reason?: string }[];
  revision: string;
  undoToken?: string;
  lanDirect: boolean;
  targets: { groups: string[]; manualNodes: string[]; defaultGroup: string };
  repair?: { ids: string[]; token: string };
  rules: CustomRuleItem[];
  chinaDirect: boolean;
  state?: PanelState;
}

export interface DirectServerConfig {
  name: string;
  scheme: 'http' | 'https' | 'socks5';
  host: string;
  port: number;
  username: string;
  proxyDns: boolean;
  bypass: string[];
}

export interface DirectServerItem extends DirectServerConfig {
  id: string;
  hasPassword: boolean;
}

export interface DirectInfo {
  credentialStore: string;
  credentialPersistent: boolean;
  active: true;
  listeners: Record<
    string,
    {
      port: number;
      httpProxy: string;
      socksProxy: string;
      noProxy: string;
      shellCommand: string;
      powershellCommand: string;
      canLaunch: boolean;
    }
  >;
}

export interface DirectServersResponse {
  credentialStore: string;
  credentialPersistent: boolean;
  servers: DirectServerItem[];
  active: boolean;
  direct: DirectInfo | null;
  state?: PanelState;
}

export interface DiscoveredApp {
  id: string;
  label: string;
  bundle: string;
  bundleId?: string;
  paths: string[];
}

export interface TrackedAppProfile extends DiscoveredApp {
  group: string;
  system?: boolean;
  cli?: boolean;
  legacy?: boolean;
  executable?: string;
  missing?: boolean;
  extraPaths?: string[];
}

export interface TrackedAppsResponse {
  items: TrackedAppProfile[];
  mock: boolean;
  endpoint: string;
}

export interface SavedSceneItem {
  name: string;
  choices: Record<string, string>;
}

export interface PreviewResponse {
  source: string;
  closeOld: boolean;
  token: string;
  changes: ChangeItem[];
  expiresIn: number;
}

export interface NetTestGeo {
  ip: string;
  country: string;
  countryCode: string;
  region: string;
  city: string;
  isp: string;
  asn: string;
  timezone: string;
  lat: number | null;
  lon: number | null;
}

export interface NetTestChannelInfo {
  channel: string;
  channelLabel: string;
  expectedNode: string;
  actualNode: string;
  conflict: boolean;
  conflictRule: string;
  probeScope: 'simulation' | 'mixedPort';
}

export type NetTestIpResponse = NetTestChannelInfo & {
  mock: boolean;
  checkedAt: string;
} & (({ ok: true } & NetTestGeo) | { ok: false; error: string });

export type NetTestLookupResponse = {
  mock: boolean;
  checkedAt: string;
  isPrivate: boolean;
} & (({ ok: true } & NetTestGeo) | { ok: false; error: string });

export interface NetTestPrefs {
  auto: boolean;
  sites: Array<{ name: string; url: string }>;
}

export interface NetTestSiteInput {
  id: string;
  name: string;
  url: string;
}

export interface NetTestSiteResult extends NetTestSiteInput {
  ok: boolean;
  reachable: boolean;
  stage: 'queue' | 'dns' | 'proxy' | 'tls' | 'http' | 'panel';
  reason?: string;
  latencyMs: number | null;
  statusCode: number | null;
  checkedAt: string;
  error?: string;
}

export interface NetTestSitesResponse extends NetTestChannelInfo {
  ok: boolean;
  mock: boolean;
  checkedAt: string;
  items: NetTestSiteResult[];
}

export interface AboutInfo {
  version: string;
  build: string;
}

export interface KernelLogsResponse {
  source: 'user' | 'service' | 'mock' | 'external' | 'none';
  lines: string[];
}
