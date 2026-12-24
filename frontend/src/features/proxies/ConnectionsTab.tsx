import { useEffect, useMemo, useState } from 'react';
import { useApp, type ProxiesSubTab } from '@/app/AppContext';
import { nodeLabels, runtimeUnavailable } from '@/shared/routeEvidence';
import { panelApi } from '@/shared/api/client';
import type { ActiveConnectionItem, ConnectionsResponse } from '@/shared/api/types';
import { formatBytes } from '@/shared/ui/format';
import { Modal } from '@/shared/ui/Modal';
import { useToast } from '@/shared/ui/ToastContext';
import { AppLabel, BATCH_SIZE, FilterSelect, SearchField } from './ProxyControls';

const POLL_MS = 5000;
const ROW_BATCH = 100;

export function useConnections(tab: ProxiesSubTab) {
  const { state, refreshState } = useApp();
  const { showToast } = useToast();
  const [snapshot, setSnapshot] = useState<ConnectionsResponse | null>(null);
  const [error, setError] = useState('');
  const [paused, setPaused] = useState(false);
  const [closing, setClosing] = useState(false);
  const [reload, setReload] = useState(0);
  const source = runtimeUnavailable(state) ? undefined : state?.trafficSource;
  const data = source && snapshot && snapshot.source === source ? snapshot : null;
  const frozen = tab === 'connections' && paused && data !== null;
  const poll = tab === 'connections' && !paused;

  useEffect(() => {
    if (tab === 'nodes' || !source || closing || frozen) return;
    let cancelled = false;
    let timer: number | undefined;
    async function read() {
      try {
        const next = await panelApi.getConnections();
        if (cancelled) return;
        if (next.source !== source) {
          void refreshState();
          setError('接入方式已变化，请重新读取连接');
          return;
        }
        setSnapshot(next);
        setError('');
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : '读取活动连接失败');
      } finally {
        // 规则页只取一次抢先证据。活动连接按上次请求结束时间刷新，避免慢请求重叠。
        if (!cancelled && poll) timer = window.setTimeout(tick, POLL_MS);
      }
    }
    function tick() {
      if (document.visibilityState === 'hidden') timer = window.setTimeout(tick, POLL_MS);
      else void read();
    }
    void read();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [source, tab, frozen, poll, closing, reload, refreshState]);

  function retry(alsoRefreshState = false) {
    setSnapshot(null);
    setError('');
    if (alsoRefreshState) void refreshState();
    setReload((value) => value + 1);
  }

  async function disconnect(target: ConnectionsResponse, items: ActiveConnectionItem[]) {
    if (closing || !items.length) return;
    if (target.source !== source) {
      showToast('接入方式已变化，请刷新后重新选择连接');
      retry();
      return;
    }
    setClosing(true);
    let closed = 0;
    let failed = 0;
    let gone = 0;
    try {
      for (let i = 0; i < items.length; i += BATCH_SIZE) {
        const batch = items.slice(i, i + BATCH_SIZE).map(({ id, start }) => ({ id, start }));
        const res = await panelApi.closeActiveConnections(target.source, batch);
        closed += res.closed;
        failed += res.failed;
        gone += res.gone;
      }
      const summary = [`已断开 ${closed} 条连接`];
      if (gone) summary.push(`${gone} 条已结束或身份未确认`);
      if (failed) summary.push(`${failed} 条失败`);
      showToast(summary.join('，'));
    } catch (err) {
      showToast(`已断开 ${closed} 条连接 · ${err instanceof Error ? err.message : '断开失败'}`);
    } finally {
      // 即使已暂停也回读一次，且不恢复周期刷新。
      retry();
      setClosing(false);
      void refreshState();
    }
  }

  return { data, error, paused, setPaused, closing, disconnect, retry };
}

interface ConnectionsProps {
  connections: ReturnType<typeof useConnections>;
}

