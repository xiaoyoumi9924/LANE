import { useEffect, useId, useState } from 'react';

/* ============================================================
 * Region helpers
 * ========================================================== */

export type RegionCode =
  | 'HK'
  | 'JP'
  | 'SG'
  | 'US'
  | 'TW'
  | 'CN'
  | 'GB'
  | 'DE'
  | 'KR'
  | 'NL'
  | 'DIRECT'
  | 'AUTO'
  | 'OTHER';

const REGION_CODES: readonly RegionCode[] = [
  'HK', 'JP', 'SG', 'US', 'TW', 'CN',
  'GB', 'DE', 'KR', 'NL', 'DIRECT', 'AUTO', 'OTHER',
];

const COUNTRY_TO_REGION: Record<string, RegionCode> = {
  HK: 'HK',
  JP: 'JP',
  SG: 'SG',
  US: 'US',
  TW: 'TW',
  CN: 'CN',
  GB: 'GB',
  UK: 'GB',
  DE: 'DE',
  KR: 'KR',
  NL: 'NL',
};

/** Keyword table matched against node names (Chinese first, then English). */
const NAME_KEYWORDS: ReadonlyArray<{ code: RegionCode; words: string[] }> = [
  { code: 'HK', words: ['香港', 'hong kong', 'hongkong'] },
  { code: 'JP', words: ['日本', '东京', '大阪', 'japan', 'tokyo', 'osaka'] },
  { code: 'SG', words: ['新加坡', '狮城', 'singapore'] },
  { code: 'US', words: ['美国', '洛杉矶', '凤凰城', '硅谷', 'united states', 'los angeles', 'phoenix', 'silicon valley', 'usa'] },
  { code: 'TW', words: ['台湾', '台北', 'taiwan', 'taipei'] },
  { code: 'CN', words: ['中国', 'china', 'mainland'] },
  { code: 'GB', words: ['英国', '伦敦', 'united kingdom', 'london'] },
  { code: 'DE', words: ['德国', '法兰克福', 'germany', 'frankfurt'] },
  { code: 'KR', words: ['韩国', '首尔', 'korea', 'seoul'] },
  { code: 'NL', words: ['荷兰', 'netherlands', 'amsterdam'] },
];

export function guessRegionCode(name?: string, countryCode?: string): RegionCode {
  const nameText = (name ?? '').toLowerCase();
  const codeText = (countryCode ?? '').trim().toUpperCase();

  // Explicit connection modes come from the node name and take priority.
  if (nameText.includes('直连') || nameText.includes('direct')) return 'DIRECT';
  if (nameText.includes('自动') || nameText.includes('auto')) return 'AUTO';

  // Authoritative two-letter country code wins over fuzzy name matching.
  const fromCountry = COUNTRY_TO_REGION[codeText];
  if (fromCountry) return fromCountry;

  for (const entry of NAME_KEYWORDS) {
    for (const word of entry.words) {
      if (nameText.includes(word)) return entry.code;
    }
  }

  return 'OTHER';
}

export function regionLabel(code: RegionCode): string {
  switch (code) {
    case 'HK': return '香港';
    case 'JP': return '日本';
    case 'SG': return '新加坡';
    case 'US': return '美国';
    case 'TW': return '台湾';
    case 'CN': return '中国';
    case 'GB': return '英国';
    case 'DE': return '德国';
    case 'KR': return '韩国';
    case 'NL': return '荷兰';
    case 'DIRECT': return '直连';
    case 'AUTO': return '自动';
    case 'OTHER': return '其他';
  }
}

function resolveRegion(code?: string, name?: string): RegionCode {
  const upper = (code ?? '').trim().toUpperCase();
  if ((REGION_CODES as readonly string[]).includes(upper)) {
    return upper as RegionCode;
  }
  return guessRegionCode(name, code);
}

/** React useId() values contain colons; strip them for safe SVG fragment ids. */
function cleanId(raw: string): string {
  return raw.replace(/:/g, '');
}

