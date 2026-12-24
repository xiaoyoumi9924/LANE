import { useRef, useState, type MutableRefObject } from 'react';
import { Check } from 'lucide-react';
import { nodeLabels } from '@/shared/routeEvidence';
import { useApp } from '@/app/AppContext';
import { panelApi } from '@/shared/api/client';
import type { AppRow, PanelState, ProxyMode } from '@/shared/api/types';
import { useToast } from '@/shared/ui/ToastContext';
import { ProxyAppIcon } from './ProxyControls';

function formatPolicy(value: string) {
  const cleaned = value.replace(/^(⚡|🛡)\uFE0F?\s*/, '');
  if (cleaned.toUpperCase() === 'DIRECT') return '直连';
  return cleaned || value;
}

function canAssign(app: AppRow, name: string) {
  return app.valid && app.selected !== null && app.selected !== name
    && app.options.includes(app.selected) && app.options.includes(name);
}

interface AssignmentProps {
  name: string;
  pending: boolean;
  setPending: (busy: boolean) => void;
  busyRef?: MutableRefObject<boolean>;
}

export function NodeAssignment({ name, pending, setPending, busyRef }: AssignmentProps) {
  const { state, setStateDirect, refreshState, navigate } = useApp();
  const { showToast } = useToast();
  const label = nodeLabels(state?.resources);
  const apps = (state?.apps ?? []).filter((app) => !app.system && app.app !== 'system:default');
  const [choice, setChoice] = useState(() => apps.find((app) => canAssign(app, name))?.app);
  const target = apps.find((app) => app.app === choice && canAssign(app, name));
  const localBusyRef = useRef(false);
  const lockRef = busyRef ?? localBusyRef;
  const setBusy = (busy: boolean) => {
    lockRef.current = busy;
    setPending(busy);
  };
  const hasEmbeddedRef = useRef(Boolean(state?.embedded));
  hasEmbeddedRef.current = Boolean(state?.embedded);
  const commitState = (next: PanelState) => {
    setStateDirect(next);
    if (next.embedded === undefined && hasEmbeddedRef.current) {
      void refreshState();
    }
  };

  async function assign(app: AppRow) {
    if (lockRef.current || pending || !canAssign(app, name)) return;
    setBusy(true);
    try {
      const { preview, state: next } = await panelApi.applyChoices({ [app.app]: name }, false, state?.trafficSource);
      commitState(next);
      if (!preview.changes?.length) {
        if (next.apps.some((row) => row.app === app.app && row.selected === name)) {
          setChoice(undefined);
          showToast(`${app.label} 当前已分配到「${label(name)}」`);
        } else {
          showToast(`未能确认「${app.label}」的分配结果，正在刷新`);
          void refreshState();
        }
        return;
      }
      if (!next.apps.some((row) => row.app === app.app && row.selected === name)) {
        showToast(`未能确认「${app.label}」的分配结果，正在刷新`);
        void refreshState();
        return;
      }
      setChoice(undefined);
      const expected = next.undoChanges;
      let undoing = false;
      showToast(`${app.label} 已分配到「${label(name)}」`, {
        durationMs: 5000,
        action: next.canUndo && expected.length ? {
          label: '撤销',
          onClick: async () => {
            if (undoing || lockRef.current) {
              showToast('请等待当前操作完成后再撤回');
              return;
            }
            undoing = true;
            setBusy(true);
            try {
              const reverted = await panelApi.undo(expected);
              commitState(reverted);
              const unconfirmed = expected.filter(
                (c) => !reverted.apps.some((row) => row.app === c.app && row.selected === c.to),
              );
              if (unconfirmed.length > 0) {
                showToast(`未能确认「${unconfirmed.map((c) => c.label || c.app).join('、')}」的撤回结果，正在刷新`);
                void refreshState();
                return;
              }
              showToast(`已撤销对「${app.label}」的分配`);
            } catch (err) {
              showToast(err instanceof Error ? err.message : '撤销失败');
              void refreshState();
            } finally {
              undoing = false;
              setBusy(false);
            }
          },
        } : undefined,
      });
    } catch (err) {
      showToast(err instanceof Error ? err.message : '分配节点失败');
      void refreshState();
    } finally {
      setBusy(false);
    }
  }

  const proxyMode = String(state?.kernel?.mode || state?.embedded?.mode || 'rule').toLowerCase() as ProxyMode;
  const assignableCount = apps.filter((app) => canAssign(app, name)).length;
  const assignedCount = apps.filter((app) => app.valid && app.selected === name).length;
  const allUnbound = apps.length > 0 && apps.every((app) => !app.valid);
  const isNonRuleMode = !state?.direct?.active && (proxyMode === 'global' || proxyMode === 'direct');
  const previewHint = target
    ? `仅更改 ${target.label} 的策略。`
    : assignableCount > 0
      ? '请选择要分配的应用。'
      : assignedCount > 0
        ? '暂无其他可分配的应用。'
        : isNonRuleMode
          ? `当前处于${proxyMode === 'global' ? '全局' : '直连'}模式，请切回规则模式后再分配。`
          : allUnbound
            ? '当前应用尚未绑定可用策略组，暂无法分配。'
            : '当前没有支持此节点的应用。';

  return (
    <>
      <div className="node-heading">
        <h3>分配给应用</h3>
        <span>单选</span>
      </div>
      <div className="node-apps" role="radiogroup" aria-label={`将「${label(name)}」分配给应用`}>
        {!apps.length && (
          <div className="empty-state">
            暂无可分配的应用
            <button type="button" className="btn btn-soft" onClick={() => navigate('routing')}>
              前往应用分流 ›
            </button>
          </div>
        )}
        {apps.map((app) => {
          const assigned = app.valid && app.selected === name;
          const compatible = canAssign(app, name);
          const checked = target === app;
          const subtitle = !app.valid
            ? app.reason || '未绑定策略组'
            : app.selected
              ? formatPolicy(label(app.selected))
              : '未选择';
          const tip = assigned
            ? `${app.label} · 已分配到此节点`
            : !app.valid
              ? `${app.label} · ${app.reason || '未绑定独立策略组'}`
              : !compatible
                ? (!app.options.includes(name)
                    ? app.reason || '该应用的策略组不支持此节点'
                    : '当前策略不在可选列表中，请刷新核对')
                : `${app.label} · ${formatPolicy(label(app.selected!))}`;
          const badgeText = assigned ? '已分配' : !app.valid ? '未绑定' : '不可分配';
          return (
            <label
              key={app.app}
              className={checked ? 'node-app chosen' : 'node-app'}
              title={tip}
            >
              <ProxyAppIcon id={app.app} name={app.label} />
              <span className="node-app-info">
                <b className="ellipsis">{app.label}</b>
                <span className="ellipsis">{subtitle}</span>
              </span>
              {compatible ? (
                <span className="node-radio">
                  <input
                    type="radio"
                    name="node-assignment"
                    aria-label={app.label}
                    checked={checked}
                    disabled={pending}
                    onChange={() => setChoice(app.app)}
                  />
                  {checked && <Check size={13} aria-hidden />}
                </span>
              ) : (
                <span className="pill-muted">{badgeText}</span>
              )}
            </label>
          );
        })}
      </div>
      {apps.length > 0 && (
        <>
          <p className="node-preview" aria-live="polite">
            {previewHint}
          </p>
          <button
            type="button"
            className="btn btn-primary node-confirm"
            disabled={!target || pending}
            onClick={() => target && void assign(target)}
          >
            <span className="ellipsis">
              {pending ? '分配中…' : target ? `确认分配给 ${target.label}` : '确认分配'}
            </span>
          </button>
        </>
      )}
    </>
  );
}
