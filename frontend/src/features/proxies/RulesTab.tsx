import { useEffect, useMemo, useRef, useState } from 'react';
import { useApp } from '@/app/AppContext';
import { panelApi } from '@/shared/api/client';
import type {
  AppRow, ConnectionsResponse, CustomRuleItem, CustomRulesResponse, PreemptInfo, RuleItem, RulesResponse,
} from '@/shared/api/types';
import { CustomRulesModal } from '@/features/subs/CustomRulesModal';
import { useToast } from '@/shared/ui/ToastContext';
import { FilterSelect, SearchField } from './ProxyControls';

interface RulesProps {
  connections: ConnectionsResponse | null;
  conflictsOnly: boolean;
  highlightIndex: number | null;
  clearHighlight: (index: null) => void;
}

// Mihomo 返回 DomainSuffix、ProcessPath 等名称，配置中使用 DOMAIN-SUFFIX、PROCESS-PATH。
function ruleType(type: string) {
  return type.replace(/([a-z])([A-Z])/g, '$1-$2').replace(/^IPCIDR/i, 'IP-CIDR').toUpperCase();
}

function ruleKey(type: string, payload: string) {
  return `${type.replace(/-/g, '').toUpperCase()}:${payload.trim().toLowerCase()}`;
}

function conflictLabels(rules: RuleItem[], apps: AppRow[], connections: ConnectionsResponse | null) {
  const byIndex = new Map(rules.map((rule) => [rule.index, rule]));
  const conflicts = new Map<number, Set<string>>();
  const record = (evidence: PreemptInfo | null | undefined, label: string) => {
    if (!evidence) return;
    const rule = byIndex.get(evidence.index);
    // 快照和规则列表可能分别来自配置重载前后，不能仅凭复用的序号标红。
    if (!rule || rule.disabled || evidence.proxy !== rule.proxy ||
        ruleKey(rule.type, rule.payload) !== ruleKey(evidence.rule, evidence.payload)) return;
    const labels = conflicts.get(evidence.index) ?? new Set<string>();
    labels.add(label);
    conflicts.set(evidence.index, labels);
  };
  for (const app of apps) {
    record(app.check.preemptedBy ?? app.evidence?.preemptedBy, app.label);
    for (const sample of app.samples) record(sample.preemptedBy, app.label);
  }
  const names = new Map(connections?.apps.map((app) => [app.id, app.label]));
  for (const item of connections?.items ?? []) {
    if (item.preemptedBy) {
      record(item.preemptedBy, item.app ? names.get(item.app) ?? item.app : item.process || '未归属应用');
    }
  }
  return conflicts;
}