/** Generate a five-pointed star path, used by the CN and US flags. */
function starPoints(cx: number, cy: number, outer: number, inner: number): string {
  let d = '';
  for (let i = 0; i < 10; i += 1) {
    const radius = i % 2 === 0 ? outer : inner;
    const angle = (Math.PI / 5) * i - Math.PI / 2;
    const x = cx + radius * Math.cos(angle);
    const y = cy + radius * Math.sin(angle);
    d += `${i === 0 ? 'M' : 'L'}${x.toFixed(2)} ${y.toFixed(2)} `;
  }
  return `${d}Z`;
}

/* ============================================================
 * BrandLogo — v5 3D blue/violet glass globe + glowing orbit ring
 * ========================================================== */

export function BrandLogo({ className }: { className?: string }) {
  const uid = cleanId(useId());
  const globeId = `${uid}-globe`;
  const ringId = `${uid}-ring`;
  const orbId = `${uid}-orb`;
  const cls = className ? `brand-logo ${className}` : 'brand-logo';

  return (
    <svg className={cls} viewBox="0 0 64 64" fill="none" role="img" aria-label="LANE">
      <defs>
        <radialGradient id={globeId} cx="35%" cy="28%" r="72%">
          <stop offset="0%" stopColor="#e8f3ff" />
          <stop offset="32%" stopColor="#7c98ff" />
          <stop offset="72%" stopColor="#6046f0" />
          <stop offset="100%" stopColor="#4528c8" />
        </radialGradient>
        <linearGradient id={ringId} x1="0%" y1="100%" x2="100%" y2="0%">
          <stop offset="0%" stopColor="#7a56f8" />
          <stop offset="48%" stopColor="#ffffff" />
          <stop offset="100%" stopColor="#b488ff" />
        </linearGradient>
        <radialGradient id={orbId} cx="35%" cy="35%" r="65%">
          <stop offset="0%" stopColor="#ffffff" />
          <stop offset="55%" stopColor="#8b66fc" />
          <stop offset="100%" stopColor="#492bc4" />
        </radialGradient>
      </defs>
      <ellipse cx="32" cy="33" rx="27" ry="10.5" transform="rotate(-26 32 33)" stroke="#9e7bff" strokeWidth={2.2} opacity={0.45} />
      <circle cx="32" cy="32" r="20.5" fill={`url(#${globeId})`} />
      <ellipse cx="32" cy="32" rx="10" ry="20.2" stroke="rgba(255,255,255,0.58)" strokeWidth={1.35} />
      <path d="M12 32h40" stroke="rgba(255,255,255,0.52)" strokeWidth={1.3} />
      <path d="M15.5 22.5c5.5 3 27.5 3 33 0" stroke="rgba(255,255,255,0.42)" strokeWidth={1.2} />
      <path d="M15.5 41.5c5.5-3 27.5-3 33 0" stroke="rgba(255,255,255,0.42)" strokeWidth={1.2} />
      <ellipse cx="25" cy="21" rx="9" ry="5.5" transform="rotate(-24 25 21)" fill="rgba(255,255,255,0.42)" />
      <path
        d="M8.5 44.5C15.5 48.2 31 44.5 44.5 36.2C54.2 30.2 59.5 23.8 56.5 20.5"
        stroke={`url(#${ringId})`}
        strokeWidth={3.2}
        strokeLinecap="round"
      />
      <circle cx="9.5" cy="44.2" r="4.2" fill={`url(#${orbId})`} />
    </svg>
  );
}

/* ============================================================
 * FlagIcon — crisp 4:3 colored SVG flags (viewBox 0 0 28 20)
 * ========================================================== */

