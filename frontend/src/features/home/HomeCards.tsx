import { useState, useEffect, useRef, type ReactNode } from 'react';
import {
  Activity,
  ArrowDown,
  ArrowUp,
  CalendarDays,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Cloud,
  RefreshCw,
  Terminal,
  type LucideIcon,
} from 'lucide-react';
import { useApp } from '@/app/AppContext';
import { useToast } from '@/shared/ui/ToastContext';
import {
  buildTerminalProxyCommand,
  copyText,
  formatSpeed,
  formatBytes,
  formatExpireInfo,
} from '@/shared/ui/format';
import { calcQuotaGauge } from '../subs/subUtils';
import { TrafficChart } from './TrafficChart';

interface CardProps {
  icon: LucideIcon;
  title: string;
  action?: string;
  onAction?: () => void;
  children: ReactNode;
  bodyClass?: string;
}
export function HomeCard({
  icon: Icon,
  title,
  action,
  onAction,
  children,
  bodyClass = '',
}: CardProps) {
  return (
    <article className="home-card">
      <div className="home-line topline">
        <div className="home-line card-caption">
          <span className="glyph">
            <Icon size={21} />
          </span>
          <h3 className="cut" title={title}>
            {title}
          </h3>
        </div>
        {action && (
          <button type="button" className="link" onClick={onAction}>
            {action}
            <ChevronRight size={15} />
          </button>
        )}
      </div>
      <div className={'inside ' + bodyClass}>{children}</div>
    </article>
  );
}

function updatedAt(stamp: string | null | undefined) {
  if (!stamp) return '未更新';
  const date = new Date(stamp);
  if (!Number.isFinite(date.getTime()) || date.getFullYear() < 1970) return '未更新';
  const day =
    date.toDateString() === new Date().toDateString() ? '今天' : formatExpireInfo(stamp).dateText;
  return day + ' ' + date.toTimeString().slice(0, 5);
}

export function SubscriptionCard({ provider, ambiguous }: { provider?: string; ambiguous?: boolean }) {
  const { subscriptions, navigate } = useApp();
  const sub = ambiguous ? undefined : provider
    ? subscriptions.find((s) => s.enabled && s.name === provider)
    : subscriptions.find((s) => s.enabled) ?? subscriptions[0];
  const unknown = ambiguous || (provider && !sub);
  const quota = calcQuotaGauge(sub?.subscriptionInfo);
  const [total, unit] = formatBytes(quota?.total).split(' ');
  const factor = 1024 ** ['B', 'KB', 'MB', 'GB', 'TB'].indexOf(unit);
  const ratio = quota ? (100 * quota.used) / quota.total : 0;
  return (
    <HomeCard
      title={sub?.name || '订阅'}
      icon={Cloud}
      action="管理订阅"
      onAction={() => navigate('subs')}
      bodyClass="subscription-body"
    >
      {quota ? (
        <div>
          <div className="home-line">
            <div className="numline">
              <span className="big">
                {Number((quota.used / factor).toFixed(2))}
                <span className="unit">
                  / {Number(total)} {unit}
                </span>
              </span>
              <span className="mut">已用</span>
            </div>
            <span className="amount">{Number(ratio.toFixed(1))}%</span>
          </div>
          <div
            className="track"
            role="progressbar"
            aria-label="已用流量"
            aria-valuenow={Math.min(100, ratio)}
          >
            <i style={{ width: Math.min(100, ratio) + '%' }} />
          </div>
        </div>
      ) : (
        <div className="no-quota">
          <strong>{unknown ? '订阅来源待确认' : sub ? (sub.enabled ? '暂无流量信息' : '订阅已停用') : '尚未添加订阅'}</strong>
          {!sub && !unknown && (
            <button type="button" className="link" onClick={() => navigate('subs')}>
              前往添加
              <ChevronRight size={15} />
            </button>
          )}
        </div>
      )}
      {sub && (
        <div className="pairlist">
          <div className="home-line pair">
            <span className="home-line mut">
              <RefreshCw size={16} />
              最近更新
            </span>
            {updatedAt(sub.updatedAt)}
          </div>
          <div className="home-line pair">
            <span className="home-line mut">
              <CalendarDays size={16} />
              到期时间
            </span>
            {formatExpireInfo(sub.subscriptionInfo?.expire).dateText}
          </div>
        </div>
      )}
    </HomeCard>
  );
}

