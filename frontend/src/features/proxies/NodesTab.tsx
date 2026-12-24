import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronRight, Info, RotateCcw, RotateCw, X } from 'lucide-react';
import { nodeLabel } from '@/shared/routeEvidence';
import { useApp } from '@/app/AppContext';
import { panelApi } from '@/shared/api/client';
import type { AppRow, PanelState, ProxyProviderItem, ProxyResource } from '@/shared/api/types';
import { FlagIcon, guessRegionCode, regionLabel, type RegionCode } from '@/shared/ui/FlagsAndLogos';
import { formatLatency, latencyTone } from '@/shared/ui/format';
import { useToast } from '@/shared/ui/ToastContext';
import { NodeAssignment } from './NodeAssignment';
import { BATCH_SIZE, FilterSelect, ProxyAppIcon, SearchField } from './ProxyControls';

const RESERVED = new Set(['GLOBAL', 'DIRECT', 'REJECT', 'REJECT-DROP', 'PASS', 'COMPATIBLE']);
const SORTS = ['延迟优先', '按国家/地区', '默认'] as const;
const PINYIN = new Intl.Collator('zh-CN-u-co-pinyin', { numeric: true });
const NodeFlag = memo(FlagIcon);

interface NodeInfo {
  resource: ProxyResource;
  sources: string[];
  region: RegionCode;
  assigned: AppRow[];
  delay?: number | null;
}

function compareRegions(a: RegionCode, b: RegionCode) {
  if (a === b) return 0;
  if (a === 'OTHER') return 1;
  if (b === 'OTHER') return -1;
  return PINYIN.compare(regionLabel(a), regionLabel(b));
}

function delayRank({ delay }: NodeInfo) {
  return delay != null && Number.isFinite(delay) && delay > 0 ? delay : Infinity;
}

function timedOut(delay: NodeInfo['delay']) {
  return delay === null || (delay !== undefined && delay <= 0);
}

function delayText(delay: NodeInfo['delay']) {
  return timedOut(delay) ? '超时' : formatLatency(delay).replace(/ms$/, ' ms');
}

function providerIndex(providers: ProxyProviderItem[]) {
  const index = new Map<string, string[]>();
  for (const provider of providers) {
    for (const name of provider.nodes) {
      const names = index.get(name) ?? [];
      names.push(provider.name);
      index.set(name, names);
    }
  }
  return index;
}