export function FlagIcon({ code, name, className }: { code?: string; name?: string; className?: string }) {
  const uid = cleanId(useId());
  const gradId = `${uid}-flagbg`;
  const region = resolveRegion(code, name);
  const cls = className ? `flag-svg ${className}` : 'flag-svg';

  return (
    <svg className={cls} viewBox="0 0 28 20" role="img" aria-label={regionLabel(region)}>
      <defs>
        <linearGradient id={gradId} x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stopColor="#7c98ff" />
          <stop offset="100%" stopColor="#5b3ed6" />
        </linearGradient>
      </defs>
      <g>
        {region === 'JP' && (
          <circle cx="14" cy="10" r="5.6" fill="#bc002d" />
        )}
        {region === 'SG' && (
          <>
            <rect width="28" height="10" fill="#ef3340" />
            <circle cx="7.4" cy="5.1" r="3.2" fill="#ffffff" />
            <circle cx="8.8" cy="4.7" r="2.8" fill="#ef3340" />
            {[0, 72, 144, 216, 288].map(angle => (
              <circle key={angle} transform={`rotate(${angle},12,5)`} cx="12" cy="3.1" r=".61" fill="white" />
            ))}
          </>
        )}
        {region === 'HK' && (
          <>
            <rect width="28" height="20" fill="#df2917" />
            {[0, 72, 144, 216, 288].map(angle => (
              <path key={angle} transform={`rotate(${angle},14,10)`} d="M14 10Q9 6 15 3Q13 5 15 7Q16 9 14 10" fill="white" />
            ))}
          </>
        )}
        {region === 'US' && (
          <>
            <rect width="28" height="20" fill="#ffffff" />
            {Array.from({ length: 13 }, (_, i) => (
              i % 2 === 0 ? <rect key={i} y={(i * 20) / 13} width="28" height={20 / 13} fill="#b22234" /> : null
            ))}
            <rect width="12.6" height="10.8" fill="#3c3b6e" />
            {Array.from({ length: 4 }, (_, row) =>
              Array.from({ length: 5 }, (_, col) => (
                <circle
                  key={`${row}-${col}`}
                  cx={1.5 + col * 2.4}
                  cy={1.4 + row * 2.4}
                  r="0.52"
                  fill="#ffffff"
                />
              )),
            )}
          </>
        )}
        {region === 'TW' && (
          <>
            <rect width="28" height="20" fill="#fe0000" />
            <rect width="14" height="10" fill="#000095" />
            <circle cx="7" cy="5" r="2.8" fill="#ffffff" />
          </>
        )}
        {region === 'CN' && (
          <>
            <rect width="28" height="20" fill="#de2910" />
            <path d={starPoints(6.8, 6.4, 3.3, 1.4)} fill="#ffde00" />
            <path d={starPoints(12.6, 2.6, 1.1, 0.45)} fill="#ffde00" />
            <path d={starPoints(15, 5.1, 1.1, 0.45)} fill="#ffde00" />
            <path d={starPoints(15, 8.3, 1.1, 0.45)} fill="#ffde00" />
            <path d={starPoints(12.6, 10.8, 1.1, 0.45)} fill="#ffde00" />
          </>
        )}
        {region === 'GB' && (
          <>
            <rect width="28" height="20" fill="#012169" />
            <path d="M0 0L28 20M28 0L0 20" stroke="#ffffff" strokeWidth={4.6} />
            <path d="M0 0L28 20M28 0L0 20" stroke="#c8102e" strokeWidth={1.8} />
            <path d="M0 10h28" stroke="#ffffff" strokeWidth={6} />
            <path d="M14 0v20" stroke="#ffffff" strokeWidth={6} />
            <path d="M0 10h28" stroke="#c8102e" strokeWidth={3.2} />
            <path d="M14 0v20" stroke="#c8102e" strokeWidth={3.2} />
          </>
        )}
        {region === 'DE' && (
          <>
            <rect width="28" height="6.67" fill="#000000" />
            <rect y="6.67" width="28" height="6.67" fill="#dd0000" />
            <rect y="13.34" width="28" height="6.66" fill="#ffce00" />
          </>
        )}
        {region === 'KR' && (
          <>
            <rect width="28" height="20" fill="#ffffff" />
            <path d="M14 4.8a5.2 5.2 0 0 1 0 10.4 2.6 2.6 0 0 0 0-5.2 2.6 2.6 0 0 1 0-5.2z" fill="#cd2e3a" />
            <path d="M14 4.8a2.6 2.6 0 0 1 0 5.2 2.6 2.6 0 0 0 0 5.2 5.2 5.2 0 0 1 0-10.4z" fill="#0047a0" />
            {[
              { x: 3.4, y: 4.2, r: -60 },
              { x: 24.6, y: 4.2, r: 60 },
              { x: 3.4, y: 15.8, r: -120 },
              { x: 24.6, y: 15.8, r: 120 },
            ].map((trigram) => (
              <g key={`${trigram.x}-${trigram.y}`} transform={`rotate(${trigram.r} ${trigram.x} ${trigram.y})`}>
                <rect x={trigram.x - 2.2} y={trigram.y - 2.2} width="4.4" height="0.85" fill="#000000" />
                <rect x={trigram.x - 2.2} y={trigram.y - 0.43} width="4.4" height="0.85" fill="#000000" />
                <rect x={trigram.x - 2.2} y={trigram.y + 1.35} width="4.4" height="0.85" fill="#000000" />
              </g>
            ))}
          </>
        )}
        {region === 'NL' && (
          <>
            <rect width="28" height="6.67" fill="#ae1c28" />
            <rect y="6.67" width="28" height="6.67" fill="#ffffff" />
            <rect y="13.34" width="28" height="6.66" fill="#21468b" />
          </>
        )}
        {region === 'DIRECT' && (
          <>
            <rect width="28" height="20" fill={`url(#${gradId})`} />
            <path d="M15.6 3 6.8 11.2h5.1l-1.2 5.8 8.8-8.2h-5.1z" fill="#ffffff" />
          </>
        )}
        {region === 'AUTO' && (
          <>
            <rect width="28" height="20" fill={`url(#${gradId})`} />
            <circle cx="14" cy="10" r="5" fill="none" stroke="#ffffff" strokeWidth={1.7} />
            <path d="M14 4.6a5.4 5.4 0 0 1 4.7 2.7" fill="none" stroke="#ffffff" strokeWidth={1.7} strokeLinecap="round" />
            <path d="M17.2 7.1l1.7 1.4.4-2.1" fill="none" stroke="#ffffff" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" />
            <path d="M18.7 15.4a5.4 5.4 0 0 1-4.7 2.7" fill="none" stroke="#ffffff" strokeWidth={1.7} strokeLinecap="round" />
            <path d="M16.7 17.9l-1.7-1.4-.4 2.1" fill="none" stroke="#ffffff" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" />
            <circle cx="14" cy="10" r="1.5" fill="#ffffff" />
          </>
        )}
        {region === 'OTHER' && (
          <>
            <rect width="28" height="20" fill={`url(#${gradId})`} />
            <circle cx="14" cy="10" r="5.4" fill="none" stroke="#ffffff" strokeWidth={1.5} />
            <path d="M8.6 10h10.8M14 4.6c2.8 2.8 2.8 8 0 10.8M14 4.6c-2.8 2.8-2.8 8 0 10.8" fill="none" stroke="#ffffff" strokeWidth={1.3} />
          </>
        )}
      </g>
    </svg>
  );
}

