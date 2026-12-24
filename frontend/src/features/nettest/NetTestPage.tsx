import { localizeCity, localizeCountry } from '@/shared/ui/location';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  CloudOff,
  Copy,
  Eye,
  EyeOff,
  Gauge,
  Globe,
  Plus,
  RefreshCw,
  RotateCw,
  X,
} from 'lucide-react';
import { useApp } from '@/app/AppContext';
import { panelApi } from '@/shared/api/client';
import type { NetTestIpResponse, NetTestSiteInput, NetTestSiteResult } from '@/shared/api/types';
import { FlagIcon, SiteBrandLogo } from '@/shared/ui/FlagsAndLogos';
import { useToast } from '@/shared/ui/ToastContext';
import { Modal } from '@/shared/ui/Modal';
import { WorldDotMap } from '@/shared/ui/WorldDotMap';
import { copyText, maskIp } from '@/shared/ui/format';
import { AddSiteModal } from './AddSiteModal';
import './nettest.css';

const DEFAULT_SITES: readonly NetTestSiteInput[] = [
  { id: 'apple', name: 'Apple', url: 'https://www.apple.com/' },
  { id: 'github', name: 'GitHub', url: 'https://github.com/' },
  { id: 'google', name: 'Google', url: 'https://www.google.com/' },
  { id: 'youtube', name: 'YouTube', url: 'https://www.youtube.com/' },
  { id: 'openai', name: 'OpenAI', url: 'https://openai.com/' },
  { id: 'claude', name: 'Claude', url: 'https://claude.ai/' },
];

const MAX_SITES = 12;
const SYSTEM_CHANNEL = 'system';

function resultLabel(r: NetTestSiteResult): string {
  if (r.reachable) {
    if (r.statusCode === 403) return '403 拒绝访问';
    if (r.statusCode === 405) return '405 拒绝 HEAD';
    if (!r.ok || (r.statusCode ?? 0) >= 300) return `HTTP ${r.statusCode}`;
    return formatMs(r.latencyMs);
  }
  if (r.reason === 'fake_ip') return '疑似 Fake-IP';
  if (r.reason === 'non_public') return '非公网保护';
  if (r.reason === 'certificate') return '证书未通过';
  if (r.reason === 'timeout') {
    return { queue: '排队', dns: '解析', proxy: '代理', tls: 'TLS', http: 'HTTP', panel: '面板' }[r.stage] + '超时';
  }
  return (r.error || '测速失败').replace(/。$/, '');
}

function diagnosis(site: NetTestSiteInput, r: NetTestSiteResult) {
  if (r.stage === 'panel' || r.stage === 'queue') return r.error;
  const steps = ['dns', 'proxy', 'tls', 'http'];
  const index = steps.indexOf(r.stage);
  const detail = ['地址检查通过', '代理已连接', 'TLS 已验证']
    .filter((_, i) => i < index && (i !== 2 || /^https:/i.test(site.url)));
  if (r.reachable) {
    detail.push(`HTTP ${r.statusCode}（${formatMs(r.latencyMs)}）`);
    if (r.statusCode === 405) detail.push('站点不允许 HEAD 方法');
    else if (r.statusCode === 403) detail.push('站点拒绝访问');
    else if (r.statusCode && r.statusCode >= 300 && r.statusCode < 400) detail.push('未跟随重定向');
  } else detail.push(r.error || '未收到响应');
  return detail.join(' · ');
}

function formatClockTime(iso: string | null): string | null {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  const h = String(date.getHours()).padStart(2, '0');
  const m = String(date.getMinutes()).padStart(2, '0');
  const s = String(date.getSeconds()).padStart(2, '0');
  return `${h}:${m}:${s}`;
}


function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms <= 0) return '—';
  return `${Math.round(ms)} ms`;
}

function msToneClass(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms <= 0) return 'is-muted';
  if (ms <= 400) return '';
  if (ms <= 1000) return 'is-warn';
  return 'is-bad';
}

const CLAUDE_RAYS = Array.from({ length: 13 }, (_, idx) => (idx * 360) / 13);

