import { Component, type ErrorInfo, type ReactNode } from 'react';
import { AppProvider, useApp } from '@/app/AppContext';
import { AppShell } from '@/app/AppShell';
import { HomePage } from '@/features/home/HomePage';
import { RoutingPage } from '@/features/routing/RoutingPage';
import { ProxiesPage } from '@/features/proxies/ProxiesPage';
import { NetTestPage } from '@/features/nettest/NetTestPage';
import { SubsPage } from '@/features/subs/SubsPage';
import { SettingsPage } from '@/features/settings/SettingsPage';
import { ToastProvider } from '@/shared/ui/ToastContext';

interface ErrorBoundaryState {
  hasError: boolean;
  message: string;
}

class PanelErrorBoundary extends Component<{ children: ReactNode }, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false, message: '' };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, message: error?.message || '界面渲染出现异常' };
  }

  componentDidCatch(_error: Error, _info: ErrorInfo) {
    // 保留干净静默，避免把敏感状态输出到外部日志
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="lane-shell" data-theme="light">
          <div className="page">
            <div className="card">
              <div className="empty-state">
                <div className="card-title">界面渲染中断</div>
                <div className="net-s">{this.state.message}</div>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => {
                    this.setState({ hasError: false, message: '' });
                    window.location.reload();
                  }}
                >
                  重新加载面板
                </button>
              </div>
            </div>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

function PageRouter() {
  const { page } = useApp();
  switch (page) {
    case 'home':
      return <HomePage />;
    case 'routing':
      return <RoutingPage />;
    case 'proxies':
      return <ProxiesPage />;
    case 'nettest':
      return <NetTestPage />;
    case 'subs':
      return <SubsPage />;
    case 'settings':
      return <SettingsPage />;
  }
}

export function App() {
  return (
    <PanelErrorBoundary>
      <ToastProvider>
        <AppProvider>
          <AppShell>
            <PageRouter />
          </AppShell>
        </AppProvider>
      </ToastProvider>
    </PanelErrorBoundary>
  );
}

export default App;
