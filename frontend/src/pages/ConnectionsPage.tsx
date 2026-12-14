import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router';
import { toast } from 'sonner';
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  BookOpen,
  Calendar,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  CloudSun,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  Mail,
  Monitor,
  Music,
  PauseCircle,
  Play,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from 'lucide-react';
import { apiFetch, getBase } from '../lib/api';

type ConnectionId =
  | 'gmail'
  | 'google_calendar'
  | 'second_brain'
  | 'spotify'
  | 'youtube'
  | 'weather'
  | 'windows_control';

type ConnectionStatus = 'connected' | 'error' | 'disconnected' | 'ready';

interface ConnectionItem {
  id: ConnectionId;
  name: string;
  category: 'google' | 'apps';
  description: string;
  enabled: boolean;
  connected: boolean;
  status: ConnectionStatus;
  detail: string;
  error: string;
}

interface GooglePublicConfig {
  gmail_email: string;
  calendar_id: string;
  has_ical_url: boolean;
  ical_host: string;
  ical_url_preview: string;
  has_app_password: boolean;
  has_oauth_client: boolean;
  oauth_client_id_preview: string;
  oauth_connected: boolean;
  calendar_configured: boolean;
  calendar_verified: boolean;
  calendar_error: string;
  calendar_connected: boolean;
  calendar_method: string;
  gmail_configured: boolean;
  gmail_verified: boolean;
  gmail_error: string;
  gmail_connected: boolean;
  gmail_method: string;
  last_tested_at: string;
}

interface ConnectionsOverview {
  connections: Record<string, ConnectionItem>;
  items: ConnectionItem[];
  enabled: Record<string, boolean>;
  google: GooglePublicConfig;
}

interface GoogleTestItem {
  ok: boolean;
  method?: string;
  message: string;
}

interface GoogleConfigSaveResponse {
  ok: boolean;
  config: GooglePublicConfig;
  test: {
    calendar: GoogleTestItem;
    gmail: GoogleTestItem;
  };
}

interface GoogleTestResponse {
  calendar: GoogleTestItem;
  gmail: GoogleTestItem;
  config?: GooglePublicConfig;
}

const EMPTY_GOOGLE_CONFIG: GooglePublicConfig = {
  gmail_email: '',
  calendar_id: 'primary',
  has_ical_url: false,
  ical_host: '',
  ical_url_preview: '',
  has_app_password: false,
  has_oauth_client: false,
  oauth_client_id_preview: '',
  oauth_connected: false,
  calendar_configured: false,
  calendar_verified: false,
  calendar_error: '',
  calendar_connected: false,
  calendar_method: 'none',
  gmail_configured: false,
  gmail_verified: false,
  gmail_error: '',
  gmail_connected: false,
  gmail_method: 'none',
  last_tested_at: '',
};

const APP_CARDS_META: Array<{
  id: Exclude<ConnectionId, 'gmail' | 'google_calendar'>;
  name: string;
  description: string;
  icon: typeof BookOpen;
  accentBg: string;
  accentText: string;
}> = [
  {
    id: 'second_brain',
    name: 'Obsidian (Second Brain)',
    description: 'Lê, busca e salva notas no seu cofre pessoal do Obsidian.',
    icon: BookOpen,
    accentBg: 'bg-violet-400/14',
    accentText: 'text-violet-300',
  },
  {
    id: 'spotify',
    name: 'Spotify',
    description: 'Busca e toca músicas, playlists e curtidas no Spotify.',
    icon: Music,
    accentBg: 'bg-emerald-400/14',
    accentText: 'text-emerald-300',
  },
  {
    id: 'youtube',
    name: 'YouTube & Navegador',
    description: 'Abre vídeos, faz buscas e controla abas do navegador.',
    icon: Play,
    accentBg: 'bg-rose-400/14',
    accentText: 'text-rose-300',
  },
  {
    id: 'weather',
    name: 'Clima',
    description: 'Consulta a previsão do tempo em tempo real para qualquer cidade.',
    icon: CloudSun,
    accentBg: 'bg-sky-400/14',
    accentText: 'text-sky-300',
  },
  {
    id: 'windows_control',
    name: 'Windows & Visão de Tela',
    description: 'Abre apps, realiza cliques precisos, diagramas e digitação.',
    icon: Monitor,
    accentBg: 'bg-cyan-400/14',
    accentText: 'text-cyan-300',
  },
];

async function readErrorMessage(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    if (typeof data?.detail === 'string' && data.detail.trim()) return data.detail;
    if (typeof data?.message === 'string' && data.message.trim()) return data.message;
    if (typeof data?.error === 'string' && data.error.trim()) return data.error;
  } catch {
    // Fall back to default message
  }
  return fallback;
}

function formatLastTested(iso: string): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
}

function ToggleSwitch({
  checked,
  disabled,
  label,
  onToggle,
}: {
  checked: boolean;
  disabled?: boolean;
  label: string;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={onToggle}
      className="inline-flex items-center justify-center min-h-[44px] min-w-[52px] px-1 rounded-xl cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 shrink-0"
    >
      <span
        className={`relative inline-flex items-center w-11 h-6 rounded-full transition-colors ${
          checked ? 'bg-cyan-400' : 'bg-slate-700'
        }`}
      >
        <span
          className={`inline-block w-4 h-4 rounded-full shadow-sm transition-transform ${
            checked ? 'translate-x-6 bg-[#020810]' : 'translate-x-1 bg-white'
          }`}
        />
      </span>
    </button>
  );
}