export function useNodes(active: boolean) {
  const { state, intent, delayMap, mergeDelays, setStateDirect, refreshState, refreshExitIp } = useApp();
  const { showToast } = useToast();
  const [providers, setProviders] = useState<ProxyProviderItem[]>([]);
  const [providerError, setProviderError] = useState(false);
  const [providerReload, setProviderReload] = useState(0);
  const [source, setSource] = useState(intent.proxiesSource ?? '');
  const [region, setRegion] = useState<RegionCode | ''>('');
  const [query, setQuery] = useState('');
  const [sort, setSort] = useState<typeof SORTS[number]>('延迟优先');
  const [progress, setProgress] = useState<string | null>(null);
  const [testingName, setTestingName] = useState<string | null>(null);
  const [assigning, setAssigning] = useState(false);
  const assigningRef = useRef(false);
  const setAssigningState = useCallback((busy: boolean) => {
    assigningRef.current = busy;
    setAssigning(busy);
  }, []);
  const testing = progress !== null || testingName !== null;

  const hasEmbeddedRef = useRef(Boolean(state?.embedded));
  hasEmbeddedRef.current = Boolean(state?.embedded);
  const commitState = useCallback(
    (next: PanelState) => {
      setStateDirect(next);
      if (next.embedded === undefined && hasEmbeddedRef.current) {
        void refreshState();
      }
    },
    [refreshState, setStateDirect],
  );

  const resetFilters = useCallback((nextSource = '') => {
    setSource(nextSource);
    setRegion('');
    setQuery('');
  }, []);

  const resources = useMemo(
    () => (state?.resources ?? []).filter((r) => !r.group && !RESERVED.has(r.name.toUpperCase())),
    [state?.resources],
  );
  // 状态每 4 秒更新，只有节点目录变化或重新进入时才需要请求来源。
  const catalogKey = useMemo(() => JSON.stringify(resources.map((node) => node.name)), [resources]);
  const trafficSource = state?.trafficSource;
  const prevTrafficSourceRef = useRef(trafficSource);
  useEffect(() => {
    if (prevTrafficSourceRef.current !== trafficSource) {
      prevTrafficSourceRef.current = trafficSource;
      setProviders([]);
      setProviderError(false);
    }
  }, [trafficSource]);

  useEffect(() => {
    if (!active || !trafficSource) return;
    let cancelled = false;
    setProviderError(false);
    panelApi.getProxyProviders()
      .then((next) => {
        if (!cancelled) {
          setProviders(Array.isArray(next) ? next : []);
          setProviderError(false);
        }
      })
      .catch(() => {
        if (!cancelled) setProviderError(true);
      });
    return () => { cancelled = true; };
  }, [active, trafficSource, catalogKey, providerReload]);

  const retryProviders = useCallback(() => {
    setProviderReload((v) => v + 1);
  }, []);

  const membership = useMemo(() => providerIndex(providers), [providers]);
  const catalog = useMemo(() => {
    const assignments = new Map<string, AppRow[]>();
    for (const app of state?.apps ?? []) {
      if (!app.valid || !app.selected || app.system || app.app === 'system:default') continue;
      const assigned = assignments.get(app.selected) ?? [];
      assigned.push(app);
      assignments.set(app.selected, assigned);
    }
    return resources.map((resource): NodeInfo => {
      const { name, provider, providerSources } = resource;
      const sources = new Set<string>();
      if (provider) sources.add(provider);
      for (const entry of providerSources ?? []) sources.add(entry);
      for (const entry of membership.get(name) ?? []) sources.add(entry);
      const country = name.match(/(?:^|[^a-z])(HK|JP|SG|US|TW|CN|GB|UK|DE|KR|NL)(?=[^a-z]|$)/i)?.[1];
      return {
        resource,
        sources: [...sources],
        region: guessRegionCode(name, country),
        assigned: assignments.get(name) ?? [],
        // 显式 null 是最近一次测速超时，不能用旧快照里的正常延迟覆盖。
        delay: Object.hasOwn(delayMap, name) ? delayMap[name] : resource.lastDelay?.ms,
      };
    });
  }, [resources, state?.apps, membership, delayMap]);

  const sources = useMemo(() => {
    const names = new Set(providers.map((provider) => provider.name));
    for (const node of catalog) for (const name of node.sources) names.add(name);
    if (source) names.add(source);
    return [...names].sort(PINYIN.compare);
  }, [catalog, providers, source]);
  const regions = useMemo(() => {
    const codes = new Set(catalog.map((node) => node.region));
    if (region) codes.add(region);
    return [...codes].sort(compareRegions);
  }, [catalog, region]);

  const visible = useMemo(() => {
    const keyword = query.trim().toLowerCase();
    const result = catalog.filter((node) => {
      if (source && !node.sources.includes(source)) return false;
      if (region && region !== node.region) return false;
      const { name, type } = node.resource;
      return !keyword || [name, type || '未知协议', node.sources.join('、') || '未标注来源', node.region, regionLabel(node.region)]
        .some((field) => field.toLowerCase().includes(keyword));
    });
    if (sort !== '默认') {
      result.sort((a, b) => {
        const country = sort === '按国家/地区' ? compareRegions(a.region, b.region) : 0;
        if (country) return country;
        const left = delayRank(a);
        const right = delayRank(b);
        return left === right ? 0 : left - right;
      });
    }
    return result;
  }, [catalog, source, region, query, sort]);

  async function testOne(name: string) {
    if (testing) return;
    setTestingName(name);
    try {
      const { delay } = await panelApi.testNodeDelay(name);
      mergeDelays({ [name]: delay > 0 ? delay : null });
      showToast(`${nodeLabel(name, resources.find(node => node.name === name)?.provider)} · ${delayText(delay)}`);
    } catch (err) {
      const isTimeout = err instanceof Error && /超时|不可达|timeout/i.test(err.message);
      if (isTimeout) {
        mergeDelays({ [name]: null });
      } else {
        void refreshState();
      }
      showToast(err instanceof Error ? err.message : '节点测速失败');
    } finally {
      setTestingName(null);
    }
  }

  async function testAll() {
    if (testing || !trafficSource || !visible.length) return;
    // 固定点击时的筛选结果，后续延迟回填导致的排序变化不影响分批。
    const names = visible.map((node) => node.resource.name);
    let completed = 0;
    let failed = 0;
    try {
      while (completed < names.length) {
        setProgress(`测速中 ${completed}/${names.length}`);
        const batch = names.slice(completed, completed + BATCH_SIZE);
        const { delays } = await panelApi.testNodesDelay(batch, trafficSource);
        mergeDelays(delays);
        failed += batch.filter((name) => (delays[name] ?? 0) <= 0).length;
        completed += batch.length;
      }
      showToast(`已测速 ${completed} 个节点${failed ? `，其中 ${failed} 个超时或不可达` : ''}`);
    } catch (err) {
      showToast(`已测速 ${completed}/${names.length} · ${err instanceof Error ? err.message : '批量测速失败'}`);
      void refreshState();
    } finally {
      setProgress(null);
    }
  }

  async function undoLast() {
    const expected = state?.undoChanges;
    if (!state?.canUndo || !expected?.length) return;
    if (assigningRef.current) {
      showToast('请等待当前操作完成后再撤回');
      return;
    }
    setAssigningState(true);
    try {
      const reverted = await panelApi.undo(expected);
      commitState(reverted);
      const unconfirmed = expected.filter(
        (c) => !reverted.apps.some((row) => row.app === c.app && row.selected === c.to),
      );
      if (unconfirmed.length > 0) {
        showToast(
          `未能确认「${unconfirmed.map((c) => c.label || c.app).join('、')}」的撤回结果，正在刷新`,
        );
        void refreshState();
        return;
      }
      if (
        expected.some(
          (c) =>
            c.app === 'system:default' ||
            reverted.apps.some((a) => a.app === c.app && a.system),
        )
      ) {
        void refreshExitIp('system');
      }
      showToast(
        expected.length === 1
          ? `已撤销「${expected[0].label || expected[0].app}」的节点切换`
          : `已撤销上次 ${expected.length} 项节点切换`,
      );
    } catch (err) {
      showToast(err instanceof Error ? err.message : '撤销失败');
      void refreshState();
    } finally {
      setAssigningState(false);
    }
  }

  return {
    total: catalog.length, visible, sources, regions,
    providerError, retryProviders,
    source, setSource, region, setRegion, sort, setSort, query, setQuery, resetFilters,
    assigning, setAssigning: setAssigningState, assigningRef, undoLast,
    testing, progress, testingName, testOne, testAll,
  };
}

