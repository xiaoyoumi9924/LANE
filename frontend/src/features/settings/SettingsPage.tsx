import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import {
  Cpu,
  Database,
  Download,
  Info,
  Loader2,
  Palette,
  Pin,
  RefreshCw,
  Rocket,
  ScrollText,
  ShieldCheck,
  Trash2,
  Upload,
  Copy,
} from 'lucide-react';
import { useApp } from '@/app/AppContext';
import { apiGet, apiPost, panelApi } from '@/shared/api/client';
import type { AboutInfo, EmbeddedSettings, PanelState } from '@/shared/api/types';
import { nativeBridge, type NativeReply } from '@/shared/native/bridge';
import { Modal } from '@/shared/ui/Modal';
import { Switch } from '@/shared/ui/Switch';
import { useToast } from '@/shared/ui/ToastContext';
import { buildTerminalProxyCommand, copyText } from '@/shared/ui/format';

type ThemeChoice = 'light' | 'dark' | 'auto';

const THEME_OPTIONS: Array<[ThemeChoice, string]> = [
  ['light', '浅色'],
  ['dark', '深色'],
  ['auto', '跟随系统'],
];

type PortFormState = Omit<EmbeddedSettings, 'mixedPort'> & { mixedPort: string };
type LoadedState = PanelState & { embedded: NonNullable<PanelState['embedded']> };
type KernelHealth = {
  managed: boolean;
  healthy: boolean;
  canRecover: boolean;
  process: 'running' | 'exited' | 'unknown';
  control: boolean;
  mixedPort: number;
  actualPort: number | null;
  listening: boolean;
  actualTun: boolean | null;
  tunEnabled: boolean;
  expectedRunner: 'user' | 'service' | 'none';
  source: string;
};

interface Confirmation {
  title: string;
  message: string;
  detail?: string;
  lines?: string[];
  confirmLabel?: string;
  onConfirm?: () => void;
}

type Release = NativeReply & { latestVersion: string; downloadURL: string; assetName: string };
type UpdateState =
  | { kind: 'idle' }
  | { kind: 'available'; release: Release }
  | { kind: 'info'; message: string }
  | { kind: 'error'; message: string };

// PageRouter unmounts this page on navigation. Keep the lock until native work actually finishes.
type Operation = 'settings' | 'check' | 'install' | 'restart' | null;
let operation: Operation = null;
const listeners = new Set<() => void>();

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function setOperation(next: Operation) {
  operation = next;
  listeners.forEach((notify) => notify());
}

