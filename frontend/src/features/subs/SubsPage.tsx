import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import {
  ClipboardPaste,
  Link2,
  MoreHorizontal,
  Mountain,
  Pencil,
  Plus,
  RefreshCw,
  Send,
  Trash2,
  Upload,
} from 'lucide-react';
import { runtimeUnavailable } from '@/shared/routeEvidence';
import { useApp } from '@/app/AppContext';
import { ApiError, appIconUrl, panelApi } from '@/shared/api/client';
import type {
  CustomRulesResponse,
  DirectServerItem,
  DirectServersResponse,
  SubscriptionInfo,
  SubscriptionsResponse,
} from '@/shared/api/types';
import { AppBadgeIcon } from '@/shared/ui/FlagsAndLogos';
import { Modal } from '@/shared/ui/Modal';
import { Switch } from '@/shared/ui/Switch';
import { useToast } from '@/shared/ui/ToastContext';
import { formatBytes, formatExpireInfo, formatRelativeTime } from '@/shared/ui/format';
import { CustomRulesModal } from './CustomRulesModal';
import { DirectServersModal } from './DirectServersModal';
import { SubEditModal } from './SubEditModal';
import {
  RING_CIRCUMFERENCE,
  RING_RADIUS,
  calcQuotaGauge,
  formatInterval,
  getSanitizedSubHost,
  resolveAppsForSubscription,
  validateSubUrl,
} from './subUtils';
import './subs.css';

export type CheckImpact = <T>(request: (token?: string) => Promise<T>) => Promise<T | undefined>;

