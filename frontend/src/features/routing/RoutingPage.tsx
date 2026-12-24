import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowUpRight,
  ChevronRight,
  Ellipsis,
  RefreshCw,
  RotateCcw,
  ChevronDown,
  Layers,
  Plus,
  Search,
  ShieldAlert,
  Trash2,
} from 'lucide-react';
import { useApp } from '@/app/AppContext';
import { appIconUrl, panelApi } from '@/shared/api/client';
import type { AppRow, ChangeItem, CustomRulesResponse, PanelState, ProxyMode } from '@/shared/api/types';
import { CustomRulesModal } from '@/features/subs/CustomRulesModal';
import { AppBadgeIcon, FlagIcon, guessRegionCode } from '@/shared/ui/FlagsAndLogos';
import { Modal } from '@/shared/ui/Modal';
import { NodePopover, type NodeOptionItem } from '@/shared/ui/NodePopover';
import { useToast } from '@/shared/ui/ToastContext';
import { formatBytes } from '@/shared/ui/format';
import { AddAppModal } from './AddAppModal';
import { nodeLabels, routeVerdict, sampleAge } from '@/shared/routeEvidence';
import { EvidenceModal } from './EvidenceModal';
import { ScenesModal } from './ScenesModal';
import './routing.css';

type RouteFilter = 'all' | 'attention' | 'ok';

function needsAttention(row: AppRow): boolean {
  return routeVerdict(row) !== '一致';
}

function isMismatch(row: AppRow): boolean {
  return ['不一致', '需核对', '未绑定'].includes(routeVerdict(row));
}

function appKindLabel(row: AppRow): string {
  if (row.system || row.app === 'system:default') return '系统默认兜底';
  if (row.app.startsWith('cli:')) return '命令行工具';
  return '桌面应用';
}

