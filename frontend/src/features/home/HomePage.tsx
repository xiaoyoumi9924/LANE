import { localizeCity, localizeCountry } from '@/shared/ui/location';
import { useCallback, useMemo, useState } from 'react';
import {
  ArrowUpRight,
  ChevronDown,
  ChevronRight,
  Globe,
  ListFilter,
  Monitor,
  Plus,
  Radio,
  Shield,
  SlidersHorizontal,
  LayoutGrid,
  Gauge,
  Zap,
  ShieldCheck,
} from 'lucide-react';
import { HomeCard, SubscriptionCard, TrafficBar } from './HomeCards';
import { nodeLabel, routeVerdict, runtimeUnavailable } from '@/shared/routeEvidence';
import { useApp } from '@/app/AppContext';
import { appIconUrl, panelApi } from '@/shared/api/client';
import type { PanelState, ProxyMode } from '@/shared/api/types';
import { nativeBridge, usesPanelPort } from '@/shared/native/bridge';
import { AppBadgeIcon, FlagIcon } from '@/shared/ui/FlagsAndLogos';
import { Modal } from '@/shared/ui/Modal';
import { NodePopover, type NodeOptionItem } from '@/shared/ui/NodePopover';
import { Switch } from '@/shared/ui/Switch';
import { useToast } from '@/shared/ui/ToastContext';
import { maskIp } from '@/shared/ui/format';
import { AddAppModal } from '../routing/AddAppModal';
import './home.css';

interface ServiceModalState {
  action: 'install' | 'upgrade';
  targetEnabled: boolean;
  expectedSource: string;
  expectedRunner?: 'none' | 'user' | 'service';
}

function policyLabel(value: string) {
  return value.replace(/^(⚡|🛡)\uFE0F?\s*/, '') || value;
}

function PolicyIcon({ name }: { name: string }) {
  if (name.includes('自动选择')) return <Zap size={17} />;
  if (name.includes('故障转移')) return <ShieldCheck size={17} />;
  if (name === 'DIRECT') return <ArrowUpRight size={17} />;
  return <FlagIcon name={name} className="policy-flag" />;
}

