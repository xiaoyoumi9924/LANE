import { useCallback, useEffect, useMemo, useState } from 'react';
import { Check, RefreshCw, Search } from 'lucide-react';
import { useApp } from '@/app/AppContext';
import { appIconUrl, panelApi } from '@/shared/api/client';
import type { AppRow, DiscoveredApp, PanelState, TrackedAppProfile } from '@/shared/api/types';
import { AppBadgeIcon } from '@/shared/ui/FlagsAndLogos';
import { Modal } from '@/shared/ui/Modal';
import { useToast } from '@/shared/ui/ToastContext';
import './routing.css';

interface AddAppModalProps {
  open: boolean;
  onClose: () => void;
  trackedApps: AppRow[];
  onAdded?: (nextState: PanelState) => void;
}

type ModalMode = 'discover' | 'manual';
type ManualKind = 'app' | 'cli';

export function AddAppModal({ open, onClose, trackedApps, onAdded }: AddAppModalProps) {
  const { state, setStateDirect, refreshState } = useApp();
  const { showToast } = useToast();

  const [mode, setMode] = useState<ModalMode>('discover');
  const [discovered, setDiscovered] = useState<DiscoveredApp[]>([]);
  const [trackedProfiles, setTrackedProfiles] = useState<TrackedAppProfile[]>([]);
  const [discoverLoading, setDiscoverLoading] = useState(false);
  const [discoverQuery, setDiscoverQuery] = useState('');
  const [selectedIds, setSelectedIds] = useState<string[]>([]);

  const [manualKind, setManualKind] = useState<ManualKind>('app');
  const [manualPath, setManualPath] = useState('');
  const [manualGroup, setManualGroup] = useState('');

  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const commitState = useCallback(
    (nextState: PanelState) => {
      if (!nextState.embedded && state?.embedded) {
        setStateDirect({ ...nextState, embedded: state.embedded });
        void refreshState();
      } else {
        setStateDirect(nextState);
      }
      onAdded?.(nextState);
    },
    [onAdded, refreshState, setStateDirect, state?.embedded],
  );

  const loadDiscovered = useCallback(async () => {
    setDiscoverLoading(true);
    setErrorMsg(null);
    try {
      const [discoverRes, trackedRes] = await Promise.allSettled([
        panelApi.discoverApps(),
        panelApi.getTrackedApps(),
      ]);
      if (discoverRes.status === 'rejected') {
        throw discoverRes.reason;
      }
      const nextDiscovered = Array.isArray(discoverRes.value) ? discoverRes.value : [];
      setDiscovered(nextDiscovered);
      const validIds = new Set(nextDiscovered.map((item) => item.id));
      setSelectedIds((prev) => prev.filter((id) => validIds.has(id)));
      if (trackedRes.status === 'fulfilled' && Array.isArray(trackedRes.value?.items)) {
        setTrackedProfiles(trackedRes.value.items);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '扫描本机应用失败');
    } finally {
      setDiscoverLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!open) {
      setSelectedIds([]);
      setDiscoverQuery('');
      setManualPath('');
      setManualGroup('');
      setErrorMsg(null);
      return;
    }
    void loadDiscovered();
  }, [open, loadDiscovered]);

  const trackedLookup = useMemo(() => {
    const idToAppId = new Map<string, string>();
    const bundleToAppId = new Map<string, string>();
    const pathToAppId = new Map<string, string>();
    const legacyStems = new Set<string>();

    const normalizePath = (raw: string) => raw.trim().replace(/\/+$/, '').toLowerCase();

    for (const row of trackedApps) {
      if (row.app) {
        idToAppId.set(row.app.toLowerCase(), row.app);
      }
    }
    for (const profile of trackedProfiles) {
      if (!profile.id) continue;
      idToAppId.set(profile.id.toLowerCase(), profile.id);
      if (profile.bundle) {
        bundleToAppId.set(normalizePath(profile.bundle), profile.id);
      }
      if (profile.executable) {
        pathToAppId.set(normalizePath(profile.executable), profile.id);
      }
      for (const p of profile.paths || []) {
        if (p) pathToAppId.set(normalizePath(p), profile.id);
      }
      if (profile.legacy) {
        legacyStems.add(profile.id.toLowerCase());
      }
    }
    return { idToAppId, bundleToAppId, pathToAppId, legacyStems, normalizePath };
  }, [trackedApps, trackedProfiles]);

  const findTrackedAppId = useCallback(
    (item: DiscoveredApp): string | null => {
      const { idToAppId, bundleToAppId, pathToAppId, normalizePath } =
        trackedLookup;
      const byId = idToAppId.get(item.id.toLowerCase());
      if (byId) return byId;
      if (item.bundle) {
        const normBundle = normalizePath(item.bundle);
        const byBundle = bundleToAppId.get(normBundle);
        if (byBundle) return byBundle;
      }
      for (const p of item.paths || []) {
        if (!p) continue;
        const byPath = pathToAppId.get(normalizePath(p));
        if (byPath) return byPath;
      }
      return null;
    },
    [trackedLookup],
  );

  const isTracked = useCallback(
    (item: DiscoveredApp) => findTrackedAppId(item) !== null,
    [findTrackedAppId],
  );

  const filteredList = useMemo(() => {
    const q = discoverQuery.trim().toLowerCase();
    const list = q
      ? discovered.filter((item) => {
          const haystack = `${item.label} ${item.id} ${item.bundle} ${item.bundleId ?? ''} ${(item.paths || []).join(' ')}`.toLowerCase();
          return haystack.includes(q);
        })
      : discovered;
    return [...list].sort((a, b) => a.label.localeCompare(b.label, 'zh-CN'));
  }, [discoverQuery, discovered]);

  const selectedApps = useMemo(
    () => discovered.filter((item) => selectedIds.includes(item.id) && !isTracked(item)),
    [discovered, selectedIds, isTracked],
  );

  const toggleSelect = (id: string) => {
    setErrorMsg(null);
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );
  };

  const handleAddSelected = async () => {
    if (!selectedApps.length || submitting || discoverLoading) return;
    setSubmitting(true);
    setErrorMsg(null);
    const failedItems: Array<{ id: string; label: string; reason: string }> = [];
    let latestState: PanelState | null = null;
    let latestProfiles: TrackedAppProfile[] | null = null;
    let addedCount = 0;

    try {
      for (const target of selectedApps) {
        const { id } = target;
        const targetPath = target.bundle || target.paths?.[0];
        if (!targetPath) {
          failedItems.push({ id, label: target.label, reason: '缺少有效应用路径' });
          continue;
        }
        try {
          const res = await panelApi.mutateTrackedApps({
            action: 'add',
            path: targetPath,
            kind: 'app',
          });
          latestState = res.state;
          if (Array.isArray(res.profiles?.items)) {
            latestProfiles = res.profiles.items;
          }
          addedCount += 1;
          setSelectedIds((prev) => prev.filter((item) => item !== id));
        } catch (err) {
          const reason = err instanceof Error ? err.message : '添加失败';
          failedItems.push({ id, label: target.label, reason });
        }
      }

      if (latestProfiles) {
        setTrackedProfiles(latestProfiles);
      }
      if (latestState) {
        commitState(latestState);
      }

      if (failedItems.length > 0) {
        const reasonDetail = failedItems.map((f) => `${f.label}：${f.reason}`).join('；');
        setErrorMsg(`成功 ${addedCount} 项，失败 ${failedItems.length} 项（${reasonDetail}）`);
        if (addedCount > 0) {
          showToast(`成功 ${addedCount} 项，失败 ${failedItems.length} 项，可继续重试失败项`);
        }
        return;
      }

      showToast(addedCount > 1 ? `已添加 ${addedCount} 个应用到分流列表` : '已添加应用到分流列表');
      onClose();
    } finally {
      setSubmitting(false);
    }
  };

  const handleManualSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedPath = manualPath.trim();
    if (!trimmedPath || submitting) return;
    setSubmitting(true);
    setErrorMsg(null);
    try {
      const trimmedGroup = manualGroup.trim();
      const res = await panelApi.mutateTrackedApps({
        action: 'add',
        path: trimmedPath,
        kind: manualKind,
        ...(trimmedGroup ? { group: trimmedGroup } : {}),
      });
      commitState(res.state);
      showToast('已添加应用到分流列表');
      onClose();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '添加路径失败，请检查路径是否存在');
    } finally {
      setSubmitting(false);
    }
  };

  const footer =
    mode === 'discover' ? (
      <>
        <div className="discover-summary" aria-live="polite">
          <span className="discover-preview" aria-hidden="true">
            {selectedApps.slice(0, 4).map((item) => (
              <AppBadgeIcon
                key={item.id}
                appId={item.id}
                name={item.label}
                iconUrl={appIconUrl(item.id)}
                size="sm"
              />
            ))}
          </span>
          已选择 {selectedApps.length} 个应用
        </div>
        <button type="button" className="btn" onClick={onClose} disabled={submitting}>
          取消
        </button>
        <button
          type="button"
          className="btn btn-primary"
          disabled={!selectedApps.length || submitting || discoverLoading}
          onClick={() => void handleAddSelected()}
        >
          {submitting
            ? '正在添加...'
            : selectedApps.length > 0
              ? `添加选中 (${selectedApps.length})`
              : '添加选中'}
        </button>
      </>
    ) : (
      <>
        <button type="button" className="btn" onClick={onClose} disabled={submitting}>
          取消
        </button>
        <button
          type="submit"
          form="manual-add-app-form"
          className="btn btn-primary"
          disabled={!manualPath.trim() || submitting}
        >
          {submitting ? '正在添加...' : '确认添加'}
        </button>
      </>
    );

  return (
    <Modal open={open} title="添加应用分流" wide onClose={() => { if (!submitting) onClose(); }} footer={footer}>
      <div className="modal-tabs add-app-tabs">
        <div className="seg" role="tablist" aria-label="添加方式">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'discover'}
            className={mode === 'discover' ? 'seg-btn active' : 'seg-btn'}
            onClick={() => {
              setMode('discover');
              setErrorMsg(null);
            }}
          >
            本机应用
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'manual'}
            className={mode === 'manual' ? 'seg-btn active' : 'seg-btn'}
            onClick={() => {
              setMode('manual');
              setErrorMsg(null);
            }}
          >
            手动路径
          </button>
        </div>

        {mode === 'discover' && (
          <button
            type="button"
            className="btn-ghost"
            disabled={discoverLoading || submitting}
            onClick={() => void loadDiscovered()}
          >
            <RefreshCw size={13} />
            {discoverLoading ? '扫描中...' : '重新扫描'}
          </button>
        )}
      </div>

      {errorMsg && <div className="modal-error" role="alert">{errorMsg}</div>}

      {mode === 'discover' ? (
        <>
          <div className="search-wrap discover-search">
            <Search size={14} />
            <input
              type="text"
              className="search-input discover-search-input"
              placeholder="搜索应用名称、Bundle ID 或路径"
              aria-label="搜索应用名称、Bundle ID 或路径"
              value={discoverQuery}
              onChange={(e) => setDiscoverQuery(e.target.value)}
            />
          </div>

          {discoverLoading && discovered.length === 0 ? (
            <div className="empty-state">正在扫描本机已安装应用...</div>
          ) : filteredList.length === 0 ? (
            <div className="empty-state">
              <span>{discoverQuery.trim() ? '未找到匹配的应用' : '暂未扫描到可添加的应用'}</span>
              <button type="button" className="btn btn-sm btn-soft" onClick={() => setMode('manual')}>
                改用手动路径添加
              </button>
            </div>
          ) : (
            <div className="discover-list" role="listbox" aria-multiselectable="true">
              {filteredList.map((item) => {
                const tracked = isTracked(item);
                const stem = item.bundle?.split('/').pop()?.replace(/\.app$/i, '').toLowerCase();
                const upgrade = !tracked && stem && trackedLookup.legacyStems.has(stem);
                const selected = !tracked && selectedIds.includes(item.id);
                const subPath = item.bundle || item.paths?.[0] || item.bundleId || item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    role="option"
                    aria-selected={selected}
                    title={`${item.label} · ${subPath}`}
                    disabled={tracked || submitting}
                    className={`discover-row${selected ? ' selected' : ''}${tracked ? ' tracked' : ''}`}
                    onClick={() => toggleSelect(item.id)}
                  >
                    <div className="discover-left">
                      <span className="app-ico">
                        <AppBadgeIcon
                          appId={item.id}
                          name={item.label}
                          iconUrl={appIconUrl(item.id)}
                          size="md"
                        />
                      </span>
                      <div className="discover-meta">
                        <div className="discover-name">{item.label}{upgrade && ' · 补全进程路径'}</div>
                        <div className="discover-path">{subPath}</div>
                      </div>
                    </div>
                    {tracked ? (
                      <span className="pill-muted">已添加</span>
                    ) : (
                      <span
                        className={selected ? 'discover-check checked' : 'discover-check'}
                        aria-hidden="true"
                      >
                        {selected && <Check size={12} strokeWidth={3} />}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </>
      ) : (
        <form id="manual-add-app-form" className="manual-form" onSubmit={(e) => void handleManualSubmit(e)}>
          <div className="field-group">
            <span className="field-label">条目类型</span>
            <div className="seg">
              <button
                type="button"
                className={manualKind === 'app' ? 'seg-btn active' : 'seg-btn'}
                onClick={() => setManualKind('app')}
              >
                .app 桌面应用
              </button>
              <button
                type="button"
                className={manualKind === 'cli' ? 'seg-btn active' : 'seg-btn'}
                onClick={() => setManualKind('cli')}
              >
                CLI 命令行工具
              </button>
            </div>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="manual-app-path">
              {manualKind === 'app' ? '应用 Bundle 路径' : '可执行文件路径或命令名'}
            </label>
            <input
              id="manual-app-path"
              type="text"
              className="field-input mono"
              placeholder={
                manualKind === 'app' ? '/Applications/Cursor.app' : '/opt/homebrew/bin/node 或 curl'
              }
              value={manualPath}
              onChange={(e) => setManualPath(e.target.value)}
            />
            <span className="field-hint">
              {manualKind === 'app'
                ? '将自动解析主可执行文件及内置 Helper 子进程路径用于独立分流。'
                : '输入绝对路径或在 PATH 中可解析的命令行二进制名称。'}
            </span>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor="manual-app-group">
              策略组名称（可选）
            </label>
            <input
              id="manual-app-group"
              type="text"
              className="field-input"
              placeholder="留空则自动生成（例如 PP-Cursor）"
              value={manualGroup}
              onChange={(e) => setManualGroup(e.target.value)}
            />
          </div>
        </form>
      )}
    </Modal>
  );
}