/* ============================================================
 * AppBadgeIcon — real icon with onError fallback to vector badges
 * ========================================================== */

type AppVisualKey = 'codex' | 'antigravity' | 'terminal' | 'system' | 'chrome' | 'browser';

const APP_THEMES: Record<AppVisualKey | 'initial', { from: string; to: string }> = {
  codex: { from: '#2a2a36', to: '#14141c' },
  antigravity: { from: '#25174d', to: '#5330b8' },
  terminal: { from: '#2a3140', to: '#1c212c' },
  system: { from: '#6f778a', to: '#495060' },
  chrome: { from: '#eef4ff', to: '#dbe8ff' },
  browser: { from: '#4f8cff', to: '#2f5fd8' },
  initial: { from: '#8b66fc', to: '#5b3ed6' },
};

function matchAppKey(text: string): AppVisualKey | undefined {
  const value = text.toLowerCase();
  if (value.includes('codex')) return 'codex';
  if (value.includes('antigravity')) return 'antigravity';
  if (value.includes('terminal')) return 'terminal';
  if (value.includes('system')) return 'system';
  if (value.includes('chrome') || value.includes('chromium')) return 'chrome';
  if (value.includes('browser') || value.includes('safari') || value.includes('edge') || value.includes('firefox')) {
    return 'browser';
  }
  return undefined;
}

