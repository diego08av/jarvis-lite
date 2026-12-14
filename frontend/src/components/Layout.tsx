import { useCallback, useEffect, useState } from 'react';
import { Outlet } from 'react-router';
import { RefreshCw } from 'lucide-react';
import { Sidebar } from './Sidebar/Sidebar';
import { useAppStore } from '../lib/store';
import { checkHealth } from '../lib/api';

export function Layout() {
  const sidebarOpen = useAppStore((s) => s.sidebarOpen);
  const [apiReachable, setApiReachable] = useState<boolean | null>(null);
  const [retrying, setRetrying] = useState(false);

  const checkConnection = useCallback(async (manual = false) => {
    if (manual) setRetrying(true);
    try {
      const ok = await checkHealth();
      setApiReachable(ok);
    } finally {
      if (manual) setRetrying(false);
    }
  }, []);

  useEffect(() => {
    void checkConnection(false);
    const interval = setInterval(() => void checkConnection(false), 30000);
    const onFocus = () => void checkConnection(false);
    window.addEventListener('focus', onFocus);
    return () => {
      clearInterval(interval);
      window.removeEventListener('focus', onFocus);
    };
  }, [checkConnection]);

  return (
    <div
      className="flex flex-col h-full w-full overflow-hidden relative"
      style={{ background: '#020810' }}
    >
      <div className="hud-backdrop" aria-hidden="true" />

      {/* Clean offline health banner */}
      {apiReachable === false && (
        <div
          role="status"
          aria-live="polite"
          className="relative z-40 flex items-center gap-3 px-4 py-2 text-sm shrink-0"
          style={{
            background: 'rgba(239, 68, 68, 0.14)',
            borderBottom: '1px solid rgba(248, 113, 113, 0.28)',
            color: '#f8fafc',
          }}
        >
          <span
            className="w-2 h-2 rounded-full shrink-0 bg-rose-400"
            aria-hidden="true"
          />
          <span>Sem conexão com o motor do J.A.R.V.I.S.</span>
          <button
            type="button"
            onClick={() => void checkConnection(true)}
            disabled={retrying}
            className="ml-auto inline-flex items-center gap-1.5 min-h-[36px] px-3 rounded-lg text-xs font-medium text-cyan-200 border border-cyan-400/35 bg-[#061322]/80 hover:bg-cyan-400/15 cursor-pointer disabled:opacity-50 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 shrink-0"
          >
            <RefreshCw
              className={`w-3.5 h-3.5 ${retrying ? 'animate-spin' : ''}`}
              aria-hidden="true"
            />
            <span>{retrying ? 'Verificando…' : 'Tentar novamente'}</span>
          </button>
        </div>
      )}

      <div className="flex flex-1 min-h-0 relative z-10">
        <Sidebar />
        {sidebarOpen && (
          <div
            className="fixed inset-0 z-20 bg-black/50 backdrop-blur-[2px] md:hidden"
            onClick={() => useAppStore.getState().setSidebarOpen(false)}
            aria-hidden="true"
          />
        )}
        <main
          className="flex-1 flex flex-col min-w-0 h-full relative overflow-hidden"
          style={{ background: 'transparent' }}
        >
          <div className="flex-1 flex flex-col min-w-0 min-h-0 relative z-[2]">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
