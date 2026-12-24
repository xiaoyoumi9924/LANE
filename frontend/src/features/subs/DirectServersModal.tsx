import { useEffect, useId, useState, type FormEvent } from 'react';
import { Pencil, Trash2 } from 'lucide-react';
import { panelApi } from '@/shared/api/client';
import type { DirectServerItem, DirectServersResponse } from '@/shared/api/types';
import { Modal } from '@/shared/ui/Modal';
import type { CheckImpact } from './SubsPage';
import { Switch } from '@/shared/ui/Switch';
import { useToast } from '@/shared/ui/ToastContext';

interface DirectServersModalProps {
  checkImpact: CheckImpact;
  localForward: boolean;
  open: boolean;
  servers: DirectServerItem[];
  credentialStore: string;
  credentialPersistent: boolean;
  initialEditId?: string | null;
  onClose: () => void;
  onUpdated: (res: DirectServersResponse) => void;
}

const DEFAULT_BYPASS_TEXT = '127.0.0.1, ::1, localhost';

export function DirectServersModal({
  checkImpact,
  localForward,
  open,
  servers,
  credentialStore,
  credentialPersistent,
  initialEditId = null,
  onClose,
  onUpdated,
}: DirectServersModalProps) {
  const { showToast } = useToast();

  const formId = useId();
  const nameId = useId();
  const schemeId = useId();
  const hostId = useId();
  const portId = useId();
  const userId = useId();
  const passId = useId();
  const clearPassId = useId();
  const bypassId = useId();

  const [editingId, setEditingId] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [scheme, setScheme] = useState<'http' | 'https' | 'socks5'>('socks5');
  const [host, setHost] = useState('');
  const [port, setPort] = useState('1080');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [clearPassword, setClearPassword] = useState(false);
  const [proxyDns, setProxyDns] = useState(true);
  const [bypassText, setBypassText] = useState(DEFAULT_BYPASS_TEXT);

  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const editingServer = servers.find((s) => s.id === editingId) ?? null;

  function loadFormFromServer(srv: DirectServerItem | null) {
    if (!srv) {
      setEditingId(null);
      setName('');
      setScheme('socks5');
      setHost('');
      setPort('1080');
      setUsername('');
      setPassword('');
      setClearPassword(false);
      setProxyDns(true);
      setBypassText(DEFAULT_BYPASS_TEXT);
      setError(null);
      return;
    }
    setEditingId(srv.id);
    setName(srv.name);
    setScheme(srv.scheme);
    setHost(srv.host);
    setPort(String(srv.port));
    setUsername(srv.username || '');
    setPassword('');
    setClearPassword(false);
    setProxyDns(srv.proxyDns);
    setBypassText((srv.bypass || []).join(', '));
    setError(null);
  }

  useEffect(() => {
    if (!open) {
      setConfirmDeleteId(null);
      setBusyId(null);
      setSaving(false);
      setError(null);
      return;
    }
    if (initialEditId) {
      const target = servers.find((s) => s.id === initialEditId) ?? null;
      loadFormFromServer(target);
    } else {
      loadFormFromServer(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initialEditId]);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (saving) return;

    const trimmedName = name.trim();
    const trimmedHost = host.trim();
    const parsedPort = Number(port.trim());
    if (!trimmedName || trimmedName.length > 120 || trimmedName.includes(',')) {
      setError('请输入有效的服务器名称（1–120 字符，不含逗号）。');
      return;
    }
    if (!trimmedHost || trimmedHost.length > 253 || /[\s/,@\\]/.test(trimmedHost)) {
      setError('请输入有效的主机地址或 IP。');
      return;
    }
    if (!Number.isInteger(parsedPort) || parsedPort < 1 || parsedPort > 65535) {
      setError('端口必须为 1 至 65535 之间的整数。');
      return;
    }
    if (username.includes(':')) {
      setError('用户名不能包含冒号。');
      return;
    }

    const bypassList = bypassText
      .split(/[\r\n,]+/)
      .map((item) => item.trim())
      .filter(Boolean);

    const basePayload: Record<string, unknown> = {
      name: trimmedName,
      scheme,
      host: trimmedHost,
      port: parsedPort,
      username: username.trim(),
      proxyDns: localForward ? proxyDns : editingServer?.proxyDns,
      bypass: localForward ? bypassList : editingServer?.bypass,
    };

    if (editingServer) {
      basePayload.action = 'update';
      basePayload.id = editingServer.id;
      if (editingServer.hasPassword && clearPassword) {
        basePayload.clearPassword = true;
      } else if (password !== '') {
        basePayload.password = password;
      }
    } else {
      basePayload.action = 'add';
      if (password !== '') {
        basePayload.password = password;
      }
    }

    setSaving(true);
    setError(null);
    try {
      const res = await checkImpact((impactToken) => panelApi.manageDirectServers({ ...basePayload, impactToken }));
      if (!res) return;
      onUpdated(res);
      showToast(editingServer ? `已更新服务器「${trimmedName}」` : `已添加服务器「${trimmedName}」`);
      loadFormFromServer(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存代理服务器失败');
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(id: string) {
    if (busyId) return;
    const target = servers.find((s) => s.id === id);
    setBusyId(id);
    setError(null);
    try {
      const res = await checkImpact((impactToken) => panelApi.manageDirectServers({
        action: 'delete',
        id,
        confirm: true,
        impactToken,
      }));
      if (!res) return;
      onUpdated(res);
      setConfirmDeleteId(null);
      if (editingId === id) {
        loadFormFromServer(null);
      }
      if (target) {
        showToast(`已删除服务器「${target.name}」`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '删除代理服务器失败');
    } finally {
      setBusyId(null);
    }
  }

  return (
    <Modal
      open={open}
      wide
      title={`手动代理服务器 (${servers.length})`}
      onClose={onClose}
      footer={
        <>
          {editingServer && (
            <button
              type="button"
              className="btn"
              disabled={saving}
              onClick={() => loadFormFromServer(null)}
            >
              取消编辑
            </button>
          )}
          <button type="button" className="btn" onClick={onClose} disabled={saving}>
            关闭
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={saving}>
            {saving ? '保存中...' : editingServer ? '保存服务器' : '+ 添加服务器'}
          </button>
        </>
      }
    >
      {servers.length > 0 && (
        <>
          <div className="sub-section-head">
            <span>已配置的手动服务器</span>
            <span className="pill-muted num">{servers.length} 台</span>
          </div>

          <div className="sub-list-stack">
            {servers.map((srv) => {
              const isBusy = busyId === srv.id;
              const isEditingThis = editingId === srv.id;
              const confirming = confirmDeleteId === srv.id;
              return (
                <div
                  key={srv.id}
                  className={isEditingThis ? 'sub-list-item editing' : 'sub-list-item'}
                >
                  <div className="sub-list-main">
                    <div className="sub-list-top">
                      <span className="pill-muted mono">{srv.scheme.toUpperCase()}</span>
                      <span className="sub-list-payload">{srv.name}</span>
                    </div>
                    <div className="sub-list-meta mono">
                      {srv.host}:{srv.port}
                      {srv.username ? ` · 用户 ${srv.username}` : ''}
                      {srv.hasPassword ? ' · 已存密码' : ''}
                      {localForward && srv.proxyDns ? ' · 远程 DNS' : ''}
                    </div>
                  </div>

                  <div className="sub-list-actions">
                    <button
                      type="button"
                      className="icon-btn"
                      disabled={isBusy}
                      aria-label={`编辑服务器 ${srv.name}`}
                      title="编辑服务器"
                      onClick={() => loadFormFromServer(srv)}
                    >
                      <Pencil size={14} />
                    </button>
                    {confirming ? (
                      <span className="sub-inline-confirm">
                        <button
                          type="button"
                          className="btn btn-sm btn-danger-soft"
                          disabled={isBusy}
                          onClick={() => void handleDelete(srv.id)}
                        >
                          确认
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm"
                          disabled={isBusy}
                          onClick={() => setConfirmDeleteId(null)}
                        >
                          取消
                        </button>
                      </span>
                    ) : (
                      <button
                        type="button"
                        className="icon-btn btn-danger-hover"
                        disabled={isBusy}
                        aria-label={`删除服务器 ${srv.name}`}
                        title="删除服务器"
                        onClick={() => setConfirmDeleteId(srv.id)}
                      >
                        <Trash2 size={14} />
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>

          <div className="sub-modal-divider" />
        </>
      )}

      <div className="sub-section-head">
        <span>{editingServer ? `编辑：${editingServer.name}` : '新增手动服务器'}</span>
      </div>

      <form id={formId} className="sub-modal-form" onSubmit={(e) => void handleSubmit(e)}>
        <div className="sub-form-row-3">
          <div className="field-group">
            <label className="field-label" htmlFor={schemeId}>
              协议
            </label>
            <select
              id={schemeId}
              name="serverScheme"
              className="sub-select"
              value={scheme}
              onChange={(e) => setScheme(e.target.value as 'http' | 'https' | 'socks5')}
            >
              <option value="socks5">SOCKS5</option>
              <option value="http">HTTP</option>
              <option value="https">HTTPS</option>
            </select>
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor={hostId}>
              服务器地址
            </label>
            <input
              id={hostId}
              name="serverHost"
              type="text"
              className="field-input mono"
              value={host}
              maxLength={253}
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              placeholder="例如 127.0.0.1 或 proxy.example.com"
              required
              onChange={(e) => {
                setHost(e.target.value);
                if (error) setError(null);
              }}
            />
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor={portId}>
              端口
            </label>
            <input
              id={portId}
              name="serverPort"
              type="text"
              inputMode="numeric"
              className="field-input mono"
              value={port}
              maxLength={5}
              placeholder="1080"
              required
              onChange={(e) => {
                setPort(e.target.value);
                if (error) setError(null);
              }}
            />
          </div>
        </div>

        <div className="field-group">
          <label className="field-label" htmlFor={nameId}>
            显示名称
          </label>
          <input
            id={nameId}
            name="serverName"
            type="text"
            className="field-input"
            value={name}
            maxLength={120}
            autoCorrect="off"
            autoCapitalize="none"
            spellCheck={false}
            placeholder="例如 自建落地节点"
            required
            onChange={(e) => {
              setName(e.target.value);
              if (error) setError(null);
            }}
          />
        </div>

        <div className="sub-form-row-2">
          <div className="field-group">
            <label className="field-label" htmlFor={userId}>
              用户名（可选）
            </label>
            <input
              id={userId}
              name="serverUsername"
              type="text"
              className="field-input"
              value={username}
              maxLength={128}
              autoComplete="username"
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              placeholder="无认证可留空"
              onChange={(e) => {
                setUsername(e.target.value);
                if (error) setError(null);
              }}
            />
          </div>

          <div className="field-group">
            <label className="field-label" htmlFor={passId}>
              {editingServer?.hasPassword ? '密码（留空保留原密码）' : '密码（可选）'}
            </label>
            <input
              id={passId}
              name="serverPassword"
              type="password"
              className="field-input"
              value={password}
              autoComplete="new-password"
              disabled={Boolean(editingServer?.hasPassword && clearPassword)}
              placeholder={
                editingServer?.hasPassword
                  ? clearPassword
                    ? '保存后将清除原密码'
                    : '••••••（留空不变）'
                  : '无认证可留空'
              }
              onChange={(e) => {
                setPassword(e.target.value);
                if (error) setError(null);
              }}
            />
          </div>
        </div>

        {editingServer?.hasPassword && (
          <label className="sub-check-inline" htmlFor={clearPassId}>
            <input
              id={clearPassId}
              type="checkbox"
              checked={clearPassword}
              onChange={(e) => {
                const next = e.target.checked;
                setClearPassword(next);
                if (next) setPassword('');
              }}
            />
            <span>清除已保存的密码</span>
          </label>
        )}

        {localForward ? (
          <>
            <div className="sub-check-row">
              <span>经代理执行远程 DNS 解析</span>
              <Switch
                checked={proxyDns}
                ariaLabel="经代理执行远程 DNS 解析"
                onChange={setProxyDns}
              />
            </div>

            <div className="field-group">
              <label className="field-label" htmlFor={bypassId}>
                绕过直连列表（逗号或换行分隔）
              </label>
              <input
                id={bypassId}
                name="serverBypass"
                type="text"
                className="field-input mono"
                value={bypassText}
                autoCorrect="off"
                autoCapitalize="none"
                spellCheck={false}
                placeholder="127.0.0.1, ::1, localhost"
                onChange={(e) => setBypassText(e.target.value)}
              />
            </div>
          </>
        ) : (
          <div className="sub-form-hint">远程 DNS 与绕过列表仅在本机转发模式下生效，已保存的设置会保留。</div>
        )}
        <div className="field-group">
          <span className="sub-form-hint">
            凭据存储：{credentialPersistent ? `系统持久存储 (${credentialStore})` : `当前会话内存 (${credentialStore})`}
          </span>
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
