import { useEffect, useId, useState, type FormEvent } from 'react';
import type { NetTestSiteInput } from '@/shared/api/types';
import { Modal } from '@/shared/ui/Modal';

interface AddSiteModalProps {
  open: boolean;
  existingSites: NetTestSiteInput[];
  onClose: () => void;
  onAdd: (site: NetTestSiteInput, temporary: boolean) => Promise<void>;
  auto: boolean;
}

function isBlockedLocalHost(hostname: string): boolean {
  const lower = hostname.toLowerCase().replace(/\.$/, '');
  if (!lower) return true;
  if (lower === 'localhost' || lower.endsWith('.local') || lower.endsWith('.internal')) {
    return true;
  }
  // Reject dotted-quad private/loopback/link-local/unspecified IPv4 literals
  const ipv4Parts = lower.split('.');
  if (ipv4Parts.length === 4 && ipv4Parts.every((p) => /^\d+$/.test(p))) {
    const nums = ipv4Parts.map((p) => Number(p));
    if (nums.some((n) => n < 0 || n > 255)) return true;
    const [a, b] = nums;
    if (
      a === 0 ||
      a === 10 ||
      a === 127 ||
      (a === 169 && b === 254) ||
      (a === 172 && b >= 16 && b <= 31) ||
      (a === 192 && b === 168) ||
      (a === 100 && b >= 64 && b <= 127) ||
      a >= 224
    ) {
      return true;
    }
    return false;
  }
  // Reject IPv6 loopback / link-local / unique-local literals
  if (lower.includes(':')) {
    const bare = lower.replace(/^\[|\]$/g, '');
    if (
      bare === '::' ||
      bare === '::1' ||
      bare.startsWith('fe80:') ||
      bare.startsWith('fc') ||
      bare.startsWith('fd')
    ) {
      return true;
    }
    return false;
  }
  const labels = lower.split('.');
  if (labels.length < 2) return true;
  if (/^(?:0x[0-9a-f]+|\d+)$/i.test(labels[labels.length - 1])) return true;
  return false;
}

export function AddSiteModal({ open, existingSites, onClose, onAdd, auto }: AddSiteModalProps) {
  const formId = useId();
  const nameInputId = useId();
  const urlInputId = useId();

  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  const [temporary, setTemporary] = useState(false);
  const [saving, setSaving] = useState(false);
  const sensitive = /[?#]/.test(url);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      setName('');
      setUrl('');
      setTemporary(false);
      setError(null);
    }
  }, [open]);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (saving) return;
    if (existingSites.length >= 12) {
      setError('最多保留 12 个测速站点，请先移除不需要的自定义站点。');
      return;
    }
    const trimmedName = name.trim();
    const trimmedUrl = url.trim();
    if (!trimmedName || trimmedName.length > 40) {
      setError('请输入 1 至 40 个字符的站点名称。');
      return;
    }
    if (!trimmedUrl || /\s/.test(trimmedUrl)) {
      setError('请输入有效的 HTTP 或 HTTPS 站点地址，不能包含空格。');
      return;
    }
    let parsed: URL;
    try {
      parsed = new URL(trimmedUrl);
    } catch {
      setError('站点地址格式无效，例如 https://www.cloudflare.com/');
      return;
    }
    if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || !parsed.hostname) {
      setError('仅支持 http:// 或 https:// 协议地址。');
      return;
    }
    if (parsed.username || parsed.password) {
      setError('站点地址不能包含内嵌账号或密码。');
      return;
    }
    if (isBlockedLocalHost(parsed.hostname)) {
      setError('仅支持公网域名或公网 IP，禁止添加本机与内网地址。');
      return;
    }
    const normalizedUrl = parsed.toString();
    if (existingSites.some((s) => s.url.toLowerCase() === normalizedUrl.toLowerCase())) {
      setError('该测试站点已在列表中。');
      return;
    }

    setSaving(true);
    try {
      await onAdd({
        id: `custom-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`,
        name: trimmedName,
        url: normalizedUrl,
      }, temporary || sensitive);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : '无法确认站点是否已添加，请核对列表。');
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open={open}
      title="添加自定义测试站点"
      onClose={() => { if (!saving) onClose(); }}
      footer={
        <>
          <button type="button" className="btn" disabled={saving} onClick={onClose}>
            取消
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={saving}>
            添加到测速墙
          </button>
        </>
      }
    >
      <form id={formId} className="net-modal-form" onSubmit={handleSubmit}>
        <div className="field-group">
          <label className="field-label" htmlFor={nameInputId}>
            站点名称
          </label>
          <input
            id={nameInputId}
            name="siteName"
            type="text"
            className="field-input"
            value={name}
            maxLength={40}
            autoCorrect="off"
            autoCapitalize="none"
            spellCheck={false}
            placeholder="例如 Cloudflare"
            onChange={(e) => {
              setName(e.target.value);
              if (error) setError(null);
            }}
            required
          />
        </div>

        <div className="field-group">
          <label className="field-label" htmlFor={urlInputId}>
            探测地址 (HTTP / HTTPS)
          </label>
          <input
            id={urlInputId}
            name="siteUrl"
            type="url"
            className="field-input mono"
            value={url}
            maxLength={2048}
            autoCorrect="off"
            autoCapitalize="none"
            spellCheck={false}
            placeholder="https://www.cloudflare.com/"
            onChange={(e) => {
              setUrl(e.target.value);
              if (error) setError(null);
            }}
            required
          />
          <label className="field-label">
            <input type="checkbox" checked={temporary || sensitive} disabled={sensitive || saving}
              onChange={e => setTemporary(e.target.checked)} /> 仅本次使用
          </label>
          <span className="net-form-hint">
            {sensitive ? '查询参数或片段可能含密钥，已限定仅本次使用。请求会向站点发送查询参数。'
              : temporary ? '切换页面后保留，重载或退出后清除。'
                : '将保存到桌面偏好，重启后保留。请勿填写含密钥的地址。'}
            {auto ? '已开启自动探测，添加后会立即测试。' : '当前仅手动测试。'}
            已配置 {existingSites.length} / 12 个站点。
          </span>
        </div>

        {error && (
          <div className="net-form-err" role="alert">
            {error}
          </div>
        )}
      </form>
    </Modal>
  );
}