function errorText(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

function requireReply(reply: NativeReply | undefined, message: string): NativeReply {
  if (!reply || reply.error || reply.ok === false || reply.cancelled) {
    throw new Error(reply?.error || message);
  }
  return reply;
}

function requireState(next: PanelState | null): LoadedState {
  if (!next?.embedded || !next.trafficSource || typeof next.mock !== 'boolean' ||
      typeof next.embedded.active !== 'boolean' || !Number.isInteger(next.embedded.mixedPort)) {
    throw new Error('未能读取完整内核状态，请刷新后重试。');
  }
  return next as LoadedState;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function parseBackup(text: string) {
  const data: unknown = JSON.parse(text);
  if (!isRecord(data) || (data.version !== 1 && data.version !== 2) || !Array.isArray(data.scenes)) {
    throw new Error('备份格式或版本无效，请选择LANE 配置或情景备份。');
  }
  const legacy = data.version === 1 && data.format === 'proxy-panel-scenes';
  const full = data.format === 'proxy-panel-backup' && isRecord(data.trackedApps) && Array.isArray(data.directServers);
  if ((!legacy && !full) || Object.keys(data).length !== (legacy ? 3 : data.version === 2 ? 9 : 5)) {
    throw new Error('备份格式不受支持，或备份字段不完整。');
  }
  const limit = legacy ? 262144 : 524288;
  const body = JSON.stringify({ confirm: true, backup: data });
  if (new TextEncoder().encode(body).byteLength > limit) {
    throw new Error(`导入请求超过 ${limit} 字节，请缩减备份内容。`);
  }
  return data;
}

function importSummary(name: string, imported: number, skipped: number) {
  if (![imported, skipped].every((n) => Number.isInteger(n) && n >= 0)) return name + '导入计数未确认';
  return `${name}导入 ${imported} 项，跳过 ${skipped} 项`;
}

function versionLabel(raw: string): string {
  if (!raw) return 'v—';
  return raw.startsWith('v') ? raw : `v${raw}`;
}

function ToggleField({
  label,
  checked,
  onChange,
}: {
  label: string;
  checked: boolean;
  onChange: (next: boolean) => void;
}) {
  return (
    <div className="s-row">
      <span className="field-label">{label}</span>
      <Switch checked={checked} ariaLabel={label} onChange={onChange} />
    </div>
  );
}

export function SettingsPage() {
  const {
    state,
    error: stateError,
    intent,
    clearIntent,
    setStateDirect,
    refreshState,
    refreshScenes,
    refreshNettestPrefs,
    themePref,
    setThemePref,
    desktopPrefs,
    setPinned,
    setLaunchAtLogin,
    updaterProgress,
  } = useApp();
  const { showToast } = useToast();

  const [about, setAbout] = useState<AboutInfo | null>(null);
  const activeOperation = useSyncExternalStore(subscribe, () => operation);
  const busy = activeOperation !== null;
  const [dialog, setDialog] = useState<Confirmation | null>(null);
  const [health, setHealth] = useState<KernelHealth | null>(null);
  const healthSeq = useRef(0);

  const [portBase, setPortBase] = useState<LoadedState['embedded'] | null>(null);
  const [lanCidr, setLanCidr] = useState('');
  const [portForm, setPortForm] = useState<PortFormState>({
    mixedPort: '17890',
    tunStack: 'mixed',
    dnsMode: 'fake-ip',
    allowLan: false,
    lanDirect: false,
    chinaDirect: true,
  });

  const [logsOpen, setLogsOpen] = useState(false);
  const [logs, setLogs] = useState<string[]>([]);
  const [logsSource, setLogsSource] = useState('');
  const [logsLoading, setLogsLoading] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const [updateState, setUpdateState] = useState<UpdateState>({ kind: 'idle' });

  useEffect(() => {
    let alive = true;
    panelApi
      .getAbout()
      .then((info) => {
        if (alive) setAbout(info);
      })
      .catch(() => {
        // 版本信息读取失败时保留占位
      });
    return () => {
      alive = false;
    };
  }, []);

  const embedded = state?.embedded;
  const mixedPort = embedded?.mixedPort ?? state?.kernel?.mixedPort ?? 17890;
  const source = state?.trafficSource;
  const running = Boolean(embedded?.active);
  const mock = Boolean(state?.mock);
  const runtime = embedded?.runtimeState;
  const disconnected = runtime === 'disconnected';
  const externalLost = disconnected && embedded?.runner === 'none';
  const inactive = runtime === 'failed' || runtime === 'stopped';
  const desktop = nativeBridge.isDesktop();

  const checkHealth = useCallback(async () => {
    const seq = ++healthSeq.current;
    try {
      const next = await apiGet<KernelHealth>('embedded-status');
      if (seq === healthSeq.current) setHealth(next);
    } catch {
      if (seq === healthSeq.current) {
        setHealth(null);
        showToast('无法读取内核健康状态，请稍后重试。');
      }
    }
  }, [showToast]);

  const needsCheck = !!stateError || !source || (!!embedded && embedded.runner !== 'none'
    && (!running || !!embedded.bootError));
  useEffect(() => {
    setHealth(null);
    if (needsCheck) void checkHealth();
    return () => { ++healthSeq.current; };
  }, [source, needsCheck, checkHealth, mixedPort, running]);

  const impaired = health?.managed && !health.healthy;
  const kernelStatus = (() => {
    if (disconnected) return { label: externalLost ? '外部失联' : '内核失联', cls: 'pill-warn' };
    if (runtime === 'failed') return { label: '启动失败', cls: 'pill-bad' };
    if (runtime === 'stopped') return { label: '已停止', cls: 'pill-bad' };
    if (impaired) {
      const label = health.process === 'exited' ? '已退出' : health.process === 'unknown' ? '进程未知' : '运行异常';
      return { label, cls: 'pill-warn' };
    }
    if (stateError || !embedded) return { label: stateError ? '快照失联' : '状态未知', cls: 'pill-warn' };
    if (mock) return { label: '模拟演示', cls: 'pill-warn' };
    return running ? { label: '运行中', cls: 'pill-ok' } : { label: '未运行', cls: 'pill-bad' };
  })();

  const service = embedded?.service;
  const serviceStatus = !service
    ? { label: '状态未知', cls: 'pill-warn' }
    : !service.installed
      ? { label: '未安装', cls: 'pill-bad' }
      : service.outdated
        ? { label: '已过期', cls: 'pill-warn' }
        : service.running
          ? { label: '已安装', cls: 'pill-ok' }
          : { label: '服务未运行', cls: 'pill-warn' };
  const serviceActionType: 'install' | 'uninstall' =
    !service?.installed || service?.outdated ? 'install' : 'uninstall';
  const serviceActionLabel =
    serviceActionType === 'uninstall'
      ? '卸载'
      : service?.installed
        ? '升级'
        : '安装';

  const openPortModal = () => {
    if (!embedded || busy) return;
    setPortBase(embedded);
    setLanCidr(embedded.lanShare?.cidr ?? '');
    setPortForm({
      mixedPort: String(embedded.mixedPort),
      tunStack: embedded.tunStack,
      dnsMode: embedded.dnsMode,
      allowLan: embedded.allowLan,
      lanDirect: embedded.lanDirect,
      chinaDirect: embedded.chinaDirect,
    });
  };

  const copyPort = async () => {
    const ok = await copyText(buildTerminalProxyCommand(mixedPort));
    showToast(ok ? '终端代理命令已复制到剪贴板' : '复制失败，请手动复制');
  };

  const recoverKernel = (expected: KernelHealth) => {
    setDialog({
      title: '恢复内置内核？',
      message: `将以${expected.expectedRunner === 'service' ? '服务' : '用户'}模式重新启动内核，恢复端口 ${expected.mixedPort} 和已保存的选路，并${expected.tunEnabled ? '开启' : '关闭'} TUN。`,
      detail: '现有连接可能中断。若系统代理正在使用该端口，恢复期间网络可能暂时不可用。',
      confirmLabel: '确认恢复',
      onConfirm: async () => {
        if (operation) return;
        setOperation('settings');
        ++healthSeq.current;
        try {
          const result = await apiPost<KernelHealth>('embedded-recover', { confirm: true, expected });
          if (!result.healthy) throw new Error('内核恢复未确认，请再次检查。');
          setHealth(result);
          const next = await refreshState();
          showToast(next?.trafficSource === result.source && next.embedded?.active
            ? '已恢复内核并核对端口与 TUN'
            : '内核健康检查通过，完整快照仍未确认。');
        } catch (err) {
          await checkHealth();
          showToast(errorText(err, '内核恢复未确认，请再次检查。'), { durationMs: 6500 });
        } finally {
          setOperation(null);
        }
      },
    });
  };

  const runSettings = async (work: () => Promise<void>) => {
    if (operation) return;
    setOperation('settings');
    try {
      await work();
    } catch (err) {
      const current = await refreshState();
      if (!current) void checkHealth();
      const recovery = !current?.embedded
        ? '未能确认内核状态，请刷新。'
        : current.embedded.runtimeState === 'disconnected'
          ? '内核失联，请检查内核。'
          : running && current.embedded.runtimeState === 'stopped'
            ? '内核已停止，可点击「启动」重新连接。'
            : '';
      showToast([errorText(err, '操作未确认'), recovery].filter(Boolean).join(' '), { durationMs: 6500 });
    } finally {
      setOperation(null);
    }
  };

  // Recheck the source and runner captured when the user opened the confirmation.
  const readCurrent = async () => {
    const current = requireState(await refreshState());
    if (!embedded || current.trafficSource !== source || current.mock !== mock ||
        current.embedded.runtimeState !== runtime || current.embedded.runner !== embedded.runner || current.embedded.active !== running ||
        current.embedded.mixedPort !== embedded.mixedPort) {
      throw new Error('接入方式或内核状态已变化，请重新确认。');
    }
    return current;
  };

  const canInterruptKernel = async (current: LoadedState) => {
    if (current.mock) return true;
    const status: NativeReply = desktop
      ? requireReply(await nativeBridge.systemProxy({ action: 'status' }), '无法确认系统代理状态。')
      : { enabled: (await panelApi.macProxyStatus()).enabled.length > 0 };
    if (status.otherPending) {
      setDialog({
        title: '请先核对其他网络的系统代理',
        message: '其他网络仍有 LANE 接管记录。请从菜单栏打开「网络恢复检查」，核对并恢复原配置后重试。',
        detail: '本次操作已暂停，内核和系统代理保持不变。',
      });
      return false;
    }
    if (status.enabled === false) return true;
    if (status.enabled !== true) throw new Error('无法确认系统代理状态，操作已暂停。');

    // Different protocols can point at different ports. An ambiguous result stays blocked.
    const host = typeof status.host === 'string' ? status.host.trim().toLowerCase() : '';
    const port = status.port;
    const known = host && typeof port === 'number' && Number.isInteger(port) && port > 0 && port <= 65535;
    if (known) {
      const local = ['127.0.0.1', 'localhost', '::1', '[::1]'].includes(host);
      const matches = port === current.embedded.mixedPort || (current.embedded.active && port === current.kernel.mixedPort);
      if (!local || !matches) return true;
    }
    setDialog({
      title: '请先核对系统代理',
      message: known
        ? `系统代理正在使用本应用的端口 ${status.port}。请先到首页关闭系统代理，再重试此操作。`
        : 'macOS 系统代理已开启，当前无法确认它是否使用内置端口。请在系统网络设置中核对。若由 LANE 接管，请先到首页解除接管。',
      detail: '本次操作已暂停，系统代理保持不变。',
    });
    return false;
  };

  const stopKernel = async (current: LoadedState) => {
    const stopped = requireState(await panelApi.embeddedStop(current.trafficSource));
    setStateDirect(stopped);
    if (stopped.embedded.active || stopped.embedded.runner !== 'none' || stopped.mock ||
        stopped.embedded.runtimeState !== 'stopped' ||
        (current.embedded.runner === 'service' && stopped.embedded.service.mihomoRunning === true)) {
      throw new Error('内置内核停止状态未确认，未继续操作。');
    }
    return stopped;
  };

  const toggleEmbedded = () => {
    const previous = state?.direct ? '本机转发' : '外部内核';
    setDialog({
      title: running ? '停止内置内核？' : '启动内置内核？',
      message: running
        ? '经过内置内核的连接将断开。已保存的配置仍可管理。'
        : inactive
          ? '将根据已保存的订阅、手动服务器和应用分流设置启动内置内核。'
          : `将断开当前${previous}，切换至内置内核。已有连接可能中断。`,
      confirmLabel: running ? '确认停止' : inactive ? '确认启动' : '确认切换',
      onConfirm: () => void runSettings(async () => {
        const current = await readCurrent();
        if (running) {
          if (!(await canInterruptKernel(current))) return;
          await stopKernel(current);
        } else {
          const started = requireState(await panelApi.embeddedConnect({ confirm: true }));
          setStateDirect(started);
          if (!started.embedded.active || started.mock) throw new Error('未能确认内置内核已启动。');
        }
        showToast(running ? '内置内核已停止' : '内置内核已启动');
      }),
    });
  };

  const savePortSettings = async () => {
    if (!portBase || !embedded) return;
    const port = Number(portForm.mixedPort);
    if (!Number.isInteger(port) || port < 1024 || port > 65535) {
      showToast('混合端口需为 1024–65535 之间的整数');
      return;
    }
    const form: EmbeddedSettings = { ...portForm, mixedPort: port };
    const changed = (Object.keys(form) as Array<keyof EmbeddedSettings>).filter((key) => form[key] !== portBase[key]);
    const enableShare = form.allowLan && (!portBase.allowLan || lanCidr.trim() !== (portBase.lanShare?.cidr ?? ''));
    if (enableShare && changed.some((key) => key !== 'allowLan')) {
      showToast('请先关闭共享并保存其他内核参数，再单独确认共享范围。');
      return;
    }
    if (!changed.length && !enableShare) {
      setPortBase(null);
      return;
    }
    await runSettings(async () => {
      if (!form.allowLan && changed.length === 1 && changed[0] === 'allowLan') {
        // Do not require a successful pre-read of a failing kernel to revoke access.
        const next = requireState(await panelApi.embeddedSettings({ allowLan: false }));
        setStateDirect(next);
        setPortBase(null);
        showToast(next.embedded.allowLan ? '未能确认共享已关闭，请刷新。' : '共享已关闭');
        return;
      }
      const current = await readCurrent();
      if (changed.some((key) => current.embedded[key] !== portBase[key]) ||
          current.embedded.allowLan !== portBase.allowLan ||
          current.embedded.lanShare?.cidr !== portBase.lanShare?.cidr) {
        setPortBase(null);
        throw new Error('内核设置已变化，请重新打开端口设置。');
      }
      if (enableShare) {
        const preview = await panelApi.previewLan(port, lanCidr.trim());
        setDialog({
          title: '允许其他设备使用这台 Mac 的代理？',
          message: `仅在 ${preview.interface} 的 ${preview.address}:${preview.port} 提供 HTTP / SOCKS5（仅 TCP），仅转发来自 ${preview.cidr} 的连接。控制接口仍限本机。`,
          detail: '只核对来源 IP，无密码。范围内的设备可使用你的出口和流量，也可能访问本机及内网资源。请只在可信网络开启。检测到换网、内核重载或退出后关闭，重新开启须再确认。',
          confirmLabel: '确认本次共享',
          onConfirm: () => void runSettings(async () => {
            const next = requireState(await panelApi.embeddedSettings({
              mixedPort: preview.port, allowLan: true, lanCidr: preview.cidr, confirmLan: true, lanToken: preview.token,
            }));
            setStateDirect(next);
            setPortBase(null);
            const scope = next.embedded.lanShare;
            if (!next.embedded.allowLan || scope?.address !== preview.address || scope.port !== preview.port ||
                scope.interface !== preview.interface || scope.cidr !== preview.cidr) {
              throw new Error('共享范围未能核对，请刷新检查。');
            }
            showToast(`本次共享已开启，仅允许 ${scope.cidr}`);
          }),
        });
        return;
      }
      if (changed.includes('mixedPort') && !(await canInterruptKernel(current))) return;
      const patch = Object.fromEntries(changed.map((key) => [key, form[key]]));
      const next = requireState(await panelApi.embeddedSettings(patch));
      setStateDirect(next);
      if (changed.some((key) => next.embedded[key] !== form[key])) {
        throw new Error('内核未确认保存全部改动，请核对设置。');
      }
      if (changed.includes('mixedPort') && current.embedded.active &&
          (!next.embedded.active || next.kernel.mixedPort !== port)) {
        throw new Error('已保存端口设置，但内核尚未确认新端口，请检查内核状态。');
      }
      setPortBase(null);
      showToast(portBase.allowLan && !next.embedded.allowLan ? '内核设置已保存，共享已关闭' : '内核设置已保存');
    });
  };

  const handleServiceAction = () => {
    const uninstall = serviceActionType === 'uninstall';
    setDialog({
      title: `${serviceActionLabel}免密 TUN 系统服务？`,
      message: uninstall
        ? '将移除系统守护进程。运行中的内置内核会切回用户模式，TUN 将关闭。'
        : '将在 macOS 安装常驻守护进程。正在使用服务模式时，内核将重启并恢复原来的 TUN 设置。',
      detail: '需要 macOS 管理员授权。重启内核会中断连接，若授权取消或失败，可能需要手动重新启动内核。',
      confirmLabel: `确认${serviceActionLabel}`,
      onConfirm: () => void runSettings(async () => {
        const current = await readCurrent();
        const before = current.embedded;
        if (!service || before.service.installed !== service.installed || before.service.outdated !== service.outdated) {
          throw new Error('系统服务状态已变化，请重新确认。');
        }
        const serviceRunner = before.runner === 'service';
        const reconnect = before.active && (uninstall || serviceRunner);
        const tunEnabled = current.kernel.tunEnable;
        if (!uninstall && reconnect && typeof tunEnabled !== 'boolean') {
          throw new Error('无法确定当前 TUN 状态，已暂停升级。');
        }
        if ((serviceRunner || reconnect) && !(await canInterruptKernel(current))) return;
        const baseline = serviceRunner ? await stopKernel(current) : current;
        const reply = requireReply(await nativeBridge.service({ action: serviceActionType }), '系统服务操作未确认。');
        if (uninstall ? reply.installed !== false || reply.running === true
                      : reply.installed !== true || reply.running !== true) {
          throw new Error(`系统服务${serviceActionLabel}结果未确认，请核对服务状态。`);
        }

        const verifyService = (next: LoadedState) => {
          const svc = next.embedded.service;
          if (uninstall ? svc.installed !== false || svc.running
                        : !svc.installed || !svc.running || svc.outdated) {
            throw new Error(`系统服务${serviceActionLabel}后的状态与预期不符，请刷新后核对。`);
          }
        };
        // Administrator authorization may have taken long enough for the source to change.
        const after = requireState(await refreshState());
        verifyService(after);
        if (after.trafficSource !== baseline.trafficSource || after.embedded.runner !== baseline.embedded.runner) {
          throw new Error('接入方式已变化，未继续重连内核。');
        }
        if (reconnect) {
          const connected = requireState(await panelApi.embeddedConnect(uninstall
            ? { confirm: true, preferService: false, tunEnabled: false }
            : { confirm: true, preferService: true, tunEnabled }));
          setStateDirect(connected);
          const final = requireState(await refreshState());
          verifyService(final);
          if (final.trafficSource !== connected.trafficSource || !final.embedded.active || final.mock ||
              final.embedded.runner !== (uninstall ? 'user' : 'service') ||
              final.kernel.tunEnable !== (uninstall ? false : tunEnabled)) {
            throw new Error('内核重连后运行模式或 TUN 状态未确认，请核对内核状态。');
          }
        }
        showToast(`免密 TUN 服务已${serviceActionLabel}${reconnect ? (uninstall ? '，已切回用户模式' : '，已恢复服务模式') : ''}`);
      }),
    });
  };

  const exportBackup = async () => {
    try {
      const data = await panelApi.exportBackup();
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = `lane-backup-${new Date().toISOString().slice(0, 10)}.json`;
      document.body.appendChild(anchor);
      try {
        anchor.click();
        showToast('已请求导出备份文件');
      } finally {
        anchor.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 3000);
      }
    } catch (err) {
      showToast(errorText(err, '导出备份失败'));
    }
  };

  const confirmImport = async (backup: Record<string, unknown>, token?: string) => {
    let summary: string;
    if (backup.format === 'proxy-panel-scenes') {
      const result = await panelApi.importScenes(backup);
      summary = importSummary('情景', result.imported, result.skipped);
    } else {
      if (!token) throw new Error('请重新预览备份。');
      const result = await panelApi.importBackup(token);
      if (result.importedSites) await refreshNettestPrefs();
      summary = [
        importSummary('情景', result.importedScenes, result.skippedScenes),
        importSummary('应用', result.importedApps, result.skippedApps),
        importSummary('服务器', result.importedServers, result.skippedServers),
        importSummary('规则', result.importedRules, result.skippedRules),
        `新增站点 ${result.importedSites} 项，更改设置 ${result.changedSettings} 项`,
      ].join('。');
    }
    const [next] = await Promise.all([refreshState(), refreshScenes()]);
    showToast(summary + (next ? '' : '。面板刷新失败，请重试。'), { durationMs: 7000 });
  };

  const previewFile = async (file: File) => {
    try {
      if (file.size > 2 * 1024 * 1024) throw new Error('备份文件超过 2 MB。');
      const backup = parseBackup(await file.text());
      const preview = backup.format === 'proxy-panel-scenes' ? null : await panelApi.previewBackup(backup);
      setDialog({
        title: '确认导入备份',
        message: preview
          ? `请在 ${preview.expiresIn} 秒内核对变更。保留同名项，只导入可信文件。`
          : '这是旧版情景备份。仅合并导入情景并跳过同名项。',
        lines: preview ? (preview.lines.length ? preview.lines : ['没有配置变化']) : undefined,
        detail: '订阅链接和代理密码需另行填写。保留本机端口，不会开启共享、系统代理或 TUN。',
        confirmLabel: '确认导入',
        onConfirm: () => void runSettings(() => confirmImport(backup, preview?.token)),
      });
    } catch (err) {
      showToast(err instanceof SyntaxError ? '备份文件解析失败，请选择有效的 JSON 文件' : errorText(err, '读取备份失败'));
    }
  };

  // File selection requires a direct click in the originating WKWebView page.
  const handledFile = useRef<File | null>(null);
  useEffect(() => {
    const file = intent.backupFile;
    if (!file || handledFile.current === file) return;
    handledFile.current = file;
    clearIntent();
    void previewFile(file);
  }, [intent.backupFile, clearIntent]);

  const clearCache = () => {
    setDialog({
      title: '清空内核缓存？',
      message: '将分别清空当前内核的 Fake-IP 和 DNS 缓存，之后需要重新解析域名。',
      confirmLabel: '确认清空',
      onConfirm: () => void runSettings(async () => {
        const results: string[] = [];
        for (const kind of ['fakeip', 'dns'] as const) {
          const name = kind === 'fakeip' ? 'Fake-IP' : 'DNS';
          try {
            const result = await panelApi.flushCache(kind, source);
            results.push(name + (result?.kind === kind ? ' 已清空' : ' 未确认'));
          } catch (err) {
            results.push(`${name} 失败（${errorText(err, '操作未确认')}）`);
          }
        }
        // flush-cache returns a partial panel snapshot without embedded settings.
        if (!(await refreshState())) results.push('面板刷新失败，请重试');
        showToast(results.join(' · '), { durationMs: 6000 });
      }),
    });
  };

  const loadLogs = useCallback(async () => {
    setLogsLoading(true);
    try {
      const result = await panelApi.getKernelLogs();
      setLogs(Array.isArray(result.lines) ? result.lines : []);
      setLogsSource(result.source || '—');
    } catch (err) {
      showToast(err instanceof Error ? err.message : '读取内核日志失败');
    } finally {
      setLogsLoading(false);
    }
  }, [showToast]);

  useEffect(() => {
    if (logsOpen) void loadLogs();
  }, [logsOpen, loadLogs]);

  const copyLogs = async () => {
    const ok = await copyText(logs.join('\n'));
    showToast(ok ? '内核日志已复制到剪贴板' : '复制失败，请手动复制');
  };

  const checkUpdate = async () => {
    if (operation) return;
    if (!desktop) {
      setUpdateState({ kind: 'info', message: '请在 macOS 桌面应用内检查更新。' });
      return;
    }
    setOperation('check');
    setUpdateState({ kind: 'idle' });
    try {
      const reply = requireReply(await nativeBridge.updater({ action: 'check' }), '未确认更新检查结果。');
      if (reply.noRelease === true) {
        setUpdateState({ kind: 'info', message: '暂未发布正式版本。' });
      } else if (reply.missingAsset === true) {
        setUpdateState({ kind: 'error', message: '新版本缺少 macOS 安装包，请稍后重试。' });
      } else if (reply.hasUpdate === true) {
        const { latestVersion, downloadURL, assetName, sha256URL } = reply;
        if (typeof latestVersion !== 'string' || !latestVersion.trim() ||
            typeof downloadURL !== 'string' || !downloadURL.trim() ||
            typeof assetName !== 'string' || !assetName.trim() ||
            (sha256URL !== undefined && typeof sha256URL !== 'string')) {
          throw new Error('更新包信息不完整，请重新检查更新。');
        }
        const notes = reply.notes ?? reply.releaseNotes;
        const releaseNotes = typeof notes === 'string' ? notes : '';
        setUpdateState({ kind: 'available', release: { ...reply, latestVersion, downloadURL, assetName, releaseNotes } });
      } else if (reply.hasUpdate === false) {
        setUpdateState({ kind: 'info', message: '当前已是最新版本' });
      } else {
        throw new Error('未确认更新检查结果，请重试。');
      }
    } catch (err) {
      setUpdateState({ kind: 'error', message: errorText(err, '检查更新失败') });
    } finally {
      setOperation(null);
    }
  };

  const installUpdate = async (release: Release) => {
    if (operation) return;
    setOperation('install');
    try {
      const { downloadURL, latestVersion, assetName, sha256URL } = release;
      const reply = requireReply(await nativeBridge.updater({
        action: 'install', downloadURL, version: latestVersion, assetName, sha256URL: sha256URL ?? '',
      }), '未收到安装确认，请核对版本后重试。');
      if (reply.installing !== true) throw new Error('未收到安装确认，请核对版本后重试。');
      // The native helper takes over from here. Do not submit again before restart.
      setOperation('restart');
    } catch (err) {
      const message = errorText(err, '安装更新失败');
      setUpdateState({ kind: 'error', message });
      showToast(message);
      setOperation(null);
    }
  };

  const confirmUpdate = (release: Release) => {
    const size = typeof release.assetSize === 'number' && release.assetSize > 0
      ? ` · ${(release.assetSize / 1048576).toFixed(1)} MB` : '';
    setDialog({
      title: `安装 ${versionLabel(release.latestVersion)}？`,
      message: `将下载 ${release.assetName}${size}，验证后替换并重启应用。请先保存未完成的工作。`,
      detail: release.releaseNotes || '此版本没有提供更新说明。',
      confirmLabel: '确认安装',
      onConfirm: () => void installUpdate(release),
    });
  };

  const checking = activeOperation === 'check';
  const installing = activeOperation === 'install' || activeOperation === 'restart';
  const progress = installing ? updaterProgress : null;
  const restarting = activeOperation === 'restart' || progress?.phase === 'installing';
  const percent = typeof progress?.percent === 'number' && Number.isFinite(progress.percent)
    ? Math.round(Math.min(100, Math.max(0, progress.percent))) : null;
  const progressText = restarting
    ? '正在交接安装，应用即将重启…'
    : [progress?.message || '正在准备更新…', percent !== null && !progress?.message?.includes('%') ? `${percent}%` : '']
        .filter(Boolean).join(' · ');
  const updateNote = installing
    ? progressText
    : updateState.kind === 'info' || updateState.kind === 'error'
      ? updateState.message
      : null;

  return (
    <section className="page">
      <div className="page-head">
        <div className="head-left">
          <h1 className="page-title">设置</h1>
        </div>
        {about && <div className="head-actions"><span className="seg-count num">{versionLabel(about.version)}</span></div>}
      </div>

      <div className="settings-wrap">
        <div>
          <div className="settings-label">核心引擎</div>
          <div className="settings-group">
            <div className="s-row head-actions">
              <div className="s-left">
                <div className="s-ico"><Cpu size={15} /></div>
                <div>
                  <div>内置 Mihomo 内核</div>
                  <div className="s-sub">{embedded?.lanShare
                    ? `共享 ${embedded.lanShare.address}:${embedded.lanShare.port} · 仅 ${embedded.lanShare.cidr}`
                    : mock ? '演示配置退出即清除，正常启动可用内核' : '本地回环混合端口 · 供终端与系统代理使用'}</div>
                </div>
              </div>
              <div className="head-actions">
                <span className={kernelStatus.cls}>{kernelStatus.label}</span>
                <button type="button" className="port-copy mono" disabled={!running || busy} title="点击复制终端代理命令" onClick={() => void copyPort()}>
                  {embedded ? `127.0.0.1:${mixedPort}` : '—'}
                </button>
                <button type="button" className="btn btn-sm btn-soft" disabled={busy || mock || (disconnected && !externalLost) || !embedded || !source || impaired || !!stateError} onClick={toggleEmbedded}>
                  {running ? '停止' : runtime === 'failed' ? '重试启动' : '启动'}
                </button>
                <button type="button" className="btn btn-sm" disabled={busy || !embedded} onClick={openPortModal}>端口设置</button>
                <button type="button" className="btn btn-sm" title="检查内核" aria-label="检查内核" disabled={busy} onClick={() => void (externalLost ? refreshState() : checkHealth())}>
                  <RefreshCw size={14} />
                </button>
              </div>
            </div>
            {health && (
              <div className="s-row">
                <div className="s-sub" role="status">
                  {health.managed ? [
                    health.process === 'unknown' ? '进程未知，暂停恢复' : health.process === 'running' ? '进程运行中' : '进程已退出',
                    health.control ? '控制通道正常' : '控制通道失联',
                    `端口 ${health.mixedPort} ${health.listening ? '监听中' : '未监听'}`,
                    health.actualPort !== null && health.actualPort !== health.mixedPort ? `内核端口 ${health.actualPort}` : '',
                    health.actualTun === null ? 'TUN 未知' : health.actualTun ? 'TUN 已开' : 'TUN 已关',
                  ].filter(Boolean).join(' · ') : '当前未使用内置内核'}
                </div>
                {health.canRecover && (disconnected || impaired || stateError || !source) && (
                  <button type="button" className="btn btn-sm btn-soft" disabled={busy} onClick={() => recoverKernel(health)}>恢复内核</button>
                )}
              </div>
            )}
            {embedded?.bootError && !running && (
              <div className="s-row" role="alert">{disconnected ? '无法核对运行状态。' : '内核启动失败。'}{embedded.bootError}</div>
            )}
            <div className="s-row head-actions">
              <div className="s-left">
                <div className="s-ico"><ShieldCheck size={15} /></div>
                <div>
                  <div>免密 TUN 系统服务</div>
                  <div className="s-sub">安装系统守护进程后，开关 TUN 无需输入密码</div>
                </div>
              </div>
              <div className="s-right">
                <span className={serviceStatus.cls}>{serviceStatus.label}</span>
                {desktop && (
                  <button
                    type="button"
                    className={`btn btn-sm btn-soft ${serviceActionType === 'uninstall' ? 'btn-danger-hover' : ''}`}
                    disabled={busy || mock || disconnected || !service || !source}
                    onClick={handleServiceAction}
                  >
                    {serviceActionLabel}
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>

        <div>
          <div className="settings-label">通用偏好</div>
          <div className="settings-group">
            <div className="s-row">
              <div className="s-left">
                <div className="s-ico"><Palette size={15} /></div>
                <span>外观主题</span>
              </div>
              <div className="seg">
                {THEME_OPTIONS.map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={themePref === value ? 'seg-btn active' : 'seg-btn'}
                    onClick={() => setThemePref(value)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <div className="s-row">
              <div className="s-left">
                <div className="s-ico"><Rocket size={15} /></div>
                <div>
                  <div>登录时自动启动</div>
                  <div className="s-sub">{mock ? '演示模式不会修改登录项' : '关闭窗口后默认常驻顶部菜单栏'}</div>
                </div>
              </div>
              <Switch checked={desktopPrefs.launchAtLogin} disabled={mock} ariaLabel="登录时自动启动" onChange={setLaunchAtLogin} />
            </div>
            <div className="s-row">
              <div className="s-left">
                <div className="s-ico"><Pin size={15} /></div>
                <div>
                  <div>窗口置顶显示</div>
                  <div className="s-sub">始终浮于其他窗口之上</div>
                </div>
              </div>
              <Switch checked={desktopPrefs.pinned} ariaLabel="窗口置顶显示" onChange={setPinned} />
            </div>
          </div>
        </div>

        <div>
          <div className="settings-label">配置与维护</div>
          <div className="settings-group">
            <div className="s-row head-actions">
              <div className="s-left">
                <div className="s-ico"><Database size={15} /></div>
                <div>
                  <div>配置备份与导入</div>
                  <div className="s-sub">导入前可预览。明文备份含路径、用户名和站点首页</div>
                </div>
              </div>
              <div className="s-right">
                <button type="button" className="btn btn-sm btn-soft" onClick={() => void exportBackup()}>
                  <Download size={14} />导出备份
                </button>
                <button type="button" className="btn btn-sm btn-soft" disabled={busy} onClick={() => fileInputRef.current?.click()}>
                  <Upload size={14} />导入备份
                </button>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".json,application/json"
                  className="sr-copy-hidden"
                  onChange={event => {
                    const file = event.target.files?.[0];
                    event.target.value = '';
                    if (file) void previewFile(file);
                  }}
                />
              </div>
            </div>
            <div className="s-row head-actions">
              <div className="s-left">
                <div className="s-ico"><ScrollText size={15} /></div>
                <div>
                  <div>内核缓存与日志</div>
                  <div className="s-sub">清理 DNS / Fake-IP 缓存，查看运行日志</div>
                </div>
              </div>
              <div className="s-right">
                <button type="button" className="btn btn-sm btn-soft" onClick={() => setLogsOpen(true)}>
                  <ScrollText size={14} />查看内核日志
                </button>
                <button type="button" className="btn btn-sm btn-danger-hover" disabled={busy || inactive || disconnected || !source} onClick={clearCache}>
                  <Trash2 size={14} />清空缓存
                </button>
              </div>
            </div>
            <div className="s-row head-actions">
              <div className="s-left">
                <div className="s-ico"><Info size={15} /></div>
                <div>
                  <div>关于与更新</div>
                  <div className="s-sub">
                    {about ? `版本 ${about.version} · 构建 ${about.build}` : '版本信息读取中…'}
                  </div>
                </div>
              </div>
              <div className="head-actions">
                {updateNote && <span className="s-sub" role="status">{updateNote}</span>}
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={busy}
                  onClick={() => void checkUpdate()}
                >
                  {checking || installing ? <Loader2 size={14} /> : null}
                  {checking ? '检查中…' : installing ? (restarting ? '即将重启' : '更新中…') : '检查更新'}
                </button>
              </div>
            </div>
            {updateState.kind === 'available' && (
              <div className="s-row">
                <div className="s-left">
                  <div className="s-ico"><Info size={15} /></div>
                  <div>
                    <div>发现新版本 {versionLabel(updateState.release.latestVersion)}</div>
                    <div className="s-sub">{updateState.release.assetName}</div>
                  </div>
                </div>
                <div className="s-right">
                  <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={() => confirmUpdate(updateState.release)}>
                    安装更新
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      <Modal
        open={Boolean(portBase) && !dialog}
        title="内核端口设置"
        onClose={() => { if (!busy) setPortBase(null); }}
        footer={
          <>
            <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setPortBase(null)}>取消</button>
            <button type="button" className="btn btn-sm btn-primary" disabled={busy || !embedded} onClick={() => void savePortSettings()}>
              保存
            </button>
          </>
        }
      >
        <div className="field-group">
          <label className="field-label" htmlFor="settings-mixed-port">混合端口 (Mixed Port)</label>
          <input
            id="settings-mixed-port"
            className="field-input mono"
            type="number"
            min={1024}
            max={65535}
            value={portForm.mixedPort}
            onChange={(event) => setPortForm((form) => ({ ...form, mixedPort: event.target.value }))}
          />
        </div>
        <div className="field-group">
          <label className="field-label" htmlFor="settings-tun-stack">TUN 栈</label>
          <select
            id="settings-tun-stack"
            className="field-input"
            value={portForm.tunStack}
            onChange={(event) =>
              setPortForm((form) => ({ ...form, tunStack: event.target.value as EmbeddedSettings['tunStack'] }))
            }
          >
            <option value="mixed">mixed</option>
            <option value="system">system</option>
            <option value="gvisor">gvisor</option>
          </select>
        </div>
        <div className="field-group">
          <label className="field-label" htmlFor="settings-dns-mode">DNS 模式</label>
          <select
            id="settings-dns-mode"
            className="field-input"
            value={portForm.dnsMode}
            onChange={(event) =>
              setPortForm((form) => ({ ...form, dnsMode: event.target.value as EmbeddedSettings['dnsMode'] }))
            }
          >
            <option value="fake-ip">fake-ip</option>
            <option value="redir-host">redir-host</option>
          </select>
        </div>
        <ToggleField
          label="允许其他设备使用这台 Mac 的代理"
          checked={portForm.allowLan}
          onChange={(next) => {
            if (next && !running) {
              showToast('仅运行中的内置内核可临时共享');
              return;
            }
            setPortForm((form) => ({ ...form, allowLan: next }));
          }}
        />
        {portForm.allowLan && (
          <div className="field-group">
            <label className="field-label" htmlFor="settings-lan-cidr">可信来源 IPv4 地址或网段</label>
            <input id="settings-lan-cidr" className="field-input mono" value={lanCidr}
              placeholder="留空预览当前私网的 /24 或更小网段" maxLength={18}
              onChange={(event) => setLanCidr(event.target.value)} />
            <div className="s-sub">建议指定单台设备。仅按来源 IP 放行，无密码。换网、重载或退出后关闭。</div>
          </div>
        )}
        <ToggleField
          label="访问内网时直接连接"
          checked={portForm.lanDirect}
          onChange={(next) => setPortForm((form) => ({ ...form, lanDirect: next }))}
        />
        <div className="s-sub">仅影响出站规则。关闭后，国内直连规则和 macOS 系统代理例外仍可能让内网流量直连。</div>
        <ToggleField
          label="国内域名直连 (chinaDirect)"
          checked={portForm.chinaDirect}
          onChange={(next) => setPortForm((form) => ({ ...form, chinaDirect: next }))}
        />
      </Modal>

      <Modal
        open={logsOpen}
        title="内核日志"
        wide
        onClose={() => setLogsOpen(false)}
        footer={
          <>
            <button type="button" className="btn btn-sm" disabled={logsLoading} onClick={() => void loadLogs()}>
              <RefreshCw size={14} />刷新
            </button>
            <button type="button" className="btn btn-sm btn-soft" onClick={() => void copyLogs()}>
              <Copy size={14} />复制
            </button>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setLogsOpen(false)}>关闭</button>
          </>
        }
      >
        <div className="field-label">来源：{logsSource || '—'}{logsLoading ? ' · 读取中…' : ''}</div>
        {logs.length > 0 ? (
          <div className="mono selectable">
            {logs.map((line, index) => (
              <div key={index}>{line || '\u00a0'}</div>
            ))}
          </div>
        ) : (
          <div className="empty-state">{logsLoading ? '正在读取内核日志…' : '暂无内核日志'}</div>
        )}
      </Modal>

      <Modal
        open={Boolean(dialog)}
        title={dialog?.title ?? ''}
        onClose={() => setDialog(null)}
        footer={
          <>
            <button type="button" className="btn btn-sm" onClick={() => setDialog(null)}>
              {dialog?.onConfirm ? '取消' : '知道了'}
            </button>
            {dialog?.onConfirm && (
              <button
                type="button"
                className="btn btn-sm btn-primary"
                disabled={busy}
                onClick={() => {
                  setDialog(null);
                  dialog.onConfirm?.();
                }}
              >
                {dialog.confirmLabel}
              </button>
            )}
          </>
        }
      >
        <div>{dialog?.message}</div>
        {dialog?.lines?.map((line, i) => <div key={i} className="field-hint selectable">{line}</div>)}
        {dialog?.detail && <div className="s-sub selectable">{dialog.detail}</div>}
      </Modal>
    </section>
  );
}

export default SettingsPage;
