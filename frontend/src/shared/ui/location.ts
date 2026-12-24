const CITY_ZH_MAP: Readonly<Record<string, string>> = {
  tokyo: '东京',
  osaka: '大阪',
  sapporo: '札幌',
  fukuoka: '福冈',
  'hong kong': '香港',
  central: '中环',
  kowloon: '九龙',
  singapore: '新加坡',
  seoul: '首尔',
  busan: '釜山',
  taipei: '台北',
  beijing: '北京',
  shanghai: '上海',
  guangzhou: '广州',
  shenzhen: '深圳',
  changchun: '长春',
  'los angeles': '洛杉矶',
  'san francisco': '旧金山',
  'san jose': '圣何塞',
  'mountain view': '山景城',
  seattle: '西雅图',
  'new york': '纽约',
  chicago: '芝加哥',
  dallas: '达拉斯',
  miami: '迈阿密',
  london: '伦敦',
  frankfurt: '法兰克福',
  amsterdam: '阿姆斯特丹',
  paris: '巴黎',
  berlin: '柏林',
  zurich: '苏黎世',
  sydney: '悉尼',
  melbourne: '墨尔本',
  toronto: '多伦多',
  vancouver: '温哥华',
  dubai: '迪拜',
};

const REGION_NAMES_ZH =
  typeof Intl !== 'undefined' && typeof Intl.DisplayNames === 'function'
    ? new Intl.DisplayNames(['zh-Hans'], { type: 'region' })
    : null;

export function localizeCountry(countryCode?: string, country?: string): string {
  const code = (countryCode ?? '').trim().toUpperCase();
  if (/^[A-Z]{2}$/.test(code) && REGION_NAMES_ZH) {
    try {
      const zh = REGION_NAMES_ZH.of(code);
      if (zh && zh.toUpperCase() !== code) {
        if (code === 'HK') return '中国香港';
        if (code === 'TW') return '中国台湾';
        if (code === 'MO') return '中国澳门';
        return zh;
      }
    } catch {
      // ignore unsupported region code
    }
  }
  return (country ?? '').trim();
}

export function localizeCity(city?: string): string {
  const trimmed = (city ?? '').trim();
  if (!trimmed) return '';
  return CITY_ZH_MAP[trimmed.toLowerCase()] ?? trimmed;
}
