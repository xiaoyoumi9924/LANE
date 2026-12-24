import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { Trash2 } from 'lucide-react';
import { panelApi } from '@/shared/api/client';
import type {
  CustomRuleItem,
  CustomRuleType,
  CustomRulesResponse,
} from '@/shared/api/types';
import { Modal } from '@/shared/ui/Modal';
import { Switch } from '@/shared/ui/Switch';
import { useToast } from '@/shared/ui/ToastContext';

interface CustomRulesModalProps {
  open: boolean;
  app?: string;
  data: CustomRulesResponse;
  onClose: () => void;
  onUpdated: (res: CustomRulesResponse) => void;
}

const RULE_TYPE_OPTIONS: ReadonlyArray<{
  value: CustomRuleType;
  label: string;
  placeholder: string;
}> = [
  { value: 'DOMAIN-SUFFIX', label: 'DOMAIN-SUFFIX（域名后缀）', placeholder: '例如 openai.com' },
  { value: 'DOMAIN', label: 'DOMAIN（完整域名）', placeholder: '例如 api.github.com' },
  { value: 'DOMAIN-KEYWORD', label: 'DOMAIN-KEYWORD（域名关键字）', placeholder: '例如 anthropic' },
  { value: 'IP-CIDR', label: 'IP-CIDR（IPv4 网段）', placeholder: '例如 192.168.10.0/24' },
  { value: 'IP-CIDR6', label: 'IP-CIDR6（IPv6 网段）', placeholder: '例如 fd00::/8' },
  { value: 'PROCESS-NAME', label: 'PROCESS-NAME（进程名）', placeholder: '例如 curl' },
];


type Change = Parameters<typeof panelApi.changeCustomRule>[1];
type Preview = { change: Change; summary: string; revision: string };

function describe(rule: Pick<CustomRuleItem, 'type' | 'payload' | 'policy'>) {
  return `${rule.type} · ${rule.payload} → ${rule.policy}`;
}

function matchesDomain(rule: CustomRuleItem, host: string) {
  const value = rule.payload.toLowerCase();
  if (rule.type === 'DOMAIN') return host === value;
  if (rule.type === 'DOMAIN-SUFFIX') return host === value || host.endsWith('.' + value);
  return rule.type === 'DOMAIN-KEYWORD' && host.includes(value);
}