export function RulesTab({ connections, conflictsOnly, highlightIndex, clearHighlight }: RulesProps) {
  const { state, refreshState } = useApp();
  const { showToast } = useToast();
  const [rules, setRules] = useState<RulesResponse | null>(null);
  const [custom, setCustom] = useState<CustomRuleItem[]>([]);
  const [editor, setEditor] = useState<CustomRulesResponse | null>(null);
  async function openEditor() {
    try {
      setEditor(await panelApi.getCustomRules());
    } catch (err) {
      showToast(err instanceof Error ? err.message : '读取自定义规则失败');
    }
  }
  const [customError, setCustomError] = useState(false);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  const [filter, setFilter] = useState('');
  const [query, setQuery] = useState('');
  const targetRow = useRef<HTMLDivElement>(null);
  const source = state?.trafficSource;

  useEffect(() => {
    let cancelled = false;
    setRules(null);
    setCustom([]);
    setError('');
    setCustomError(false);
    panelApi.getRules().then((response) => {
      if (!cancelled) setRules(response);
    }).catch((err) => {
      if (!cancelled) setError(err instanceof Error ? err.message : '读取分流规则失败');
    });
    panelApi.getCustomRules().then((response) => {
      if (!cancelled) setCustom(response.rules);
    }).catch(() => {
      if (!cancelled) {
        setCustomError(true);
        setFilter((current) => current === 'managed' ? current : '');
      }
    });
    return () => { cancelled = true; };
  }, [source, reload]);

  useEffect(() => {
    if (highlightIndex === null) return;
    setFilter('');
    setQuery('');
  }, [highlightIndex]);

  useEffect(() => {
    if (highlightIndex !== null && rules && !rules.available) {
      clearHighlight(null);
    }
  }, [clearHighlight, highlightIndex, rules]);

  useEffect(() => {
    if (highlightIndex === null || !rules?.available) return;
    if (!rules.items.some((rule) => rule.index === highlightIndex)) {
      showToast(`当前列表中没有规则 #${highlightIndex}，配置可能已更新`);
      clearHighlight(null);
      return;
    }
    const frame = window.requestAnimationFrame(() => {
      targetRow.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
    const timer = window.setTimeout(() => clearHighlight(null), 2000);
    return () => {
      window.cancelAnimationFrame(frame);
      window.clearTimeout(timer);
    };
  }, [rules, highlightIndex, clearHighlight, showToast]);

  const conflicts = useMemo(
    () => conflictLabels(rules?.items ?? [], state?.apps ?? [], connections),
    [rules, state?.apps, connections],
  );
  const visible = useMemo(() => {
    const items = rules?.items ?? [];
    const keyword = query.trim().toLowerCase();
    const customKeys = new Map(custom.filter((rule) => rule.enabled && !rule.scope)
      .map((rule) => [ruleKey(rule.type, rule.payload), rule.policy]));
    const fallback = items.find((rule) => ruleType(rule.type) === 'MATCH' && !rule.disabled)?.proxy;
    const appGroups = new Set(state?.apps.filter((app) => !app.system && app.group).map((app) => app.group));
    return items.filter((rule) => {
      if (conflictsOnly && !conflicts.has(rule.index)) return false;
      const type = ruleType(rule.type);
      const policy = customKeys.get(ruleKey(rule.type, rule.payload));
      const isCustom = (policy !== undefined && (policy === 'PROXY' ? fallback : policy) === rule.proxy)
        || (type === 'SUB-RULE' && rule.proxy?.startsWith('domains-panel-'));
      const isManaged = (appGroups.has(rule.proxy) && (type.startsWith('PROCESS-') || type === 'IN-NAME'))
        || (type === 'SUB-RULE' && /process-path/i.test(rule.payload));
      if (filter === 'custom' && !isCustom) return false;
      if (filter === 'managed' && !isManaged) return false;
      if (filter === 'both' && !isCustom && !isManaged) return false;
      return !keyword || [`#${rule.index}`, type, rule.type, rule.payload, rule.proxy, ...(conflicts.get(rule.index) ?? [])]
        .some((value) => value.toLowerCase().includes(keyword));
    });
  }, [query, filter, rules, custom, state?.apps, conflictsOnly, conflicts]);

  const manage = (
    <>
      <button type="button" className="btn btn-soft" onClick={() => void openEditor()}>编辑自定义规则</button>
      {editor && (
        <CustomRulesModal open data={editor}
          onClose={() => { setEditor(null); setReload((v) => v + 1); }}
          onUpdated={(data) => {
            setEditor(data);
            setCustom(data.rules);
            void refreshState();
          }} />
      )}
    </>
  );
  if (error) {
    return (
      <div className="card empty-state" role="alert">
        {error}
        {manage}
        <button
          type="button"
          className="btn"
          onClick={() => {
            void refreshState();
            setReload((value) => value + 1);
          }}
        >
          重试
        </button>
      </div>
    );
  }
  if (!rules) return <div className="empty-state">正在读取分流规则…</div>;
  if (!rules.available) {
    return <div className="card empty-state">当前为免 Mihomo 转发模式，暂无分流规则列表。</div>;
  }

  return (
    <>
      <div>
        <div className="toolbar-card proxy-tools">
          <FilterSelect label="规则来源筛选" value={filter} onChange={setFilter}>
            <option value="">全部来源</option>
            <option value="custom" disabled={customError}>仅看自定义</option>
            <option value="managed">仅看应用托管</option>
            <option value="both" disabled={customError}>自定义与应用托管</option>
          </FilterSelect>
          <SearchField label="搜索序号、类型、匹配内容或策略" value={query} onChange={setQuery} />
          {manage}
        </div>
      </div>
      {customError && (
        <div className="route-alert" role="alert">
          暂时无法读取自定义规则，已保留内核规则列表。
          <button
            type="button"
            className="btn-ghost"
            onClick={() => {
              void refreshState();
              setReload((value) => value + 1);
            }}
          >
            重试
          </button>
        </div>
      )}
      <div>
        <div className="table-card">
          <div className="t-row t-head rule-cols">
            <span>序号</span><span>规则类型</span><span>匹配内容</span><span>目标策略</span>
          </div>
          {visible.map((rule) => {
            const labels = conflicts.get(rule.index);
            const highlighted = rule.index === highlightIndex;
            const payload = rule.payload || (ruleType(rule.type) === 'MATCH' ? '其余全部流量' : '—');
            return (
              <div
                key={rule.index}
                id={`rule-row-${rule.index}`}
                ref={highlighted ? targetRow : undefined}
                className={`t-row rule-cols${labels ? ' err-row' : ''}${highlighted ? ' flash' : ''}`}
              >
                <span className="num">#{rule.index}</span>
                <div className="ellipsis" title={rule.type}>
                  <span className="pill-muted">{ruleType(rule.type)}</span>
                </div>
                <div className="nt-left">
                  <span className="mono ellipsis selectable" title={payload}>{payload}</span>
                  {labels && <span className="pill-bad" title={[...labels].join('、')}>抢先 {[...labels].join('、')}</span>}
                  {rule.disabled && <span className="pill-muted">已停用</span>}
                </div>
                <strong className="ellipsis" title={rule.proxy}>{rule.proxy || '—'}</strong>
              </div>
            );
          })}
          {!visible.length && (
            <div className="empty-state">
              {conflictsOnly && !conflicts.size ? '暂未发现抢先匹配的规则' : '没有符合条件的规则'}
              {rules.items.length > 0 && (filter || query.trim()) && (
                <button
                  type="button"
                  className="btn btn-soft"
                  onClick={() => {
                    setFilter('');
                    setQuery('');
                  }}
                >
                  清除筛选
                </button>
              )}
            </div>
          )}
        </div>
      </div>
    </>
  );
}