type Nodes = ReturnType<typeof useNodes>;

function NodeDetails({ node, nodes, onClose }: { node: NodeInfo; nodes: Nodes; onClose: () => void }) {
  const { resource, delay, sources } = node;
  const details = [
    ['来源', sources.join('、') || '未标注来源'],
    ['协议', resource.type || '未知'],
    ['UDP', resource.udp === undefined ? '未知' : resource.udp ? '支持' : '不支持'],
  ];
  return (
    <aside className="card node-inspector" aria-label="节点详情">
      <div className="node-heading">
        <h3>节点详情</h3>
        <button type="button" className="node-close" aria-label="关闭节点详情" onClick={onClose}>
          <X size={17} aria-hidden />
        </button>
      </div>
      <div className="node-identity">
        <NodeFlag code={node.region} />
        <b className="selectable ellipsis" title={resource.name}>{nodeLabel(resource.name, resource.scopeLabel ?? resource.provider)}</b>
      </div>
      <dl className="node-details">
        {details.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd className="selectable ellipsis" title={value}>{value}</dd>
          </div>
        ))}
        <div>
          <dt>节点延迟</dt>
          <dd>
            <button
              type="button"
              className="node-retest"
              title={`重新测速「${resource.name}」`}
              disabled={nodes.testing}
              onClick={() => void nodes.testOne(resource.name)}
            >
              {nodes.testingName === resource.name ? '测速中' : delayText(delay)}
              <RotateCw size={13} aria-hidden />
            </button>
          </dd>
        </div>
      </dl>
      <div className="node-divider" />
      <NodeAssignment
        name={resource.name}
        pending={nodes.assigning}
        setPending={nodes.setAssigning}
        busyRef={nodes.assigningRef}
      />
    </aside>
  );
}

function NodeFilters({ nodes }: { nodes: Nodes }) {
  return (
    <div className="card node-filters">
      <FilterSelect label="来源筛选" value={nodes.source} onChange={nodes.setSource}>
        <option value="">全部来源</option>
        {nodes.sources.map((source) => <option key={source} value={source}>{source}</option>)}
      </FilterSelect>
      {nodes.source && (
        <button
          type="button"
          className="btn-ghost"
          aria-label="清除来源筛选"
          title={`清除来源筛选「${nodes.source}」`}
          onClick={() => nodes.setSource('')}
        >
          <X size={14} />
        </button>
      )}
      <FilterSelect
        label="地区筛选"
        value={nodes.region}
        onChange={(value) => nodes.setRegion(value as RegionCode | '')}
      >
        <option value="">全部地区</option>
        {nodes.regions.map((code) => <option key={code} value={code}>{regionLabel(code)}</option>)}
      </FilterSelect>
      <div className="sort-seg" role="group" aria-label="节点排序">
        {SORTS.map((sort) => (
          <button
            key={sort}
            type="button"
            className={nodes.sort === sort ? 'active' : ''}
            aria-pressed={nodes.sort === sort}
            onClick={() => nodes.setSort(sort)}
          >
            {sort}
          </button>
        ))}
      </div>
      <SearchField
        label="搜索节点、协议、来源或地区"
        placeholder="搜索节点、协议或地区"
        value={nodes.query}
        onChange={nodes.setQuery}
      />
    </div>
  );
}

