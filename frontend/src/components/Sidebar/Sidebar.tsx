import { useState } from 'react';
import { useNavigate, useLocation } from 'react-router';
import {
  Brain,
  Link2,
  MessageSquare,
  PanelLeft,
  PanelLeftClose,
  Plus,
  Search,
  Sparkles,
} from 'lucide-react';
import { ConversationList } from './ConversationList';
import { useAppStore } from '../../lib/store';

export function Sidebar() {
  const navigate = useNavigate();
  const location = useLocation();
  const [searchQuery, setSearchQuery] = useState('');

  const sidebarOpen = useAppStore((s) => s.sidebarOpen);
  const toggleSidebar = useAppStore((s) => s.toggleSidebar);
  const setSidebarOpen = useAppStore((s) => s.setSidebarOpen);
  const createConversation = useAppStore((s) => s.createConversation);
  const selectedModel = useAppStore((s) => s.selectedModel);
  const messages = useAppStore((s) => s.messages);

  const closeOnCompact = () => {
    if (typeof window !== 'undefined' && window.innerWidth < 768) {
      setSidebarOpen(false);
    }
  };

  const handleNewChat = () => {
    if (messages.length === 0) {
      navigate('/chat');
      closeOnCompact();
      return;
    }
    createConversation(selectedModel);
    navigate('/chat');
    closeOnCompact();
  };

  const navItems = [
    { path: '/', icon: Sparkles, label: 'Jarvis 2.0' },
    { path: '/connections', icon: Link2, label: 'Conexões' },
    { path: '/brain', icon: Brain, label: 'Cérebro & Skills' },
    { path: '/chat', icon: MessageSquare, label: 'Conversas' },
  ];

  return (
    <>
      {/* Subtle mid-left rail toggle when sidebar is closed — never overlaps top-left "Jarvis 2.0" */}
      {!sidebarOpen && (
        <button
          type="button"
          onClick={toggleSidebar}
          aria-label="Abrir menu lateral"
          title="Abrir menu (Jarvis 2.0, Conexões, Cérebro & Skills, Conversas)"
          className="fixed top-1/2 -translate-y-1/2 left-2 z-30 inline-flex items-center justify-center min-h-[44px] min-w-[40px] rounded-xl text-slate-300 hover:text-cyan-200 transition-all cursor-pointer backdrop-blur-md shadow-[0_8px_24px_rgba(0,0,0,0.45)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
          style={{
            background: 'rgba(6, 18, 33, 0.86)',
            border: '1px solid rgba(56, 232, 255, 0.22)',
          }}
        >
          <PanelLeft size={18} aria-hidden="true" />
        </button>
      )}

      <aside
        aria-label="Navegação principal"
        className={`
          flex flex-col h-full shrink-0 transition-all duration-200 ease-in-out overflow-hidden
          fixed md:relative z-30
          ${sidebarOpen ? 'w-[264px]' : 'w-0'}
        `}
        style={{
          background: 'linear-gradient(180deg, #030a14 0%, #061221 100%)',
          backdropFilter: 'blur(20px)',
          WebkitBackdropFilter: 'blur(20px)',
          borderRight: sidebarOpen ? '1px solid rgba(56, 232, 255, 0.18)' : 'none',
        }}
      >
        <div className="flex flex-col h-full w-[264px] text-slate-100">
          {/* Header */}
          <div
            className="flex items-center justify-between px-3 py-3"
            style={{ borderBottom: '1px solid rgba(56, 232, 255, 0.14)' }}
          >
            <div className="flex items-center gap-2 min-w-0">
              <button
                type="button"
                onClick={toggleSidebar}
                aria-label="Recolher menu lateral"
                title="Recolher menu"
                className="inline-flex items-center justify-center min-h-[40px] min-w-[40px] rounded-lg text-slate-300 hover:text-cyan-200 hover:bg-cyan-400/10 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
              >
                <PanelLeftClose size={18} aria-hidden="true" />
              </button>
              <span className="text-sm font-semibold tracking-tight text-white truncate">
                Jarvis 2.0
              </span>
            </div>

            <button
              type="button"
              onClick={handleNewChat}
              aria-label="Nova conversa"
              title="Nova conversa"
              className="inline-flex items-center justify-center min-h-[40px] min-w-[40px] rounded-lg text-cyan-200 hover:bg-cyan-400/15 border border-cyan-400/25 hover:border-cyan-400/50 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
            >
              <Plus size={18} aria-hidden="true" />
            </button>
          </div>

          {/* Primary Navigation (4 clean destinations) */}
          <nav
            aria-label="Páginas"
            className="px-2.5 pt-3 pb-2.5 flex flex-col gap-1"
            style={{ borderBottom: '1px solid rgba(56, 232, 255, 0.14)' }}
          >
            {navItems.map((item) => {
              const isActive = location.pathname === item.path;
              return (
                <button
                  key={item.path}
                  type="button"
                  aria-current={isActive ? 'page' : undefined}
                  onClick={() => {
                    navigate(item.path);
                    closeOnCompact();
                  }}
                  className={`relative flex items-center gap-3 min-h-[44px] px-3.5 rounded-xl text-sm transition-all w-full text-left cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                    isActive
                      ? 'bg-cyan-400/14 text-white font-semibold border border-cyan-400/35'
                      : 'text-slate-300 hover:text-white hover:bg-white/[0.05] font-normal border border-transparent'
                  }`}
                >
                  {isActive && (
                    <span
                      aria-hidden="true"
                      className="absolute left-0 top-2 bottom-2 w-[3px] rounded-r-full bg-cyan-400 shadow-[0_0_10px_rgba(56,232,255,0.8)]"
                    />
                  )}
                  <item.icon
                    size={17}
                    aria-hidden="true"
                    className={isActive ? 'text-cyan-300 shrink-0' : 'text-slate-400 shrink-0'}
                  />
                  <span className="truncate">{item.label}</span>
                </button>
              );
            })}
          </nav>

          {/* Quick new chat + conversation search */}
          <div className="px-3 pt-3 pb-2 flex flex-col gap-2">
            <button
              type="button"
              onClick={handleNewChat}
              className="flex items-center justify-center gap-2 min-h-[40px] w-full rounded-xl text-xs font-semibold text-cyan-100 bg-[#061221] hover:bg-cyan-400/15 border border-cyan-400/25 hover:border-cyan-400/50 transition cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
            >
              <Plus size={15} aria-hidden="true" />
              <span>Nova conversa</span>
            </button>

            <div
              className="flex items-center gap-2 px-3 min-h-[40px] rounded-xl text-sm focus-within:border-cyan-400/55 transition"
              style={{
                background: 'rgba(6, 18, 33, 0.85)',
                border: '1px solid rgba(56, 232, 255, 0.18)',
              }}
            >
              <Search size={14} className="text-slate-400 shrink-0" aria-hidden="true" />
              <input
                type="text"
                aria-label="Buscar conversas"
                placeholder="Buscar conversas..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className="flex-1 min-w-0 bg-transparent outline-none text-sm text-slate-100 placeholder:text-slate-400"
              />
            </div>
          </div>

          {/* Conversation list */}
          <div className="flex-1 overflow-y-auto px-2 pb-3">
            <ConversationList searchQuery={searchQuery} />
          </div>
        </div>
      </aside>
    </>
  );
}
