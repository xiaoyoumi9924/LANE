import { Check, Search, ShieldCheck, Zap } from 'lucide-react';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { FlagIcon, guessRegionCode } from './FlagsAndLogos';
import { formatLatency, latencyTone } from './format';

export interface NodeOptionItem {
  name: string;
  label?: string;
  delay?: number | null;
  type?: string;
}

interface NodePopoverProps {
  open: boolean;
  anchorEl: HTMLElement | null;
  options: NodeOptionItem[];
  currentNode?: string;
  selected?: string | null;
  onSelect: (nodeName: string) => void;
  onClose: () => void;
  showSearch?: boolean;
}

export function NodePopover({
  open,
  anchorEl,
  options,
  selected,
  currentNode,
  onSelect,
  onClose,
  showSearch = true,
}: NodePopoverProps) {
  const popRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [query, setQuery] = useState('');

  useEffect(() => {
    if (!open) {
      setQuery('');
      return;
    }
    const onMove = (e: Event) => {
      if (!popRef.current?.contains(e.target as Node)) onClose();
    };
    window.addEventListener('resize', onClose);
    document.addEventListener('scroll', onMove, true);
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      if (popRef.current?.contains(target) || anchorEl?.contains(target)) return;
      onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('mousedown', onDown);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('resize', onClose);
      document.removeEventListener('scroll', onMove, true);
      window.removeEventListener('mousedown', onDown);
      window.removeEventListener('keydown', onKey);
    };
  }, [open, anchorEl, onClose]);

  useLayoutEffect(() => {
    if (!open || !anchorEl || !popRef.current) return;
    inputRef.current?.focus({ preventScroll: true });
    const rect = anchorEl.getBoundingClientRect();
    const pop = popRef.current;
    const popW = pop.offsetWidth || 252;
    const popH = pop.offsetHeight || 240;
    let left = Math.max(12, rect.right - popW);
    if (left + popW > window.innerWidth - 12) {
      left = Math.max(12, window.innerWidth - popW - 12);
    }
    let top = rect.bottom + 6;
    if (top + popH > window.innerHeight - 12 && rect.top > window.innerHeight - rect.bottom) {
      top = Math.max(12, rect.top - popH - 6);
    }
    top = Math.max(12, Math.min(top, window.innerHeight - popH - 12));
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  }, [open, anchorEl]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter((o) => (o.label || o.name).toLowerCase().includes(q));
  }, [options, query]);

  if (!open || !anchorEl) return null;

  return (
    <div ref={popRef} className="popover">
      {showSearch && (
        <label className="pop-field">
          <Search size={15} />
          <input
            ref={inputRef}
            className="pop-search"
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索节点"
            aria-label="搜索节点"
          />
        </label>
      )}
      <div role="listbox" aria-label="节点策略" className="pop-list">
        {filtered.length === 0 ? (
          <div className="empty-state">无匹配节点</div>
        ) : (
          filtered.map((opt) => {
            const code = guessRegionCode(opt.name);
            const tone = latencyTone(opt.delay);
            const label = (opt.label || opt.name).replace(/^(⚡|🛡)\uFE0F?\s*/, '') || opt.name;
            const GroupIcon =
              label === '自动选择' ? Zap : label === '故障转移' ? ShieldCheck : null;
            const isSelected = opt.name === selected;
            return (
              <button
                key={opt.name}
                type="button"
                role="option"
                aria-selected={isSelected}
                className={isSelected ? 'pop-item selected' : 'pop-item'}
                onClick={() => {
                  onSelect(opt.name);
                  onClose();
                }}
              >
                <span className="nt-left">
                  {GroupIcon ? <GroupIcon size={17} /> : <FlagIcon code={code} name={opt.name} />}
                  <span className="ellipsis" title={opt.label || opt.name}>
                    {label}
                  </span>
                  {!isSelected && currentNode === opt.name && <small>当前使用</small>}
                </span>
                {isSelected ? (
                  <Check size={16} />
                ) : opt.delay !== undefined && opt.delay !== null && opt.delay > 0 ? (
                  <span className={`pill-${tone} num`}>{formatLatency(opt.delay)}</span>
                ) : null}
              </button>
            );
          })
        )}
      </div>
    </div>
  );
}