export function HomePage() {
  const {
    state,
    mergeDelays,
    delayMap,
    exitIpInfo,
    systemProxyEnabled,
    systemProxyKnown,
    otherSystemProxy,
    setSystemProxyEnabled,
    refreshSystemProxy,
    setStateDirect,
    refreshState,
    refreshExitIp,
    navigate,
  } = useApp();
  const { showToast } = useToast();

  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [picker, setPicker] = useState<{
    anchor: HTMLElement;
    id: string;
    mode: ProxyMode;
    source?: string;
  } | null>(null);
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [serviceModal, setServiceModal] = useState<ServiceModalState | null>(null);

  const commitState = useCallback(
    (nextState: PanelState) => {
      if (!nextState.embedded && state?.embedded) {
        setStateDirect({ ...nextState, embedded: state.embedded });
        void refreshState();
      } else {
        setStateDirect(nextState);
      }
    },
    [refreshState, setStateDirect, state?.embedded],
  );

  const readFreshState = useCallback(async (): Promise<PanelState | null> => {
    try {
      const fresh = await panelApi.getState();
      commitState(fresh);
      return fresh;
    } catch {
      return null;
    }
  }, [commitState]);

  const apps = state?.apps || [];
  const proxyMode = (String(state?.kernel?.mode || state?.embedded?.mode || 'rule').toLowerCase() ||
    'rule') as ProxyMode;
  const rawTunEnable = state?.kernel?.tunEnable;
  const tunKnown = typeof rawTunEnable === 'boolean';
  const tunEnabled = rawTunEnable === true;
  const mixedPort =
    state?.kernel?.mixedPort || state?.kernel?.httpPort || state?.embedded?.mixedPort || 17890;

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
      const fromMap = delayMap[nodeName];
      if (Object.hasOwn(delayMap, nodeName)) return fromMap && fromMap > 0 ? fromMap : null;
      const fromRes = resourceDelayMap[nodeName];
      return typeof fromRes === 'number' && fromRes > 0 ? fromRes : null;
    },
    [delayMap, resourceDelayMap],
  );

  const systemRow = useMemo(
    () => apps.find((r) => r.system || r.app === 'system:default') ?? null,
    [apps],
  );

  const rawGlobalProxySelected = state?.kernel?.globalProxy?.selected?.trim() || '';
  const globalProxyOptions: NodeOptionItem[] = useMemo(() => {
    const fromKernel = state?.kernel?.globalProxy?.options;
    const names =
      fromKernel && fromKernel.length > 0
        ? fromKernel
        : (state?.resources || []).filter((r) => !r.group).map((r) => r.name);
    return names.map((name) => ({ name, delay: getDelay(name) }));
  }, [getDelay, state?.kernel?.globalProxy?.options, state?.resources]);
  const canSwitchGlobalNode = Boolean(
    state?.trafficSource && rawGlobalProxySelected && globalProxyOptions.length > 0,
  );

  const handleToggleSystemProxy = async (next: boolean) => {
    if (busyAction) return;
    if (!state) {
      showToast('代理状态尚未就绪，请稍后重试');
      return;
    }
    if (state.mock) {
      setSystemProxyEnabled(next);
      showToast(
        next
          ? '模拟模式已开启系统代理，不影响本机真实网络'
          : '模拟模式已关闭系统代理，不影响本机真实网络',
      );
      return;
    }
    if (!nativeBridge.isDesktop()) {
      showToast('仅在 macOS 桌面应用内支持控制本机系统代理');
      void refreshSystemProxy();
      return;
    }
    if (!state.trafficSource) {
      showToast('代理状态尚未就绪，请稍后重试');
      void refreshSystemProxy();
      return;
    }

    setBusyAction('sysproxy');
    try {
      const currentStatus = await nativeBridge.systemProxy({ action: 'status', prepare: true });
      if (
        currentStatus.error ||
        currentStatus.ok === false ||
        typeof currentStatus.enabled !== 'boolean' || !currentStatus.snapshot
      ) {
        showToast(currentStatus.error || '无法读取当前本机系统代理状态，请稍后重试');
        await refreshSystemProxy();
        return;
      }
      if (currentStatus.enabled && !usesPanelPort(currentStatus, [
        state.kernel?.mixedPort, state.kernel?.httpPort,
        state.embedded?.active ? state.embedded.mixedPort : null,
      ])) {
        showToast('系统代理归属未确认或地址已改变，未更改。请先核对网络设置。', {
          action: { label: '打开设置', onClick: () => { nativeBridge.openNetworkSettings(); } },
        });
        await refreshSystemProxy();
        return;
      }
      if (currentStatus.enabled === next) {
        setSystemProxyEnabled(currentStatus.enabled);
        showToast(currentStatus.enabled ? '系统代理已处于开启状态' : '系统代理已处于关闭状态');
        await refreshSystemProxy();
        return;
      }

      let host: string | undefined;
      let port: number | undefined;
      if (next) {
        const target = await panelApi.systemProxyTarget(state.trafficSource);
        if (
          !target ||
          typeof target.host !== 'string' ||
          !target.host.trim() ||
          typeof target.port !== 'number' ||
          !Number.isInteger(target.port) ||
          target.port < 1 ||
          target.port > 65535
        ) {
          showToast('未能获取有效的本地代理端口，无法开启系统代理');
          await refreshSystemProxy();
          return;
        }
        host = target.host;
        port = target.port;
      }
      const reply = await nativeBridge.systemProxy({
        action: 'set', enabled: next, snapshot: currentStatus.snapshot,
        ...(next ? { host, port } : {}),
      });
      if (reply.error || reply.ok === false || typeof reply.enabled !== 'boolean') {
        showToast(reply.error || '未能确认系统代理状态变更');
        await refreshSystemProxy();
        return;
      }
      setSystemProxyEnabled(reply.enabled);
      if (reply.enabled !== next) {
        showToast(
          reply.enabled ? '未能关闭系统代理，已同步真实状态' : '未能开启系统代理，已同步真实状态',
        );
      } else {
        showToast(reply.enabled ? '系统代理已开启' : '系统代理已关闭');
      }
      await refreshSystemProxy();
    } catch (err) {
      showToast(err instanceof Error ? err.message : '设置系统代理失败');
      await refreshSystemProxy();
    } finally {
      setBusyAction(null);
    }
  };

  const handleToggleTun = async (next: boolean) => {
    if (busyAction) return;
    if (!state?.trafficSource) {
      showToast('代理状态尚未就绪，请稍后重试');
      return;
    }
    if (!tunKnown) {
      showToast('当前 TUN 状态未知，正在刷新状态');
      void refreshState();
      return;
    }

    const svc = state.embedded?.service;
    const needsUpgrade = Boolean(svc?.outdated);
    const needsServiceInstall = Boolean(
      state.embedded?.active &&
      next &&
      state.embedded.runner !== 'service' &&
      (!svc?.running || svc?.outdated),
    );
    const needsServiceUpgradeForServiceRunner = Boolean(
      state.embedded?.active && state.embedded.runner === 'service' && svc?.outdated,
    );
    if (needsServiceInstall || needsServiceUpgradeForServiceRunner) {
      setServiceModal({
        action: needsUpgrade ? 'upgrade' : 'install',
        targetEnabled: next,
        expectedSource: state.trafficSource,
        expectedRunner: state.embedded?.runner,
      });
      return;
    }

    setBusyAction('tun');
    try {
      const nextState = await panelApi.switchTun(next, rawTunEnable, state.trafficSource);
      commitState(nextState);
      const actualTun = nextState.kernel?.tunEnable;
      if (actualTun === next) {
        showToast(next ? '虚拟网卡模式 (TUN) 已开启' : '虚拟网卡模式 (TUN) 已关闭');
      } else if (typeof actualTun !== 'boolean') {
        showToast('TUN 操作已提交，但当前状态未知，正在重新核对');
        void refreshState();
      } else {
        showToast(
          actualTun
            ? '未能关闭虚拟网卡模式 (TUN)，已同步实际状态'
            : '未能开启虚拟网卡模式 (TUN)，已同步实际状态',
        );
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : '切换 TUN 模式失败';
      if (msg.includes('SERVICE_UPGRADE_REQUIRED')) {
        setServiceModal({
          action: 'upgrade',
          targetEnabled: next,
          expectedSource: state.trafficSource,
          expectedRunner: state.embedded?.runner,
        });
      } else if (msg.includes('SERVICE_REQUIRED')) {
        setServiceModal({
          action: 'install',
          targetEnabled: next,
          expectedSource: state.trafficSource,
          expectedRunner: state.embedded?.runner,
        });
      } else {
        showToast(msg);
      }
      void refreshState();
    } finally {
      setBusyAction(null);
    }
  };

  const handleServiceActionAndApplyTun = async () => {
    const pending = serviceModal;
    if (!pending || busyAction) return;
    if (!nativeBridge.isDesktop()) {
      setServiceModal(null);
      navigate('settings');
      return;
    }

    setBusyAction('service-install');
    try {
      const before = await readFreshState();
      if (!before?.embedded?.active || before.mock || before.trafficSource !== pending.expectedSource ||
          before.embedded.runner !== pending.expectedRunner || before.kernel?.tunEnable !== !pending.targetEnabled) {
        throw new Error('内核状态已变化或无法确认，请重新检查 TUN。');
      }
      if (before.embedded.runner !== 'user' || before.embedded.service.mihomoRunning) {
        throw new Error('请到设置中核对并更新运行中的系统服务。');
      }
      if (before.embedded.service.running && !before.embedded.service.outdated) {
        throw new Error('系统服务已经就绪，请重新切换 TUN。');
      }
      const svcReply = await nativeBridge.service({ action: 'install' });
      if (
        svcReply.error ||
        svcReply.cancelled ||
        svcReply.ok === false ||
        svcReply.installed !== true ||
        svcReply.running !== true
      ) {
        showToast(
          svcReply.cancelled
            ? '已取消安装系统服务'
            : svcReply.error || '系统服务未能启动，请在设置页查看详情',
        );
        setServiceModal(null);
        await refreshState();
        return;
      }

      // Leave the original user runner in place until the backend can perform
      // the entire TUN handover, including rollback, in a single operation.
      const currentState = await readFreshState();
      if (!currentState?.embedded?.active || currentState.mock ||
          currentState.trafficSource !== pending.expectedSource || currentState.embedded.runner !== 'user' ||
          !currentState.embedded.service.running || currentState.embedded.service.outdated) {
        throw new Error('授权后未确认原内核和新服务状态，未自动切换 TUN。请在设置中检查。');
      }

      const latestTunEnable = currentState?.kernel?.tunEnable;
      if (!currentState?.trafficSource || typeof latestTunEnable !== 'boolean') {
        showToast('当前 TUN 状态未知，已停止自动切换，请刷新后核对');
        setServiceModal(null);
        await refreshState();
        return;
      }

      if (latestTunEnable !== pending.targetEnabled) {
        const nextState = await panelApi.switchTun(
          pending.targetEnabled,
          latestTunEnable,
          currentState.trafficSource,
        );
        commitState(nextState);
        const readback = await readFreshState();
        const confirmed = (readback ?? nextState).kernel?.tunEnable;
        setServiceModal(null);
        if (confirmed === pending.targetEnabled) {
          showToast(
            pending.targetEnabled
              ? '系统服务已就绪，虚拟网卡模式 (TUN) 已开启'
              : '系统服务已就绪，虚拟网卡模式 (TUN) 已关闭',
          );
        } else if (typeof confirmed !== 'boolean') {
          showToast('系统服务已就绪，但 TUN 状态未知，请刷新核对');
        } else {
          showToast(
            pending.targetEnabled
              ? '系统服务已就绪，但虚拟网卡模式 (TUN) 未能开启，已同步实际状态'
              : '系统服务已就绪，但虚拟网卡模式 (TUN) 未能关闭，已同步实际状态',
          );
        }
        return;
      }

      setServiceModal(null);
      showToast(
        pending.targetEnabled
          ? '系统服务已就绪，虚拟网卡模式 (TUN) 已开启'
          : '系统服务已就绪，虚拟网卡模式 (TUN) 已关闭',
      );
    } catch (err) {
      showToast(err instanceof Error ? err.message : '安装服务或切换 TUN 失败');
      setServiceModal(null);
      await refreshState();
    } finally {
      setBusyAction(null);
    }
  };

  const handleSwitchMode = async (nextMode: ProxyMode) => {
    if (nextMode === proxyMode || busyAction) return;
    setBusyAction(`mode:${nextMode}`);
    try {
      const nextState = await panelApi.switchProxyMode(nextMode, proxyMode, state?.trafficSource);
      commitState(nextState);
      void refreshExitIp('system');
      const label = nextMode === 'rule' ? '规则' : nextMode === 'global' ? '全局' : '直连';
      showToast(`已切换为${label}模式`);
    } catch (err) {
      showToast(err instanceof Error ? err.message : '切换代理模式失败');
      await refreshState();
    } finally {
      setBusyAction(null);
    }
  };

  const handleSwitchGlobalNode = async (nodeName: string) => {
    if (busyAction) return;
    if (!state?.trafficSource || !rawGlobalProxySelected) {
      setPicker(null);
      showToast('全局出口尚未就绪，正在刷新状态');
      void refreshState();
      return;
    }
    if (nodeName === rawGlobalProxySelected) return;
    setBusyAction('global-node');
    try {
      const nextState = await panelApi.switchGlobalProxy(
        nodeName,
        rawGlobalProxySelected,
        state.trafficSource,
      );
      commitState(nextState);
      void refreshExitIp('system');
      showToast(`全局出口已切换至 ${nodeLabel(nodeName, resources.get(nodeName)?.scopeLabel ?? resources.get(nodeName)?.provider)}`);
    } catch (err) {
      showToast(err instanceof Error ? err.message : '切换全局节点失败');
      await refreshState();
    } finally {
      setBusyAction(null);
    }
  };

  const isRule = proxyMode === 'rule';
  const isDirect = proxyMode === 'direct';
  const strategy = isDirect
    ? 'DIRECT'
    : isRule
      ? systemRow?.selected ||
        state?.resources.find((resource) => resource.group && resource.name === systemRow?.group)
          ?.current ||
        (state?.mock && exitIpInfo?.channel === 'system' ? exitIpInfo.expectedNode : '')
      : rawGlobalProxySelected;
  const resources = useMemo(
    () => new Map(state?.resources.map((item) => [item.name, item])),
    [state?.resources],
  );
  // Follow the selected group rather than showing an older connection after a change.
  const seen = new Set<string>();
  let target = strategy;
  while (target && resources.get(target)?.current && !seen.has(target)) {
    seen.add(target);
    target = resources.get(target)?.current ?? '';
  }
  const resolved = target ? resources.get(target) : undefined;
  const observedProvider = isRule && systemRow?.node === target && systemRow?.status === '一致'
    ? systemRow.evidence?.provider : undefined;
  const currentProvider = resolved?.provider ?? (observedProvider && resolved?.providerSources?.includes(observedProvider)
    ? observedProvider : undefined);
  const sourceUncertain = Boolean((resolved?.providerSources?.length && !currentProvider)
    || (isRule && systemRow?.node === target && systemRow?.evidence?.providerUncertain));
  const nodeName = !target
    ? '未选择节点'
    : target === 'DIRECT'
      ? '直连'
      : resolved?.group
        ? '等待选定节点'
        : nodeLabel(target, currentProvider);
  const nodeDelay = getDelay(target);
  const canTest =
    !!target && !resolved?.group && !['DIRECT', 'REJECT', 'REJECT-DROP'].includes(target);
  const canChoose = isRule
    ? systemRow?.valid && systemRow.options.length > 0
    : !isDirect && canSwitchGlobalNode;
  const picking =
    picker?.mode === proxyMode && picker.source === state?.trafficSource ? picker : null;
  const selectedApp = apps.find((a) => a.app === picking?.id);
  const activeOptions = isRule
    ? (selectedApp?.options ?? []).map((name) => ({ name, delay: getDelay(name) }))
    : globalProxyOptions;
  const tiles = apps
    .filter((a) => a !== systemRow && !a.system)
    .sort((a, b) => Number(b.status === '不一致') - Number(a.status === '不一致'))
    .slice(0, 3);
  const ip = exitIpInfo?.ok && exitIpInfo.channel === 'system' ? exitIpInfo : null;
  const country = localizeCountry(ip?.countryCode, ip?.country);
  const city = localizeCity(ip?.city);
  const geo = [country, city !== country && city].filter(Boolean).join(' · ') || ip?.countryCode;
  const tunActionLabel = serviceModal?.targetEnabled === false ? '关闭' : '开启';
  const openPicker = (anchor: HTMLElement, id: string) => {
    setPicker((prev) =>
      prev?.anchor === anchor
        ? null
        : { anchor, id, mode: proxyMode, source: state?.trafficSource },
    );
  };
  const choose = async (name: string) => {
    if (!picking || busyAction) return;
    if (proxyMode === 'global') return handleSwitchGlobalNode(name);
    if (
      !isRule ||
      !selectedApp?.valid ||
      selectedApp.selected === name ||
      !selectedApp.options.includes(name)
    )
      return;
    setBusyAction('select');
    try {
      const { preview, state: next } = await panelApi.applyChoices({ [selectedApp.app]: name }, false, state?.trafficSource);
      commitState(next);
      if (!next.apps.some(row => row.app === selectedApp.app && row.selected === name)) {
        showToast('未能确认分流策略，正在重新核对');
        await refreshState();
        return;
      }
      if (selectedApp === systemRow) void refreshExitIp('system');
      const undo = next.undoChanges;
      showToast(`${selectedApp.label} 已切换至 ${nodeLabel(name, resources.get(name)?.scopeLabel ?? resources.get(name)?.provider)}`, {
        action:
          preview.changes?.length && next.canUndo && undo?.length
            ? {
                label: '撤销',
                onClick: async () => {
                  try {
                    const reverted = await panelApi.undo(undo);
                    commitState(reverted);
                    if (!undo.every(change => reverted.apps.some(
                      row => row.app === change.app && row.selected === change.to,
                    ))) {
                      showToast('未能确认撤销结果，正在重新核对');
                      await refreshState();
                      return;
                    }
                    if (selectedApp === systemRow) void refreshExitIp('system');
                    showToast('已撤销切换');
                  } catch (e) {
                    showToast(e instanceof Error ? e.message : '撤销失败');
                    await refreshState();
                  }
                },
              }
            : undefined,
      });
    } catch (e) {
      showToast(e instanceof Error ? e.message : '切换失败');
      await refreshState();
    } finally {
      setBusyAction(null);
    }
  };
  const testExit = async () => {
    if (!target || !canTest || busyAction) return;
    setBusyAction('test');
    try {
      const result = await panelApi.testNodeDelay(target);
      mergeDelays({ [target]: result.delay });
      showToast(`${nodeName} · ${result.delay > 0 ? result.delay + ' ms' : '超时'}`);
    } catch (e) {
      mergeDelays({ [target]: null });
      showToast(e instanceof Error ? e.message : '测速失败');
    } finally {
      setBusyAction(null);
    }
  };
  const modes = [
    ['rule', '规则', ListFilter],
    ['global', '全局', Globe],
    ['direct', '直连', ArrowUpRight],
  ] as const;
  return (
    <section className="page hub">
      <header className="home-line hd">
        <h1>首页</h1>
        <button
          type="button"
          className="home-line location"
          title="混合端口出口 IP · 查看网络测试"
          onClick={() => navigate('nettest', { nettestChannel: 'system', fromPage: 'home' })}
        >
          <FlagIcon code={ip?.countryCode} name={geo} />
          <span className="cut">{geo || '出口 IP'}</span>
          <span className="mut cut">{ip?.ip ? maskIp(ip.ip) : '点击测试'}</span>
          <ChevronRight size={16} />
        </button>
      </header>
      <div className="dash">
        <SubscriptionCard provider={currentProvider} ambiguous={sourceUncertain} />
        <HomeCard
          icon={Radio}
          title={isRule ? '默认出口' : isDirect ? '直连模式' : '全局出口'}
          action="代理连接"
          onAction={() => navigate('proxies', { proxiesTab: 'nodes' })}
          bodyClass="exit-body"
        >
          <div className="home-line">
            <div className="home-line node-info">
              <FlagIcon name={target || nodeName} />
              <div className="node-copy">
                <div className="node-title cut" title={nodeName}>
                  {nodeName}
                </div>
                <div className="tech">
                  {[resolved?.type, resolved?.udp ? 'UDP' : ''].filter(Boolean).join('　·　') ||
                    (isDirect ? '使用本机网络' : strategy || '请先配置代理')}
                </div>
              </div>
            </div>
            {canTest && (
              <button
                className="home-line ms"
                type="button"
                disabled={!!busyAction}
                title="测试当前节点延迟"
                onClick={testExit}
              >
                {busyAction === 'test' ? '测速中' : nodeDelay ? `${nodeDelay} ms` : '测速'}
                <Gauge size={18} />
              </button>
            )}
          </div>
          {isDirect ? (
            <span className="mut">直连模式下不使用代理节点</span>
          ) : (
            <button
              type="button"
              className="home-line dropdown"
              title={canChoose ? '切换策略' : systemRow?.reason || '当前未绑定可切换的策略组'}
              disabled={!!busyAction || !canChoose}
              aria-expanded={!!picking && (!isRule || selectedApp === systemRow)}
              onClick={(e) => openPicker(e.currentTarget, isRule ? systemRow!.app : 'global')}
            >
              <span className="left">{isRule ? '默认策略' : '全局策略'}</span>
              <span className="home-line value">
                {strategy && <PolicyIcon name={strategy} />}
                <span className="cut">{strategy ? policyLabel(nodeLabel(strategy, resources.get(strategy)?.scopeLabel ?? resources.get(strategy)?.provider)) : '暂无可选策略'}</span>
                <ChevronDown size={16} />
              </span>
            </button>
          )}
        </HomeCard>
        <HomeCard
          icon={LayoutGrid}
          title="应用分流"
          action="全部应用"
          onAction={() => navigate('routing')}
          bodyClass="listapp"
        >
          {!isRule ? (
            <div className="paused">
              <span className="mut">{isDirect ? '直连' : '全局'}模式下应用分流已暂停</span>
              <button
                type="button"
                className="link"
                disabled={!!busyAction}
                onClick={() => handleSwitchMode('rule')}
              >
                切回规则模式
              </button>
            </div>
          ) : (
            tiles.map((row) => (
              <div key={row.app} className="home-line quick-row">
                <button
                  type="button"
                  className="home-line quick-app"
                  title={row.label}
                  onClick={() =>
                    navigate('routing', { routingFocusApp: row.app, fromPage: 'home' })
                  }
                >
                  <AppBadgeIcon appId={row.app} name={row.label} iconUrl={appIconUrl(row.app)} />
                  <b className="cut">{row.label}</b>
                  {['不一致', '需核对'].includes(routeVerdict(row)) && (
                    <span className="conflict-dot" title="有连接需要核对" />
                  )}
                </button>
                <button
                  type="button"
                  className="home-line quick-policy"
                  title={row.selected || '未选择'}
                  aria-label={row.label + ' 分流策略'}
                  aria-expanded={selectedApp === row}
                  disabled={!row.valid || !row.options.length || !!busyAction}
                  onClick={(e) => openPicker(e.currentTarget, row.app)}
                >
                  {row.selected && <PolicyIcon name={row.selected} />}
                  <span className="cut">{policyLabel(nodeLabel(row.selected || '未选择', resources.get(row.selected || '')?.scopeLabel ?? resources.get(row.selected || '')?.provider))}</span>
                  <ChevronDown size={15} />
                </button>
              </div>
            ))
          )}
          {isRule && tiles.length < 3 && (
            <button
              className="home-line add-app"
              type="button"
              onClick={() => setAddModalOpen(true)}
            >
              <Plus size={16} />
              添加应用
            </button>
          )}
        </HomeCard>
        <HomeCard icon={SlidersHorizontal} title="网络与代理" bodyClass="network-body">
          <div
            className="home-line setting"
            title={systemProxyKnown ? '系统代理' : '正在读取系统代理状态'}
          >
            <div className="home-line">
              <Monitor size={20} />
              <b>系统代理{otherSystemProxy ? '（其他配置）' : ''}</b>
            </div>
            <Switch
              ariaLabel="系统代理"
              disabled={!state || (runtimeUnavailable(state) && !systemProxyEnabled) || !!busyAction}
              checked={systemProxyEnabled}
              onChange={handleToggleSystemProxy}
            />
          </div>
          <div className="home-line setting">
            <div className="home-line">
              <Shield size={20} />
              <b>虚拟网卡 (TUN)</b>
            </div>
            <Switch
              ariaLabel="虚拟网卡模式 (TUN)"
              disabled={!state || !tunKnown || !!busyAction}
              checked={tunEnabled}
              onChange={handleToggleTun}
            />
          </div>
          <div className="home-line modepick" role="group" aria-label="代理模式切换">
            {modes.map(([mode, label, Icon]) => (
              <button
                key={mode}
                type="button"
                className="home-line"
                aria-pressed={proxyMode === mode}
                disabled={!state || runtimeUnavailable(state) || !!state.direct?.active || !!busyAction}
                onClick={() => handleSwitchMode(mode)}
              >
                <Icon size={17} />
                {label}
              </button>
            ))}
          </div>
        </HomeCard>
      </div>
      <TrafficBar mixedPort={mixedPort} />
      <NodePopover
        open={!!picking && !!activeOptions.length}
        anchorEl={picking?.anchor ?? null}
        options={activeOptions.map(opt => ({ ...opt, label: nodeLabel(opt.name, resources.get(opt.name)?.scopeLabel ?? resources.get(opt.name)?.provider) }))}
        selected={isRule ? selectedApp?.selected : strategy}
        currentNode={
          isRule && selectedApp !== systemRow
            ? (resources.get(selectedApp?.selected || '')?.current ?? undefined)
            : (target ?? undefined)
        }
        onSelect={choose}
        onClose={() => setPicker(null)}
      />

      <AddAppModal open={addModalOpen} onClose={() => setAddModalOpen(false)} trackedApps={apps} />

      <Modal
        open={Boolean(serviceModal)}
        title={
          serviceModal?.action === 'upgrade'
            ? `升级系统服务以${tunActionLabel} TUN`
            : `安装免密系统服务以${tunActionLabel} TUN`
        }
        onClose={() => {
          if (busyAction === 'service-install') return;
          setServiceModal(null);
          void refreshState();
        }}
        footer={
          <>
            <button
              type="button"
              className="btn"
              disabled={busyAction === 'service-install'}
              onClick={() => {
                setServiceModal(null);
                void refreshState();
              }}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn-soft"
              disabled={busyAction === 'service-install'}
              onClick={() => {
                setServiceModal(null);
                navigate('settings');
              }}
            >
              前往设置
            </button>
            {nativeBridge.isDesktop() && (
              <button
                type="button"
                className="btn btn-primary"
                disabled={busyAction === 'service-install'}
                onClick={() => void handleServiceActionAndApplyTun()}
              >
                {busyAction === 'service-install'
                  ? serviceModal?.action === 'upgrade'
                    ? '正在更新服务...'
                    : '正在安装服务...'
                  : serviceModal?.action === 'upgrade'
                    ? `更新服务并${tunActionLabel} TUN`
                    : `安装服务并${tunActionLabel} TUN`}
              </button>
            )}
          </>
        }
      >
        <p className="service-modal-copy">
          {serviceModal?.action === 'upgrade'
            ? `当前系统服务版本过旧，需要更新本地特权服务后才能${tunActionLabel}虚拟网卡 (TUN) 模式。`
            : `虚拟网卡 (TUN) 模式需要系统级特权服务协同工作，因此需要先安装一次后台系统服务后才能${tunActionLabel}。`}
        </p>
        <div className="service-modal-note">
          {nativeBridge.isDesktop()
            ? '安装过程将弹出一次 macOS 管理员授权框，完成后以后切换 TUN 将不再重复输入密码。'
            : '当前不在 macOS 桌面应用环境内，请前往设置页查看服务状态或使用桌面端安装。'}
        </div>
      </Modal>
    </section>
  );
}