function NetSiteGlyph({ siteId, name }: { siteId: string; name: string }) {
  const key = `${siteId} ${name}`.toLowerCase();
  if (key.includes('apple')) {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <path
          fill="currentColor"
          d="M18.71 19.5c-.83 1.24-1.71 2.45-3.05 2.47-1.34.03-1.77-.79-3.29-.79-1.53 0-2 .77-3.27.82-1.31.05-2.3-1.32-3.14-2.53C4.25 17 2.94 12.45 4.7 9.39c.87-1.52 2.43-2.48 4.12-2.51 1.28-.02 2.5.87 3.29.87.78 0 2.26-1.07 3.81-.91.65.03 2.47.26 3.64 1.98-.09.06-2.17 1.28-2.15 3.81.03 3.02 2.65 4.03 2.68 4.04-.03.07-.42 1.44-1.38 2.83M15.97 6.33c.67-.81 1.12-1.94 1-3.08-.96.04-2.13.64-2.82 1.45-.61.71-1.15 1.87-1 2.98 1.07.08 2.16-.54 2.82-1.35z"
        />
      </svg>
    );
  }
  if (key.includes('github')) {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <path
          fill="currentColor"
          d="M12 2A10 10 0 0 0 2 12c0 4.42 2.87 8.17 6.84 9.5.5.08.66-.23.66-.5v-1.69c-2.77.6-3.36-1.34-3.36-1.34-.46-1.16-1.11-1.47-1.11-1.47-.91-.62.07-.6.07-.6 1 .07 1.53 1.03 1.53 1.03.87 1.52 2.34 1.07 2.91.83.09-.65.35-1.09.63-1.34-2.22-.25-4.55-1.11-4.55-4.92 0-1.11.38-2 1.03-2.71-.1-.25-.45-1.29.1-2.64 0 0 .84-.27 2.75 1.02.79-.22 1.65-.33 2.5-.33.85 0 1.71.11 2.5.33 1.91-1.29 2.75-1.02 2.75-1.02.55 1.35.2 2.39.1 2.64.65.71 1.03 1.6 1.03 2.71 0 3.82-2.34 4.66-4.57 4.91.36.31.69.92.69 1.85V21c0 .27.16.59.67.5C19.14 20.16 22 16.42 22 12A10 10 0 0 0 12 2z"
        />
      </svg>
    );
  }
  if (key.includes('google')) {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <path
          fill="#4285f4"
          d="M23.5 12.3c0-.8-.1-1.6-.2-2.3H12v4.5h6.5c-.3 1.5-1.1 2.8-2.4 3.6v3h3.9c2.3-2.1 3.5-5.2 3.5-8.8z"
        />
        <path
          fill="#34a853"
          d="M12 24c3.2 0 6-1.1 8-2.9l-3.9-3c-1.1.7-2.5 1.2-4.1 1.2-3.1 0-5.8-2.1-6.8-5H1.2v3.1C3.2 21.3 7.3 24 12 24z"
        />
        <path
          fill="#fbbc05"
          d="M5.2 14.3c-.2-.7-.4-1.5-.4-2.3s.1-1.6.4-2.3V6.6H1.2C.4 8.2 0 10 0 12s.4 3.8 1.2 5.4l4-3.1z"
        />
        <path
          fill="#ea4335"
          d="M12 4.8c1.8 0 3.3.6 4.6 1.8l3.4-3.4C17.9 1.2 15.2 0 12 0 7.3 0 3.2 2.7 1.2 6.6l4 3.1c1-2.9 3.7-4.9 6.8-4.9z"
        />
      </svg>
    );
  }
  if (key.includes('youtube')) {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <rect y="4" width="24" height="16" rx="5" fill="#ff0033" />
        <path fill="#ffffff" d="M9.6 15.8V8.2l6.8 3.8-6.8 3.8z" />
      </svg>
    );
  }
  if (key.includes('openai')) {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <path
          fill="currentColor"
          d="M22.28 9.82a5.98 5.98 0 0 0-.52-4.91 6.05 6.05 0 0 0-6.51-2.9A6.07 6.07 0 0 0 4.98 4.18a5.98 5.98 0 0 0-4 2.9 6.05 6.05 0 0 0 .74 7.1 5.98 5.98 0 0 0 .51 4.91 6.05 6.05 0 0 0 6.51 2.9A5.98 5.98 0 0 0 13.26 24a6.06 6.06 0 0 0 5.77-4.21 5.99 5.99 0 0 0 4-2.9 6.06 6.06 0 0 0-.75-7.07zm-9.02 12.61a4.47 4.47 0 0 1-2.88-1.04l.14-.08 4.78-2.76a.79.79 0 0 0 .39-.68v-6.74l2.02 1.17a.07.07 0 0 1 .04.06v5.58a4.5 4.5 0 0 1-4.49 4.49zm-9.66-4.13a4.47 4.47 0 0 1-.54-3.01l.14.09 4.78 2.75a.77.77 0 0 0 .78 0l5.84-3.37v2.33a.08.08 0 0 1-.03.06L9.74 19.95a4.5 4.5 0 0 1-6.14-1.65zM2.34 7.9a4.49 4.49 0 0 1 2.37-1.97V11.6a.77.77 0 0 0 .39.68l5.81 3.35-2.02 1.17a.08.08 0 0 1-.07 0l-4.83-2.79A4.5 4.5 0 0 1 2.34 7.9zm16.6 3.85-5.84-3.38 2.02-1.16a.08.08 0 0 1 .07 0l4.83 2.79a4.49 4.49 0 0 1-.68 8.1v-5.68a.79.79 0 0 0-.4-.67zm2.01-3.02-.14-.09-4.77-2.78a.78.78 0 0 0-.79 0L9.41 9.23V6.9a.07.07 0 0 1 .03-.06l4.83-2.79a4.5 4.5 0 0 1 6.68 4.66zM8.31 12.86 6.29 11.7a.08.08 0 0 1-.04-.06V6.06a4.5 4.5 0 0 1 7.38-3.45l-.14.08-4.78 2.76a.79.79 0 0 0-.39.68zm1.1-2.37 2.6-1.5 2.6 1.5v3l-2.6 1.5-2.6-1.5z"
        />
      </svg>
    );
  }
  if (key.includes('claude')) {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        {CLAUDE_RAYS.map((deg) => (
          <path
            key={deg}
            d="M11 13L10 1L12.5 0L13 12"
            transform={`rotate(${deg} 12 12)`}
            fill="#d97954"
          />
        ))}
      </svg>
    );
  }
  return <SiteBrandLogo siteId={siteId} name={name} />;
}