export function ConnectionActions({ connections }: ConnectionsProps) {
  const { data, paused, setPaused, closing, disconnect } = connections;
  const [target, setTarget] = useState<ConnectionsResponse | null>(null);
  return (
    <>
      <button type="button" className="btn" onClick={() => setPaused(!paused)}>
        {paused ? '继续刷新' : '暂停刷新'}
      </button>
      <button
        type="button"
        className="btn btn-danger-soft"
        disabled={!data?.items.length || closing}
        onClick={() => setTarget(data)}
      >
        {closing ? '断开中…' : '断开全部'}
      </button>
      {target && (
        <Modal
          open
          title="断开全部活动连接"
          onClose={() => setTarget(null)}
          footer={(
            <>
              <button type="button" className="btn" onClick={() => setTarget(null)}>取消</button>
              <button
                type="button"
                className="btn btn-danger-soft"
                onClick={() => {
                  setTarget(null);
                  void disconnect(target, target.items);
                }}
              >
                确认断开
              </button>
            </>
          )}
        >
          <p>将断开这次快照中的全部 {target.items.length} 条连接，包括筛选隐藏和尚未展开的连接。正在进行的传输可能中断。</p>
        </Modal>
      )}
    </>
  );
}

function destination({ host, destinationIP, port }: ActiveConnectionItem) {
  const address = host || destinationIP;
  if (!address) return '未知主机';
  if (!port) return address;
  return address.includes(':') && !address.startsWith('[') ? `[${address}]:${port}` : `${address}:${port}`;
}