function AppGlyph({ appKey }: { appKey: AppVisualKey }) {
  switch (appKey) {
    case 'codex':
      return (
        <>
          <circle cx="12" cy="12" r="3" fill="none" stroke="#ffffff" strokeWidth={2} />
          <path
            d="M12 3a4.5 4.5 0 0 1 4.5 4.5M21 12a4.5 4.5 0 0 1-4.5 4.5M12 21a4.5 4.5 0 0 1-4.5-4.5M3 12a4.5 4.5 0 0 1 4.5-4.5"
            fill="none"
            stroke="#ffffff"
            strokeWidth={2}
          />
        </>
      );
    case 'antigravity':
      return (
        <path
          d="M5 19L12 5l7 14M8.5 14h7"
          fill="none"
          stroke="#d5c2ff"
          strokeWidth={2.5}
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      );
    case 'terminal':
      return (
        <path d="m5 8 5 4-5 4M12 16h7" fill="none" stroke="#ffffff" strokeWidth={2.3} strokeLinecap="round" />
      );
    case 'system':
      return (
        <>
          <circle cx="12" cy="12" r="3" fill="none" stroke="#ffffff" strokeWidth={2} />
          <path
            d="M12 2v3m0 14v3M2 12h3m14 0h3m-2.9-7.1-2.1 2.1M7 17l-2.1 2.1M19.1 19.1 17 17M7 7 4.9 4.9"
            fill="none"
            stroke="#ffffff"
            strokeWidth={2}
          />
        </>
      );
    case 'chrome':
      return (
        <g transform="translate(1.8 1.8) scale(0.85)">
          <circle cx="12" cy="12" r="11" fill="#4285f4" />
          <path d="M12 1a11 11 0 0 1 9.53 5.5H12a5.5 5.5 0 0 0-4.76 2.75L3.7 4A11 11 0 0 1 12 1z" fill="#ea4335" />
          <path d="M21.53 6.5A11 11 0 0 1 12 23l4.24-7.35A5.5 5.5 0 0 0 17.5 11.9z" fill="#fbbc05" />
          <path d="M3.7 4 7.24 10.25A5.5 5.5 0 0 0 7.5 11.9 5.5 5.5 0 0 0 12 17.5L7.76 24.85A11 11 0 0 1 3.7 4z" fill="#34a853" />
          <circle cx="12" cy="12" r="5" fill="#ffffff" />
          <circle cx="12" cy="12" r="4" fill="#4285f4" />
        </g>
      );
    case 'browser':
      return (
        <>
          <rect x="3" y="5" width="18" height="14" rx="2.6" fill="none" stroke="#ffffff" strokeWidth={1.8} />
          <path d="M3 9h18" stroke="#ffffff" strokeWidth={1.5} />
          <circle cx="6" cy="7" r="0.8" fill="#ffffff" />
          <circle cx="8.6" cy="7" r="0.8" fill="#ffffff" />
          <circle cx="11.2" cy="7" r="0.8" fill="#ffffff" />
          <circle cx="12" cy="14.2" r="3.2" fill="none" stroke="#ffffff" strokeWidth={1.4} />
          <path d="M8.8 14.2h6.4M12 11c1.6 1.6 1.6 4.8 0 6.4M12 11c-1.6 1.6-1.6 4.8 0 6.4" fill="none" stroke="#ffffff" strokeWidth={1.2} />
        </>
      );
  }
}

