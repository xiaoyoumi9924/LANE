import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';

export interface ToastAction {
  label: string;
  onClick: () => void | Promise<void>;
}

export interface ToastMessage {
  id: number;
  text: string;
  action?: ToastAction;
}

interface ToastContextValue {
  toast: ToastMessage | null;
  showToast: (text: string, options?: { action?: ToastAction; durationMs?: number }) => void;
  dismissToast: () => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toast, setToast] = useState<ToastMessage | null>(null);
  const timerRef = useRef<number | null>(null);
  const nextId = useRef(1);

  const dismissToast = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    setToast(null);
  }, []);

  const showToast = useCallback(
    (text: string, options?: { action?: ToastAction; durationMs?: number }) => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
      const id = nextId.current++;
      setToast({ id, text, action: options?.action });
      const duration = options?.durationMs ?? (options?.action ? 5500 : 2800);
      timerRef.current = window.setTimeout(() => {
        setToast((curr) => (curr?.id === id ? null : curr));
        timerRef.current = null;
      }, duration);
    },
    [],
  );

  useEffect(
    () => () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    },
    [],
  );

  return (
    <ToastContext.Provider value={{ toast, showToast, dismissToast }}>
      {children}
    </ToastContext.Provider>
  );
}

/**
 * 必须在 .lane-shell 主题根元素内部渲染，确保正确继承浅色 / 深色 CSS 变量。
 */
export function ToastViewport() {
  const ctx = useContext(ToastContext);
  if (!ctx?.toast) return null;
  const { toast, dismissToast } = ctx;
  return (
    <div className="toast" role="status" aria-live="polite">
      <span>{toast.text}</span>
      {toast.action && (
        <button
          type="button"
          className="toast-btn"
          onClick={() => {
            const fn = toast.action?.onClick;
            dismissToast();
            void fn?.();
          }}
        >
          {toast.action.label}
        </button>
      )}
    </div>
  );
}

export function useToast(): Omit<ToastContextValue, 'toast'> {
  const ctx = useContext(ToastContext);
  if (!ctx) {
    throw new Error('useToast must be used within ToastProvider');
  }
  return { showToast: ctx.showToast, dismissToast: ctx.dismissToast };
}
