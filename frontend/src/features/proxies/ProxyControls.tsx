import type { ReactNode } from 'react';
import { ChevronDown, Search } from 'lucide-react';
import { appIconUrl } from '@/shared/api/client';
import { AppBadgeIcon } from '@/shared/ui/FlagsAndLogos';

export const BATCH_SIZE = 24;

interface FieldProps {
  value: string;
  onChange: (value: string) => void;
  label: string;
}

export function FilterSelect({ label, value, onChange, children }: FieldProps & { children: ReactNode }) {
  return (
    <div className="select-wrap">
      <select
        aria-label={label}
        className="ellipsis"
        value={value}
        onChange={(event) => onChange(event.currentTarget.value)}
      >
        {children}
      </select>
      <ChevronDown aria-hidden />
    </div>
  );
}

export function SearchField({ label, value, onChange, placeholder = label }: FieldProps & { placeholder?: string }) {
  return (
    <div className="search-wrap">
      <Search aria-hidden />
      <input
        type="search"
        className="search-input"
        aria-label={label}
        placeholder={placeholder}
        value={value}
        onChange={(event) => onChange(event.currentTarget.value)}
      />
    </div>
  );
}

interface AppIconProps {
  id: string | null;
  name: string;
}

export function ProxyAppIcon({ id, name }: AppIconProps) {
  return <AppBadgeIcon appId={id ?? ''} name={name} iconUrl={id ? appIconUrl(id) : undefined} size="sm" />;
}

export function AppLabel({ id, name }: AppIconProps) {
  return (
    <span className="node-bind-app" title={name}>
      <ProxyAppIcon id={id} name={name} />
      <span className="ellipsis">{name}</span>
    </span>
  );
}