export function RoutingPage() {
  const {
    state,
    loading,
    delayMap,
    intent,
    clearIntent,
    navigate,
    setStateDirect,
    refreshState,
    refreshExitIp,
    lastObservedAt,
  } = useApp();
  const { showToast } = useToast();

  const [filter, setFilter] = useState<RouteFilter>('all');
  const [query, setQuery] = useState('');
  const [closeOldOnSwitch, setCloseOldOnSwitch] = useState(false);
  const [expandedApps, setExpandedApps] = useState<Record<string, boolean>>({});
  const [popoverState, setPopoverState] = useState<{
    app: string;
    anchorEl: HTMLElement;
  } | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const busyKeyRef = useRef<string | null>(null);
  const setBusy = useCallback((next: string | null) => {
    busyKeyRef.current = next;
    setBusyKey(next);
  }, []);
  const [confirmRemoveApp, setConfirmRemoveApp] = useState<string | null>(null);
  const [confirmCloseOldRow, setConfirmCloseOldRow] = useState<AppRow | null>(null);
  const [evidenceApp, setEvidenceApp] = useState<string | null>(null);
  const [editor, setEditor] = useState<{ app: string; data: CustomRulesResponse } | null>(null);
  async function editExceptions(app: string) {
    if (busyKeyRef.current) return;
    setBusy('exceptions');
    try {
      setEditor({ app, data: await panelApi.getCustomRules() });
    } catch (err) {
      showToast(err instanceof Error ? err.message : '读取应用例外失败');
    } finally {
      setBusy(null);
    }
  }
  const displayNode = useMemo(() => {
    const label = nodeLabels(state?.resources);
    return (name: string) => name === 'DIRECT' ? '直连' : label(name);
  }, [state?.resources]);
  const [pendingFocusApp, setPendingFocusApp] = useState<string | null>(null);
  const [pendingSceneName, setPendingSceneName] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [scenesOpen, setScenesOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const rowRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const hasEmbeddedRef = useRef(Boolean(state?.embedded));
  hasEmbeddedRef.current = Boolean(state?.embedded);

  const handleRefresh = async () => {
    setRefreshing(true);
    try {
      await refreshState();
    } finally {
      setRefreshing(false);
    }
  };

  const commitState = useCallback(
    (nextState: PanelState) => {
      setStateDirect(nextState);
      if (nextState.embedded === undefined && hasEmbeddedRef.current) {
        void refreshState();
      }
    },
    [refreshState, setStateDirect],
  );

  // Handle focus and scene intents from HomePage / macOS menu bar
  useEffect(() => {
    const targetApp = intent.routingFocusApp;
    const targetScene = intent.pendingSceneName;
    if (!targetApp && !targetScene) return;
    if (targetApp) {
      setFilter('all');
      setQuery('');
      setExpandedApps((prev) => ({ ...prev, [targetApp]: true }));
      setPendingFocusApp(targetApp);
    }
    if (targetScene) {
      setPendingSceneName(targetScene);
      setScenesOpen(true);
    }
    clearIntent();
  }, [clearIntent, intent.pendingSceneName, intent.routingFocusApp]);

  const apps = state?.apps || [];

  const resourceDelayMap = useMemo(() => {
    const map: Record<string, number> = {};
    for (const res of state?.resources || []) {
      if (typeof res.lastDelay?.ms === 'number' && res.lastDelay.ms > 0) {
        map[res.name] = res.lastDelay.ms;
      }
    }
    return map;
  }, [state?.resources]);

  const getDelay = useCallback(
    (nodeName: string | null | undefined): number | null => {
      if (!nodeName) return null;
      if (Object.hasOwn(delayMap, nodeName)) {
        const fromMap = delayMap[nodeName];
        return typeof fromMap === 'number' && fromMap > 0 ? fromMap : null;
      }
      const fromRes = resourceDelayMap[nodeName];
      return typeof fromRes === 'number' && fromRes > 0 ? fromRes : null;
    },
    [delayMap, resourceDelayMap],
  );

  const stats = useMemo(() => {
    let attention = 0;
    let conflict = 0;
    let mismatched = 0;
    let unbound = 0;
    let pending = 0;
    let ok = 0;
    for (const row of apps) {
      if (row.status === '不一致') mismatched += 1;
      if (!row.valid) unbound += 1;
      if (isMismatch(row)) {
        conflict += 1;
        attention += 1;
      } else if (needsAttention(row)) {
        pending += 1;
        attention += 1;
      } else {
        ok += 1;
      }
    }
    return { total: apps.length, attention, conflict, mismatched, unbound, pending, ok };
  }, [apps]);

  const filteredApps = useMemo(() => {
    const q = query.trim().toLowerCase();
    return apps.filter((row) => {
      if (filter === 'attention' && !needsAttention(row)) return false;
      if (filter === 'ok' && needsAttention(row)) return false;
      if (!q) return true;
      const haystack = `${row.label} ${row.app} ${row.group} ${row.selected ?? ''} ${row.node ?? ''} ${!row.valid ? '未绑定' : ''} ${row.reason || ''}`.toLowerCase();
      return haystack.includes(q) || [row.selected, row.node].some((name) => name && displayNode(name).toLowerCase().includes(q));
    });
  }, [apps, filter, query]);

  useEffect(() => {
    if (!pendingFocusApp) return;
    const el = rowRefs.current[pendingFocusApp];
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      setPendingFocusApp(null);
      return;
    }
    if (state && !apps.some((r) => r.app === pendingFocusApp)) {
      setPendingFocusApp(null);
    }
  }, [apps, filteredApps, pendingFocusApp, state]);

  const confirmCloseOldIds = useMemo(
    () => (confirmCloseOldRow?.staleConnections || []).map((c) => c.id).filter(Boolean),
    [confirmCloseOldRow],
  );

  const proxyMode = String(state?.kernel?.mode || state?.embedded?.mode || 'rule').toLowerCase() as ProxyMode;
  const isNonRuleMode = !state?.direct?.active && (proxyMode === 'global' || proxyMode === 'direct');

  useEffect(() => {
    setPopoverState(null);
    setConfirmCloseOldRow(null);
    setEvidenceApp(null);
  }, [state?.trafficSource, proxyMode]);

  const activePopoverRow = useMemo(() => {
    if (!popoverState) return null;
    return apps.find((r) => r.app === popoverState.app) ?? null;
  }, [apps, popoverState]);

  const popoverOptions: NodeOptionItem[] = useMemo(() => {
    if (!activePopoverRow) return [];
    const list = activePopoverRow.options || [];
    return list.map((name) => ({
      name,
      label: displayNode(name),
      delay: getDelay(name),
    }));
  }, [activePopoverRow, getDelay, displayNode]);

  const handleUndo = useCallback(
    async (expectedChanges: ChangeItem[], successMsg?: string) => {
      if (!expectedChanges.length) return;
      if (busyKeyRef.current) {
        showToast('请等待当前操作完成后再撤回');
        return;
      }
      setBusy('undo');
      try {
        const reverted = await panelApi.undo(expectedChanges);
        commitState(reverted);
        const unconfirmed = expectedChanges.filter(
          (change) => !reverted.apps.some((a) => a.app === change.app && a.selected === change.to),
        );
        if (unconfirmed.length > 0) {
          showToast(
            `未能确认「${unconfirmed.map((c) => c.label || c.app).join('、')}」的撤回结果，正在刷新`,
          );
          void refreshState();
          return;
        }
        const touchedSystem = expectedChanges.some(
          (change) =>
            change.app === 'system:default' ||
            reverted.apps.some((a) => a.app === change.app && a.system),
        );
        if (touchedSystem) {
          void refreshExitIp('system');
        }
        showToast(
          successMsg ||
            (expectedChanges.length === 1
              ? `已撤销「${expectedChanges[0].label || expectedChanges[0].app}」的节点切换`
              : `已撤销上次 ${expectedChanges.length} 项节点切换`),
        );
      } catch (err) {
        showToast(err instanceof Error ? err.message : '撤销失败');
        void refreshState();
      } finally {
        setBusy(null);
      }
    },
    [commitState, refreshExitIp, refreshState, setBusy, showToast],
  );

  const handleSwitchModeToRule = async () => {
    if (busyKeyRef.current) return;
    setBusy('mode:rule');
    try {
      const nextState = await panelApi.switchProxyMode('rule', proxyMode, state?.trafficSource);
      commitState(nextState);
      if (String(nextState.kernel?.mode || '').toLowerCase() !== 'rule') {
        showToast('未能确认切回规则模式，正在刷新');
        void refreshState();
        return;
      }
      void refreshExitIp('system');
      showToast('已切回规则模式，应用独立分流已恢复生效');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '切换规则模式失败');
      void refreshState();
    } finally {
      setBusy(null);
    }
  };

  const handleSelectNode = async (row: AppRow, nextNode: string) => {
    if (
      !row.valid ||
      !nextNode ||
      nextNode === row.selected ||
      !row.options.includes(nextNode) ||
      busyKeyRef.current
    ) {
      return;
    }
    setBusy(`switch:${row.app}`);
    try {
      const { preview, state: nextState } = await panelApi.applyChoices(
        { [row.app]: nextNode },
        closeOldOnSwitch,
        state?.trafficSource,
      );
      commitState(nextState);
      if (!preview.changes || preview.changes.length === 0) {
        if (nextState.apps.some((a) => a.app === row.app && a.selected === nextNode)) {
          showToast(`「${row.label}」当前已使用 ${displayNode(nextNode)}`);
        } else {
          showToast(`未能确认「${row.label}」的节点切换，正在刷新`);
          void refreshState();
        }
        return;
      }
      if (!nextState.apps.some((a) => a.app === row.app && a.selected === nextNode)) {
        showToast(`未能确认「${row.label}」的节点切换结果，正在刷新`);
        void refreshState();
        return;
      }
      if (row.system || row.app === 'system:default') {
        void refreshExitIp('system');
      }
      const undoChanges = nextState.undoChanges || [];
      showToast(`已切换至 ${nextNode}（${row.label}）`, {
        durationMs: 5000,
        action:
          nextState.canUndo && undoChanges.length > 0
            ? {
                label: '撤销',
                onClick: () => handleUndo(undoChanges, `已撤销「${row.label}」的节点切换`),
              }
            : undefined,
      });
    } catch (err) {
      showToast(err instanceof Error ? err.message : '切换出口节点失败');
      void refreshState();
    } finally {
      setBusy(null);
    }
  };

  const handleCloseOldConnections = async (row: AppRow) => {
    if (busyKeyRef.current) return;
    const staleIds = (row.staleConnections || []).map((c) => c.id).filter(Boolean);
    if (staleIds.length === 0) {
      setConfirmCloseOldRow(null);
      showToast('当前没有可断开的旧连接');
      return;
    }

    setBusy(`close:${row.app}`);
    try {
      const res = await panelApi.closeAppConnections(row.app, row.staleConnections, row.staleSource, row.staleOperation);
      commitState(res.state);
      setConfirmCloseOldRow(null);
      const updatedRow = (res.state?.apps || []).find((a) => a.app === row.app);
      const remaining = updatedRow
        ? (updatedRow.staleCount ?? 0)
        : 0;
      const closed = typeof res.closed === 'number' ? res.closed : 0;
      const failed = typeof res.failed === 'number' ? res.failed : 0;
      showToast(
        failed > 0
          ? `「${row.label}」旧连接清理：已断开 ${closed} 条，失败 ${failed} 条，剩余 ${remaining} 条`
          : `「${row.label}」旧连接清理完成：已断开 ${closed} 条，失败 0 条，剩余 ${remaining} 条`,
      );
    } catch (err) {
      showToast(err instanceof Error ? err.message : '断开旧连接失败');
      void refreshState();
    } finally {
      setBusy(null);
    }
  };

  const handleRemoveApp = async (row: AppRow) => {
    if (busyKeyRef.current || row.system || row.app === 'system:default') return;
    setBusy(`remove:${row.app}`);
    try {
      const res = await panelApi.mutateTrackedApps({ action: 'remove', app: row.app });
      commitState(res.state);
      setConfirmRemoveApp(null);
      if (res.state.apps.some((a) => a.app === row.app)) {
        showToast(`未能确认移除「${row.label}」，正在刷新`);
        void refreshState();
        return;
      }
      showToast(`已移除「${row.label}」`);
    } catch (err) {
      showToast(err instanceof Error ? err.message : '移除应用失败');
      void refreshState();
    } finally {
      setBusy(null);
    }
  };

  const toggleExpand = (appId: string) => {
    const wasExpanded = Boolean(expandedApps[appId]);
    if (wasExpanded && confirmRemoveApp === appId) {
      setConfirmRemoveApp(null);
    }
    setExpandedApps((prev) => ({ ...prev, [appId]: !prev[appId] }));
  };

  return (
    <section className="page routing-page">
      <div className="page-head">
        <div className="head-left">
          <h1 className="page-title">应用分流</h1>
          {stats.conflict > 0 ? (
            <span className="pill-bad">
              {stats.conflict} 项
              {stats.mismatched === stats.conflict
                ? '不一致'
                : stats.unbound === stats.conflict
                  ? '未绑定'
                  : '需核对'}
            </span>
          ) : stats.pending > 0 ? (
            <span className="pill-muted">{stats.pending} 项待验证</span>
          ) : stats.total > 0 ? (
            <span className="pill-ok">全部一致</span>
          ) : null}
        </div>

        <div className="head-actions">
          <button
            type="button"
            className="btn"
            onClick={() => setScenesOpen(true)}
          >
            <Layers size={14} />
            预设方案
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => setAddOpen(true)}
          >
            <Plus size={14} />
            添加应用
          </button>
        </div>
      </div>

      {isNonRuleMode && (
        <div className="routing-mode-banner" role="status">
          <div className="routing-mode-banner-left">
            <AlertTriangle size={15} />
            <span>
              当前处于「{proxyMode === 'global' ? '全局' : '直连'}」模式，按应用独立分流暂不生效
            </span>
          </div>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={busyKey === 'mode:rule'}
            onClick={() => void handleSwitchModeToRule()}
          >
            {busyKey === 'mode:rule' ? '切换中...' : '切回规则模式'}
          </button>
        </div>
      )}

      <div className="toolbar-card">
        <div className="seg" role="tablist" aria-label="分流状态筛选">
          <button
            type="button"
            role="tab"
            aria-selected={filter === 'all'}
            className={filter === 'all' ? 'seg-btn active' : 'seg-btn'}
            onClick={() => setFilter('all')}
          >
            全部 <span className="seg-count">{stats.total}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={filter === 'attention'}
            className={filter === 'attention' ? 'seg-btn active' : 'seg-btn'}
            onClick={() => setFilter('attention')}
          >
            需核对 <span className="seg-count">{stats.attention}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={filter === 'ok'}
            className={filter === 'ok' ? 'seg-btn active' : 'seg-btn'}
            onClick={() => setFilter('ok')}
          >
            已一致 <span className="seg-count">{stats.ok}</span>
          </button>
        </div>

        <div className="search-wrap">
          <Search size={14} />
          <input
            type="text"
            className="search-input"
            placeholder="搜索应用或节点"
            aria-label="搜索应用或节点"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      </div>

      <div className="routing-table">
        <div className="col-head">
          <span>应用</span>
          <span>指定策略</span>
          <span>实际节点</span>
          <span>验证状态</span>
        </div>

        <div id="rows" className="route-list">
          {filteredApps.length === 0 ? (
            <div className="card">
              <div className="empty-state">
                <span>
                  {!state
                    ? (loading ? '正在读取应用分流…' : '暂未读取到应用分流条目')
                    : query.trim() || filter !== 'all'
                      ? '没有符合筛选条件的应用条目'
                      : '暂无应用分流条目'}
                </span>
                {state && (query.trim() || filter !== 'all') && (
                  <button
                    type="button"
                    className="btn btn-sm btn-soft"
                    onClick={() => {
                      setFilter('all');
                      setQuery('');
                    }}
                  >
                    显示全部条目
                  </button>
                )}
              </div>
            </div>
          ) : (
            filteredApps.map((row) => {
              const isSystemRow = row.system || row.app === 'system:default';
              const canSwitch = row.valid && (row.options?.length ?? 0) > 0;
              const selectedName = row.selected || (row.valid ? '未选择' : '未绑定');
              const direct = row.node && displayNode(row.node) === '直连';
              const preempt = row.check?.preemptedBy || row.evidence?.preemptedBy || null;
              const hasAlert = isMismatch(row);
              const expanded = Boolean(expandedApps[row.app]);
              const isPopoverOpen = popoverState?.app === row.app;

              let alertReason = '';
              if (!row.valid) {
                alertReason = row.reason || '未绑定独立策略组，按应用分流暂不生效';
              } else if (preempt) {
                alertReason = `被规则 #${preempt.index}（${preempt.rule}${preempt.payload ? `, ${preempt.payload}` : ''}）抢先命中`;
                if (row.staleCount > 0) {
                  alertReason += ` · 另有 ${row.staleCount} 条切节点前旧连接`;
                }
              } else if (row.staleCount > 0) {
                alertReason = `存在 ${row.staleCount} 条切换节点前的旧连接，建议断开后重建`;
              } else if (row.status === '不一致') {
                alertReason =
                  row.reason ||
                  `指定出口为「${selectedName}」，当前实测命中「${row.node || '未知'}」`;
              } else if (row.check?.mixedSamples || row.check?.inconsistentSamples) {
                alertReason = `近期样本同时出现一致与不一致（${row.check.inconsistentSamples} 条不一致），建议核对规则与连接`;
              } else if (row.check?.uncertainSamples) {
                alertReason = '部分新连接的节点或来源无法确认，请查看新连接。';
              }

              const recentTarget =
                row.evidence?.destination ||
                row.samples?.[0]?.destination ||
                row.traffic?.topHosts?.[0]?.host ||
                '暂无活跃目标';
              const recentSamples = (row.samples || []).slice(0, 2);
              const totalTraffic =
                (row.traffic?.downloadBytes || 0) + (row.traffic?.uploadBytes || 0);
              const ruleTargetIdx =
                preempt?.index ?? row.check?.earlierMatch ?? row.check?.firstRule ?? null;
              const staleIds = (row.staleConnections || []).map((c) => c.id).filter(Boolean);

              return (
                <div
                  key={row.app}
                  ref={(el) => {
                    rowRefs.current[row.app] = el;
                  }}
                  data-app={row.app}
                  className={`route-card route-item${hasAlert ? ' conflict' : ''}${expanded ? ' expanded' : ''}`}
                >
                  <div className="route-main">
                    <div className="route-app">
                      <span className="app-ico">
                        <AppBadgeIcon
                          appId={row.app}
                          name={row.label}
                          iconUrl={isSystemRow ? undefined : appIconUrl(row.app)}
                          size="md"
                        />
                      </span>
                      <strong className="ellipsis" title={row.label}>{row.label}</strong>
                    </div>

                    <div className="route-policy">
                      <button
                        type="button"
                        className="node-trigger"
                        title={
                          canSwitch
                            ? selectedName
                            : row.reason || (!row.valid ? '未绑定专用策略组' : '暂无可选节点')
                        }
                        aria-label={`${row.label} 指定策略，${displayNode(selectedName)}`}
                        aria-haspopup="listbox"
                        aria-expanded={isPopoverOpen}
                        disabled={Boolean(busyKey) || !canSwitch}
                        onClick={(e) => {
                          if (!canSwitch) return;
                          const anchor = e.currentTarget;
                          setPopoverState((curr) =>
                            curr?.app === row.app ? null : { app: row.app, anchorEl: anchor },
                          );
                        }}
                      >
                        <span className="ellipsis">{displayNode(selectedName)}</span>
                        <ChevronDown className="nt-chev" size={12} />
                      </button>
                    </div>

                    <div className="route-actual">
                      {row.node ? (
                        <>
                          {direct ? <ArrowUpRight size={16} /> : (
                            <FlagIcon code={guessRegionCode(row.node)} name={row.node} />
                          )}
                          <div className="route-actual-meta">
                            <strong className="ellipsis" title={row.node}>{displayNode(row.node)}</strong>
                            <small className="num">
                              {sampleAge(row.evidence?.start)} · {row.evidence?.processRole || '进程'}
                            </small>
                          </div>
                        </>
                      ) : (
                        <small>
                          {!row.valid || row.evidenceReason === 'binding'
                            ? '未绑定策略组'
                            : row.evidenceReason === 'waiting'
                              ? '等待新连接'
                              : row.evidenceReason === 'unknown'
                                ? '出口未明'
                                : '暂无观测'}
                        </small>
                      )}
                    </div>

                    <div className="route-status-cell" title={alertReason || row.reason}>
                      {!row.valid ? (
                        <span className="pill-bad">未绑定</span>
                      ) : hasAlert ? (
                        <span className="pill-bad">{row.status === '不一致' ? '不一致' : '需核对'}</span>
                      ) : routeVerdict(row) === '一致' ? (
                        <span className="route-ok">一致</span>
                      ) : (
                        <span className="pill-muted">待验证</span>
                      )}
                    </div>

                    <button
                      type="button"
                      className="btn-ghost route-expand-btn"
                      aria-label={`${expanded ? '收起' : hasAlert ? '核对' : '展开'}${row.label}详情`}
                      aria-expanded={expanded}
                      onClick={() => toggleExpand(row.app)}
                    >
                      {expanded ? '收起' : hasAlert ? '核对' : <Ellipsis size={16} />}
                      {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                    </button>
                  </div>

                  {expanded && hasAlert && (
                    <div className="route-alert">
                      <div className="route-alert-text">
                        <ShieldAlert size={14} />
                        <span>{alertReason}</span>
                      </div>
                      <div className="route-alert-actions">
                        <button
                          type="button"
                          className="btn btn-sm btn-soft"
                          onClick={() =>
                            navigate('proxies', {
                              proxiesTab: 'rules',
                              highlightRuleIndex: ruleTargetIdx,
                              fromPage: 'routing',
                            })
                          }
                        >
                          看规则 ›
                        </button>
                        {staleIds.length > 0 && (
                          <button
                            type="button"
                            className="btn btn-sm btn-danger-soft"
                            disabled={Boolean(busyKey)}
                            onClick={() => setConfirmCloseOldRow(row)}
                          >
                            {busyKey === `close:${row.app}` ? '断开中...' : '断开旧连接'}
                          </button>
                        )}
                      </div>
                    </div>
                  )}

                  {expanded && (
                    <div className="route-detail">
                      <div className="route-detail-info">
                        <div className="route-detail-meta">
                          <span>{appKindLabel(row)} · {row.traffic?.activeCount ?? 0} 条活跃连接</span>
                          <span>·</span>
                          <span>
                            策略组：<b className="mono">{row.group || '未配置'}</b>
                          </span>
                          <span>·</span>
                          <span>
                            最近目标：<b className="mono">{recentTarget}</b>
                          </span>
                          {totalTraffic > 0 && (
                            <>
                              <span>·</span>
                              <span className="num">活跃连接已传输 {formatBytes(totalTraffic)}</span>
                            </>
                          )}
                        </div>
                        {recentSamples.length > 0 && (
                          <div className="route-detail-samples">
                            <span>样本摘要：</span>
                            {recentSamples.map((sample, idx) => (
                              <span key={sample.id || `${row.app}-s-${idx}`} className="sample-chip ellipsis">
                                {sample.processRole} · {sample.destination || sample.process} → {displayNode(sample.node || '未记录')}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>

                      <div className="route-detail-actions">
                        {!isSystemRow && (
                          <button type="button" className="btn-ghost" disabled={Boolean(busyKey)}
                            onClick={() => void editExceptions(row.app)}>
                            域名例外 ›
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn-ghost"
                          onClick={() => setEvidenceApp(row.app)}
                        >
                          查看新连接 ›
                        </button>
                        {!isSystemRow &&
                          (confirmRemoveApp === row.app ? (
                            <>
                              <button
                                type="button"
                                className="btn btn-sm btn-danger-soft"
                                disabled={Boolean(busyKey)}
                                onClick={() => void handleRemoveApp(row)}
                              >
                                {busyKey === `remove:${row.app}` ? '移除中...' : '确认移除'}
                              </button>
                              <button
                                type="button"
                                className="btn btn-sm"
                                disabled={Boolean(busyKey)}
                                onClick={() => setConfirmRemoveApp(null)}
                              >
                                取消
                              </button>
                            </>
                          ) : (
                            <button
                              type="button"
                              className="btn btn-sm btn-danger-hover"
                              disabled={Boolean(busyKey)}
                              onClick={() => setConfirmRemoveApp(row.app)}
                            >
                              <Trash2 size={12} />
                              移除应用
                            </button>
                          ))}
                      </div>
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>

        <div className="routing-foot num">
          <span>面板快照 {new Date(lastObservedAt).toLocaleTimeString('zh-CN', { hour12: false })}</span>
          <label className="close-old-toggle" title="切换节点时自动断开该应用之前的长连接">
            <input
              type="checkbox"
              checked={closeOldOnSwitch}
              onChange={(e) => setCloseOldOnSwitch(e.target.checked)}
            />
            <span>切换时断开旧连接</span>
          </label>
          <div className="routing-foot-actions">
            {state?.canUndo && (state.undoChanges?.length ?? 0) > 0 && (
              <button
                type="button"
                className="btn-ghost"
                disabled={Boolean(busyKey)}
                title={state.undoChanges
                  .map((c) => `${c.label || c.app}: ${c.from} → ${c.to}`)
                  .join('；')}
                onClick={() => void handleUndo(state.undoChanges)}
              >
                <RotateCcw size={13} />
                {busyKey === 'undo' ? '撤回中…' : '撤回上次切换'}
              </button>
            )}
            <button
              type="button"
              className="btn-ghost"
              disabled={refreshing || Boolean(busyKey)}
              onClick={() => void handleRefresh()}
            >
              <RefreshCw size={13} />
              {refreshing ? '刷新中…' : '刷新观测'}
            </button>
          </div>
        </div>
      </div>

      <NodePopover
        open={Boolean(
          popoverState &&
            activePopoverRow?.valid &&
            popoverOptions.length > 0 &&
            filteredApps.some((r) => r.app === activePopoverRow.app),
        )}
        anchorEl={popoverState?.anchorEl ?? null}
        options={popoverOptions}
        selected={activePopoverRow?.selected}
        onSelect={(nodeName) => {
          if (activePopoverRow) {
            void handleSelectNode(activePopoverRow, nodeName);
          }
        }}
        onClose={() => setPopoverState(null)}
      />

      <AddAppModal
        open={addOpen}
        onClose={() => setAddOpen(false)}
        trackedApps={apps}
      />

      {evidenceApp && <EvidenceModal app={evidenceApp} onClose={() => setEvidenceApp(null)} />}
      {editor && (
        <CustomRulesModal open app={editor.app} data={editor.data} onClose={() => setEditor(null)}
          onUpdated={(data) => {
            setEditor((current) => current && { ...current, data });
            if (data.state) commitState(data.state);
            else void refreshState();
          }} />
      )}

      <ScenesModal
        open={scenesOpen}
        initialSceneName={pendingSceneName}
        onClose={() => {
          setScenesOpen(false);
          setPendingSceneName(null);
        }}
      />

      <Modal
        open={Boolean(confirmCloseOldRow)}
        title="确认断开切换前旧连接"
        onClose={() => {
          if (!busyKey) setConfirmCloseOldRow(null);
        }}
        footer={
          <>
            <button
              type="button"
              className="btn"
              disabled={Boolean(busyKey)}
              onClick={() => setConfirmCloseOldRow(null)}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn-danger-soft"
              disabled={
                !confirmCloseOldRow ||
                confirmCloseOldIds.length === 0 ||
                Boolean(busyKey)
              }
              onClick={() => {
                if (confirmCloseOldRow) {
                  void handleCloseOldConnections(confirmCloseOldRow);
                }
              }}
            >
              {confirmCloseOldRow && busyKey === `close:${confirmCloseOldRow.app}`
                ? '断开中...'
                : '确认断开'}
            </button>
          </>
        }
      >
        {confirmCloseOldIds.length > 0 ? (
          <>
            <div className="field-label">
              确定要断开「{confirmCloseOldRow?.label}」的 {confirmCloseOldIds.length} 条切换前旧连接吗？
            </div>
            <div className="field-hint">
              共 {confirmCloseOldRow?.staleCount} 条待清理，本次仅检查下列连接。已消失或身份变化的连接会跳过。
              {confirmCloseOldRow?.staleConnections.map(c => (
                <div key={c.id}>{c.process} · {c.destination || c.network} · {new Date(c.start).toLocaleTimeString('zh-CN', { hour12: false })}</div>
              ))}
            </div>
          </>
        ) : (
          <div className="field-hint">
            「{confirmCloseOldRow?.label}」当前已无待清理的切换前旧连接。
          </div>
        )}
      </Modal>
    </section>
  );
}
