import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Play, Plus, Trash2 } from 'lucide-react';
import { useApp } from '@/app/AppContext';
import { panelApi } from '@/shared/api/client';
import type { PanelState, PreviewResponse, SavedSceneItem } from '@/shared/api/types';
import { nodeLabels, originalNode, repairCandidates } from '@/shared/routeEvidence';
import { Modal } from '@/shared/ui/Modal';
import { useToast } from '@/shared/ui/ToastContext';
import './routing.css';

interface ScenesModalProps {
  open: boolean;
  initialSceneName?: string | null;
  onClose: () => void;
}

export function ScenesModal({ open, initialSceneName, onClose }: ScenesModalProps) {
  const { state, setStateDirect, refreshState, refreshExitIp, refreshScenes } = useApp();
  const { showToast } = useToast();

  const [repair, setRepair] = useState<{ scene: SavedSceneItem; source: string; choices: Record<string, string> } | null>(null);
  const label = useMemo(() => nodeLabels(state?.resources), [state?.resources]);
  const [scenes, setScenes] = useState<SavedSceneItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [sceneName, setSceneName] = useState('');
  const [closeOld, setCloseOld] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const busyActionRef = useRef<string | null>(null);
  const setBusy = useCallback((next: string | null) => {
    busyActionRef.current = next;
    setBusyAction(next);
  }, []);
  const [confirmation, setConfirmation] = useState<{
    scene: SavedSceneItem;
    preview: PreviewResponse;
    deadline: number;
  } | null>(null);
  const initialRequest = useRef<string | null>(null);
  const [confirmDeleteName, setConfirmDeleteName] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const loadSeqRef = useRef(0);
  const hasEmbeddedRef = useRef(Boolean(state?.embedded));
  hasEmbeddedRef.current = Boolean(state?.embedded);

  const commitState = useCallback(
    (nextState: PanelState) => {
      setStateDirect(nextState);
      if (nextState.embedded === undefined && hasEmbeddedRef.current) {
        void refreshState();
      }
    },
    [refreshState, setStateDirect],
  );

  const handleClose = useCallback(() => {
    if (busyActionRef.current) return;
    onClose();
  }, [onClose]);

  const loadScenes = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    setLoading(true);
    setErrorMsg(null);
    try {
      const items = await panelApi.getSavedScenes();
      if (seq !== loadSeqRef.current) return;
      setScenes(Array.isArray(items) ? items : []);
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      setErrorMsg(err instanceof Error ? err.message : '加载预设方案失败');
    } finally {
      if (seq === loadSeqRef.current) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!open) {
      loadSeqRef.current += 1;
      initialRequest.current = null;
      setRepair(null);
      setScenes([]);
      setLoading(false);
      setSceneName('');
      setConfirmation(null);
      setCloseOld(false);
      setConfirmDeleteName(null);
      setErrorMsg(null);
      return;
    }
    void loadScenes();
  }, [open, loadScenes]);

  const source = state?.trafficSource;
  const missing = useCallback((scene: SavedSceneItem) => {
    if (!state?.embedded?.active) return [];
    return Object.entries(scene.choices).flatMap(([app, name]) => {
      const options = state.apps.find(row => row.app === app && row.valid)?.options ?? [];
      if (options.includes(name)) return [];
      // Never silently rebind a missing fixed identity, even with a single candidate.
      const candidates = repairCandidates(name, options);
      return [{ app, name, candidates }];
    });
  }, [state]);

  const saveRepair = async () => {
    if (!repair || !source || source !== repair.source || busyActionRef.current) return;
    setBusy('repair');
    setErrorMsg(null);
    try {
      const next = await panelApi.updateScene(repair.scene, { ...repair.scene.choices, ...repair.choices }, source);
      setScenes(next);
      setRepair(null);
      showToast('已保存预设来源，当前分流未改变');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '保存预设来源失败');
      void refreshState();
    } finally {
      setBusy(null);
    }
  };

  const requestPreview = useCallback(async (scene: SavedSceneItem) => {
    if (busyActionRef.current || !source) return;
    setConfirmation(null);
    setConfirmDeleteName(null);
    if (missing(scene).length) {
      setErrorMsg(null);
      setRepair({ scene, source, choices: {} });
      return;
    }
    setRepair(null);
    setBusy(`preview:${scene.name}`);
    setErrorMsg(null);
    const seq = loadSeqRef.current;
    const started = performance.now();
    try {
      const preview = await panelApi.previewChoices(scene.choices, closeOld, source, scene);
      if (seq !== loadSeqRef.current) return;
      if (preview.source !== source || preview.closeOld !== closeOld || !preview.changes.length) {
        throw new Error('预览范围已变化，请重新预览');
      }
      setConfirmation({ scene, preview, deadline: started + preview.expiresIn * 1000 });
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      setErrorMsg(err instanceof Error ? err.message : '预览方案失败，请重试');
      void refreshState();
    } finally {
      setBusy(null);
    }
  }, [closeOld, source, refreshState, setBusy, missing]);

  useEffect(() => {
    if (repair && repair.source !== source) {
      setRepair(null);
      setErrorMsg('内核来源已变化，请重新核对预设');
    }
  }, [repair, source]);

  useEffect(() => {
    if (!open || loading || !source || !initialSceneName || initialRequest.current === initialSceneName) return;
    const found = scenes.find((s) => s.name === initialSceneName);
    if (!found || busyActionRef.current) return;
    initialRequest.current = initialSceneName;
    void requestPreview(found);
  }, [initialSceneName, open, scenes, loading, source, requestPreview]);

  useEffect(() => {
    if (!confirmation) return;
    const expire = () => {
      setConfirmation(null);
      setErrorMsg('预览已过期或来源已变化，请重新预览');
    };
    if (confirmation.preview.source !== source) {
      expire();
      return;
    }
    const timer = window.setTimeout(expire, Math.max(0, confirmation.deadline - performance.now()));
    return () => window.clearTimeout(timer);
  }, [confirmation, source]);

  const appLabelMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const row of state?.apps || []) {
      map.set(row.app, row.label);
    }
    map.set('system:default', '系统默认');
    return map;
  }, [state?.apps]);

  const currentChoices = useMemo(() => {
    const out: Record<string, string> = {};
    for (const row of state?.apps || []) {
      if (row.valid && row.selected && row.options.includes(row.selected)) {
        out[row.app] = row.selected;
      }
    }
    return out;
  }, [state?.apps]);

  const handleSaveCurrent = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = sceneName.trim();
    if (!trimmed || busyActionRef.current) return;
    setConfirmation(null);
    setBusy('save');
    setErrorMsg(null);
    try {
      const nextList = await panelApi.saveScene(trimmed, currentChoices);
      setScenes(Array.isArray(nextList) ? nextList : []);
      setSceneName('');
      void refreshScenes();
      showToast(`已保存预设方案「${trimmed}」`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '保存方案失败');
      void refreshState();
    } finally {
      setBusy(null);
    }
  };

  const handleApplyScene = async (scene: SavedSceneItem) => {
    if (busyActionRef.current || confirmation?.scene !== scene) return;
    const { preview, deadline } = confirmation;
    setConfirmation(null);
    if (preview.source !== source || preview.closeOld !== closeOld || performance.now() >= deadline) {
      setErrorMsg('预览已过期或范围已变化，请重新预览');
      return;
    }
    setBusy(`apply:${scene.name}`);
    setErrorMsg(null);
    try {
      const nextState = await panelApi.applyToken(preview.token);
      commitState(nextState);
      const unconfirmed = preview.changes.filter(
        (c) => !nextState.apps.some((a) => a.app === c.app && a.selected === c.to),
      );
      if (unconfirmed.length > 0) {
        setErrorMsg(
          `未能确认「${unconfirmed.map((c) => c.label || c.app).join('、')}」的应用结果，正在刷新状态`,
        );
        void refreshState();
        return;
      }
      void refreshExitIp('system');
      const undoChanges = nextState.undoChanges || [];
      showToast(`已应用方案「${scene.name}」`, {
        durationMs: 5000,
        action:
          nextState.canUndo && undoChanges.length > 0
            ? {
                label: '撤销',
                onClick: async () => {
                  if (busyActionRef.current) {
                    showToast('请等待当前操作完成后再撤回');
                    return;
                  }
                  setBusy('undo');
                  try {
                    const reverted = await panelApi.undo(undoChanges);
                    commitState(reverted);
                    const undoUnconfirmed = undoChanges.filter(
                      (c) => !reverted.apps.some((a) => a.app === c.app && a.selected === c.to),
                    );
                    if (undoUnconfirmed.length > 0) {
                      showToast(
                        `未能确认「${undoUnconfirmed.map((c) => c.label || c.app).join('、')}」的撤回结果，正在刷新`,
                      );
                      void refreshState();
                      return;
                    }
                    void refreshExitIp('system');
                    showToast(`已撤销方案「${scene.name}」`);
                  } catch (err) {
                    showToast(err instanceof Error ? err.message : '撤销失败');
                    void refreshState();
                  } finally {
                    setBusy(null);
                  }
                },
              }
            : undefined,
      });
      onClose();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '应用方案失败');
      void refreshState();
    } finally {
      setBusy(null);
    }
  };

  const handleDeleteScene = async (name: string) => {
    if (busyActionRef.current) return;
    setBusy(`delete:${name}`);
    setErrorMsg(null);
    try {
      const nextList = await panelApi.deleteScene(name);
      setScenes(Array.isArray(nextList) ? nextList : []);
      setConfirmDeleteName(null);
      void refreshScenes();
      showToast(`已删除方案「${name}」`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '删除方案失败');
      void loadScenes();
      void refreshScenes();
    } finally {
      setBusy(null);
    }
  };

  return (
    <Modal
      open={open}
      title="预设方案管理"
      wide
      onClose={handleClose}
      footer={
        <button type="button" className="btn" disabled={Boolean(busyAction)} onClick={handleClose}>
          关闭
        </button>
      }
    >
      {errorMsg && <div className="modal-error" role="alert">{errorMsg}</div>}

      <form className="scene-save-form" onSubmit={(e) => void handleSaveCurrent(e)}>
        <input
          type="text"
          className="field-input scene-save-input"
          placeholder="输入方案名称，保存当前全部分流分配..."
          value={sceneName}
          onChange={(e) => setSceneName(e.target.value)}
        />
        <button
          type="submit"
          className="btn btn-primary"
          disabled={!sceneName.trim() || Object.keys(currentChoices).length === 0 || Boolean(busyAction)}
        >
          <Plus size={14} />
          {busyAction === 'save' ? '保存中...' : '保存当前'}
        </button>
      </form>

      <div className="scene-options-row">
        <span className="field-hint">将记录当前 {Object.keys(currentChoices).length} 项应用的指定出口</span>
        <label className="close-old-toggle">
          <input
            type="checkbox"
            checked={closeOld}
            disabled={Boolean(busyAction)}
            onChange={(e) => {
              if (confirmation) setErrorMsg('断开选项已变化，请重新预览');
              setConfirmation(null);
              setCloseOld(e.target.checked);
            }}
          />
          <span>应用方案时断开旧连接</span>
        </label>
      </div>

      {loading && scenes.length === 0 ? (
        <div className="empty-state">正在加载预设方案...</div>
      ) : scenes.length === 0 ? (
        <div className="empty-state">暂无保存的预设方案，可先在上方保存当前分配</div>
      ) : (
        <div className="scene-list">
          {scenes.map((scene) => {
            const entries = Object.entries(scene.choices || {});
            const preview = confirmation?.scene === scene ? confirmation.preview : null;
            const repairing = repair?.scene === scene && repair.source === source;
            const unresolved = repairing ? missing(scene) : [];
            const previewEntries = entries.slice(0, 4);
            const extraCount = entries.length - previewEntries.length;
            const isPreviewing = busyAction === `preview:${scene.name}`;
            const isConfirmingDelete = confirmDeleteName === scene.name;
            const isApplying = busyAction === `apply:${scene.name}`;
            const isDeleting = busyAction === `delete:${scene.name}`;

            return (
              <div key={scene.name} className="scene-item">
                <div className="scene-info">
                  <div className="scene-name">{scene.name}</div>
                  <div className="scene-choices">
                    {entries.length === 0 ? (
                      <span className="scene-chip">空方案</span>
                    ) : repairing ? (
                      <div className="scene-info">
                        <div className="field-hint">原线路不可用。请核对同名节点或限定备用的来源，保存后再预览分流。</div>
                        {unresolved.map(({ app, name, candidates }) => (
                          <label className="field-hint" key={app}>
                            {appLabelMap.get(app) || app} · {label(name)}
                            {candidates.length ? (
                              <select className="field-input" aria-label={`${appLabelMap.get(app) || app} 的订阅来源`}
                                value={repair.choices[app] ?? ''} disabled={Boolean(busyAction)}
                                onChange={e => setRepair({ ...repair, choices: { ...repair.choices, [app]: e.target.value } })}>
                                <option value="">请选择来源</option>
                                {candidates.map(opt => <option key={opt} value={opt}>{label(opt)}</option>)}
                              </select>
                            ) : ' · 未找到匹配项，请先检查应用绑定和订阅'}
                          </label>
                        ))}
                      </div>
                    ) : preview ? (
                      <div className="scene-info">
                        {preview.changes.map((change) => (
                          <span key={change.app} className="field-hint">
                            <strong>{change.label || change.app}</strong>：{originalNode(change.from)}（{change.fromSource}） → {originalNode(change.to)}（{change.toSource}）
                            {preview.closeOld && ` · 最多断开 ${change.closeCount ?? 0} 条`}
                          </span>
                        ))}
                        <span className="field-hint">
                          {preview.closeOld
                            ? `仅断开预览时已匹配的旧连接，合计最多 ${preview.changes.reduce((n, c) => n + (c.closeCount ?? 0), 0)} 条`
                            : '保留现有连接'}
                          {' · '}{preview.expiresIn} 秒内有效
                        </span>
                      </div>
                    ) : (
                      <>
                        {previewEntries.map(([appId, node]) => (
                          <span key={appId} className="scene-chip">
                            {appLabelMap.get(appId) || appId} → {label(node)}
                          </span>
                        ))}
                        {extraCount > 0 && <span className="scene-chip">+{extraCount} 项</span>}
                      </>
                    )}
                  </div>
                </div>

                <div className="scene-actions">
                  {repairing ? (
                    <>
                      <button type="button" className="btn btn-sm btn-primary"
                        disabled={Boolean(busyAction) || !unresolved.length || unresolved.some(
                          item => !item.candidates.includes(repair.choices[item.app] ?? '')
                        )} onClick={() => void saveRepair()}>保存来源</button>
                      <button type="button" className="btn btn-sm" disabled={Boolean(busyAction)}
                        onClick={() => setRepair(null)}>取消</button>
                    </>
                  ) : preview ? (
                    <>
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        disabled={Boolean(busyAction) || preview.source !== source}
                        onClick={() => void handleApplyScene(scene)}
                      >
                        {isApplying ? '应用中...' : `确认应用 (${preview.changes.length} 项)`}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={Boolean(busyAction)}
                        onClick={() => setConfirmation(null)}
                      >
                        取消
                      </button>
                    </>
                  ) : isConfirmingDelete ? (
                    <>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger-soft"
                        disabled={Boolean(busyAction)}
                        onClick={() => void handleDeleteScene(scene.name)}
                      >
                        {isDeleting ? '删除中...' : '确认删除'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={Boolean(busyAction)}
                        onClick={() => setConfirmDeleteName(null)}
                      >
                        取消
                      </button>
                    </>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="btn btn-sm btn-soft"
                        disabled={Boolean(busyAction) || !source || loading || entries.length === 0}
                        onClick={() => void requestPreview(scene)}
                      >
                        <Play size={12} />
                        {isPreviewing ? '预览中...' : isApplying ? '应用中...' : '应用'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm btn-danger-hover"
                        aria-label={`删除方案 ${scene.name}`}
                        disabled={Boolean(busyAction)}
                        onClick={() => {
                          setConfirmation(null);
                          setRepair(null);
                          setConfirmDeleteName(scene.name);
                        }}
                      >
                        <Trash2 size={13} />
                      </button>
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </Modal>
  );
}