function dashboardSpeed(value: number) {
  // Keep fractional MB/s readable alongside the download rate, without rounding small transfers to zero.
  if (value >= 0.1 * 1024 ** 2 && value < 1024 ** 2)
    return (value / 1024 ** 2).toFixed(2) + ' MB/s';
  return formatSpeed(value);
}

function Speed({ value, up = false }: { value: number; up?: boolean }) {
  const [speed, unit] = dashboardSpeed(value).split(' ');
  return (
    <span className="home-line speed" aria-label={(up ? '上传' : '下载') + dashboardSpeed(value)}>
      {up ? <ArrowUp size={16} className="up" /> : <ArrowDown size={16} className="down" />}
      <b>
        {speed}
        <span className="sp">{unit}</span>
      </b>
    </span>
  );
}

export function TrafficBar({ mixedPort }: { mixedPort: number }) {
  const { traffic, trafficHistory, state, navigate } = useApp();
  const { showToast } = useToast();
  const [minutes, setMinutes] = useState(10);
  const panel = useRef<HTMLDialogElement>(null);
  const current = state?.activeConnectionCount ?? traffic.active;
  const showConnections = () => navigate('proxies', { proxiesTab: 'connections' });
  const copy = async () => {
    const ok = await copyText(buildTerminalProxyCommand(mixedPort));
    showToast(ok ? `已复制终端代理命令（127.0.0.1:${mixedPort}）` : '复制失败，请检查剪贴板权限');
  };
  useEffect(() => {
    const dialog = panel.current;
    return () => dialog?.close();
  }, []);
  const metrics = [
    ['下载速度', dashboardSpeed(traffic.downSpeed)],
    ['上传速度', dashboardSpeed(traffic.upSpeed)],
    ['本次会话', formatBytes(traffic.downloadTotal + traffic.uploadTotal)],
    ['活动连接', current + ' 条'],
  ];
  return (
    <>
      <footer className="home-line strip">
        <div className="home-line rates">
          <span className="home-line traffic-label">
            <Activity size={18} />
            实时流量
          </span>
          <i className="rulev" />
          <Speed value={traffic.downSpeed} />
          <Speed up value={traffic.upSpeed} />
        </div>
        <div className="home-line tools">
          <button type="button" className="mut" onClick={showConnections}>
            {`${current} 条活动连接`}
          </button>
          <i className="rulev" />
          <button type="button" className="link" onClick={() => panel.current?.showModal()}>
            展开图表
            <ChevronUp size={14} />
          </button>
        </div>
      </footer>
      <dialog
        ref={panel}
        className="speedbox"
        aria-label="实时流量"
        onClick={(event) => {
          if (event.target === panel.current) panel.current.close();
        }}
      >
        <div className="speed-content">
          <div className="home-line">
            <h3 className="home-line">
              <span className="glyph">
                <Activity size={18} />
              </span>
              实时流量
            </h3>
            <div className="home-line tools">
              <select
                aria-label="流量时段"
                value={minutes}
                onChange={(e) => setMinutes(Number(e.target.value))}
              >
                {[1, 5, 10].map((n) => (
                  <option key={n} value={n}>
                    最近 {n} 分钟
                  </option>
                ))}
              </select>
              <button className="link" onClick={() => panel.current?.close()}>
                收起
                <ChevronDown size={14} />
              </button>
            </div>
          </div>
          <div className="metrics">
            {metrics.map(([name, value], i) => (
              <div key={name}>
                <span className="home-line mut">
                  {i === 0 ? (
                    <ArrowDown size={15} className="down" />
                  ) : i === 1 ? (
                    <ArrowUp size={15} className="up" />
                  ) : null}
                  {name}
                </span>
                <strong>
                  {value.split(' ')[0]}
                  <span className="sp">{value.split(' ')[1]}</span>
                </strong>
              </div>
            ))}
          </div>
          <TrafficChart history={trafficHistory} minutes={minutes} />
          <div className="home-line traffic-actions">
            <div className="home-line tools">
              <span className="mut">混合端口 {mixedPort}</span>
              <button type="button" className="link" onClick={copy}>
                <Terminal size={15} />
                复制终端命令
              </button>
            </div>
            <button type="button" className="link" onClick={showConnections}>
              查看活动连接
              <ChevronRight size={14} />
            </button>
          </div>
        </div>
      </dialog>
    </>
  );
}