export function AppBadgeIcon({
  appId,
  name,
  iconUrl,
  size = 'md',
}: {
  appId: string;
  name: string;
  iconUrl?: string;
  size?: 'sm' | 'md';
}) {
  const [failed, setFailed] = useState(false);
  const uid = cleanId(useId());
  const gradId = `${uid}-appbg`;
  const px = size === 'sm' ? 20 : 28;
  const sizeClass = size === 'sm' ? 'sm' : 'md';
  const imgClass = `app-badge-img ${sizeClass}`;

  useEffect(() => {
    setFailed(false);
  }, [iconUrl]);

  if (iconUrl && !failed) {
    return (
      <img
        loading="lazy"
        decoding="async"
        src={iconUrl}
        alt={name}
        width={px}
        height={px}
        className={imgClass}
        onError={() => setFailed(true)}
      />
    );
  }

  const appKey = matchAppKey(`${appId} ${name}`);
  const theme = appKey ? APP_THEMES[appKey] : APP_THEMES.initial;
  const initial = (name.trim().charAt(0) || appId.trim().charAt(0) || '?').toUpperCase();

  return (
    <svg
      width={px}
      height={px}
      viewBox="0 0 24 24"
      className={`app-badge ${sizeClass}`}
      role="img"
      aria-label={name}
    >
      <defs>
        <linearGradient id={gradId} x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stopColor={theme.from} />
          <stop offset="100%" stopColor={theme.to} />
        </linearGradient>
      </defs>
      <rect width="24" height="24" rx="6" fill={`url(#${gradId})`} />
      {appKey ? (
        <AppGlyph appKey={appKey} />
      ) : (
        <text
          x="12"
          y="12.5"
          textAnchor="middle"
          dominantBaseline="central"
          fontSize="12"
          fontWeight="700"
          fill="#ffffff"
        >
          {initial}
        </text>
      )}
    </svg>
  );
}

/* ============================================================
 * SiteBrandLogo — six known site brands + initial fallback
 * ========================================================== */

const SITE_KEYS = ['apple', 'github', 'google', 'youtube', 'openai', 'claude'] as const;
type SiteKey = (typeof SITE_KEYS)[number];

const SITE_BACKGROUND: Record<SiteKey, string> = {
  apple: '#ffffff',
  github: '#181717',
  google: '#ffffff',
  youtube: '#ff0033',
  openai: '#10a37f',
  claude: '#d97757',
};

