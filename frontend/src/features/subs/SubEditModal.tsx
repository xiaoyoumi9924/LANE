import { useEffect, useId, useMemo, useState, type FormEvent } from 'react';
import { panelApi } from '@/shared/api/client';
import type { SubscriptionInfo, SubscriptionsResponse } from '@/shared/api/types';
import { Modal } from '@/shared/ui/Modal';
import type { CheckImpact } from './SubsPage';
import {
  INTERVAL_PRESETS,
  formatInterval,
  getSanitizedSubHost,
  validateSubUrl,
} from './subUtils';

interface SubEditModalProps {
  checkImpact: CheckImpact;
  open: boolean;
  editing: SubscriptionInfo | null;
  initialUrl?: string;
  onClose: () => void;
  onSaved: (res: SubscriptionsResponse, mode: 'add' | 'edit') => void;
}

const RESERVED_SUB_NAMES = new Set([
  'GLOBAL',
  'DIRECT',
  'REJECT',
  'REJECT-DROP',
  'PASS',
  'COMPATIBLE',
]);

export function SubEditModal({
  checkImpact,
  open,
  editing,
  initialUrl = '',
  onClose,
  onSaved,
}: SubEditModalProps) {
  const formId = useId();
  const urlId = useId();
  const nameId = useId();
  const intervalId = useId();

  const [url, setUrl] = useState('');
  const [name, setName] = useState('');
  const [interval, setInterval] = useState<number>(3600);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isEdit = editing !== null;

  useEffect(() => {
    if (!open) {
      setError(null);
      setSaving(false);
      return;
    }
    if (editing) {
      // Never pre-fill tokenized subscription URL in plain input
      setUrl('');
      setName(editing.name);
      setInterval(editing.interval || 3600);
    } else {
      setUrl(initialUrl);
      setName('');
      setInterval(3600);
    }
    setError(null);
  }, [open, editing, initialUrl]);

  const intervalOptions = useMemo(() => {
    if (INTERVAL_PRESETS.some((p) => p.value === interval)) {
      return INTERVAL_PRESETS;
    }
    return [...INTERVAL_PRESETS, { value: interval, label: formatInterval(interval) }].sort(
      (a, b) => a.value - b.value,
    );
  }, [interval]);

  function validateName(rawName: string): string | null {
    const trimmed = rawName.trim();
    if (!trimmed) return null;
    if (
      trimmed.length > 64 ||
      trimmed.includes(',') ||
      trimmed.includes('/') ||
      trimmed.includes('\\') ||
      RESERVED_SUB_NAMES.has(trimmed.toUpperCase())
    ) {
      return '订阅名称须为 1 至 64 个字符，且不能包含逗号、斜杠或内置策略保留名。';
    }
    return null;
  }

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (saving) return;

    const trimmedName = name.trim();
    const trimmedUrl = url.trim();

    if (isEdit) {
      if (!trimmedName) {
        setError('订阅名称不能为空。');
        return;
      }
      const nameErr = validateName(trimmedName);
      if (nameErr) {
        setError(nameErr);
        return;
      }
      if (trimmedUrl) {
        const urlErr = validateSubUrl(trimmedUrl);
        if (urlErr) {
          setError(urlErr);
          return;
        }
      }

      const patch: Partial<{ name: string; url: string; interval: number }> = {};
      if (trimmedName !== editing.name) patch.name = trimmedName;
      if (interval !== editing.interval) patch.interval = interval;
      if (trimmedUrl) patch.url = trimmedUrl;

      if (Object.keys(patch).length === 0) {
        onClose();
        return;
      }

      setSaving(true);
      setError(null);
      try {
        const res = await checkImpact((token) => panelApi.updateSubscription(editing.id, patch, token));
        if (!res) return;
        onSaved(res, 'edit');
        onClose();
      } catch (err) {
        setError(err instanceof Error ? err.message : '更新订阅失败');
      } finally {
        setSaving(false);
      }
      return;
    }

    const urlErr = validateSubUrl(trimmedUrl);
    if (urlErr) {
      setError(urlErr);
      return;
    }
    const nameErr = validateName(trimmedName);
    if (nameErr) {
      setError(nameErr);
      return;
    }

    setSaving(true);
    setError(null);
    try {
      const res = await panelApi.addSubscription(
        trimmedUrl,
        trimmedName || undefined,
        interval,
      );
      onSaved(res, 'add');
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : '导入订阅失败');
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open={open}
      title={isEdit ? `编辑订阅 · ${editing.name}` : '新建订阅'}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={saving}>
            取消
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={saving}>
            {saving ? '保存中...' : isEdit ? '保存更改' : '添加订阅'}
          </button>
        </>
      }
    >
      <form id={formId} className="sub-modal-form" onSubmit={(e) => void handleSubmit(e)}>
        {isEdit && (
          <div className="sub-host-readonly">
            <span>当前来源域名</span>
            <span className="mono">{getSanitizedSubHost(editing.url)}</span>
          </div>
        )}

        <div className="field-group">
          <label className="field-label" htmlFor={urlId}>
            {isEdit ? '替换订阅链接（可选）' : '订阅链接 (HTTP / HTTPS)'}
          </label>
          <input
            id={urlId}
            name="subUrl"
            type="url"
            className="field-input mono"
            value={url}
            maxLength={2048}
            autoCorrect="off"
            autoCapitalize="none"
            spellCheck={false}
            placeholder={
              isEdit
                ? '留空则保留原有订阅链接与令牌不变'
                : 'https://sub.example.com/api/v1/client/subscribe?...'
            }
            required={!isEdit}
            onChange={(e) => {
              setUrl(e.target.value);
              if (error) setError(null);
            }}
          />
          {!isEdit && (
            <span className="sub-form-hint">
              只导入节点，保留本地规则、组、DNS 和端口。链接及令牌仅保存在本地，界面脱敏展示。LANE 配置备份请在设置中预览导入。
            </span>
          )}
        </div>

        <div className="sub-form-row-2">
          <div className="field-group">
            <label className="field-label" htmlFor={nameId}>
              {isEdit ? '订阅名称' : '订阅名称（可选）'}
            </label>
            <input
              id={nameId}
              name="subName"
              type="text"
              className="field-input"
              value={name}
              maxLength={64}
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              placeholder="留空默认使用域名"
              required={isEdit}
              onChange={(e) => {
                setName(e.target.value);
                if (error) setError(null);
              }}
            />
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor={intervalId}>
              自动更新周期
            </label>
            <select
              id={intervalId}
              name="subInterval"
              className="sub-select"
              value={interval}
              onChange={(e) => setInterval(Number(e.target.value))}
            >
              {intervalOptions.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>

        {error && (
          <div className="sub-form-err" role="alert">
            {error}
          </div>
        )}
      </form>
    </Modal>
  );
}
