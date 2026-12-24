import { useId } from 'react';
import type { TrafficPoint } from '@/app/AppContext';
import { formatSpeed } from '@/shared/ui/format';

function curve(points: [number, number][]) {
  let d = '';
  for (const [i, [x, y]] of points.entries()) {
    if (!i) {
      d = `M${x} ${y}`;
      continue;
    }
    const [prevX, prevY] = points[i - 1],
      mid = (prevX + x) / 2;
    d += ` C${mid} ${prevY} ${mid} ${y} ${x} ${y}`;
  }
  return d;
}

export function TrafficChart({ history, minutes }: { history: TrafficPoint[]; minutes: number }) {
  const id = useId().replace(/:/g, '');
  const end = history.at(-1)?.at ?? Date.now(),
    duration = minutes * 60000;
  const start = end - duration;
  const samples = history.filter((p) => p.at >= start);
  const max = Math.max(1024, ...samples.map((p) => Math.max(p.down, p.up)));
  const ceiling = 2 ** Math.ceil(Math.log2(max));
  const x = (t: number) => 76 + (710 * (t - start)) / duration;
  return (
    <svg
      viewBox="0 0 810 178"
      role="img"
      aria-label={`最近 ${minutes} 分钟流量趋势`}
      className="home-chart"
    >
      {[0, 0.5, 1].map((level) => (
        <g key={level} transform={`translate(0 ${10 + level * 136})`}>
          <text y={4}>
            {level === 1 ? '0' : formatSpeed(ceiling * (1 - level)).replace(/\.0+ /, ' ')}
          </text>
          <path d="M76 0H786" stroke="var(--ln)" strokeDasharray="4 4" />
        </g>
      ))}
      {[0, 1, 2, 3, 4, 5].map((i) => {
        const time = start + (duration * i) / 5;
        return (
          <text key={i} x={x(time)} y="168" textAnchor="middle">
            {new Date(time).toTimeString().slice(0, minutes === 1 ? 8 : 5)}
          </text>
        );
      })}
      {(['down', 'up'] as const).map((key) => {
        const color = key === 'down' ? 'var(--chart-down)' : '#ed975a';
        const points = samples.map((p): [number, number] => [
          x(p.at),
          146 - (p[key] * 136) / ceiling,
        ]);
        const last = points.at(-1);
        if (!last) return null;
        const d = curve(points);
        return (
          <g key={key}>
            <defs>
              <linearGradient id={id + key} x1="0" y1="0" x2="0" y2="1">
                <stop stopColor={color} stopOpacity=".26" />
                <stop offset="1" stopColor={color} stopOpacity=".015" />
              </linearGradient>
            </defs>
            <path d={`${d}V146H${points[0][0]}Z`} fill={`url(#${id + key})`} />
            <path d={d} fill="none" stroke={color} strokeWidth="2.2" />
            <circle
              cx={last[0]}
              cy={last[1]}
              r={4}
              fill={color}
              stroke="var(--card)"
              strokeWidth={1.5}
            />
          </g>
        );
      })}
    </svg>
  );
}
