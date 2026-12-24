import type { AppRow, PanelState, ProxyResource } from './api/types';

export function runtimeUnavailable(state: PanelState | null) {
  return ['failed', 'stopped', 'disconnected'].includes(state?.embedded?.runtimeState ?? '');
}

// Keep the latest sample's own status separate from the verdict for the whole row.
export function routeVerdict(row: AppRow) {
  if (!row.valid) return '未绑定';
  if (row.status === '不一致') return '不一致';
  if (row.staleCount || row.check?.preemptedBy || row.evidence?.preemptedBy ||
      row.check?.inconsistentSamples || row.check?.mixedSamples ||
      (row.status === '一致' && row.check?.uncertainSamples)) return '需核对';
  return row.status === '一致' && row.evidence ? '一致' : '待验证';
}

export function sampleAge(start?: string) {
  const stamp = Date.parse(start ?? '');
  if (!Number.isFinite(stamp)) return '本次尚无样本';
  const seconds = Math.max(0, Math.floor((Date.now() - stamp) / 1000));
  if (seconds < 60) return '刚刚';
  if (seconds < 3600) return Math.floor(seconds / 60) + ' 分钟前';
  return new Date(stamp).toLocaleString('zh-CN', { hour12: false });
}

const sourceSuffix = /〔sub:([0-9a-f]{8,32})〕$/;
const limitedFallback = /^🛡 仅此订阅〔sub:([0-9a-f]{8,32})〕备用$/;

export function repairCandidates(target: string, options: string[]) {
  // A re-added subscription has a new ID. Only suggest another limited fallback
  // for a missing limited group. Never suggest a global fallback or a fixed node.
  const scoped = limitedFallback.test(target);
  return options.filter(name => scoped
    ? limitedFallback.test(name)
    : !limitedFallback.test(name) && originalNode(name) === originalNode(target));
}

export function originalNode(name: string) {
  return name.replace(sourceSuffix, '');
}

export function nodeLabel(name: string, provider?: string) {
  const fallback = name.match(limitedFallback);
  if (fallback) return '🛡 限定备用 · ' + (provider || '#' + fallback[1].slice(-6));
  const id = name.match(sourceSuffix)?.[1];
  return id ? originalNode(name) + ' · ' + (provider || '#' + id.slice(-6)) : name;
}

export function nodeLabels(resources?: ProxyResource[]) {
  const providers = new Map(resources?.map(r => [r.name, r.scopeLabel ?? r.provider]));
  return (name: string) => nodeLabel(name, providers.get(name));
}
