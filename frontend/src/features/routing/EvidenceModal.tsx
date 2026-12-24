import { useEffect } from 'react';
import { useApp } from '@/app/AppContext';
import { apiPost } from '@/shared/api/client';
import type { AppSample } from '@/shared/api/types';
import { nodeLabel, routeVerdict, sampleAge } from '@/shared/routeEvidence';
import { Modal } from '@/shared/ui/Modal';

function Flow({ sample }: { sample: AppSample }) {
  const name = sample.process || sample.processPath?.split('/').pop() || '未提供进程名';
  const rule = sample.ruleIndex ?? sample.preemptedBy?.index;
  const chain = [...sample.chains].reverse().map(n => nodeLabel(n, n === sample.node ? sample.provider : undefined));
  return (
    <div className="scene-item">
      <div className="scene-info">
        <div className="scene-name">
          {sample.processRole || '进程'} · {name} · {sample.status}
        </div>
        <div className="field-hint selectable" style={{ overflowWrap: 'anywhere' }}>
          {new Date(sample.start).toLocaleString('zh-CN', { hour12: false })} · {sample.network.toUpperCase()} · {sample.destination || '目标未知'}
          {sample.processPath && <div>{sample.processPath}</div>}
          <div>规则 {rule ? '#' + rule : ''} {[sample.rule, sample.rulePayload].filter(Boolean).join(' · ') || '未记录'}</div>
          <div>策略链 {chain.join(' → ') || '未记录'}</div>
          {sample.providerUncertain ? '来源待确认' : sample.provider && '订阅来源 ' + sample.provider}
          {sample.note && <div>{sample.note}</div>}
        </div>
      </div>
    </div>
  );
}

export function EvidenceModal({ app, onClose }: { app: string; onClose: () => void }) {
  const { state, navigate, refreshState, error } = useApp();
  const row = state?.apps.find(r => r.app === app);
  const source = state?.trafficSource;
  const processes = row?.processSamples ?? [];
  const recent = (row?.samples ?? []).filter(s => !processes.some(p => p.id === s.id && p.start === s.start));

  useEffect(() => {
    if (!source) return;
    void apiPost('/api/watch', { active: true, source }).catch(() => {});
    void refreshState();
  }, [source, refreshState]);

  return (
    <Modal open title={(row?.label || app) + ' · 新连接证据'} onClose={onClose}
      footer={<>
        <button type="button" className="btn" onClick={() => {
          onClose();
          navigate('nettest', { nettestChannel: 'system', fromPage: 'routing' });
        }}>测面板出口</button>
        <button type="button" className="btn btn-primary" onClick={() => void refreshState()}>刷新证据</button>
      </>}>
      <div className="field-hint">
        {state?.mock ? '模拟演示 · ' : ''}
        {error ? '读取失败，以下为上次快照' : row ? routeVerdict(row) : '已移除'}
        {row?.observedSince && ' · 观测起点 ' + new Date(row.observedSince).toLocaleString('zh-CN', { hour12: false })}
        <div>仅展示可归属的新连接，每个进程保留最新一条。面板出口 IP 仅代表面板自己的请求。</div>
      </div>
      {!row?.valid ? <div className="empty-state">{row?.reason || '应用未绑定'}</div> :
        processes.length + recent.length === 0 ?
          <div className="empty-state">本次尚无样本。请在「{row.label}」发起一次新请求，等待刷新。短连接可能未被捕获。</div> :
          <>
            <div className="field-label">最后新连接 · {sampleAge(row.evidence?.start)}</div>
            <div className="scene-list">
              {processes.map(s => <Flow key={s.id + s.start} sample={s} />)}
              {recent.length > 0 && <details>
                <summary>更多近期样本（{recent.length}）</summary>
                {recent.map(s => <Flow key={s.id + s.start} sample={s} />)}
              </details>}
            </div>
          </>}
      {!!row?.staleCount && <div className="field-hint">另有 {row.staleCount} 条切换前连接，已从新样本排除。</div>}
    </Modal>
  );
}