export function NetTestPage() {
  const { state, exitIpInfo, exitKey, refreshExitIp, navigate, intent, clearIntent,
    nettestPrefs, nettestSaving, saveNettestPrefs, refreshNettestPrefs, sessionSites, setSessionSites } = useApp();
  const { showToast } = useToast();

  const auto = nettestPrefs?.auto === true;
  const [detailsOpen, setDetailsOpen] = useState(false);
  const customSites = useMemo(() => [...(nettestPrefs?.sites ?? []), ...sessionSites], [nettestPrefs, sessionSites]);
  const [ipData, setIpData] = useState<NetTestIpResponse | null>(() =>
    exitIpInfo && exitIpInfo.ok && state && Boolean(exitIpInfo.mock) === Boolean(state.mock)
      ? exitIpInfo
      : null,
  );
  const [ipLoading, setIpLoading] = useState(false);
  const [ipError, setIpError] = useState<string | null>(null);
  const [ipFailedAt, setIpFailedAt] = useState<string | null>(null);
  const [ipMasked, setIpMasked] = useState(true);

  const [siteResults, setSiteResults] = useState<Record<string, NetTestSiteResult>>({});
  const [testingAllSites, setTestingAllSites] = useState(false);
  const [testingSiteIds, setTestingSiteIds] = useState<Record<string, boolean>>({});
  const [addSiteOpen, setAddSiteOpen] = useState(false);

  const currentSource = exitKey;
  const sourceRef = useRef(currentSource);
  sourceRef.current = currentSource;

  const ipSeqRef = useRef(0);
  const sitesEpochRef = useRef(0);
  const sitesSeqRef = useRef(0);
  const siteLatestSeqRef = useRef<Record<string, number>>({});

  const allSites = useMemo(() => [...DEFAULT_SITES, ...customSites], [customSites]);
  const allSitesRef = useRef(allSites);
  allSitesRef.current = allSites;

  const customSiteIdSet = useMemo(() => new Set(customSites.map((s) => s.id)), [customSites]);

  // Clear leftover cross-page navigation intent so state stays clean
  useEffect(() => {
    if (intent.nettestChannel || intent.fromPage) {
      clearIntent();
    }
  }, [intent.nettestChannel, intent.fromPage, clearIntent]);

  const detectIp = useCallback(async (automatic = false): Promise<NetTestIpResponse | null> => {
    const seq = ++ipSeqRef.current;
    const expectedSource = sourceRef.current;
    setIpError(null);
    setIpLoading(true);
    try {
      const res = await refreshExitIp(SYSTEM_CHANNEL, !automatic);
      if (seq !== ipSeqRef.current || expectedSource !== sourceRef.current) {
        return null;
      }
      if (!res) throw new Error('暂时无法获取出口 IP，请重试。');
      setIpData(res);
      if (!res.ok) {
        setIpError(res.error || '暂时无法获取出口 IP');
        setIpFailedAt(res.checkedAt || new Date().toISOString());
      } else {
        setIpError(null);
        setIpFailedAt(null);
      }
      return res;
    } catch (err) {
      if (seq !== ipSeqRef.current || expectedSource !== sourceRef.current) {
        return null;
      }
      const msg = err instanceof Error ? err.message : '暂时无法获取出口 IP';
      setIpData(null);
      setIpError(msg);
      setIpFailedAt(new Date().toISOString());
      return null;
    } finally {
      if (seq === ipSeqRef.current) {
        setIpLoading(false);
      }
    }
  }, [refreshExitIp]);

  const testSites = useCallback(
    async (sitesToTest: NetTestSiteInput[], isBatch: boolean, automatic = false): Promise<NetTestSiteResult[] | null> => {
      if (sitesToTest.length === 0) return [];
      const expectedSource = sourceRef.current;
      const epoch = isBatch ? ++sitesEpochRef.current : sitesEpochRef.current;
      const seq = ++sitesSeqRef.current;
      for (const s of sitesToTest) {
        siteLatestSeqRef.current[s.id] = seq;
      }

      if (isBatch) {
        setTestingAllSites(true);
        setTestingSiteIds({});
      } else {
        setTestingSiteIds((prev) => {
          const next = { ...prev };
          for (const s of sitesToTest) next[s.id] = true;
          return next;
        });
      }

      try {
        const res = await panelApi.nettestSites({
          channel: SYSTEM_CHANNEL,
          automatic,
          sites: sitesToTest,
        });
        if (epoch !== sitesEpochRef.current || expectedSource !== sourceRef.current) {
          return null;
        }
        if (res.items) {
          setSiteResults((prev) => {
            const next = isBatch ? {} : { ...prev };
            if (isBatch) {
              for (const [id, existing] of Object.entries(prev)) {
                if ((siteLatestSeqRef.current[id] ?? 0) > seq) {
                  next[id] = existing;
                }
              }
            }
            for (const item of res.items) {
              const latestSeq = siteLatestSeqRef.current[item.id] ?? 0;
              if (isBatch ? latestSeq <= seq : latestSeq === seq) {
                next[item.id] = item;
              }
            }
            return next;
          });
        }
        return res.items || [];
      } catch (err) {
        if (epoch === sitesEpochRef.current && expectedSource === sourceRef.current) {
          const msg = err instanceof Error ? err.message : '网站连通性测速失败';
          setSiteResults(prev => {
            const next = { ...prev };
            for (const site of sitesToTest) {
              if (siteLatestSeqRef.current[site.id] === seq) {
                next[site.id] = { ...site, ok: false, reachable: false, stage: 'panel', latencyMs: null, statusCode: null,
                  checkedAt: new Date().toISOString(), error: '测速失败' };
              }
            }
            return next;
          });
          showToast(msg);
        }
        return null;
      } finally {
        if (isBatch) {
          if (epoch === sitesEpochRef.current) {
            setTestingAllSites(false);
          }
        } else if (epoch === sitesEpochRef.current && expectedSource === sourceRef.current) {
          setTestingSiteIds((prev) => {
            const next = { ...prev };
            for (const s of sitesToTest) {
              if (siteLatestSeqRef.current[s.id] === seq) {
                delete next[s.id];
              }
            }
            return next;
          });
        }
      }
    },
    [showToast],
  );

  useEffect(() => {
    sourceRef.current = currentSource;
    ipSeqRef.current += 1;
    sitesEpochRef.current += 1;
    sitesSeqRef.current += 1;
    siteLatestSeqRef.current = {};
    setIpData(null);
    setIpError(null);
    setIpFailedAt(null);
    setIpLoading(false);
    setSiteResults({});
    setTestingAllSites(false);
    setTestingSiteIds({});

    if (currentSource && auto) {
      void detectIp(true);
      void testSites(allSitesRef.current, true, true);
    }
    return () => {
      sourceRef.current = '';
      ipSeqRef.current += 1;
      sitesEpochRef.current += 1;
    };
  }, [currentSource, detectIp, testSites, auto]);

  async function handleRetestAll() {
    const [ipRes, siteItems] = await Promise.all([detectIp(), testSites(allSites, true)]);
    if (!ipRes || !siteItems) return;
    if (!ipRes.ok) {
      showToast(ipRes.error);
      return;
    }
    showToast(`出口 IP 检测完成，${siteItems.filter(item => item.reachable).length} / ${siteItems.length} 个网站有响应`);
  }

  async function handleTestAllSites() {
    const items = await testSites(allSites, true);
    if (items) {
      const count = items.filter(item => item.reachable).length;
      showToast(`网站测速完成，${count} / ${items.length} 有响应`);
    }
  }

  async function handleTestSingleSite(site: NetTestSiteInput) {
    const items = await testSites([site], false);
    if (items && items[0]) {
      const r = items[0];
      showToast(`${site.name} · ${diagnosis(site, r)}`);
    }
  }

  async function handleAddCustomSite(site: NetTestSiteInput, temporary: boolean) {
    if (!nettestPrefs || nettestSaving) throw new Error('请先重新读取网络测试偏好。');
    if (temporary) {
      await panelApi.validateNettestSite(site);
      setSessionSites([...sessionSites, site]);
    } else {
      await saveNettestPrefs({ ...nettestPrefs, sites: [...nettestPrefs.sites, site] });
    }
    showToast(`已添加站点「${site.name}」${temporary ? '，仅本次使用' : ''}`);
    if (auto && currentSource && currentSource === sourceRef.current) void testSites([site], false, true);
  }

  async function handleRemoveCustomSite(siteId: string) {
    const target = customSites.find(s => s.id === siteId);
    if (!target) return;
    if (sessionSites.includes(target)) {
      setSessionSites(sessionSites.filter(s => s.id !== siteId));
    } else if (nettestPrefs) {
      try {
        await saveNettestPrefs({ ...nettestPrefs, sites: nettestPrefs.sites.filter(s => s.id !== siteId) });
      } catch (err) {
        showToast(err instanceof Error ? err.message : '无法确认移除结果，请核对列表。');
        return;
      }
    }
    siteLatestSeqRef.current[siteId] = ++sitesSeqRef.current;
    setSiteResults((prev) => {
      const copy = { ...prev };
      delete copy[siteId];
      return copy;
    });
    showToast(`已移除站点「${target.name}」`);
  }

  async function handleCopyIp() {
    if (!ipData?.ok || !ipData.ip) return;
    const copied = await copyText(ipData.ip);
    showToast(copied ? '已复制出口 IP' : '复制失败，请手动选中复制');
  }

  const mixedPort = state?.kernel?.mixedPort ?? (state?.embedded?.active ? state.embedded.mixedPort : null);
  const httpPort = state?.kernel?.httpPort ?? null;
  const portTagLabel = state?.mock
    ? mixedPort
      ? `模拟端口 · ${mixedPort}`
      : '模拟样本'
    : mixedPort
      ? `混合端口 · ${mixedPort}`
      : httpPort
        ? `HTTP 端口 · ${httpPort}`
        : '混合端口';
  const sitesScopePrefix = state?.mock ? '模拟端口' : '混合端口';

  const isIpOk = Boolean(ipData?.ok) && !ipError;
  const isIpFailed = Boolean(ipError) && !ipLoading && !isIpOk;
  const isBusyAll = ipLoading || testingAllSites;

  const { testedCount, responseCount, latestCheckedIso } = useMemo(() => {
    let tested = 0;
    let ok = 0;
    let latestTs = 0;
    let latestIso: string | null = null;

    const consider = (iso?: string | null) => {
      if (!iso) return;
      const t = Date.parse(iso);
      if (Number.isFinite(t) && t > latestTs) {
        latestTs = t;
        latestIso = iso;
      }
    };

    consider(ipData?.checkedAt);
    consider(ipFailedAt);

    for (const s of allSites) {
      const r = siteResults[s.id];
      if (!r) continue;
      tested += 1;
      if (r.reachable) ok += 1;
      consider(r.checkedAt);
    }

    return { testedCount: tested, responseCount: ok, latestCheckedIso: latestIso };
  }, [allSites, siteResults, ipData?.checkedAt, ipFailedAt]);

  const lastCheckedClock = formatClockTime(latestCheckedIso);
  const lastCheckedText = lastCheckedClock
    ? `上次检测 ${lastCheckedClock}`
    : isBusyAll
      ? '正在检测...'
      : '尚未检测';

  const ipDisplay = isIpOk && ipData?.ok ? (ipMasked ? maskIp(ipData.ip) : ipData.ip) : ipLoading ? '正在探测...' : '—';
  const isLongIp = isIpOk && ipData?.ok && !ipMasked && ipData.ip.length > 18;

  const countryZh = isIpOk && ipData?.ok ? localizeCountry(ipData.countryCode, ipData.country) : '';
  const cityZh = isIpOk && ipData?.ok ? localizeCity(ipData.city) : '';
  const locationParts: string[] = [];
  if (countryZh) locationParts.push(countryZh);
  if (cityZh && cityZh !== countryZh) locationParts.push(cityZh);
  const locationText =
    locationParts.length > 0
      ? locationParts.join(' · ')
      : isIpOk && ipData?.ok
        ? ipData.countryCode || '未知地区'
        : ipLoading
          ? '正在定位...'
          : '等待检测';
  const pinCityLabel = cityZh || countryZh || undefined;

  const addressType =
    isIpOk && ipData?.ok ? (ipData.ip.includes(':') ? 'IPv6' : 'IPv4') : '—';

  const errorSummaryText = testedCount
    ? `${ipError} 已测 ${testedCount} 个站点，${responseCount} 个有响应。可单独重试 IP 检测。`
    : ipError || '可单独重试 IP 检测，或前往设置检查混合端口配置。';

  const sitesSummaryText = testingAllSites
    ? `${sitesScopePrefix} · 测速中...`
    : testedCount > 0
      ? `${sitesScopePrefix} · ${responseCount}/${allSites.length} 有响应`
      : `${sitesScopePrefix} · ${allSites.length} 个站点待测`;

  return (
    <section className={isIpFailed ? 'page nettest-page nt-nfail' : 'page nettest-page'} aria-label="网络测试">
      <div className="nt-head">
        <h1 className="nt-title">网络测试</h1>
        <div className="nt-head-right head-actions">
          <span className="nt-mut nt-site-sub num" title={lastCheckedText}>{lastCheckedText}</span>
          <button type="button" className="nt-link-btn" onClick={() => setDetailsOpen(true)}>
            探测说明与诊断
          </button>
          {nettestPrefs ? (
            <button type="button" className="nt-bt is-soft" role="switch" aria-label="自动探测"
              aria-checked={auto} disabled={nettestSaving}
              title="控制面板出口 IP 查询及网站自动测速，关闭后仅手动运行"
              onClick={() => void saveNettestPrefs({ ...nettestPrefs, auto: !auto })
                .catch(err => showToast(err instanceof Error ? err.message : '保存失败，请核对开关'))}>
              {auto ? '自动探测 · 开' : '仅手动'}
            </button>
          ) : (
            <button type="button" className="nt-bt is-soft" onClick={() => void refreshNettestPrefs()}>
              重读探测偏好
            </button>
          )}
          <button
            type="button"
            className="nt-bt is-primary"
            disabled={isBusyAll}
            onClick={() => void handleRetestAll()}
          >
            <RefreshCw size={14} className={isBusyAll ? 'net-spin' : undefined} />
            {isBusyAll ? '检测中...' : '全部重测'}
          </button>
        </div>
      </div>

      {isIpFailed ? (
        <article className="nt-card nt-error-card" role="alert">
          <div className="nt-ttl-row">
            <div className="nt-ttl-left">
              <div className="nt-ttl-head">
                <span className="nt-glyph">
                  <Globe size={19} />
                </span>
                <h3 className="nt-card-title">面板出口 IP</h3>
              </div>
              <span className="nt-tag">{portTagLabel}</span>
            </div>
          </div>

          <div className="nt-error-body">
            <div className="nt-error-main">
              <span className="nt-bigicon" aria-hidden="true">
                <CloudOff size={26} />
              </span>
              <div>
                <strong className="nt-error-title">暂时无法获取出口 IP</strong>
                <span className="nt-error-desc">{errorSummaryText}</span>
              </div>
            </div>

            <div className="nt-error-actions">
              <button
                type="button"
                className="nt-bt"
                onClick={() => navigate('settings')}
              >
                检查设置
              </button>
              <button
                type="button"
                className="nt-bt is-primary"
                disabled={ipLoading}
                onClick={() => void detectIp()}
              >
                <RotateCw size={14} className={ipLoading ? 'net-spin' : undefined} />
                重试 IP 检测
              </button>
            </div>
          </div>
        </article>
      ) : (
        <article className="nt-card nt-wide">
          <div className="nt-info">
            <div className="nt-ttl-row">
              <div className="nt-ttl-left">
                <div className="nt-ttl-head">
                  <span className="nt-glyph">
                    <Globe size={19} />
                  </span>
                  <h3 className="nt-card-title">面板出口 IP</h3>
                </div>
                <span className="nt-tag">{portTagLabel}</span>
              </div>
              <button
                type="button"
                className="nt-icon-plain"
                title="刷新出口 IP"
                aria-label="刷新出口 IP"
                disabled={ipLoading}
                onClick={() => void detectIp()}
              >
                <RefreshCw size={15} className={ipLoading ? 'net-spin' : undefined} />
              </button>
            </div>

            <div className="nt-ip-row">
              <strong
                className={`nt-ipbig num${ipMasked ? '' : ' selectable'}${isLongIp ? ' is-long' : ''}${
                  ipLoading && !isIpOk ? ' is-loading' : ''
                }`}
                title={isIpOk && ipData?.ok ? (ipMasked ? '已脱敏隐藏' : ipData.ip) : undefined}
              >
                {ipDisplay}
              </strong>
              {isIpOk && ipData?.ok && (
                <div className="nt-ip-actions">
                  <button
                    type="button"
                    className="nt-icon-plain"
                    aria-pressed={!ipMasked}
                    aria-label={ipMasked ? '显示完整 IP' : '隐藏 IP'}
                    title={ipMasked ? '显示完整 IP' : '隐藏 IP'}
                    onClick={() => setIpMasked((prev) => !prev)}
                  >
                    {ipMasked ? <EyeOff size={17} /> : <Eye size={17} />}
                  </button>
                  <button
                    type="button"
                    className="nt-icon-plain"
                    aria-label="复制出口 IP"
                    title="复制出口 IP"
                    onClick={() => void handleCopyIp()}
                  >
                    <Copy size={16} />
                  </button>
                </div>
              )}
            </div>

            <div className="nt-city-row">
              <FlagIcon
                code={isIpOk && ipData?.ok ? ipData.countryCode : undefined}
                name={isIpOk && ipData?.ok ? ipData.country : undefined}
                className="nt-flag"
              />
              <b className="nt-city">{locationText}</b>
            </div>

            <div className="nt-rule" />

            <div className="nt-kv">
              <div>
                <span className="nt-mut">运营商</span>
                <strong title={isIpOk && ipData?.ok ? ipData.isp : undefined}>
                  {isIpOk && ipData?.ok ? ipData.isp || '—' : '—'}
                </strong>
              </div>
              <div>
                <span className="nt-mut">自治系统</span>
                <strong className="num">
                  {isIpOk && ipData?.ok ? ipData.asn || '—' : '—'}
                </strong>
              </div>
              <div>
                <span className="nt-mut">时区</span>
                <strong title={isIpOk && ipData?.ok ? ipData.timezone : undefined}>
                  {isIpOk && ipData?.ok ? ipData.timezone || '—' : '—'}
                </strong>
              </div>
              <div>
                <span className="nt-mut">地址类型</span>
                <strong>{addressType}</strong>
              </div>
            </div>
          </div>

          <WorldDotMap
            lat={isIpOk && ipData?.ok ? ipData.lat : null}
            lon={isIpOk && ipData?.ok ? ipData.lon : null}
            cityLabel={pinCityLabel}
            coordLabel={ipLoading && !isIpOk ? '正在定位...' : isIpOk ? undefined : '等待检测'}
          />
        </article>
      )}

      <article className="nt-card nt-sitelist">
        <div className="nt-ttl-row">
          <div className="nt-sitelist-head-left">
            <div className="nt-ttl-head">
              <span className="nt-glyph">
                <Activity size={19} />
              </span>
              <h3 className="nt-card-title">网站连通性</h3>
            </div>
            <span className="nt-mut num">{sitesSummaryText}</span>
          </div>

          <div className="nt-sitelist-head-right">
            <button
              type="button"
              className="nt-link-btn"
              disabled={allSites.length >= MAX_SITES || !nettestPrefs || nettestSaving}
              title={allSites.length >= MAX_SITES ? '最多支持 12 个测试站点' : '添加自定义测试站点'}
              onClick={() => setAddSiteOpen(true)}
            >
              <Plus size={14} />
              添加站点
            </button>
            <button
              type="button"
              className="nt-bt is-soft"
              disabled={testingAllSites}
              onClick={() => void handleTestAllSites()}
            >
              <Gauge size={15} />
              {testingAllSites ? '测速中...' : '全部测速'}
            </button>
          </div>
        </div>

        <div className="nt-sites">
          {allSites.map((site) => {
            const res = siteResults[site.id];
            const isCustom = customSiteIdSet.has(site.id);
            const isTesting = testingAllSites || Boolean(testingSiteIds[site.id]);
            const isErr = !isTesting && Boolean(res) && !res.reachable;

            const cardClass = [
              'nt-site-card',
              'site-tile',
              isErr ? 'is-err' : '',
              isTesting ? 'is-busy' : '',
            ]
              .filter(Boolean)
              .join(' ');

            const msLabel = isTesting ? '测速中...' : res ? resultLabel(res) : '待测';
            const subStatusText = !isTesting && res?.ok ? `HTTP ${res.statusCode}` : msLabel;

            return (
              <div
                key={site.id}
                className={cardClass}
                role="button"
                tabIndex={0}
                aria-disabled={isTesting}
                aria-label={`${site.name}，点击重新测速`}
                title={`${site.name} · ${res ? diagnosis(site, res) : '待测'} · 点击单独测速`}
                onClick={() => {
                  if (!isTesting) void handleTestSingleSite(site);
                }}
                onKeyDown={(e) => {
                  if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ') && !isTesting) {
                    e.preventDefault();
                    void handleTestSingleSite(site);
                  }
                }}
              >
                <div className="nt-site-left">
                  <span className="nt-site-icon">
                    <NetSiteGlyph siteId={site.id} name={site.name} />
                  </span>
                  <div className="nt-site-info">
                    <b className="nt-site-name">{site.name}</b>
                    {isIpFailed ? (
                      <span className={`nt-site-sub${isErr ? ' is-err' : ''}`}>
                        {subStatusText}
                      </span>
                    ) : (
                      <span
                        className={`nt-site-latency num ${isErr || (res && !res.ok) ? 'nt-site-sub' : ''} ${
                          isTesting || !res
                            ? 'is-muted'
                            : isErr
                              ? 'is-bad'
                              : !res.ok ? 'is-warn' : msToneClass(res.latencyMs)
                        }`}
                      >
                        {msLabel}
                      </span>
                    )}
                  </div>
                </div>

                <div className="nt-site-right">
                  {isIpFailed && !isTesting && res?.ok && (
                    <span className={`nt-site-latency num ${msToneClass(res.latencyMs)}`}>
                      {formatMs(res.latencyMs)}
                    </span>
                  )}
                  {isErr ? (
                    <button
                      type="button"
                      className="nt-retry-btn"
                      disabled={isTesting}
                      aria-label={`重试 ${site.name}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        void handleTestSingleSite(site);
                      }}
                    >
                      重试
                      <RotateCw size={14} />
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="nt-spin-btn"
                      disabled={isTesting}
                      aria-label={`重测 ${site.name}`}
                      title={`重测 ${site.name}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        void handleTestSingleSite(site);
                      }}
                    >
                      <RotateCw size={16} className={isTesting ? 'net-spin' : undefined} />
                    </button>
                  )}
                </div>

                {isCustom && (
                  <button
                    type="button"
                    className="nt-site-remove"
                    disabled={nettestSaving}
                    aria-label={`移除站点 ${site.name}`}
                    title={`移除站点 ${site.name}`}
                    onClick={(e) => {
                      e.stopPropagation();
                      handleRemoveCustomSite(site.id);
                    }}
                  >
                    <X size={12} />
                  </button>
                )}
              </div>
            );
          })}
        </div>
      </article>

      <Modal open={detailsOpen} title="探测说明与诊断" onClose={() => setDetailsOpen(false)}>
        <div className="net-modal-form">
          {state?.mock && <strong>当前为模拟数据，不会访问外部站点。</strong>}
          <p>开启自动探测后，面板启动或出口变化时向 ipwho.is 查询出口 IP 和归属地。
            进入本页或在本页切换出口还会测试下列站点，添加后会测试新站点。关闭后仅手动运行。</p>
          <p>面板在本机解析站点，通过混合或 HTTP 端口连接已核对的公网 IP。
            HTTPS 使用原域名验证证书。只发送 HEAD，不跟随跳转，域名规则可能与实际应用不同。</p>
          <p>收到 HTTP 响应表示连接已建立。账号、模型和 API 可用性未验证。
            请在应用分流查看目标 App 的新连接，没有新连接时仍待验证。</p>
          {allSites.map(site => (
            <div key={site.id}>
              <strong>{site.name} · {site.url.split('/')[2].split(/[?#]/)[0]}
                {sessionSites.includes(site) ? ' · 仅本次' : customSiteIdSet.has(site.id) ? ' · 已保存' : ''}</strong>
              <div className="net-form-hint">
                {testingAllSites || testingSiteIds[site.id] ? '测速中...' : siteResults[site.id]
                  ? diagnosis(site, siteResults[site.id]) : '待测'}
              </div>
            </div>
          ))}
        </div>
      </Modal>

      <AddSiteModal
        auto={auto}
        open={addSiteOpen}
        existingSites={allSites}
        onClose={() => setAddSiteOpen(false)}
        onAdd={handleAddCustomSite}
      />
    </section>
  );
}

export default NetTestPage;
