export function formatSpeed(bytesPerSec: number | null | undefined): string {
  const v = Number(bytesPerSec ?? 0);
  if (!Number.isFinite(v) || v <= 0) return '0 B/s';
  if (v < 1024) return `${Math.round(v)} B/s`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB/s`;
  if (v < 1024 * 1024 * 1024) return `${(v / (1024 * 1024)).toFixed(2)} MB/s`;
  return `${(v / (1024 * 1024 * 1024)).toFixed(2)} GB/s`;
}

export function formatBytes(bytes: number | null | undefined): string {
  const v = Number(bytes ?? 0);
  if (!Number.isFinite(v) || v <= 0) return '0 B';
  if (v < 1024) return `${Math.round(v)} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  if (v < 1024 * 1024 * 1024) return `${(v / (1024 * 1024)).toFixed(1)} MB`;
  if (v < 1024 * 1024 * 1024 * 1024) return `${(v / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  return `${(v / (1024 * 1024 * 1024 * 1024)).toFixed(2)} TB`;
}

export function maskIp(ip: string): string {
  if (!ip) return '—';
  if (ip.includes('.')) {
    const parts = ip.split('.');
    if (parts.length === 4) {
      return `${parts[0]}.${parts[1]}.•••.${parts[3]}`;
    }
  }
  if (ip.includes(':')) {
    const parts = ip.split(':').filter(Boolean);
    if (parts.length >= 2) {
      return `${parts[0]}:••••:${parts[parts.length - 1]}`;
    }
  }
  return ip;
}

export function formatLatency(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms <= 0) return '未测';
  return `${Math.round(ms)}ms`;
}

export function latencyTone(ms: number | null | undefined): 'ok' | 'warn' | 'bad' | 'muted' {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms <= 0) return 'muted';
  if (ms <= 110) return 'ok';
  if (ms <= 260) return 'warn';
  return 'bad';
}

export function formatRelativeTime(isoOrEpoch: string | number | null | undefined): string {
  if (!isoOrEpoch) return '未更新';
  const date = typeof isoOrEpoch === 'number'
    ? new Date(isoOrEpoch > 1e12 ? isoOrEpoch : isoOrEpoch * 1000)
    : new Date(isoOrEpoch);
  if (Number.isNaN(date.getTime())) return String(isoOrEpoch);
  const diffSec = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
  if (diffSec < 15) return '刚刚';
  if (diffSec < 60) return `${diffSec} 秒前`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin} 分钟前`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr} 小时前`;
  const diffDay = Math.floor(diffHr / 24);
  return `${diffDay} 天前`;
}

export function formatExpireInfo(expireEpochOrIso: string | number | null | undefined): {
  dateText: string;
  daysLeft: number | null;
} {
  if (!expireEpochOrIso) return { dateText: '未提供', daysLeft: null };
  const date = typeof expireEpochOrIso === 'number'
    ? new Date(expireEpochOrIso > 1e12 ? expireEpochOrIso : expireEpochOrIso * 1000)
    : new Date(expireEpochOrIso);
  if (Number.isNaN(date.getTime())) return { dateText: '未提供', daysLeft: null };
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  const daysLeft = Math.ceil((date.getTime() - Date.now()) / (24 * 3600 * 1000));
  return { dateText: `${y}-${m}-${d}`, daysLeft };
}

export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback below
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', 'true');
    ta.className = 'sr-copy-hidden';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

export function buildTerminalProxyCommand(port: number): string {
  const p = Number.isFinite(port) && port > 0 ? port : 17890;
  return `export https_proxy=http://127.0.0.1:${p} http_proxy=http://127.0.0.1:${p} all_proxy=socks5://127.0.0.1:${p}`;
}