export function ConnectionsTab({ connections }: ConnectionsProps) {
  const { navigate, state, loading } = useApp();
  const { data, closing, disconnect, error, retry } = connections;
  const [appId, setAppId] = useState('');
  const [query, setQuery] = useState('');
  const [selection, setSelection] = useState<{
    snapshot: ConnectionsResponse;
    items: ActiveConnectionItem[];
    criterion: string;
  } | null>(null);
  const [limit, setLimit] = useState(ROW_BATCH);
  const labelNode = useMemo(() => nodeLabels(state?.resources), [state?.resources]);
  useEffect(() => setLimit(ROW_BATCH), [appId, query, data?.source]);
  const labels = useMemo(() => new Map(data?.apps.map((app) => [app.id, app.label])), [data]);
  const validAppFilter = !appId.startsWith('app:') || !data || data.apps.some((app) => app.id === appId.slice(4));
  const effectiveAppId = validAppFilter ? appId : '';
  useEffect(() => {
    if (!validAppFilter) setAppId('');
  }, [validAppFilter]);
  const visible = useMemo(() => {
    const keyword = query.trim().toLowerCase();
    return data?.items.filter((item) => {
      if (effectiveAppId === 'unassigned' && item.app !== null) return false;
      if (effectiveAppId.startsWith('app:') && item.app !== effectiveAppId.slice(4)) return false;
      return !keyword || [destination(item), item.destinationIP, ...item.chains.map(labelNode)]
        .some((value) => value.toLowerCase().includes(keyword));
    }) ?? [];
  }, [data, effectiveAppId, query, labelNode]);

  function showRule(index: number) {
    navigate('proxies', { proxiesTab: 'rules', highlightRuleIndex: index });
  }

  if (!state) {
    return (
      <div className="card empty-state">
        {loading ? '正在读取活动连接…' : '暂未读取到活动连接'}
      </div>
    );
  }

  return (
    <>
      <div>
        <div className="toolbar-card proxy-tools">
          <FilterSelect label="应用筛选" value={effectiveAppId} onChange={setAppId}>
            <option value="">全部应用</option>
            {data?.apps.map((app) => <option key={app.id} value={`app:${app.id}`}>{app.label}</option>)}
            <option value="unassigned">未归属应用</option>
          </FilterSelect>
          <SearchField label="搜索目标主机或节点" value={query} onChange={setQuery} />
          {data && (effectiveAppId || query.trim()) && (
            <button type="button" className="btn btn-danger-soft" disabled={closing || !visible.length}
              onClick={() => {
                const app = effectiveAppId === 'unassigned' ? '未归属应用' : labels.get(effectiveAppId.slice(4));
                setSelection({ snapshot: data, items: visible, criterion: [app, query.trim()].filter(Boolean).join(' · ') });
              }}
            >断开筛选结果（{visible.length}）</button>
          )}
        </div>
      </div>
      {selection && (
        <Modal open title="断开筛选结果" onClose={() => setSelection(null)}
          footer={<>
            <button type="button" className="btn" onClick={() => setSelection(null)}>取消</button>
            <button type="button" className="btn btn-danger-soft"
              disabled={closing || selection.snapshot.source !== data?.source}
              onClick={() => {
                setSelection(null);
                void disconnect(selection.snapshot, selection.items);
              }}>确认断开</button>
          </>}
        >
          <p>筛选条件「{selection.criterion}」共 {selection.items.length} 条连接，含尚未展开的结果。只断开预览时已存在且身份仍匹配的连接。</p>
          {selection.snapshot.source !== data?.source && <p role="alert">来源已变化，请重新选择。</p>}
          {selection.items.slice(0, 20).map((item, index) => (
            <div className="field-hint selectable" key={index}>
              {labels.get(item.app ?? '') || '未归属应用'} · {destination(item)} · {item.start || '建立时间未知，将跳过'}
            </div>
          ))}
          {selection.items.length > 20 && <p>另有 {selection.items.length - 20} 条符合条件的连接。</p>}
        </Modal>
      )}
      {error && (
        <div className="route-alert" role="alert">
          {error}
          <button type="button" className="btn-ghost" onClick={() => retry(true)}>重试</button>
        </div>
      )}
      <div>
        <div className="table-card">
          <div className="t-row t-head conn-cols">
            <span>应用</span><span>目标主机</span><span>链路 / 出口节点</span><span>流量</span><span>操作</span>
          </div>
          {data && visible.slice(0, limit).map((item) => {
            const app = item.app ? labels.get(item.app) || item.app : item.process || '未归属应用';
            const host = destination(item);
            // Mihomo 从最终出口向上记录链路，展示时按应用到出口的方向读取。
            const chain = [...item.chains].reverse().map(labelNode).join(' → ') || '—';
            const conflict = item.preemptedBy;
            return (
              <div
                key={`${item.id}:${item.start}`}
                className={conflict ? 't-row conn-cols err-row' : 't-row conn-cols'}
                onClick={conflict ? () => showRule(conflict.index) : undefined}
              >
                <AppLabel id={item.app} name={app} />
                <span className="mono ellipsis selectable" title={host}>{host}</span>
                <div className="ellipsis">
                  <div className="ellipsis" title={chain}>{chain}</div>
                  {conflict && (
                    <button
                      type="button"
                      className="pill-bad ms-btn"
                      title={`查看规则 #${conflict.index}`}
                      onClick={(event) => {
                        event.stopPropagation();
                        showRule(conflict.index);
                      }}
                    >
                      被规则 #{conflict.index} 抢先
                    </button>
                  )}
                </div>
                <div className="num">
                  <div title="上传">↑ {item.upload == null ? '—' : formatBytes(item.upload)}</div>
                  <div title="下载">↓ {item.download == null ? '—' : formatBytes(item.download)}</div>
                </div>
                <button
                  type="button"
                  className="btn-ghost btn-danger-soft"
                  disabled={closing}
                  title={`断开与 ${host} 的连接`}
                  onClick={(event) => {
                    event.stopPropagation();
                    void disconnect(data, [item]);
                  }}
                >
                  断开
                </button>
              </div>
            );
          })}
          {visible.length > limit && (
            <div className="empty-state">
              <button type="button" className="btn btn-soft" onClick={() => setLimit(n => n + ROW_BATCH)}>
                继续显示 {Math.min(ROW_BATCH, visible.length - limit)} 条（已显示 {limit} / {visible.length}）
              </button>
            </div>
          )}
          {visible.length === 0 && !error && (
            <div className="empty-state">
              {runtimeUnavailable(state) ? '内核未连接' : !data ? '正在读取活动连接…' : data.items.length ? '没有符合筛选条件的连接' : '暂无活动连接'}
              {data && data.items.length > 0 && (effectiveAppId || query.trim()) && (
                <button
                  type="button"
                  className="btn btn-soft"
                  onClick={() => {
                    setAppId('');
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