export function CustomRulesModal({ open, app, data, onClose, onUpdated }: CustomRulesModalProps) {
  const { showToast } = useToast();
  const typeId = useId();
  const payloadId = useId();
  const policyId = useId();
  const form = useRef<HTMLFormElement>(null);
  const [scope, setScope] = useState(app ?? '');
  const [ruleType, setRuleType] = useState<CustomRuleType>('DOMAIN-SUFFIX');
  const [payload, setPayload] = useState('');
  const [policy, setPolicy] = useState('DIRECT');
  const [query, setQuery] = useState('');
  const [editing, setEditing] = useState<CustomRuleItem | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [undo, setUndo] = useState<Preview | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');

  function resetForm() {
    setEditing(null);
    setPayload('');
    setRuleType('DOMAIN-SUFFIX');
    setPolicy('DIRECT');
    setError('');
  }

  useEffect(() => {
    if (!open) {
      resetForm();
      setScope(app ?? '');
      setQuery('');
      setPreview(null);
      setUndo(null);
    }
  }, [open, app]);

  const { targets, repair, scopes, revision } = data;
  const { groups, manualNodes, defaultGroup } = targets;
  const rules = data.rules.filter((r) => (r.scope ?? '') === scope);
  const owner = scopes.find((s) => s.id === scope);
  const orphans = [...new Set(data.rules.flatMap((r) =>
    r.scope && !scopes.some((s) => s.id === r.scope) ? [r.scope] : []))];
  const label = scope ? `仅 ${owner?.label ?? scope}` : '全局 · 应用分流之后';
  const unavailable = scope && (!owner || owner.reason);
  const validPolicies = new Set(scope ? ['DIRECT', 'REJECT'] : ['DIRECT', 'REJECT', 'PROXY', ...groups, ...manualNodes]);
  const activeTypeMeta = RULE_TYPE_OPTIONS.find((item) => item.value === ruleType) ?? RULE_TYPE_OPTIONS[0];
  const host = query.trim().toLowerCase().replace(/\.$/, '');
  const matches = rules.flatMap((r, i) => r.enabled && matchesDomain(r, host) ? [`#${i + 1} ${describe(r)}`] : []);

  function prepare(change: Change, summary: string) {
    setError('');
    setPreview({ change, summary, revision });
  }

  function handleAdd(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = payload.trim();
    if (!trimmed || /[,\n\r\0]/.test(trimmed) || !validPolicies.has(policy) || unavailable) {
      setError('请检查匹配目标、作用范围和策略。');
      return;
    }
    const rule = { type: ruleType, payload: trimmed, policy, scope: scope || undefined };
    prepare({ ...rule, action: editing ? 'edit' : 'add', id: editing?.id }, editing
      ? `编辑 ${describe(editing)}，改为 ${describe(rule)}（顺序和启停不变）`
      : `添加到首位并启用 ${describe(rule)}`);
  }

  async function commit() {
    if (pending || !preview) return;
    setPending(true);
    setError('');
    try {
      const response = await panelApi.changeCustomRule(preview.revision, preview.change);
      onUpdated(response);
      setUndo(response.undoToken ? {
        revision: response.revision, summary: '撤销上次操作，恢复之前的规则。上次操作为 ' + preview.summary,
        change: { action: 'undo', undoToken: response.undoToken },
      } : null);
      setPreview(null);
      resetForm();
      showToast('已保存规则');
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存规则失败');
    } finally {
      setPending(false);
    }
  }

  async function handleRepair() {
    if (pending || !repair) return;
    setPending(true);
    setError('');
    try {
      onUpdated(await panelApi.repairCustomRules(repair.token));
      setUndo(null);
      showToast('已将冲突规则改为系统默认策略');
    } catch (err) {
      setError(err instanceof Error ? err.message : '修复规则失败');
    } finally {
      setPending(false);
    }
  }


  const hint = scope
    ? `只匹配下列 ${owner?.paths.length ?? 0} 条路径。先检查域名例外，再走${data.lanDirect ? '局域网直连和' : ''}应用策略「${owner?.group ?? '未绑定'}」。其他应用和系统兜底不变。`
    : `应用分流优先。全局规则适用于其余流量，排在${data.chinaDirect ? '国内直连规则和' : ''}系统兜底之前。`;
  const details = (
    <div className="sub-form-hint">
      {unavailable ? owner?.reason ?? '原应用已移除，只能停用或删除例外。' : hint}
      {owner && owner.paths.length > 0 && (
        <details>
          <summary>查看进程路径（含已跟踪的 Helper 和附加路径）</summary>
          {owner.paths.map((path) => <div key={path} className="sub-list-payload mono">{path}</div>)}
        </details>
      )}
      仅用于内置内核的规则模式。DNS、UDP 与实际命中需连接验证。
    </div>
  );

  if (preview) {
    const cancel = () => { if (!pending) { setPreview(null); setError(''); } };
    return (
      <Modal open={open} wide title="确认规则变更" onClose={cancel} footer={
        <>
          <button type="button" className="btn" disabled={pending} onClick={cancel}>返回</button>
          <button type="button" className="btn btn-primary" disabled={pending} onClick={() => void commit()}>
            {pending ? '保存中…' : '确认保存'}
          </button>
        </>
      }>
        <div className="sub-modal-form">
          <strong>{label}</strong>
          <div className="sub-list-payload">{preview.summary}</div>
          {details}
          {error && <div className="sub-form-err" role="alert">{error}</div>}
        </div>
      </Modal>
    );
  }

  return (
    <Modal
      open={open}
      wide
      title={app ? `${label} · 域名例外` : `自定义分流规则 (${data.rules.length})`}
      onClose={onClose}
      footer={
        <button type="button" className="btn" onClick={onClose}>
          完成
        </button>
      }
    >
      <form ref={form} className="sub-modal-form" onSubmit={handleAdd}>
        <div className="sub-form-row-2">
          <label className="field-group">
            <span className="field-label">作用范围</span>
            <select className="sub-select" name="scope" value={scope} disabled={!!app || pending || !!editing}
              onChange={(e) => { setScope(e.target.value); resetForm(); setUndo(null); }}>
              {!app && <option value="">全局 · 应用分流之后（{data.rules.filter((r) => !r.scope).length}）</option>}
              {scopes.map((s) => (
                <option key={s.id} value={s.id}>仅 {s.label} · {s.group}（{data.rules.filter((r) => r.scope === s.id).length}）{s.reason ? '缺少独占路径' : ''}</option>
              ))}
              {orphans.map((id) => <option key={id} value={id}>{id}（已移除）</option>)}
              {app && !owner && !orphans.includes(app) && <option value={app}>{app}（未跟踪）</option>}
            </select>
          </label>
          <label className="field-group">
            <span className="field-label">检查已保存的域名规则</span>
            <input className="field-input mono" value={query} maxLength={253} placeholder="输入域名，按顺序查看候选"
              onChange={(e) => setQuery(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') e.preventDefault(); }} />
          </label>
        </div>
        {details}
        {host && <div className="sub-form-hint" role="status">
          {label} · {matches.length ? '可能命中（按优先级）' : '无匹配的已启用域名规则'}
          {matches.map((match) => <div className="sub-list-payload" key={match}>{match}</div>)}
          {!scope && '应用、进程或 IP 条件可能先命中，需连接验证。'}
        </div>}
        <div className="sub-form-row-2">
          <div className="field-group">
            <label className="field-label" htmlFor={typeId}>
              规则类型
            </label>
            <select
              id={typeId}
              name="ruleType"
              className="sub-select"
              value={ruleType}
              onChange={(e) => {
                setRuleType(e.target.value as CustomRuleType);
                if (error) setError('');
              }}
            >
              {RULE_TYPE_OPTIONS.filter((opt) => !scope || opt.value.startsWith('DOMAIN')).map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor={policyId}>
              目标策略
            </label>
            <select
              id={policyId}
              name="rulePolicy"
              className="sub-select"
              value={policy}
              onChange={(e) => setPolicy(e.target.value)}
            >
              <optgroup label="内置动作">
                <option value="DIRECT">DIRECT（直连）</option>
                <option value="REJECT">REJECT（拦截）</option>
                {!scope && <option value="PROXY">PROXY（默认兜底）</option>}
              </optgroup>
              {!scope && groups.length > 0 && (
                <optgroup label="策略组">
                  {groups.map((g) => (
                    <option key={g} value={g}>
                      {g}
                    </option>
                  ))}
                </optgroup>
              )}
              {!scope && manualNodes.length > 0 && (
                <optgroup label="手动代理节点">
                  {manualNodes.map((n) => (
                    <option key={n} value={n}>
                      {n}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </div>
        </div>

        <div className="sub-form-row-2">
          <div className="field-group">
            <label className="field-label" htmlFor={payloadId}>
              匹配目标
            </label>
            <input
              id={payloadId}
              name="rulePayload"
              type="text"
              className="field-input mono"
              value={payload}
              maxLength={253}
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              placeholder={activeTypeMeta.placeholder}
              required
              onChange={(e) => {
                setPayload(e.target.value);
                if (error) setError('');
              }}
            />
          </div>

          <div className="field-group">
            <span className="field-label">操作</span>
            <div className="sub-list-actions">
              <button type="submit" className="btn btn-primary" disabled={pending || !!unavailable}>
                {editing ? '预览修改' : '+ 添加规则'}
              </button>
              {editing && <button type="button" className="btn" onClick={resetForm}>取消编辑</button>}
              {undo && !editing && undo.revision === revision &&
                <button type="button" className="btn" onClick={() => setPreview(undo)}>撤销上次</button>}
            </div>
          </div>
        </div>

        {error && (
          <div className="sub-form-err" role="alert">
            {error}
          </div>
        )}
      </form>

      <div className="sub-modal-divider" />

      <div className="sub-section-head">
        <span>{label}（从上到下）</span>
        <span className="pill-muted num">{rules.filter((r) => r.enabled).length} 条已启用</span>
      </div>

      {!scope && repair && (
        <div className="sub-list-item">
          <div className="sub-list-main">
            <div className="sub-list-top">修复预览 · {repair.ids.length} 条规则引用了应用专用组</div>
            <div className="sub-form-hint">
              下方标出的目标将改为 PROXY，跟随系统默认组「{defaultGroup}」，可能改走其他线路或直连。顺序和启停状态不变。
            </div>
          </div>
          <button type="button" className="btn btn-sm" disabled={pending || !!editing} onClick={() => void handleRepair()}>
            确认修复
          </button>
        </div>
      )}

      {rules.length === 0 ? (
        <div className="sub-ext-empty">暂无自定义分流规则，可在上方新增。</div>
      ) : (
        <div className="sub-list-stack">
          {rules.map((rule, index) => {
            const conflict = repair?.ids.includes(rule.id);
            const invalidPolicy = !validPolicies.has(rule.policy);
            const disabled = pending || !!editing;
            return (
              <div
                key={rule.id}
                className={rule.enabled ? 'sub-list-item' : 'sub-list-item disabled'}
              >
                <div className="sub-list-main">
                  <div className="sub-list-top">
                    <span className="pill-muted mono">#{index + 1} {rule.type}</span>
                    <span className="sub-list-payload mono">{rule.payload}</span>
                    {invalidPolicy && <span className="pill-bad">{conflict ? '专用组冲突' : '策略目标不可用'}</span>}
                  </div>
                  <div className="sub-list-meta">
                    目标策略：{rule.policy}
                    {conflict ? ' → PROXY（修复后）' : invalidPolicy ? '（请停用或删除后重新添加）' : ''}
                  </div>
                </div>

                <div className="sub-list-actions">

                  {([-1, 1] as const).map((delta) => {
                    const other = rules[index + delta];
                    const action = delta < 0 ? '上移' : '下移';
                    return (
                      <button key={delta} type="button" className="icon-btn" title={action}
                        aria-label={`${action}规则 ${rule.payload}`} disabled={disabled || !other || !!unavailable}
                        onClick={() => prepare({ action: 'move', id: rule.id, delta },
                          `${action} #${index + 1} ${describe(rule)}，与 #${index + delta + 1} ${describe(other)} 交换顺序`)}>
                        {delta < 0 ? '↑' : '↓'}
                      </button>
                    );
                  })}
                  <button type="button" className="btn-ghost" disabled={disabled || !!unavailable}
                    onClick={() => {
                      setEditing(rule);
                      setRuleType(rule.type);
                      setPolicy(invalidPolicy ? 'DIRECT' : rule.policy);
                      setPayload(rule.payload);
                      setError('');
                      form.current?.scrollIntoView({ block: 'start' });
                    }}>编辑</button>
                  <Switch checked={rule.enabled} disabled={disabled || ((invalidPolicy || !!unavailable) && !rule.enabled)}
                    ariaLabel={`${rule.enabled ? '停用' : '启用'}规则 ${rule.payload}`}
                    onChange={() => prepare({ action: 'toggle', id: rule.id },
                      `${rule.enabled ? '停用' : '启用'} #${index + 1} ${describe(rule)}`)} />
                  <button type="button" className="icon-btn btn-danger-hover" disabled={disabled}
                    aria-label={`删除规则 ${rule.payload}`} title="删除规则"
                    onClick={() => prepare({ action: 'delete', id: rule.id }, `删除 #${index + 1} ${describe(rule)}`)}>
                    <Trash2 size={14} />
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </Modal>
  );
}