export function ConnectionsPage() {
  const navigate = useNavigate();

  const [loadingInitial, setLoadingInitial] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [testingAll, setTestingAll] = useState(false);

  const [overview, setOverview] = useState<ConnectionsOverview | null>(null);
  const [google, setGoogle] = useState<GooglePublicConfig>(EMPTY_GOOGLE_CONFIG);
  const [enabledMap, setEnabledMap] = useState<Record<string, boolean>>({
    gmail: true,
    google_calendar: true,
    second_brain: true,
    spotify: true,
    youtube: true,
    weather: true,
    windows_control: true,
  });
  const [togglingId, setTogglingId] = useState<string | null>(null);

  // ── Gmail form state ────────────────────────────────────────────────
  const [gmailEmailInput, setGmailEmailInput] = useState('');
  const [gmailAppPasswordInput, setGmailAppPasswordInput] = useState('');
  const [showAppPassword, setShowAppPassword] = useState(false);
  const [gmailFieldErrors, setGmailFieldErrors] = useState<{ email?: string; password?: string }>({});
  const [savingGmail, setSavingGmail] = useState(false);

  // ── Google Calendar form state ──────────────────────────────────────
  const [icalUrlInput, setIcalUrlInput] = useState('');
  const [icalFieldError, setIcalFieldError] = useState<string | null>(null);
  const [savingCalendar, setSavingCalendar] = useState(false);

  // ── OAuth2 collapsible state ────────────────────────────────────────
  const [oauthExpanded, setOauthExpanded] = useState(false);
  const [oauthClientIdInput, setOauthClientIdInput] = useState('');
  const [oauthClientSecretInput, setOauthClientSecretInput] = useState('');
  const [showOauthSecret, setShowOauthSecret] = useState(false);
  const [savingOauth, setSavingOauth] = useState(false);
  const [startingOauth, setStartingOauth] = useState(false);

  const applyOverview = useCallback((data: ConnectionsOverview, hydrateEmail = false) => {
    setOverview(data);
    if (data.google) {
      setGoogle({ ...EMPTY_GOOGLE_CONFIG, ...data.google });
      if (hydrateEmail && typeof data.google.gmail_email === 'string') {
        setGmailEmailInput(data.google.gmail_email);
      }
    }
    if (data.enabled) {
      setEnabledMap((prev) => ({ ...prev, ...data.enabled }));
    }
  }, []);

  const fetchConnections = useCallback(
    async (hydrateEmail = false, silent = false) => {
      if (!silent) setLoadError(null);
      try {
        const res = await apiFetch('/v1/brain/connections');
        if (!res.ok) {
          throw new Error(
            await readErrorMessage(res, 'Não conseguimos carregar suas conexões agora.'),
          );
        }
        const data: ConnectionsOverview = await res.json();
        applyOverview(data, hydrateEmail);
      } catch (err) {
        if (!silent) {
          const message =
            err instanceof Error
              ? err.message
              : 'Não conseguimos falar com o motor do J.A.R.V.I.S. agora.';
          setLoadError(message);
        }
      } finally {
        if (!silent) setLoadingInitial(false);
      }
    },
    [applyOverview],
  );

  useEffect(() => {
    void fetchConnections(true);
  }, [fetchConnections]);

  // ── Toggle any integration ON/OFF ───────────────────────────────────
  const handleToggleConnection = async (id: ConnectionId, displayName: string) => {
    if (togglingId) return;
    const prevEnabled = enabledMap[id] ?? true;
    const nextEnabled = !prevEnabled;

    setTogglingId(id);
    setEnabledMap((prev) => ({ ...prev, [id]: nextEnabled }));

    try {
      const res = await apiFetch('/v1/brain/connections', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id, enabled: nextEnabled }),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res, `Não foi possível atualizar ${displayName}.`));
      }
      const data: ConnectionsOverview = await res.json();
      applyOverview(data, false);
      toast.success(nextEnabled ? `${displayName} ativado.` : `${displayName} pausado.`);
    } catch (err) {
      setEnabledMap((prev) => ({ ...prev, [id]: prevEnabled }));
      toast.error(err instanceof Error ? err.message : `Erro ao atualizar ${displayName}.`);
    } finally {
      setTogglingId(null);
    }
  };

  // ── Testar Tudo (Google + Local Apps) ───────────────────────────────
  const handleTestAll = async () => {
    if (testingAll) return;
    setTestingAll(true);
    try {
      const testRes = await apiFetch('/v1/brain/google/test', { method: 'POST' });
      if (!testRes.ok) {
        throw new Error(await readErrorMessage(testRes, 'Não foi possível testar as conexões agora.'));
      }
      const testData: GoogleTestResponse = await testRes.json();
      if (testData.config) {
        setGoogle({ ...EMPTY_GOOGLE_CONFIG, ...testData.config });
      }
      await fetchConnections(false);

      const gmailOk = Boolean(testData.gmail?.ok);
      const calOk = Boolean(testData.calendar?.ok);
      if (gmailOk && calOk) {
        toast.success('Tudo verificado: Gmail, Google Agenda e apps locais ativos.');
      } else if (gmailOk || calOk) {
        const activeName = gmailOk ? 'Gmail' : 'Google Agenda';
        toast.message(`${activeName} conectado. Confira os detalhes dos demais serviços abaixo.`);
      } else {
        toast.message('Verificação concluída. Confira o status real de cada serviço nos cartões.');
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao testar conexões.');
    } finally {
      setTestingAll(false);
    }
  };

  // ── Save & Auto-Test Gmail ──────────────────────────────────────────
  const handleSaveGmail = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savingGmail) return;

    const cleanEmail = gmailEmailInput.trim();
    const cleanPassword = gmailAppPasswordInput.trim();
    const errors: { email?: string; password?: string } = {};

    if (!cleanEmail) {
      errors.email = 'Digite seu endereço do Gmail (ex.: voce@gmail.com).';
    } else if (!cleanEmail.includes('@')) {
      errors.email = 'Digite um endereço de e-mail válido.';
    }
    if (!cleanPassword && !google.has_app_password && !google.oauth_connected) {
      errors.password = 'Cole a Senha de App de 16 letras gerada no Google.';
    }

    if (Object.keys(errors).length > 0) {
      setGmailFieldErrors(errors);
      return;
    }

    setGmailFieldErrors({});
    setSavingGmail(true);

    try {
      const patch: Record<string, string> = { gmail_email: cleanEmail };
      if (cleanPassword) {
        patch.gmail_app_password = cleanPassword;
      }

      const res = await apiFetch('/v1/brain/google/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res, 'Não foi possível salvar e testar o Gmail.'));
      }
      const data: GoogleConfigSaveResponse = await res.json();
      if (data.config) {
        setGoogle({ ...EMPTY_GOOGLE_CONFIG, ...data.config });
      }
      void fetchConnections(false, true);

      if (data.config?.gmail_connected || data.test?.gmail?.ok) {
        setGmailAppPasswordInput('');
        toast.success('Gmail conectado e verificado.');
      } else {
        const reason =
          data.config?.gmail_error ||
          data.test?.gmail?.message ||
          'O Google recusou a autenticação. Confira a Senha de App de 16 letras.';
        toast.error(reason);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao testar Gmail.');
    } finally {
      setSavingGmail(false);
    }
  };

  // ── Save & Auto-Test Google Calendar ────────────────────────────────
  const handleSaveCalendar = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savingCalendar) return;

    const cleanIcal = icalUrlInput.trim();
    if (!cleanIcal && !google.has_ical_url && !google.oauth_connected) {
      setIcalFieldError('Cole o endereço secreto iCal (.ics) copiado da sua Google Agenda.');
      return;
    }

    setIcalFieldError(null);
    setSavingCalendar(true);

    try {
      const patch: Record<string, string> = {};
      if (cleanIcal) {
        patch.ical_url = cleanIcal;
      }

      const res = await apiFetch('/v1/brain/google/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      });
      if (!res.ok) {
        throw new Error(
          await readErrorMessage(res, 'Não foi possível salvar e testar a Google Agenda.'),
        );
      }
      const data: GoogleConfigSaveResponse = await res.json();
      if (data.config) {
        setGoogle({ ...EMPTY_GOOGLE_CONFIG, ...data.config });
      }
      void fetchConnections(false, true);

      if (data.config?.calendar_connected || data.test?.calendar?.ok) {
        setIcalUrlInput('');
        toast.success('Google Agenda conectada e verificada.');
      } else {
        const reason =
          data.config?.calendar_error ||
          data.test?.calendar?.message ||
          'Não conseguimos validar o link iCal. Confira o endereço secreto copiado.';
        toast.error(reason);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao testar Google Agenda.');
    } finally {
      setSavingCalendar(false);
    }
  };

  // ── Save OAuth2 Credentials ─────────────────────────────────────────
  const handleSaveOauth = async () => {
    if (savingOauth) return;
    const cleanId = oauthClientIdInput.trim();
    const cleanSecret = oauthClientSecretInput.trim();

    if (!cleanId && !cleanSecret) {
      toast.message('Preencha o Client ID ou o Client Secret para salvar.');
      return;
    }

    setSavingOauth(true);
    try {
      const patch: Record<string, string> = {};
      if (cleanId) patch.oauth_client_id = cleanId;
      if (cleanSecret) patch.oauth_client_secret = cleanSecret;

      const res = await apiFetch('/v1/brain/google/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res, 'Não foi possível salvar as credenciais OAuth2.'));
      }
      const data: GoogleConfigSaveResponse = await res.json();
      if (data.config) {
        setGoogle({ ...EMPTY_GOOGLE_CONFIG, ...data.config });
      }
      setOauthClientIdInput('');
      setOauthClientSecretInput('');
      void fetchConnections(false, true);
      toast.success('Credenciais OAuth2 salvas. Agora clique em Conectar com Google.');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao salvar credenciais OAuth2.');
    } finally {
      setSavingOauth(false);
    }
  };

  // ── Start OAuth2 Consent Flow ───────────────────────────────────────
  const handleStartOauth = async () => {
    if (startingOauth) return;
    setStartingOauth(true);
    try {
      if (oauthClientIdInput.trim() || oauthClientSecretInput.trim()) {
        const patch: Record<string, string> = {};
        if (oauthClientIdInput.trim()) patch.oauth_client_id = oauthClientIdInput.trim();
        if (oauthClientSecretInput.trim()) patch.oauth_client_secret = oauthClientSecretInput.trim();
        const saveRes = await apiFetch('/v1/brain/google/config', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(patch),
        });
        if (!saveRes.ok) {
          throw new Error(
            await readErrorMessage(saveRes, 'Salve o Client ID e Client Secret antes de conectar.'),
          );
        }
        const savedData: GoogleConfigSaveResponse = await saveRes.json();
        if (savedData.config) {
          setGoogle({ ...EMPTY_GOOGLE_CONFIG, ...savedData.config });
        }
        setOauthClientSecretInput('');
      }

      const res = await apiFetch('/v1/brain/google/oauth/start');
      if (!res.ok) {
        throw new Error(
          await readErrorMessage(
            res,
            'Configure e salve o Client ID e Client Secret do Google OAuth2 primeiro.',
          ),
        );
      }
      const contentType = res.headers.get('content-type') || '';
      if (contentType.includes('application/json')) {
        const data = await res.json();
        if (data?.url) {
          window.open(data.url, '_blank', 'noopener,noreferrer');
          toast.success('Aba do Google aberta. Após autorizar, clique em Testar Tudo.');
          return;
        }
      }
      const fallbackUrl = `${getBase()}/v1/brain/google/oauth/start?redirect=true`;
      window.open(fallbackUrl, '_blank', 'noopener,noreferrer');
      toast.success('Autorização do Google aberta em nova aba.');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao iniciar conexão com Google.');
    } finally {
      setStartingOauth(false);
    }
  };

  // ── Honest status derivations ───────────────────────────────────────
  const gmailEnabled = enabledMap.gmail ?? true;
  const calendarEnabled = enabledMap.google_calendar ?? true;

  const gmailIsConnected = google.gmail_connected === true;
  const gmailHasError = !gmailIsConnected && Boolean(google.gmail_error?.trim());

  const calendarIsConnected = google.calendar_connected === true;
  const calendarHasError = !calendarIsConnected && Boolean(google.calendar_error?.trim());

  const lastTestedLabel = formatLastTested(google.last_tested_at);

  return (
    <div
      className="h-full w-full overflow-y-auto text-slate-100"
      style={{
        background:
          'radial-gradient(circle at 50% 0%, rgba(56, 232, 255, 0.08) 0%, #020810 46%, #020810 100%)',
        fontFamily: '"Geist Variable", "Segoe UI", system-ui, -apple-system, sans-serif',
      }}
    >
      <div className="max-w-5xl mx-auto px-5 sm:px-8 pl-14 sm:pl-16 py-6 md:py-8 flex flex-col gap-8">
        {/* Header */}
        <header className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="flex flex-col gap-2">
            <div>
              <button
                type="button"
                onClick={() => navigate('/')}
                className="inline-flex items-center gap-2 min-h-[40px] px-3.5 rounded-xl text-sm font-medium text-cyan-200 bg-[#061322]/85 hover:bg-cyan-400/15 border border-cyan-400/25 hover:border-cyan-400/50 transition cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
              >
                <ArrowLeft className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span>Voltar ao Jarvis 2.0</span>
              </button>
            </div>
            <div>
              <h1 className="text-2xl sm:text-3xl font-semibold tracking-tight text-white">
                Conexões
              </h1>
              <p className="text-sm text-slate-300 mt-1 max-w-2xl leading-relaxed">
                Conecte serviços para o J.A.R.V.I.S. agir por você
              </p>
            </div>
          </div>

          <div className="self-start sm:self-center flex flex-col sm:items-end gap-1.5">
            <button
              type="button"
              onClick={() => void handleTestAll()}
              disabled={testingAll || loadingInitial}
              className="inline-flex items-center gap-2 min-h-[44px] px-4 rounded-xl text-sm font-semibold text-cyan-100 bg-cyan-400/12 hover:bg-cyan-400/20 border border-cyan-400/35 hover:border-cyan-400/60 transition cursor-pointer disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
            >
              {testingAll ? (
                <Loader2 className="w-4 h-4 animate-spin text-cyan-300" aria-hidden="true" />
              ) : (
                <RefreshCw className="w-4 h-4 text-cyan-300" aria-hidden="true" />
              )}
              <span>{testingAll ? 'Testando…' : 'Testar Tudo'}</span>
            </button>
            {lastTestedLabel && (
              <span className="text-xs text-slate-400">
                Última verificação às {lastTestedLabel}
              </span>
            )}
          </div>
        </header>

        {/* Global Error Banner */}
        {loadError && (
          <div
            role="alert"
            className="flex flex-col sm:flex-row sm:items-center gap-3 p-4 rounded-2xl bg-rose-500/12 border border-rose-400/35 text-rose-100"
          >
            <div className="flex items-start gap-2.5">
              <AlertCircle className="w-5 h-5 text-rose-300 shrink-0 mt-0.5" aria-hidden="true" />
              <div>
                <p className="text-sm font-medium">{loadError}</p>
                <p className="text-xs text-rose-200/85 mt-0.5">
                  Verifique se o servidor local do J.A.R.V.I.S. está ativo e tente novamente.
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => void fetchConnections(true)}
              className="sm:ml-auto min-h-[40px] px-4 rounded-xl text-xs font-semibold text-white bg-rose-500/25 hover:bg-rose-500/35 border border-rose-400/40 transition cursor-pointer shrink-0"
            >
              Tentar novamente
            </button>
          </div>
        )}

        {/* Loading Skeleton */}
        {loadingInitial ? (
          <div className="flex flex-col gap-6 animate-pulse">
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
              <div className="h-80 rounded-2xl bg-[#061322]/85 border border-cyan-400/15" />
              <div className="h-80 rounded-2xl bg-[#061322]/85 border border-cyan-400/15" />
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="h-32 rounded-2xl bg-[#061322]/85 border border-cyan-400/15" />
              <div className="h-32 rounded-2xl bg-[#061322]/85 border border-cyan-400/15" />
              <div className="h-32 rounded-2xl bg-[#061322]/85 border border-cyan-400/15" />
              <div className="h-32 rounded-2xl bg-[#061322]/85 border border-cyan-400/15" />
            </div>
          </div>
        ) : (
          <>
            {/* ═══════════════════════════════════════════════════════════════ */}
            {/* SECTION 1 — GOOGLE WORKSPACE                                   */}
            {/* ═══════════════════════════════════════════════════════════════ */}
            <section aria-labelledby="section-google-heading" className="flex flex-col gap-4">
              <div>
                <h2
                  id="section-google-heading"
                  className="text-lg font-semibold text-white tracking-tight"
                >
                  Google Workspace
                </h2>
                <p className="text-sm text-slate-400 mt-0.5">
                  Conecte Gmail e Google Agenda com validação real de credenciais.
                </p>
              </div>

              <div className="grid grid-cols-1 lg:grid-cols-2 gap-5 items-start">
                {/* ── GMAIL CARD ───────────────────────────────────────────── */}
                <article
                  className={`rounded-2xl bg-[#061322]/90 border p-5 sm:p-6 flex flex-col gap-4 transition ${
                    gmailEnabled ? 'border-cyan-400/20' : 'border-white/10 opacity-80'
                  }`}
                >
                  {/* Card Top Row */}
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-center gap-3 min-w-0">
                      <div className="w-11 h-11 rounded-xl bg-amber-400/14 flex items-center justify-center text-amber-300 shrink-0">
                        <Mail className="w-5 h-5" aria-hidden="true" />
                      </div>
                      <div className="min-w-0">
                        <h3 className="text-base font-semibold text-white">Gmail</h3>
                        <p className="text-xs text-slate-300 leading-snug mt-0.5">
                          Lê e-mails recentes e envia mensagens com sua confirmação.
                        </p>
                      </div>
                    </div>

                    <ToggleSwitch
                      checked={gmailEnabled}
                      disabled={togglingId === 'gmail'}
                      label={gmailEnabled ? 'Pausar Gmail' : 'Ativar Gmail'}
                      onToggle={() => void handleToggleConnection('gmail', 'Gmail')}
                    />
                  </div>

                  {/* Honest Verified Status Row */}
                  <div className="flex flex-wrap items-center gap-2">
                    {gmailIsConnected ? (
                      <span className="inline-flex items-center gap-1.5 text-xs font-semibold px-3 py-1 rounded-full bg-emerald-500/18 text-emerald-200">
                        <CheckCircle2
                          className="w-3.5 h-3.5 text-emerald-300 shrink-0"
                          aria-hidden="true"
                        />
                        <span>Conectado</span>
                      </span>
                    ) : gmailHasError ? (
                      <span className="inline-flex items-center gap-1.5 text-xs font-semibold px-3 py-1 rounded-full bg-rose-500/18 text-rose-200">
                        <AlertTriangle
                          className="w-3.5 h-3.5 text-rose-300 shrink-0"
                          aria-hidden="true"
                        />
                        <span>Erro de autenticação</span>
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1.5 text-xs font-semibold px-3 py-1 rounded-full bg-white/[0.08] text-slate-300">
                        <XCircle
                          className="w-3.5 h-3.5 text-slate-400 shrink-0"
                          aria-hidden="true"
                        />
                        <span>Não conectado</span>
                      </span>
                    )}

                    {!gmailEnabled && (
                      <span className="inline-flex items-center gap-1 text-xs font-medium px-2.5 py-1 rounded-full bg-white/[0.07] text-slate-300">
                        <PauseCircle className="w-3.5 h-3.5 text-slate-400" aria-hidden="true" />
                        <span>Pausado</span>
                      </span>
                    )}

                    {gmailIsConnected && google.gmail_email && (
                      <span className="text-xs text-slate-300 truncate">{google.gmail_email}</span>
                    )}
                  </div>

                  {/* Exact Portuguese Error Explanation */}
                  {gmailHasError && (
                    <div
                      role="alert"
                      className="flex items-start gap-2.5 rounded-xl bg-rose-500/12 border border-rose-400/30 px-3.5 py-3 text-xs text-rose-100 leading-relaxed"
                    >
                      <AlertTriangle
                        className="w-4 h-4 text-rose-300 shrink-0 mt-0.5"
                        aria-hidden="true"
                      />
                      <p>{google.gmail_error}</p>
                    </div>
                  )}

                  {/* Unverified saved credentials note */}
                  {!gmailIsConnected && !gmailHasError && google.gmail_configured && (
                    <div className="flex items-start gap-2.5 rounded-xl bg-amber-400/10 px-3.5 py-2.5 text-xs text-amber-100 leading-relaxed">
                      <AlertCircle
                        className="w-4 h-4 text-amber-300 shrink-0 mt-0.5"
                        aria-hidden="true"
                      />
                      <p>
                        Credenciais salvas, mas ainda não testadas. Clique em{' '}
                        <strong className="font-semibold text-white">Salvar e Testar Gmail</strong>{' '}
                        para confirmar o acesso.
                      </p>
                    </div>
                  )}

                  {/* 1-Click External Helper */}
                  <div className="rounded-xl bg-white/[0.04] p-3.5 flex flex-col gap-2.5">
                    <p id="conn-gmail-helper" className="text-xs text-slate-300 leading-relaxed">
                      O Google não aceita sua senha comum aqui. Gere uma Senha de App de 16 letras e cole abaixo.
                    </p>
                    <div>
                      <a
                        href="https://myaccount.google.com/apppasswords"
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-2 min-h-[44px] px-4 rounded-xl text-xs font-semibold text-cyan-200 bg-cyan-400/10 hover:bg-cyan-400/18 border border-cyan-400/35 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                      >
                        <span>Gerar Senha de App no Google</span>
                        <ExternalLink className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                      </a>
                    </div>
                  </div>

                  {/* Gmail Form */}
                  <form onSubmit={(e) => void handleSaveGmail(e)} className="flex flex-col gap-3.5">
                    <div className="flex flex-col gap-1.5">
                      <label htmlFor="conn-gmail-email" className="text-sm font-medium text-slate-100">
                        Seu Gmail
                      </label>
                      <input
                        id="conn-gmail-email"
                        type="email"
                        autoComplete="email"
                        value={gmailEmailInput}
                        onChange={(e) => {
                          setGmailEmailInput(e.target.value);
                          if (gmailFieldErrors.email) {
                            setGmailFieldErrors((prev) => ({ ...prev, email: undefined }));
                          }
                        }}
                        aria-invalid={Boolean(gmailFieldErrors.email)}
                        placeholder="voce@gmail.com"
                        className="min-h-[44px] px-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white placeholder:text-slate-400 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40 transition"
                      />
                      {gmailFieldErrors.email && (
                        <p className="flex items-center gap-1.5 text-xs text-rose-300">
                          <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                          <span>{gmailFieldErrors.email}</span>
                        </p>
                      )}
                    </div>

                    <div className="flex flex-col gap-1.5">
                      <label
                        htmlFor="conn-gmail-password"
                        className="text-sm font-medium text-slate-100"
                      >
                        Senha de App (16 letras)
                      </label>
                      <div className="relative flex items-center">
                        <input
                          id="conn-gmail-password"
                          type={showAppPassword ? 'text' : 'password'}
                          autoComplete="new-password"
                          aria-describedby="conn-gmail-helper"
                          value={gmailAppPasswordInput}
                          onChange={(e) => {
                            setGmailAppPasswordInput(e.target.value);
                            if (gmailFieldErrors.password) {
                              setGmailFieldErrors((prev) => ({ ...prev, password: undefined }));
                            }
                          }}
                          aria-invalid={Boolean(gmailFieldErrors.password)}
                          placeholder={
                            google.has_app_password
                              ? 'Senha salva — cole uma nova para substituir'
                              : 'abcd efgh ijkl mnop'
                          }
                          className="min-h-[44px] w-full pl-3.5 pr-12 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white placeholder:text-slate-400 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40 transition"
                        />
                        <button
                          type="button"
                          onClick={() => setShowAppPassword((v) => !v)}
                          aria-label={showAppPassword ? 'Ocultar senha de app' : 'Mostrar senha de app'}
                          className="absolute right-1 inline-flex items-center justify-center min-h-[40px] min-w-[40px] rounded-lg text-slate-300 hover:text-white cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                        >
                          {showAppPassword ? (
                            <EyeOff className="w-4 h-4" aria-hidden="true" />
                          ) : (
                            <Eye className="w-4 h-4" aria-hidden="true" />
                          )}
                        </button>
                      </div>
                      {gmailFieldErrors.password && (
                        <p className="flex items-center gap-1.5 text-xs text-rose-300">
                          <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                          <span>{gmailFieldErrors.password}</span>
                        </p>
                      )}
                    </div>

                    <button
                      type="submit"
                      disabled={savingGmail}
                      className="inline-flex items-center justify-center gap-2 min-h-[44px] w-full rounded-xl bg-cyan-400 hover:bg-cyan-300 text-[#020a14] text-sm font-semibold cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
                    >
                      {savingGmail && (
                        <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                      )}
                      <span>{savingGmail ? 'Salvando e testando…' : 'Salvar e Testar Gmail'}</span>
                    </button>

                    <div className="flex items-start gap-2 text-xs text-slate-400 leading-relaxed">
                      <ShieldCheck
                        className="w-4 h-4 text-cyan-300/80 shrink-0 mt-0.5"
                        aria-hidden="true"
                      />
                      <span>
                        O J.A.R.V.I.S. nunca envia e-mails sem sua autorização explícita antes.
                      </span>
                    </div>
                  </form>
                </article>

                {/* ── GOOGLE AGENDA CARD ───────────────────────────────────── */}
                <article
                  className={`rounded-2xl bg-[#061322]/90 border p-5 sm:p-6 flex flex-col gap-4 transition ${
                    calendarEnabled ? 'border-cyan-400/20' : 'border-white/10 opacity-80'
                  }`}
                >
                  {/* Card Top Row */}
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-center gap-3 min-w-0">
                      <div className="w-11 h-11 rounded-xl bg-cyan-400/14 flex items-center justify-center text-cyan-300 shrink-0">
                        <Calendar className="w-5 h-5" aria-hidden="true" />
                      </div>
                      <div className="min-w-0">
                        <h3 className="text-base font-semibold text-white">Google Agenda</h3>
                        <p className="text-xs text-slate-300 leading-snug mt-0.5">
                          Lê compromissos de hoje e da semana para organizar seu dia.
                        </p>
                      </div>
                    </div>

                    <ToggleSwitch
                      checked={calendarEnabled}
                      disabled={togglingId === 'google_calendar'}
                      label={calendarEnabled ? 'Pausar Google Agenda' : 'Ativar Google Agenda'}
                      onToggle={() =>
                        void handleToggleConnection('google_calendar', 'Google Agenda')
                      }
                    />
                  </div>

                  {/* Honest Verified Status Row */}
                  <div className="flex flex-wrap items-center gap-2">
                    {calendarIsConnected ? (
                      <span className="inline-flex items-center gap-1.5 text-xs font-semibold px-3 py-1 rounded-full bg-emerald-500/18 text-emerald-200">
                        <CheckCircle2
                          className="w-3.5 h-3.5 text-emerald-300 shrink-0"
                          aria-hidden="true"
                        />
                        <span>Conectado</span>
                      </span>
                    ) : calendarHasError ? (
                      <span className="inline-flex items-center gap-1.5 text-xs font-semibold px-3 py-1 rounded-full bg-rose-500/18 text-rose-200">
                        <AlertTriangle
                          className="w-3.5 h-3.5 text-rose-300 shrink-0"
                          aria-hidden="true"
                        />
                        <span>Erro</span>
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1.5 text-xs font-semibold px-3 py-1 rounded-full bg-white/[0.08] text-slate-300">
                        <XCircle
                          className="w-3.5 h-3.5 text-slate-400 shrink-0"
                          aria-hidden="true"
                        />
                        <span>Não conectado</span>
                      </span>
                    )}

                    {!calendarEnabled && (
                      <span className="inline-flex items-center gap-1 text-xs font-medium px-2.5 py-1 rounded-full bg-white/[0.07] text-slate-300">
                        <PauseCircle className="w-3.5 h-3.5 text-slate-400" aria-hidden="true" />
                        <span>Pausado</span>
                      </span>
                    )}

                    {calendarIsConnected && (
                      <span className="text-xs text-slate-300">
                        {google.calendar_method === 'oauth2'
                          ? 'Via OAuth2 (leitura e criação)'
                          : 'Via link secreto iCal (leitura)'}
                      </span>
                    )}
                  </div>

                  {/* Exact Portuguese Error Explanation */}
                  {calendarHasError && (
                    <div
                      role="alert"
                      className="flex items-start gap-2.5 rounded-xl bg-rose-500/12 border border-rose-400/30 px-3.5 py-3 text-xs text-rose-100 leading-relaxed"
                    >
                      <AlertTriangle
                        className="w-4 h-4 text-rose-300 shrink-0 mt-0.5"
                        aria-hidden="true"
                      />
                      <p>{google.calendar_error}</p>
                    </div>
                  )}

                  {/* Unverified saved credentials note */}
                  {!calendarIsConnected && !calendarHasError && google.calendar_configured && (
                    <div className="flex items-start gap-2.5 rounded-xl bg-amber-400/10 px-3.5 py-2.5 text-xs text-amber-100 leading-relaxed">
                      <AlertCircle
                        className="w-4 h-4 text-amber-300 shrink-0 mt-0.5"
                        aria-hidden="true"
                      />
                      <p>
                        Link iCal salvo, mas ainda não verificado. Clique em{' '}
                        <strong className="font-semibold text-white">Salvar e Testar Agenda</strong>{' '}
                        para validar.
                      </p>
                    </div>
                  )}

                  {/* 1-Click External Helper */}
                  <div className="rounded-xl bg-white/[0.04] p-3.5 flex flex-col gap-2.5">
                    <p id="conn-ical-helper" className="text-xs text-slate-300 leading-relaxed">
                      Na sua agenda à esquerda, role até &ldquo;Integrar agenda&rdquo; e copie o
                      &ldquo;Endereço secreto no formato iCal&rdquo;.
                    </p>
                    <div>
                      <a
                        href="https://calendar.google.com/calendar/u/0/r/settings"
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-2 min-h-[44px] px-4 rounded-xl text-xs font-semibold text-cyan-200 bg-cyan-400/10 hover:bg-cyan-400/18 border border-cyan-400/35 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                      >
                        <span>Abrir Configurações da Agenda</span>
                        <ExternalLink className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                      </a>
                    </div>
                  </div>

                  {/* Calendar Form */}
                  <form
                    onSubmit={(e) => void handleSaveCalendar(e)}
                    className="flex flex-col gap-3.5"
                  >
                    <div className="flex flex-col gap-1.5">
                      <label htmlFor="conn-ical-url" className="text-sm font-medium text-slate-100">
                        Link secreto iCal (.ics)
                      </label>
                      <input
                        id="conn-ical-url"
                        type="url"
                        aria-describedby="conn-ical-helper"
                        value={icalUrlInput}
                        onChange={(e) => {
                          setIcalUrlInput(e.target.value);
                          if (icalFieldError) setIcalFieldError(null);
                        }}
                        aria-invalid={Boolean(icalFieldError)}
                        placeholder={
                          google.has_ical_url
                            ? google.ical_url_preview
                              ? `Salvo (${google.ical_url_preview}) — cole outro para substituir`
                              : 'Link salvo — cole outro para substituir'
                            : 'https://calendar.google.com/calendar/ical/.../basic.ics'
                        }
                        className="min-h-[44px] px-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white placeholder:text-slate-400 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40 transition"
                      />
                      {icalFieldError && (
                        <p className="flex items-center gap-1.5 text-xs text-rose-300">
                          <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                          <span>{icalFieldError}</span>
                        </p>
                      )}
                    </div>

                    <button
                      type="submit"
                      disabled={savingCalendar}
                      className="inline-flex items-center justify-center gap-2 min-h-[44px] w-full rounded-xl bg-cyan-400 hover:bg-cyan-300 text-[#020a14] text-sm font-semibold cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
                    >
                      {savingCalendar && (
                        <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                      )}
                      <span>
                        {savingCalendar ? 'Salvando e testando…' : 'Salvar e Testar Agenda'}
                      </span>
                    </button>

                    <p className="text-xs text-slate-400 leading-relaxed">
                      O link secreto permite leitura rápida sem precisar criar projeto no Google Cloud.
                    </p>
                  </form>
                </article>
              </div>

              {/* ── COLLAPSIBLE OAUTH2 CARD ────────────────────────────────── */}
              <div className="rounded-2xl bg-[#061322]/90 border border-cyan-400/18 overflow-hidden">
                <button
                  type="button"
                  aria-expanded={oauthExpanded}
                  onClick={() => setOauthExpanded((v) => !v)}
                  className="w-full flex items-center justify-between gap-4 px-5 sm:px-6 py-4 min-h-[60px] text-left hover:bg-white/[0.03] transition cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                >
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="w-10 h-10 rounded-xl bg-white/[0.06] flex items-center justify-center text-cyan-300 shrink-0">
                      <KeyRound className="w-4 h-4" aria-hidden="true" />
                    </div>
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-sm sm:text-base font-semibold text-white">
                          Conta Google Completa — OAuth2 (Opcional, para criar eventos na Agenda)
                        </h3>
                        {google.oauth_connected ? (
                          <span className="inline-flex items-center gap-1 text-[11px] font-semibold px-2.5 py-0.5 rounded-full bg-emerald-500/18 text-emerald-200">
                            <CheckCircle2 className="w-3 h-3 text-emerald-300" aria-hidden="true" />
                            <span>Conectado</span>
                          </span>
                        ) : (
                          <span className="text-[11px] font-medium px-2.5 py-0.5 rounded-full bg-white/[0.07] text-slate-300">
                            Opcional
                          </span>
                        )}
                      </div>
                      <p className="text-xs text-slate-400 mt-0.5">
                        {google.oauth_connected
                          ? 'Conta Google conectada via OAuth2 para leitura e criação de eventos.'
                          : 'Expanda para configurar Client ID e Client Secret se quiser criar eventos pela voz.'}
                      </p>
                    </div>
                  </div>

                  {oauthExpanded ? (
                    <ChevronUp className="w-5 h-5 text-slate-300 shrink-0" aria-hidden="true" />
                  ) : (
                    <ChevronDown className="w-5 h-5 text-slate-300 shrink-0" aria-hidden="true" />
                  )}
                </button>

                {oauthExpanded && (
                  <div className="px-5 sm:px-6 pb-5 pt-4 border-t border-white/10 flex flex-col gap-4">
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                      <div className="flex flex-col gap-1.5">
                        <label
                          htmlFor="conn-oauth-client-id"
                          className="text-sm font-medium text-slate-100"
                        >
                          Client ID
                        </label>
                        <input
                          id="conn-oauth-client-id"
                          type="text"
                          value={oauthClientIdInput}
                          onChange={(e) => setOauthClientIdInput(e.target.value)}
                          placeholder={
                            google.has_oauth_client
                              ? google.oauth_client_id_preview
                                ? `Salvo (${google.oauth_client_id_preview}) — cole outro para substituir`
                                : 'Client ID salvo — cole outro para substituir'
                              : '1234567890-xxxx.apps.googleusercontent.com'
                          }
                          className="min-h-[44px] px-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white placeholder:text-slate-400 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40"
                        />
                      </div>

                      <div className="flex flex-col gap-1.5">
                        <label
                          htmlFor="conn-oauth-client-secret"
                          className="text-sm font-medium text-slate-100"
                        >
                          Client Secret
                        </label>
                        <div className="relative flex items-center">
                          <input
                            id="conn-oauth-client-secret"
                            type={showOauthSecret ? 'text' : 'password'}
                            autoComplete="new-password"
                            value={oauthClientSecretInput}
                            onChange={(e) => setOauthClientSecretInput(e.target.value)}
                            placeholder={
                              google.has_oauth_client
                                ? 'Client Secret salvo — deixe vazio para manter'
                                : 'GOCSPX-...'
                            }
                            className="min-h-[44px] w-full pl-3.5 pr-12 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white placeholder:text-slate-400 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40"
                          />
                          <button
                            type="button"
                            onClick={() => setShowOauthSecret((v) => !v)}
                            aria-label={
                              showOauthSecret
                                ? 'Ocultar Client Secret'
                                : 'Mostrar Client Secret'
                            }
                            className="absolute right-1 inline-flex items-center justify-center min-h-[40px] min-w-[40px] rounded-lg text-slate-300 hover:text-white cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                          >
                            {showOauthSecret ? (
                              <EyeOff className="w-4 h-4" aria-hidden="true" />
                            ) : (
                              <Eye className="w-4 h-4" aria-hidden="true" />
                            )}
                          </button>
                        </div>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                      <p className="text-xs text-slate-400">
                        URI de redirecionamento:{' '}
                        <code className="text-slate-200 select-all">
                          http://127.0.0.1:8010/v1/brain/google/oauth/callback
                        </code>
                      </p>

                      <div className="flex flex-wrap items-center gap-2.5">
                        <button
                          type="button"
                          disabled={savingOauth}
                          onClick={() => void handleSaveOauth()}
                          className="inline-flex items-center justify-center gap-2 min-h-[44px] px-4 rounded-xl text-sm font-medium text-slate-100 bg-white/[0.06] hover:bg-white/[0.12] border border-white/15 transition cursor-pointer disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                        >
                          {savingOauth && (
                            <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                          )}
                          <span>{savingOauth ? 'Salvando…' : 'Salvar'}</span>
                        </button>

                        <button
                          type="button"
                          disabled={startingOauth}
                          onClick={() => void handleStartOauth()}
                          className="inline-flex items-center justify-center gap-2 min-h-[44px] px-4 rounded-xl text-sm font-semibold text-cyan-100 bg-cyan-400/14 hover:bg-cyan-400/22 border border-cyan-400/45 transition cursor-pointer disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                        >
                          {startingOauth ? (
                            <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                          ) : (
                            <ExternalLink className="w-4 h-4" aria-hidden="true" />
                          )}
                          <span>
                            {startingOauth ? 'Abrindo Google…' : 'Conectar com Google'}
                          </span>
                        </button>
                      </div>
                    </div>
                  </div>
                )}
              </div>
            </section>

            {/* ═══════════════════════════════════════════════════════════════ */}
            {/* SECTION 2 — APPS E FERRAMENTAS INTEGRADAS                      */}
            {/* ═══════════════════════════════════════════════════════════════ */}
            <section aria-labelledby="section-apps-heading" className="flex flex-col gap-4 pb-6">
              <div>
                <h2
                  id="section-apps-heading"
                  className="text-lg font-semibold text-white tracking-tight"
                >
                  Apps e Ferramentas Integradas
                </h2>
                <p className="text-sm text-slate-400 mt-0.5">
                  Ative ou pause os recursos que o J.A.R.V.I.S. pode usar no seu computador.
                </p>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {APP_CARDS_META.map((card) => {
                  const Icon = card.icon;
                  const live = overview?.connections?.[card.id];
                  const isEnabled = enabledMap[card.id] ?? live?.enabled ?? true;
                  const status: ConnectionStatus = live?.status ?? 'ready';
                  const detail = live?.detail || 'Pronto para uso';

                  let badgeClass = 'bg-emerald-500/18 text-emerald-200';
                  let badgeLabel = 'Pronto';
                  let BadgeIcon = CheckCircle2;
                  let badgeIconClass = 'text-emerald-300';

                  if (!isEnabled) {
                    badgeClass = 'bg-white/[0.08] text-slate-300';
                    badgeLabel = 'Pausado';
                    BadgeIcon = PauseCircle;
                    badgeIconClass = 'text-slate-400';
                  } else if (status === 'connected') {
                    badgeClass = 'bg-emerald-500/18 text-emerald-200';
                    badgeLabel = 'Conectado';
                    BadgeIcon = CheckCircle2;
                    badgeIconClass = 'text-emerald-300';
                  } else if (status === 'ready') {
                    badgeClass = 'bg-emerald-500/16 text-emerald-200';
                    badgeLabel = 'Pronto';
                    BadgeIcon = CheckCircle2;
                    badgeIconClass = 'text-emerald-300';
                  } else if (status === 'error') {
                    badgeClass = 'bg-rose-500/18 text-rose-200';
                    badgeLabel = 'Erro';
                    BadgeIcon = AlertTriangle;
                    badgeIconClass = 'text-rose-300';
                  } else {
                    badgeClass = 'bg-amber-400/15 text-amber-200';
                    badgeLabel = 'Não encontrado';
                    BadgeIcon = AlertCircle;
                    badgeIconClass = 'text-amber-300';
                  }

                  return (
                    <article
                      key={card.id}
                      className={`rounded-2xl bg-[#061322]/90 border p-5 flex flex-col justify-between gap-4 transition ${
                        isEnabled
                          ? 'border-cyan-400/18 hover:border-cyan-400/35'
                          : 'border-white/10 opacity-70'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-start gap-3.5 min-w-0">
                          <div
                            className={`w-11 h-11 rounded-xl ${card.accentBg} ${card.accentText} flex items-center justify-center shrink-0`}
                          >
                            <Icon className="w-5 h-5" aria-hidden="true" />
                          </div>
                          <div className="min-w-0">
                            <h3 className="text-[15px] font-semibold text-white leading-snug">
                              {card.name}
                            </h3>
                            <p className="text-xs text-slate-300 mt-1 leading-relaxed">
                              {card.description}
                            </p>
                          </div>
                        </div>

                        <ToggleSwitch
                          checked={isEnabled}
                          disabled={togglingId === card.id}
                          label={isEnabled ? `Pausar ${card.name}` : `Ativar ${card.name}`}
                          onToggle={() => void handleToggleConnection(card.id, card.name)}
                        />
                      </div>

                      <div className="flex flex-wrap items-center justify-between gap-2 pt-3 border-t border-white/[0.07]">
                        <span
                          className={`inline-flex items-center gap-1.5 text-xs font-semibold px-2.5 py-1 rounded-full ${badgeClass}`}
                        >
                          <BadgeIcon
                            className={`w-3.5 h-3.5 shrink-0 ${badgeIconClass}`}
                            aria-hidden="true"
                          />
                          <span>{badgeLabel}</span>
                        </span>

                        <span
                          title={detail}
                          className="text-xs text-slate-400 truncate max-w-[260px]"
                        >
                          {detail}
                        </span>
                      </div>
                    </article>
                  );
                })}
              </div>
            </section>
          </>
        )}
      </div>
    </div>
  );
}