export function SubsPage() {
  const { state, subscriptions, refreshSubscriptions, refreshState, setStateDirect, navigate } =
    useApp();
  const { showToast } = useToast();
  const [impact, setImpact] = useState<{ text: string; decide: (confirmed: boolean) => void } | null>(null);
  const checkImpact: CheckImpact = async (request) => {
    try {
      return await request();
    } catch (err) {
      if (!(err instanceof ApiError) || err.status !== 409) throw err;
      const token = (err.payload as { impactToken?: string } | null)?.impactToken;
      if (!token) throw err;
      const confirmed = await new Promise<boolean>((resolve) => {
        setImpact({ text: err.message, decide: (ok) => { setImpact(null); resolve(ok); } });
      });
      if (confirmed) return request(token);
    }
  };

  const importInputRef = useRef<HTMLInputElement | null>(null);
  const backupInput = useRef<HTMLInputElement | null>(null);
  const [importUrl, setImportUrl] = useState('');
  const [importing, setImporting] = useState(false);
  const unavailable = !state || runtimeUnavailable(state) || Boolean(state.direct?.active);
  const [refreshingAll, setRefreshingAll] = useState(false);
  const [refreshingId, setRefreshingId] = useState<string | null>(null);
  const [togglingId, setTogglingId] = useState<string | null>(null);

  const [references, setReferences] = useState<{ name: string; lines: string[] } | null>(null);
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  const [subModalOpen, setSubModalOpen] = useState(false);
  const [editingSub, setEditingSub] = useState<SubscriptionInfo | null>(null);
  const [subModalInitialUrl, setSubModalInitialUrl] = useState('');

  const [deleteTarget, setDeleteTarget] = useState<SubscriptionInfo | null>(null);
  const [deletingSub, setDeletingSub] = useState(false);

  const [ruleData, setRuleData] = useState<CustomRulesResponse | null>(null);
  const [loadingRules, setLoadingRules] = useState(false);
  const customRules = ruleData?.rules ?? [];
  const [rulesModalOpen, setRulesModalOpen] = useState(false);

  const [directServers, setDirectServers] = useState<DirectServerItem[]>([]);
  const [credentialStore, setCredentialStore] = useState('memory');
  const [credentialPersistent, setCredentialPersistent] = useState(false);
  const [directModalOpen, setDirectModalOpen] = useState(false);
  const [directEditId, setDirectEditId] = useState<string | null>(null);

  const loadExtensions = useCallback(async () => {
    const [rulesRes, directRes] = await Promise.allSettled([
      panelApi.getCustomRules(),
      panelApi.getDirectServers(),
    ]);
    if (rulesRes.status === 'fulfilled') {
      setRuleData((current) => current ?? rulesRes.value);
    }
    if (directRes.status === 'fulfilled') {
      setDirectServers(directRes.value.servers || []);
      setCredentialStore(directRes.value.credentialStore || 'memory');
      setCredentialPersistent(Boolean(directRes.value.credentialPersistent));
    }
  }, []);

  useEffect(() => {
    void refreshSubscriptions();
    void loadExtensions();
  }, [refreshSubscriptions, loadExtensions]);

  // Close per-card action menu on outside click or Escape
  useEffect(() => {
    if (!openMenuId) return;
    const onMouseDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (target?.closest('.sub-menu-wrap')) return;
      setOpenMenuId(null);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpenMenuId(null);
    };
    window.addEventListener('mousedown', onMouseDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('mousedown', onMouseDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [openMenuId]);

  const enabledCount = useMemo(
    () => subscriptions.filter((s) => s.enabled).length,
    [subscriptions],
  );
  const enabledRules = useMemo(() => customRules.filter((r) => r.enabled), [customRules]);

  async function handlePasteClipboard() {
    if (!navigator.clipboard?.readText) {
      showToast('当前环境不支持读取剪贴板，请使用 ⌘V 手动粘贴');
      importInputRef.current?.focus();
      return;
    }
    try {
      const text = (await navigator.clipboard.readText()).trim();
      if (!text) {
        showToast('剪贴板为空，请复制订阅链接后重试');
        importInputRef.current?.focus();
        return;
      }
      setImportUrl(text);
      showToast('已从剪贴板粘贴订阅链接');
      importInputRef.current?.focus();
    } catch {
      showToast('读取剪贴板受限，请使用 ⌘V 手动粘贴');
      importInputRef.current?.focus();
    }
  }

  async function handleQuickImport(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (importing) return;
    const trimmed = importUrl.trim();
    const err = validateSubUrl(trimmed);
    if (err) {
      showToast(err);
      importInputRef.current?.focus();
      return;
    }

    setImporting(true);
    try {
      const res = await panelApi.addSubscription(trimmed);
      if (res.state) {
        setStateDirect(res.state);
      } else {
        await refreshState();
      }
      await refreshSubscriptions();
      setImportUrl('');
      showToast(res.mock ? '已导入临时演示，退出后清除' : '订阅已导入');
    } catch (error) {
      showToast(error instanceof Error ? error.message : '导入订阅失败');
      void refreshSubscriptions();
      void refreshState();
    } finally {
      setImporting(false);
    }
  }

  async function handleRefreshAll() {
    if (refreshingAll || refreshingId || unavailable) return;
    if (subscriptions.length === 0) {
      showToast('请先添加订阅');
      return;
    }
    if (enabledCount === 0) {
      showToast('当前没有已启用的订阅');
      return;
    }

    setRefreshingAll(true);
    try {
      const res = await checkImpact((impactToken) =>
        panelApi.refreshSubscriptions({ source: state?.trafficSource, impactToken }));
      if (!res) return;
      await refreshSubscriptions();
      await refreshState();
      const okCount = res.refreshed?.length ?? 0;
      const failCount = res.failed?.length ?? 0;
      if (res.mock) {
        showToast(`模拟刷新了 ${okCount} 个订阅，未请求真实订阅`);
      } else if (failCount > 0 && okCount > 0) {
        showToast(`订阅刷新完成：${okCount} 个成功，${failCount} 个失败`);
      } else if (failCount > 0) {
        showToast(`${failCount} 个订阅更新失败，请检查网络或订阅链接`);
      } else {
        showToast(`已成功更新 ${okCount} 个订阅`);
      }
    } catch (error) {
      showToast(error instanceof Error ? error.message : '更新订阅失败');
    } finally {
      setRefreshingAll(false);
    }
  }

  async function handleRefreshSingle(sub: SubscriptionInfo) {
    if (refreshingId || refreshingAll || unavailable) return;
    if (!sub.enabled) {
      showToast('该订阅已停用，启用后可刷新');
      return;
    }
    setRefreshingId(sub.id);
    try {
      const res = await checkImpact((impactToken) =>
        panelApi.refreshSubscriptions({ id: sub.id, source: state?.trafficSource, impactToken }));
      if (!res) return;
      await refreshSubscriptions();
      await refreshState();
      if (res.mock) {
        showToast(`模拟刷新「${sub.name}」，未请求真实订阅`);
      } else if (res.failed?.includes(sub.id)) {
        showToast(`「${sub.name}」更新失败`);
      } else {
        showToast(`「${sub.name}」已更新`);
      }
    } catch (error) {
      showToast(error instanceof Error ? error.message : '刷新订阅失败');
    } finally {
      setRefreshingId(null);
    }
  }

  async function handleToggleSub(sub: SubscriptionInfo) {
    if (togglingId) return;
    setTogglingId(sub.id);
    try {
      const res = await checkImpact((token) => panelApi.toggleSubscription(sub.id, token));
      if (!res) return;
      if (res.state) {
        setStateDirect(res.state);
      } else {
        await refreshState();
      }
      await refreshSubscriptions();
      showToast(sub.enabled ? `已停用「${sub.name}」` : `已启用「${sub.name}」`);
    } catch (error) {
      showToast(error instanceof Error ? error.message : '切换订阅状态失败');
      void refreshSubscriptions();
      void refreshState();
    } finally {
      setTogglingId(null);
    }
  }

  async function handleConfirmDeleteSub() {
    if (!deleteTarget || deletingSub) return;
    setDeletingSub(true);
    try {
      const res = await checkImpact((token) => panelApi.deleteSubscription(deleteTarget.id, token));
      if (!res) return;
      if (res.state) {
        setStateDirect(res.state);
      } else {
        await refreshState();
      }
      await refreshSubscriptions();
      showToast(`已删除订阅「${deleteTarget.name}」`);
      setDeleteTarget(null);
    } catch (error) {
      showToast(error instanceof Error ? error.message : '删除订阅失败');
      void refreshSubscriptions();
      void refreshState();
    } finally {
      setDeletingSub(false);
    }
  }

  function handleSubModalSaved(res: SubscriptionsResponse, mode: 'add' | 'edit') {
    if (res.state) {
      setStateDirect(res.state);
    } else {
      void refreshState();
    }
    void refreshSubscriptions();
    if (mode === 'add') {
      setImportUrl('');
      showToast('订阅已添加');
    } else {
      showToast('订阅设置已保存');
    }
  }

  async function openRuleManager() {
    setLoadingRules(true);
    try {
      // Sources or system groups may have changed while this page was open.
      setRuleData(await panelApi.getCustomRules());
      setRulesModalOpen(true);
    } catch (err) {
      showToast(err instanceof Error ? err.message : '获取规则目标失败');
    } finally {
      setLoadingRules(false);
    }
  }

  function handleCustomRulesUpdated(res: CustomRulesResponse) {
    setRuleData(res);
    if (res.state) {
      setStateDirect(res.state);
    } else {
      void refreshState();
    }
  }

  function handleDirectServersUpdated(res: DirectServersResponse) {
    setDirectServers(res.servers || []);
    setCredentialStore(res.credentialStore || 'memory');
    setCredentialPersistent(Boolean(res.credentialPersistent));
    if (res.state) {
      setStateDirect(res.state);
    } else {
      void refreshState();
    }
  }

  return (
    <section className="page subs-page" aria-label="订阅管理">
      <div className="page-head">
        <div className="head-left">
          <h1 className="page-title">订阅</h1>
          <span className={enabledCount > 0 ? 'pill-ok num' : 'pill-muted num'}>
            已启用 {enabledCount} / {subscriptions.length}
          </span>
        </div>

        <div className="head-actions">
          <button type="button" className="btn" title="选择 LANE 备份 JSON，在设置中预览变更"
            onClick={() => backupInput.current?.click()}>
            <Upload size={14} />导入配置
          </button>
          <input type="file" accept=".json,application/json" ref={backupInput} className="sr-copy-hidden"
            onChange={event => {
              const backupFile = event.target.files?.[0];
              event.target.value = '';
              if (backupFile) navigate('settings', { backupFile });
            }} />
          <button
            type="button"
            className="btn"
            disabled={unavailable || refreshingAll || !!refreshingId || subscriptions.length === 0}
            title={unavailable ? '请先启动或恢复内核' : undefined}
            onClick={() => void handleRefreshAll()}
          >
            <RefreshCw size={14} className={refreshingAll ? 'sub-spin' : undefined} />
            {refreshingAll ? '更新中...' : '全部更新'}
          </button>
        </div>
      </div>

      <form className="sub-import-pill" onSubmit={(e) => void handleQuickImport(e)}>
        <Link2 size={16} aria-hidden="true" />
        <input
          ref={importInputRef}
          type="url"
          name="quickSubUrl"
          className="sub-input"
          value={importUrl}
          maxLength={2048}
          autoCorrect="off"
          autoCapitalize="none"
          spellCheck={false}
          aria-label="粘贴订阅链接"
          placeholder="粘贴订阅链接 (http/https)..." title="仅导入节点。LANE 配置文件请在设置中预览导入。"
          onChange={(e) => setImportUrl(e.target.value)}
        />
        <button
          type="button"
          className="btn btn-sm btn-soft"
          disabled={importing}
          onClick={() => void handlePasteClipboard()}
        >
          <ClipboardPaste size={13} />
          粘贴
        </button>
        <button type="submit" className="btn btn-sm btn-primary" disabled={importing}>
          {importing ? '导入中...' : '导入节点'}
        </button>
        <button
          type="button"
          className="btn btn-sm btn-soft"
          disabled={importing}
          onClick={() => {
            setEditingSub(null);
            setSubModalInitialUrl(importUrl.trim());
            setSubModalOpen(true);
          }}
        >
          <Plus size={13} />
          新建
        </button>
      </form>

      <div className="sub-grid">
        {subscriptions.length === 0 ? (
          <div className="card sub-empty-card">
            <div className="empty-state">
              <span>暂无订阅配置</span>
              <span>粘贴订阅链接导入节点，或用「导入配置」预览 LANE 备份。</span>
            </div>
          </div>
        ) : (
          subscriptions.map((sub, idx) => {
            const isAlt = idx % 2 === 1;
            const host = getSanitizedSubHost(sub.url);
            const gauge = calcQuotaGauge(sub.subscriptionInfo);
            const expireInfo = formatExpireInfo(sub.subscriptionInfo?.expire);
            const { usedApps, uncertain } = resolveAppsForSubscription(sub.enabled ? sub.name : '', state);
            const isRefreshing = refreshingAll || refreshingId === sub.id;
            const isMenuOpen = openMenuId === sub.id;

            let ringArcClass = isAlt ? 'ring-arc alt' : 'ring-arc';
            if (gauge?.tone === 'warn') ringArcClass = 'ring-arc warn';
            else if (gauge?.tone === 'bad') ringArcClass = 'ring-arc bad';

            let expirePillClass = 'pill-muted sub-expire-pill';
            let expirePillText = '未提供';
            if (expireInfo.daysLeft !== null) {
              if (expireInfo.daysLeft <= 0) {
                expirePillClass = 'pill-bad sub-expire-pill';
                expirePillText = '已过期';
              } else if (expireInfo.daysLeft <= 7) {
                expirePillClass = 'pill-warn sub-expire-pill';
                expirePillText = `余 ${expireInfo.daysLeft} 天`;
              } else {
                expirePillClass = 'pill-ok sub-expire-pill';
                expirePillText = `余 ${expireInfo.daysLeft} 天`;
              }
            }

            return (
              <div key={sub.id} className={sub.enabled ? 'sub-card' : 'sub-card disabled'}>
                <div className="sub-head">
                  <div className="sub-id">
                    <div className={isAlt ? 'sub-emblem alt' : 'sub-emblem'} aria-hidden="true">
                      {isAlt ? <Mountain size={18} /> : <Send size={18} />}
                    </div>
                    <div className="mini-preview-title">
                      <div className="sub-name" title={sub.name}>
                        {sub.name}
                      </div>
                      <div className="sub-time num">
                        {host} ·{' '}
                        {sub.updatedAt
                          ? `${formatRelativeTime(sub.updatedAt)}更新`
                          : sub.enabled
                            ? '尚未更新'
                            : '已停用'}
                      </div>
                    </div>
                  </div>

                  <div className="sub-head-actions">
                    <button
                      type="button"
                      className="icon-btn"
                      title={unavailable ? '请先启动或恢复内核' : '刷新订阅'}
                      aria-label={`刷新订阅 ${sub.name}`}
                      disabled={unavailable || !sub.enabled || isRefreshing || !!refreshingId}
                      onClick={() => void handleRefreshSingle(sub)}
                    >
                      <RefreshCw size={14} className={isRefreshing ? 'sub-spin' : undefined} />
                    </button>

                    <div className="sub-menu-wrap">
                      <button
                        type="button"
                        className="icon-btn"
                        title="更多操作"
                        aria-label={`${sub.name} 更多操作`}
                        aria-expanded={isMenuOpen}
                        aria-haspopup="menu"
                        onClick={() => setOpenMenuId((prev) => (prev === sub.id ? null : sub.id))}
                      >
                        <MoreHorizontal size={15} />
                      </button>
                      {isMenuOpen && (
                        <div className="sub-menu" role="menu">
                          <button
                            type="button"
                            role="menuitem"
                            className="sub-menu-item"
                            onClick={() => {
                              setOpenMenuId(null);
                              setEditingSub(sub);
                              setSubModalInitialUrl('');
                              setSubModalOpen(true);
                            }}
                          >
                            <Pencil size={13} />
                            编辑订阅
                          </button>
                          {sub.enabled && (
                            <button type="button" role="menuitem" className="sub-menu-item"
                              onClick={() => {
                                setOpenMenuId(null);
                                void panelApi.subscriptionImpact(sub.id)
                                  .then(({ lines }) => setReferences({ name: sub.name, lines }))
                                  .catch((e) => showToast(e instanceof Error ? e.message : '读取影响失败'));
                              }}>
                              <Link2 size={13} />查看影响
                            </button>
                          )}
                          <button
                            type="button"
                            role="menuitem"
                            className="sub-menu-item danger"
                            onClick={() => {
                              setOpenMenuId(null);
                              setDeleteTarget(sub);
                            }}
                          >
                            <Trash2 size={13} />
                            删除订阅
                          </button>
                        </div>
                      )}
                    </div>

                    <Switch
                      checked={sub.enabled}
                      disabled={togglingId === sub.id}
                      ariaLabel={`${sub.enabled ? '停用' : '启用'}订阅 ${sub.name}`}
                      onChange={() => void handleToggleSub(sub)}
                    />
                  </div>
                </div>

                <div className="inset-box sub-gauge-box">
                  {gauge !== null ? (
                    <>
                      <div className="ring-wrap">
                        <svg viewBox="0 0 76 76" aria-hidden="true">
                          <circle
                            className="ring-track"
                            cx="38"
                            cy="38"
                            r={RING_RADIUS}
                            fill="none"
                            strokeWidth={6.5}
                          />
                          <circle
                            className={ringArcClass}
                            cx="38"
                            cy="38"
                            r={RING_RADIUS}
                            fill="none"
                            strokeWidth={6.5}
                            strokeLinecap="round"
                            strokeDasharray={RING_CIRCUMFERENCE}
                            strokeDashoffset={gauge.dashOffset}
                          />
                        </svg>
                        <div className="ring-center">
                          <span className="ring-pct num">{gauge.remainPct}%</span>
                          <span className="ring-lbl">剩余</span>
                        </div>
                      </div>

                      <div className="sub-stats num">
                        <div className="sub-stat-row">
                          <span>已用 / 总量</span>
                          <b>
                            {formatBytes(gauge.used)} / {formatBytes(gauge.total)}
                          </b>
                        </div>
                        <div className="sub-stat-row">
                          <span>到期日期</span>
                          <b>{expireInfo.dateText}</b>
                        </div>
                        <div className="sub-stat-row">
                          <span>剩余有效期</span>
                          <span className={expirePillClass}>{expirePillText}</span>
                        </div>
                      </div>
                    </>
                  ) : (
                    (() => {
                      const q = sub.subscriptionInfo;
                      const hasTotal =
                        typeof q?.total === 'number' && Number.isFinite(q.total) && q.total > 0;
                      const hasUpload =
                        typeof q?.upload === 'number' && Number.isFinite(q.upload) && q.upload >= 0;
                      const hasDownload =
                        typeof q?.download === 'number' &&
                        Number.isFinite(q.download) &&
                        q.download >= 0;
                      const hasExpire = expireInfo.daysLeft !== null;

                      let quotaLabel = '配额总量';
                      let quotaText = '';
                      if (hasTotal) {
                        const totalVal = q!.total as number;
                        if (hasUpload) {
                          quotaLabel = '已上传 / 总量';
                          quotaText = `${formatBytes(q!.upload)} / ${formatBytes(totalVal)}`;
                        } else if (hasDownload) {
                          quotaLabel = '已下载 / 总量';
                          quotaText = `${formatBytes(q!.download)} / ${formatBytes(totalVal)}`;
                        } else {
                          quotaText = `${formatBytes(totalVal)}（已用未返回）`;
                        }
                      } else if (hasUpload && hasDownload) {
                        quotaLabel = '已用流量';
                        quotaText = `${formatBytes((q!.upload as number) + (q!.download as number))}（总量未提供）`;
                      }

                      return (
                        <div className="sub-no-quota">
                          <div className="sub-stats num">
                            {quotaText && (
                              <div className="sub-stat-row">
                                <span>{quotaLabel}</span>
                                <b>{quotaText}</b>
                              </div>
                            )}
                            {hasExpire && (
                              <>
                                <div className="sub-stat-row">
                                  <span>到期日期</span>
                                  <b>{expireInfo.dateText}</b>
                                </div>
                                <div className="sub-stat-row">
                                  <span>剩余有效期</span>
                                  <span className={expirePillClass}>{expirePillText}</span>
                                </div>
                              </>
                            )}
                            <div className="sub-stat-row">
                              <span>节点数量</span>
                              <b>{sub.nodeCount !== null ? `${sub.nodeCount} 个节点` : '未读取'}</b>
                            </div>
                            {!quotaText && !hasExpire && (
                              <>
                                <div className="sub-stat-row">
                                  <span>更新周期</span>
                                  <b>{formatInterval(sub.interval)}</b>
                                </div>
                                <div className="sub-stat-row">
                                  <span>状态</span>
                                  <span
                                    className={
                                      sub.enabled
                                        ? 'pill-ok sub-expire-pill'
                                        : 'pill-muted sub-expire-pill'
                                    }
                                  >
                                    {sub.enabled ? '已启用（未返回配额信息）' : '已停用'}
                                  </span>
                                </div>
                              </>
                            )}
                          </div>
                        </div>
                      );
                    })()
                  )}
                </div>

                <div className="sub-foot">
                  {usedApps.length > 0 ? (
                    <div className="app-stack">
                      <span className="app-stack-icons">
                        {usedApps.slice(0, 4).map((app) => (
                          <span key={app.app} className="app-ico-sm" title={app.label}>
                            <AppBadgeIcon
                              appId={app.app}
                              name={app.label}
                              iconUrl={!state?.mock ? appIconUrl(app.app) : undefined}
                              size="sm"
                            />
                          </span>
                        ))}
                      </span>
                      <span>{usedApps.length} 个应用在用</span>
                    </div>
                  ) : (
                    <span className="sub-foot-muted num">
                      {formatInterval(sub.interval)} · {!sub.enabled ? '已停用' : unavailable ? '未接入' : uncertain ? '来源待确认' : '无应用绑定'}
                    </span>
                  )}

                  <button
                    type="button"
                    className="btn-ghost"
                    onClick={() =>
                      navigate('proxies', {
                        proxiesTab: 'nodes',
                        proxiesSource: sub.name,
                      })
                    }
                  >
                    {sub.nodeCount !== null ? `查看 ${sub.nodeCount} 个节点 ›` : '查看节点 ›'}
                  </button>
                </div>
              </div>
            );
          })
        )}
      </div>

      <div className="sub-lower">
        <div className="sub-ext">
          <div className="card-head sub-ext-head">
            <span className="card-title">
              自定义分流规则 <span className="seg-count num">{customRules.length}</span>
            </span>
            <button
              type="button"
              className="btn-ghost"
              disabled={loadingRules}
              onClick={() => void openRuleManager()}
            >
              管理 ›
            </button>
          </div>

          {enabledRules.length === 0 ? (
            <div className="sub-ext-empty">
              {customRules.length > 0
                ? '暂无已启用的规则，点击右上「管理 ›」查看'
                : '暂无自定义分流规则'}
            </div>
          ) : (
            enabledRules.slice(0, 2).map((rule) => (
              <div key={rule.id} className="mini-preview-row">
                <span className="mini-preview-title mono">
                  {rule.scope ? (ruleData?.scopes.find(app => app.id === rule.scope)?.label || rule.scope) : '全局'} · {rule.type}, {rule.payload}
                </span>
                {ruleData?.repair?.ids.includes(rule.id)
                  ? <span className="pill-bad">专用组冲突</span>
                  : <span className="pill-ok">{rule.policy}</span>}
              </div>
            ))
          )}
        </div>

        <div className="sub-ext">
          <div className="card-head sub-ext-head">
            <span className="card-title">
              手动代理服务器 <span className="seg-count num">{directServers.length}</span>
            </span>
            <button
              type="button"
              className="btn-ghost"
              onClick={() => {
                setDirectEditId(null);
                setDirectModalOpen(true);
              }}
            >
              + 添加
            </button>
          </div>

          {directServers.length === 0 ? (
            <div className="sub-ext-empty">暂无手动代理服务器</div>
          ) : (
            directServers.slice(0, 2).map((srv) => (
              <button
                key={srv.id}
                type="button"
                className="mini-preview-row mini-preview-btn"
                onClick={() => {
                  setDirectEditId(srv.id);
                  setDirectModalOpen(true);
                }}
              >
                <span className="mini-preview-title">
                  {srv.name} · {srv.scheme.toUpperCase()}
                </span>
                <span className="pill-muted mono">
                  {srv.host}:{srv.port}
                </span>
              </button>
            ))
          )}
        </div>
      </div>

      <SubEditModal
        checkImpact={checkImpact}
        open={subModalOpen}
        editing={editingSub}
        initialUrl={subModalInitialUrl}
        onClose={() => setSubModalOpen(false)}
        onSaved={handleSubModalSaved}
      />

      <Modal
        open={deleteTarget !== null}
        title="确认删除订阅"
        onClose={() => {
          if (!deletingSub) setDeleteTarget(null);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn"
              disabled={deletingSub}
              onClick={() => setDeleteTarget(null)}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn-danger-soft"
              disabled={deletingSub}
              onClick={() => void handleConfirmDeleteSub()}
            >
              {deletingSub ? '删除中...' : '确认删除'}
            </button>
          </>
        }
      >
        <p className="sub-confirm-text">
          确定要删除订阅「<b>{deleteTarget?.name}</b>」（
          <span className="mono">{deleteTarget ? getSanitizedSubHost(deleteTarget.url) : ''}</span>
          ）吗？删除后将从本地配置移除，内置内核运行时会同步重载。
        </p>
      </Modal>

      {ruleData && (
        <CustomRulesModal
          open={rulesModalOpen}
          data={ruleData}
          onClose={() => setRulesModalOpen(false)}
          onUpdated={handleCustomRulesUpdated}
        />
      )}

      <DirectServersModal
        localForward={state?.direct?.active === true}
        checkImpact={checkImpact}
        open={directModalOpen}
        servers={directServers}
        credentialStore={credentialStore}
        credentialPersistent={credentialPersistent}
        initialEditId={directEditId}
        onClose={() => setDirectModalOpen(false)}
        onUpdated={handleDirectServersUpdated}
      />
      <Modal open={!!references} title="查看订阅影响" onClose={() => setReferences(null)}>
        <p>已保存的内置线路和预设 · {references?.name}</p>
        {references?.lines.map((line, i) => <p className="sub-confirm-text" key={i}>{line}</p>)}
        <p className="field-hint">这里只列出可能受影响的选项。固定节点消失时阻断，选择「限定备用」可在该订阅内切换。</p>
      </Modal>
      <Modal
        open={!!impact}
        title="确认受影响的线路"
        onClose={() => impact?.decide(false)}
        footer={<>
          <button type="button" className="btn" onClick={() => impact?.decide(false)}>取消</button>
          <button type="button" className="btn btn-danger-soft" onClick={() => impact?.decide(true)}>确认继续</button>
        </>}
      >
        {impact?.text.split('\n').map((line, i) => <p className="sub-confirm-text" key={i}>{line}</p>)}
      </Modal>
    </section>
  );
}

export default SubsPage;
