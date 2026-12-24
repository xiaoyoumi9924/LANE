import { useState, type ReactNode } from 'react';
import {
  Activity,
  Home,
  LayoutGrid,
  Moon,
  Radio,
  Server,
  Settings,
  Sun,
} from 'lucide-react';
import { routeVerdict } from '@/shared/routeEvidence';
import { useApp, type PageId } from './AppContext';
import { BrandLogo } from '@/shared/ui/FlagsAndLogos';
import { ToastViewport, useToast } from '@/shared/ui/ToastContext';
import { apiPost } from '@/shared/api/client';
import { Modal } from '@/shared/ui/Modal';

interface NavDef {
  id: PageId;
  label: string;
  icon: typeof Home;
}

// Codex 终审定案顺序（无分割线，6 项等距）：首页 → 应用分流 → 代理连接 → 网络测试 → 订阅 → 设置
const NAV_ITEMS: NavDef[] = [
  { id: 'home', label: '首页', icon: Home },
  { id: 'routing', label: '应用分流', icon: LayoutGrid },
  { id: 'proxies', label: '代理连接', icon: Radio },
  { id: 'nettest', label: '网络测试', icon: Activity },
  { id: 'subs', label: '订阅', icon: Server },
  { id: 'settings', label: '设置', icon: Settings },
];

export function AppShell({ children }: { children: ReactNode }) {
  const { page, navigate, state, error, refreshState, subscriptions, resolvedTheme, toggleTheme } = useApp();
  const { showToast } = useToast();
  const [saving, setSaving] = useState(false);
  const [showWarnings, setShowWarnings] = useState(false);
  const saveError = state?.embedded?.saveError;
  const warnings = state?.embedded?.selectionWarnings ?? [];
  async function retrySave() {
    setSaving(true);
    try {
      await apiPost('/api/retry-save-options');
      await refreshState();
    } catch (err) {
      showToast(err instanceof Error ? err.message : '保存失败');
    } finally {
      setSaving(false);
    }
  }

  const mismatchCount = (state?.apps || []).filter((r) => ['不一致', '需核对'].includes(routeVerdict(r))).length;
  const subWarning = subscriptions.some((s) => {
    if (!s.enabled || !s.subscriptionInfo) return false;
    const { upload, download, total, expire } = s.subscriptionInfo;
    if (
      typeof upload === 'number' &&
      typeof download === 'number' &&
      typeof total === 'number' &&
      total > 0
    ) {
      if ((total - (upload + download)) / total < 0.15) return true;
    }
    if (typeof expire === 'number' && expire > 0 && expire * 1000 - Date.now() < 7 * 24 * 3600 * 1000) {
      return true;
    }
    return false;
  });

  const isMock = Boolean(state?.mock);
  const runtime = state?.embedded?.runtimeState;
  const offlineLabel = runtime === 'failed' ? '启动失败'
    : runtime === 'stopped' ? '已停止'
      : runtime === 'disconnected' ? '内核失联' : '';
  const embeddedActive = Boolean(state?.embedded?.active);
  const isDirect = Boolean(state?.direct?.active);
  const isExternal = Boolean(
    state && !offlineLabel && !isMock && !embeddedActive && !isDirect && state.kernel?.transport !== 'mock',
  );
  const envLabel = error ? '状态未知' : offlineLabel || (isMock
    ? '模拟演示'
    : isDirect
      ? '本机转发'
      : embeddedActive
        ? '内置内核'
        : isExternal
          ? '外部内核'
          : '未运行');
  const dotClass = error || offlineLabel ? 'status-dot stopped' : isMock
    ? 'status-dot mock'
    : embeddedActive || isDirect || isExternal
      ? 'status-dot'
      : 'status-dot stopped';

  return (
    <div className="lane-shell" data-theme={resolvedTheme}>
      <aside className="sidebar" aria-label="主导航">
        <div className="sidebar-drag-zone" />
        <div className="brand">
          <BrandLogo className="brand-logo" />
          <div className="brand-text">
            <div className="brand-name">LANE</div>
            <div className="brand-sub">代理分配</div>
          </div>
        </div>

        <nav className="nav">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = page === item.id;
            const showRedDot = item.id === 'routing' && mismatchCount > 0;
            const showWarnDot = item.id === 'subs' && subWarning;
            return (
              <button
                key={item.id}
                type="button"
                className={active ? 'nav-item active' : 'nav-item'}
                aria-current={active ? 'page' : undefined}
                aria-label={item.label}
                title={item.label}
                onClick={() => navigate(item.id)}
              >
                <Icon size={19} />
                <span className="nav-label">{item.label}</span>
                {showRedDot && (
                  <span className="nav-dot" title={`${mismatchCount} 项应用分流需核对`} />
                )}
                {showWarnDot && <span className="nav-dot warn" title="订阅余量或到期需关注" />}
              </button>
            );
          })}
        </nav>

        <div className="sidebar-footer">
          <button
            type="button"
            className="status-pill"
            id="environment"
            aria-label={envLabel}
            title={`当前运行环境：${envLabel}`}
            onClick={() => navigate('settings')}
          >
            <span className={dotClass} />
            <span className="status-text">{envLabel}</span>
          </button>
          <button
            type="button"
            className="icon-btn"
            aria-label={resolvedTheme === 'dark' ? '切换浅色外观' : '切换深色外观'}
            title={resolvedTheme === 'dark' ? '切换浅色外观' : '切换深色外观'}
            onClick={toggleTheme}
          >
            {resolvedTheme === 'dark' ? <Sun size={15} /> : <Moon size={15} />}
          </button>
        </div>
      </aside>

      <main className="main">
        <div className="main-drag-zone" />
        {error && (
          <div className="state-warning" role="alert">
            <span>{state ? '当前显示上次读取的数据。' : '无法读取代理状态。'}{error}</span>
            <button type="button" className="btn btn-sm" onClick={() => void refreshState()}>重试</button>
          </div>
        )}
        {!error && offlineLabel && page !== 'settings' && (
          <div className="state-warning" role="alert">
            <span>{offlineLabel}。{state?.embedded?.bootError || '可继续管理配置，启动内核后生效。'}</span>
            <button type="button" className="btn btn-sm" onClick={() => navigate('settings')}>
              {runtime === 'disconnected' ? '检查内核' : '前往设置'}
            </button>
          </div>
        )}
        {!error && saveError && (
          <div className="state-warning" role="alert">
            <span>{saveError}</span>
            <button type="button" className="btn btn-sm" disabled={saving} onClick={() => void retrySave()}>重试保存</button>
          </div>
        )}
        {!error && warnings.length > 0 && (
          <div className="state-warning" role="alert">
            <span>{warnings.length === 1 ? warnings[0] : `有 ${warnings.length} 项选路需要检查。`}</span>
            {warnings.length > 1 && <button type="button" className="btn btn-sm" onClick={() => setShowWarnings(true)}>查看详情</button>}
          </div>
        )}
        <Modal open={showWarnings && !error && warnings.length > 0} title="选路提醒" onClose={() => setShowWarnings(false)}>
          {warnings.map((warning, index) => <p key={index}>{warning}</p>)}
        </Modal>
        {children}
      </main>

      <ToastViewport />
    </div>
  );
}
