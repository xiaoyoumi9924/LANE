import { useEffect, useState } from 'react';
import { Gauge } from 'lucide-react';
import { useApp, type ProxiesSubTab } from '@/app/AppContext';
import { NodesTab, useNodes } from './NodesTab';
import { ConnectionsTab, ConnectionActions, useConnections } from './ConnectionsTab';
import { RulesTab } from './RulesTab';
import './proxies.css';

export function ProxiesPage() {
  const { state, navigate, intent, clearIntent } = useApp();
  const [tab, setTab] = useState<ProxiesSubTab>(
    intent.proxiesTab ?? (intent.highlightRuleIndex != null ? 'rules' : 'nodes'),
  );
  const [conflictsOnly, setConflictsOnly] = useState(false);
  const [ruleTarget, setRuleTarget] = useState(intent.highlightRuleIndex ?? null);
  const nodes = useNodes(tab === 'nodes');
  const connections = useConnections(tab);
  const { resetFilters } = nodes;

  useEffect(() => {
    const { proxiesTab, proxiesSource, highlightRuleIndex } = intent;
    if (!proxiesTab && proxiesSource === undefined && highlightRuleIndex == null) return;
    setTab(proxiesTab ?? (highlightRuleIndex != null ? 'rules' : 'nodes'));
    if (proxiesSource !== undefined) resetFilters(proxiesSource);
    if (highlightRuleIndex != null) setConflictsOnly(false);
    setRuleTarget(highlightRuleIndex ?? null);
    clearIntent();
  }, [intent, clearIntent, resetFilters]);

  const activeCount = tab === 'connections' && connections.data
    ? connections.data.items.length
    : state?.activeConnectionCount ?? 0;
  const tabs = [
    { key: 'nodes', label: '节点', count: nodes.total },
    { key: 'connections', label: '活动连接', count: activeCount },
    { key: 'rules', label: '分流规则' },
  ] as const;

  return (
    <section className="page" id="page-proxies" data-tab={tab}>
      <div className="page-head">
        <div className="head-left">
          <h1 className="page-title">代理连接</h1>
          <div className="seg-cloud" role="group" aria-label="代理连接视图">
            {tabs.map((item) => (
              <button
                type="button"
                key={item.key}
                aria-pressed={tab === item.key}
                className={tab === item.key ? 'seg-btn active' : 'seg-btn'}
                onClick={() => {
                  setTab(item.key);
                  setRuleTarget(null);
                }}
              >
                {item.label}
                {'count' in item && <span className="seg-count num">{item.count}</span>}
              </button>
            ))}
          </div>
        </div>
        <div className="head-actions">
          {tab === 'nodes' && (
            <>
              <button type="button" className="btn" onClick={() => navigate('subs')}>
                管理订阅
              </button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={nodes.testing || nodes.visible.length === 0}
                onClick={nodes.testAll}
                title={`测速当前筛选的 ${nodes.visible.length} 个节点`}
              >
                <Gauge size={16} aria-hidden />
                {nodes.progress ?? '全部测速'}
              </button>
            </>
          )}
          {tab === 'connections' && <ConnectionActions connections={connections} />}
          {tab === 'rules' && (
            <button
              type="button"
              className={conflictsOnly ? 'btn btn-soft' : 'btn'}
              onClick={() => setConflictsOnly(!conflictsOnly)}
            >
              {conflictsOnly ? '全部规则' : '仅看冲突'}
            </button>
          )}
        </div>
      </div>

      {tab === 'nodes' && <NodesTab nodes={nodes} />}
      {tab === 'connections' && <ConnectionsTab connections={connections} />}
      {tab === 'rules' && (
        <RulesTab
          connections={connections.data}
          conflictsOnly={conflictsOnly}
          highlightIndex={ruleTarget}
          clearHighlight={setRuleTarget}
        />
      )}
    </section>
  );
}
