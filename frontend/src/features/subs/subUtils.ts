import type { AppRow, PanelState, ProxyResource, QuotaInfo } from '@/shared/api/types';

export const RING_RADIUS = 30;
export const RING_CIRCUMFERENCE = Number((2 * Math.PI * RING_RADIUS).toFixed(2));

export const INTERVAL_PRESETS: ReadonlyArray<{ value: number; label: string }> = [
  { value: 300, label: '每 5 分钟' },
  { value: 1800, label: '每 30 分钟' },
  { value: 3600, label: '每 1 小时' },
  { value: 21600, label: '每 6 小时' },
  { value: 43200, label: '每 12 小时' },
  { value: 86400, label: '每 1 天' },
  { value: 604800, label: '每 7 天' },
];

export function formatInterval(seconds: number | null | undefined): string {
  const s = typeof seconds === 'number' && Number.isFinite(seconds) && seconds > 0 ? Math.round(seconds) : 3600;
  if (s % 86400 === 0) return `每 ${s / 86400} 天`;
  if (s % 3600 === 0) return `每 ${s / 3600} 小时`;
  if (s % 60 === 0) return `每 ${s / 60} 分钟`;
  return `每 ${s} 秒`;
}

/**
 * Strip path, query parameters, tokens, and credentials from subscription URLs.
 * Only returns the hostname for UI rendering.
 */
export function getSanitizedSubHost(rawUrl: string): string {
  const trimmed = (rawUrl || '').trim();
  if (!trimmed) return '未知来源';
  try {
    const parsed = new URL(trimmed);
    return parsed.hostname.replace(/\.$/, '') || '未知来源';
  } catch {
    const withoutScheme = trimmed.replace(/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//, '');
    const authority = withoutScheme.split(/[/?#]/)[0] || '';
    const hostPort = authority.includes('@') ? authority.split('@').pop() || '' : authority;
    const host = hostPort.replace(/:\d+$/, '').trim();
    return host || '未知来源';
  }
}

export function validateSubUrl(rawUrl: string): string | null {
  const trimmed = rawUrl.trim();
  if (!trimmed || trimmed.length < 8 || trimmed.length > 2048) {
    return '请输入有效的 HTTP 或 HTTPS 订阅链接（8–2048 个字符）。';
  }
  for (let i = 0; i < trimmed.length; i += 1) {
    const code = trimmed.charCodeAt(i);
    if (/\s/.test(trimmed[i]) || code < 32 || code === 127) {
      return '订阅链接不能包含空格或控制字符。';
    }
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return '请输入有效的 HTTP 或 HTTPS 订阅链接。';
  }
  if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || !parsed.hostname) {
    return '订阅链接仅支持 http:// 或 https:// 地址。';
  }
  if (parsed.username || parsed.password) {
    return '订阅链接不能包含内嵌账号或密码。';
  }
  return null;
}

export interface QuotaGaugeData {
  used: number;
  total: number;
  remainPct: number;
  dashOffset: number;
  tone: 'ok' | 'warn' | 'bad';
}

export function calcQuotaGauge(quota: QuotaInfo | null | undefined): QuotaGaugeData | null {
  if (
    !quota ||
    typeof quota.upload !== 'number' ||
    !Number.isFinite(quota.upload) ||
    quota.upload < 0 ||
    typeof quota.download !== 'number' ||
    !Number.isFinite(quota.download) ||
    quota.download < 0 ||
    typeof quota.total !== 'number' ||
    !Number.isFinite(quota.total) ||
    quota.total <= 0
  ) {
    return null;
  }
  const used = quota.upload + quota.download;
  const remainRatio = Math.max(0, Math.min(1, (quota.total - used) / quota.total));
  const remainPct = Math.round(remainRatio * 100);
  const dashOffset = Number((RING_CIRCUMFERENCE * (1 - remainRatio)).toFixed(2));
  const tone: QuotaGaugeData['tone'] = remainPct <= 10 ? 'bad' : remainPct <= 25 ? 'warn' : 'ok';
  return {
    used,
    total: quota.total,
    remainPct,
    dashOffset,
    tone,
  };
}

/**
 * Derive which tracked apps currently route through nodes supplied by `subName`.
 */
export function resolveAppsForSubscription(subName: string, state: PanelState | null) {
  let uncertain = false;
  if (!subName || !state) return { usedApps: [] as AppRow[], uncertain };
  const resMap = new Map<string, ProxyResource>();
  for (const res of state.resources || []) {
    resMap.set(res.name, res);
  }

  const usedApps = (state.apps || []).filter((app) => {
    if (!app.valid || !app.selected) return false;
    // Count one current assignment. A previous leaf of a dynamic group or
    // an off-policy connection must not make another subscription look active.
    let target = app.selected;
    const visited = new Set<string>();
    while (resMap.get(target)?.group && !visited.has(target)) {
      visited.add(target);
      target = resMap.get(target)?.current || '';
    }
    const leaf = resMap.get(target);
    if (!leaf || leaf.group) return false;
    if (app.node === target && app.evidence?.providerUncertain) {
      if (leaf.provider === subName || leaf.providerSources?.includes(subName)) uncertain = true;
      return false;
    }
    if (leaf.providerSources?.length) {
      if (!leaf.providerSources.includes(subName)) return false;
      const confirmed = app.node === target && app.status === '一致' && app.evidence?.provider;
      if (!confirmed) uncertain = true;
      return confirmed === subName;
    }
    return leaf.provider === subName;
  });
  return { usedApps, uncertain };
}