function SiteGlyph({ siteKey }: { siteKey: SiteKey }) {
  switch (siteKey) {
    case 'apple':
      return (
        <path
          fill="#181717"
          d="M18.71 19.5c-.83 1.24-1.71 2.45-3.05 2.47-1.34.03-1.77-.79-3.29-.79-1.53 0-2 .77-3.27.82-1.31.05-2.3-1.32-3.14-2.53C4.25 17 2.94 12.45 4.7 9.39c.87-1.52 2.43-2.48 4.12-2.51 1.28-.02 2.5.87 3.29.87.78 0 2.26-1.07 3.81-.91.65.03 2.47.26 3.64 1.98-.09.06-2.17 1.28-2.15 3.81.03 3.02 2.65 4.03 2.68 4.04-.03.07-.42 1.44-1.38 2.83M15.97 6.33c.67-.81 1.12-1.94 1-3.08-.96.04-2.13.64-2.82 1.45-.61.71-1.15 1.87-1 2.98 1.07.08 2.16-.54 2.82-1.35z"
        />
      );
    case 'github':
      return (
        <path
          fill="#ffffff"
          d="M12 2A10 10 0 0 0 2 12c0 4.42 2.87 8.17 6.84 9.5.5.08.66-.23.66-.5v-1.69c-2.77.6-3.36-1.34-3.36-1.34-.46-1.16-1.11-1.47-1.11-1.47-.91-.62.07-.6.07-.6 1 .07 1.53 1.03 1.53 1.03.87 1.52 2.34 1.07 2.91.83.09-.65.35-1.09.63-1.34-2.22-.25-4.55-1.11-4.55-4.92 0-1.11.38-2 1.03-2.71-.1-.25-.45-1.29.1-2.64 0 0 .84-.27 2.75 1.02.79-.22 1.65-.33 2.5-.33.85 0 1.71.11 2.5.33 1.91-1.29 2.75-1.02 2.75-1.02.55 1.35.2 2.39.1 2.64.65.71 1.03 1.6 1.03 2.71 0 3.82-2.34 4.66-4.57 4.91.36.31.69.92.69 1.85V21c0 .27.16.59.67.5C19.14 20.16 22 16.42 22 12A10 10 0 0 0 12 2z"
        />
      );
    case 'google':
      return (
        <>
          <path fill="#4285f4" d="M23.5 12.3c0-.8-.1-1.6-.2-2.3H12v4.5h6.5c-.3 1.5-1.1 2.8-2.4 3.6v3h3.9c2.3-2.1 3.5-5.2 3.5-8.8z" />
          <path fill="#34a853" d="M12 24c3.2 0 6-1.1 8-2.9l-3.9-3c-1.1.7-2.5 1.2-4.1 1.2-3.1 0-5.8-2.1-6.8-5H1.2v3.1C3.2 21.3 7.3 24 12 24z" />
          <path fill="#fbbc05" d="M5.2 14.3c-.2-.7-.4-1.5-.4-2.3s.1-1.6.4-2.3V6.6H1.2C.4 8.2 0 10 0 12s.4 3.8 1.2 5.4l4-3.1z" />
          <path fill="#ea4335" d="M12 4.8c1.8 0 3.3.6 4.6 1.8l3.4-3.4C17.9 1.2 15.2 0 12 0 7.3 0 3.2 2.7 1.2 6.6l4 3.1c1-2.9 3.7-4.9 6.8-4.9z" />
        </>
      );
    case 'youtube':
      return <path fill="#ffffff" d="M9.6 15.8V8.2l6.8 3.8-6.8 3.8z" />;
    case 'openai':
      return (
        <path
          d="M12 3a4.5 4.5 0 0 1 4.5 4.5M21 12a4.5 4.5 0 0 1-4.5 4.5M12 21a4.5 4.5 0 0 1-4.5-4.5M3 12a4.5 4.5 0 0 1 4.5-4.5"
          fill="none"
          stroke="#ffffff"
          strokeWidth={2}
        />
      );
    case 'claude':
      return (
        <path
          d="M12 4v16M4 12h16M6.3 6.3l11.4 11.4M17.7 6.3 6.3 17.7"
          fill="none"
          stroke="#ffffff"
          strokeWidth={2.2}
          strokeLinecap="round"
        />
      );
  }
}

const FALLBACK_SITE_COLORS = ['#6f5bf6', '#2f80ed', '#0e9f8a', '#d9567a', '#e08b2f', '#4a5568'];

function fallbackSiteColor(seed: string): string {
  let hash = 0;
  for (let i = 0; i < seed.length; i += 1) {
    hash = (hash * 31 + seed.charCodeAt(i)) | 0;
  }
  return FALLBACK_SITE_COLORS[Math.abs(hash) % FALLBACK_SITE_COLORS.length];
}

export function SiteBrandLogo({ siteId, name }: { siteId: string; name: string }) {
  const value = `${siteId} ${name}`.toLowerCase();
  const siteKey = SITE_KEYS.find((key) => value.includes(key));

  if (siteKey) {
    return (
      <svg width="20" height="20" viewBox="0 0 24 24" className="site-brand-logo" role="img" aria-label={name}>
        <rect width="24" height="24" rx="5" fill={SITE_BACKGROUND[siteKey]} />
        <g transform="translate(3 3) scale(0.75)">
          <SiteGlyph siteKey={siteKey} />
        </g>
      </svg>
    );
  }

  const initial = (name.trim().charAt(0) || siteId.trim().charAt(0) || '?').toUpperCase();
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" className="site-brand-logo" role="img" aria-label={name}>
      <rect width="24" height="24" rx="12" fill={fallbackSiteColor(value)} />
      <text
        x="12"
        y="12.5"
        textAnchor="middle"
        dominantBaseline="central"
        fontSize="12"
        fontWeight="700"
        fill="#ffffff"
      >
        {initial}
      </text>
    </svg>
  );
}