export function NodesTab({ nodes }: { nodes: Nodes }) {
  const { navigate, state, loading } = useApp();
  const [selectedName, setSelectedName] = useState<string>();
  const [collapsed, setCollapsed] = useState(false);
  const pool = useRef<HTMLDivElement>(null);
  const selected = nodes.visible.find((node) => node.resource.name === selectedName) ?? nodes.visible[0];
  const currentName = selected?.resource.name;
  // 用节点名固定当前详情，避免测速回填或定时刷新后跟着排序跳动。
  useEffect(() => {
    if (currentName !== undefined) setSelectedName(currentName);
  }, [currentName]);

  function selectNode(name: string) {
    setSelectedName(name);
    setCollapsed(false);
    requestAnimationFrame(() => {
      const inspector = pool.current?.querySelector('aside');
      if (inspector && pool.current && getComputedStyle(pool.current).flexDirection === 'column') {
        inspector.scrollIntoView({ block: 'nearest' });
      }
    });
  }

  if (!state) {
    return (
      <div className="card empty-state">
        {loading ? '正在读取节点…' : '暂未读取到代理节点'}
      </div>
    );
  }
  if (!nodes.total) {
    return (
      <div className="card empty-state">
        暂无代理节点
        <button type="button" className="btn btn-primary" onClick={() => navigate('subs')}>
          前往订阅导入节点 ›
        </button>
      </div>
    );
  }

  const available = nodes.visible.filter(({ delay, resource }) =>
    delay === undefined ? resource.alive : delay !== null && delay > 0,
  ).length;

  return (
    <>
      <NodeFilters nodes={nodes} />
      {nodes.providerError && (
        <div className="route-alert" role="alert">
          <span>暂时无法读取订阅来源列表，已保留当前节点。</span>
          <button type="button" className="btn-ghost" onClick={nodes.retryProviders}>重试</button>
        </div>
      )}
      {!selected ? (
        <div className="card empty-state">
          没有符合筛选条件的节点
          <button type="button" className="btn btn-soft" onClick={() => nodes.resetFilters()}>清除筛选</button>
        </div>
      ) : (
        <div className="node-pool" ref={pool}>
          <div className="card node-list" aria-label="节点列表" role="group">
            <div className="node-line node-list-head">
              <span>节点名称</span><span className="node-type">协议</span><span>延迟</span><span>已分配</span>
            </div>
            {nodes.visible.map(({ resource, region, delay, assigned, sources }) => {
              const { name } = resource;
              const tone = timedOut(delay) ? 'bad' : latencyTone(delay);
              const first = assigned[0];
              const assignment = assigned.map((app) => app.label).join('、') || '未分配';
              const active = !collapsed && currentName === name;
              return (
                <div key={name} className={active ? 'node-line active' : 'node-line'}>
                  <button
                    className="node-pick"
                    type="button"
                    title={`${name} · ${resource.type || '未知协议'} · ${sources.join('、') || '未标注来源'} · ${assignment}`}
                    aria-pressed={active}
                    onClick={() => selectNode(name)}
                  >
                    <NodeFlag code={region} />
                    <b className="ellipsis">{nodeLabel(name, resource.scopeLabel ?? resource.provider)}</b>
                  </button>
                  <span className="node-type ellipsis" title={resource.type}>{resource.type || '未知'}</span>
                  <button
                    type="button"
                    className={`pill-${tone} node-delay`}
                    title={`单独测速「${name}」`}
                    disabled={nodes.testing}
                    onClick={() => void nodes.testOne(name)}
                  >
                    {nodes.testingName === name ? '测速中' : delayText(delay)}
                  </button>
                  <span className="node-assigned" title={assignment}>
                    {first ? <ProxyAppIcon id={first.app} name={first.label} /> : '—'}
                    {assigned.length > 1 && <small>+{assigned.length - 1}</small>}
                    <ChevronRight size={14} aria-hidden />
                  </span>
                </div>
              );
            })}
          </div>
          {!collapsed && (
            <NodeDetails
              key={currentName}
              node={selected}
              nodes={nodes}
              onClose={() => setCollapsed(true)}
            />
          )}
        </div>
      )}
      <footer className="node-footer">
        <span><Info size={14} aria-hidden />选择左侧节点，查看详情或分配给应用。</span>
        <div className="node-footer-meta">
          {state.canUndo && state.undoChanges.length > 0 && (
            <button
              type="button"
              className="btn-ghost"
              disabled={nodes.assigning}
              title={state.undoChanges.map((c) => `${c.label || c.app}: ${c.from} → ${c.to}`).join('；')}
              onClick={() => void nodes.undoLast()}
            >
              <RotateCcw size={13} aria-hidden />
              {nodes.assigning ? '撤回中…' : '撤回上次切换'}
            </button>
          )}
          <span>共 {nodes.visible.length} 个节点 · {available} 个可用</span>
        </div>
      </footer>
    </>
  );
}
