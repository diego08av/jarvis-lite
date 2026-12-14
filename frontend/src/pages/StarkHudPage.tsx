import { useEffect, useRef, useState, useCallback } from 'react';
import { toast } from 'sonner';
import {
  Activity,
  AlertTriangle,
  Bell,
  Camera,
  Eraser,
  Eye,
  EyeOff,
  MessageCircle,
  Mic,
  MicOff,
  Play,
  Plus,
  RefreshCw,
  Send,
  Settings,
  SkipForward,
  Square,
  Trash2,
  Volume1,
  Volume2,
  X,
  Zap,
} from 'lucide-react';
import { transcribeAudio, synthesizeSpeech, fetchSavings } from '../lib/api';
import { LiveVoiceClient } from '../lib/liveAudio';
import { useAppStore, generateId } from '../lib/store';
import type { ChatMessage } from '../types';

type VisualState = 'idle' | 'recording' | 'thinking' | 'speaking';
type HudPhase =
  | 'ready'
  | 'connecting'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'dictating'
  | 'muted';
type SettingsTab = 'session' | 'audio' | 'claps' | 'modes';

interface ActivityReminder {
  id: string;
  message: string;
  kind?: string;
  due_clock?: string;
  status?: string;
  repeat?: string;
}

interface ActivityBackgroundTask {
  task_id: string;
  title?: string;
  task?: string;
  status?: string;
  summary?: string;
}

interface ActivityErrorEntry {
  timestamp?: string;
  category?: string;
  title?: string;
  status?: string;
  error?: string;
  mistake?: string;
  rule?: string;
}

interface ScreenAgentStatus {
  running?: boolean;
  goal?: string;
  step?: number;
  max_steps?: number;
  status?: string;
  last_thought?: string;
}

interface BrowserAgentStatus {
  running?: boolean;
  goal?: string;
  step?: number;
  max_steps?: number;
  status?: string;
  last_thought?: string;
  url?: string;
}

interface ErrorReviewState {
  enabled?: boolean;
  interval_minutes?: number;
  last_reviewed_at?: string;
  last_report?: {
    applied_lessons_count?: number;
    improvements_count?: number;
    summary?: string;
  };
}

interface JarvisMode {
  id: string;
  name: string;
  icon: string;
  apps: string[];
  youtube_query: string;
  description: string;
}

interface ClapDevice {
  id: number;
  name: string;
  api: string;
}

interface BrowserAudioDevice {
  deviceId: string;
  label: string;
}

const DEFAULT_MODEL = 'gemini-3.5-flash-lite';
const VOICE_IN_KEY = 'jarvis_voice_input_id';
const VOICE_OUT_KEY = 'jarvis_voice_output_id';
const WAVEFORM_BAR_COUNT = 18;

const HUD_PHASE_META: Record<
  HudPhase,
  { label: string; dotClass: string; badgeClass: string; dotColor: string; glowColor: string }
> = {
  ready: {
    label: 'PRONTO',
    dotClass: 'bg-cyan-400',
    badgeClass: 'bg-cyan-400/10 text-cyan-300',
    dotColor: '#38e8ff',
    glowColor: 'rgba(56, 232, 255, 0.7)',
  },
  connecting: {
    label: 'CONECTANDO',
    dotClass: 'bg-sky-400',
    badgeClass: 'bg-sky-400/12 text-sky-300',
    dotColor: '#38bdf8',
    glowColor: 'rgba(56, 189, 248, 0.75)',
  },
  listening: {
    label: 'OUVINDO',
    dotClass: 'bg-cyan-300',
    badgeClass: 'bg-cyan-400/20 text-cyan-200',
    dotColor: '#38e8ff',
    glowColor: 'rgba(56, 232, 255, 0.95)',
  },
  thinking: {
    label: 'PENSANDO',
    dotClass: 'bg-violet-400',
    badgeClass: 'bg-violet-400/18 text-violet-200',
    dotColor: '#a78bfa',
    glowColor: 'rgba(167, 139, 250, 0.9)',
  },
  speaking: {
    label: 'FALANDO',
    dotClass: 'bg-amber-400',
    badgeClass: 'bg-amber-400/18 text-amber-200',
    dotColor: '#ffb838',
    glowColor: 'rgba(255, 184, 56, 0.9)',
  },
  dictating: {
    label: 'DITANDO',
    dotClass: 'bg-emerald-400',
    badgeClass: 'bg-emerald-400/18 text-emerald-200',
    dotColor: '#34d399',
    glowColor: 'rgba(52, 211, 153, 0.9)',
  },
  muted: {
    label: 'MUTADO',
    dotClass: 'bg-slate-400',
    badgeClass: 'bg-white/10 text-slate-300',
    dotColor: '#94a3b8',
    glowColor: 'rgba(148, 163, 184, 0.45)',
  },
};

const LIVE_TOOL_LABELS: Record<string, string> = {
  windows_control: '🪟 Controle Windows',
  get_weather: '🌦️ Clima',
  memory_manage: '💾 Memória',
  user_profile_manage: '💾 Memória',
  second_brain: '🧠 Second Brain',
  see_screen: '👁️ Analisando tela',
  draw_on_screen: '✏️ Desenhando na tela',
  click_screen: '🖱️ Clique na tela',
  web_search: '🌐 Pesquisa na web',
  background_task: '⚡ Tarefa em segundo plano',
  update_personality: '🎭 Personalidade',
  learn_lesson: '🧠 Aprendizado salvo',
  jarvis_skills: '🧩 Skill',
  google_calendar: '📅 Google Agenda',
  gmail: '✉️ Gmail',
  daily_briefing: '☀️ Briefing diário',
  reminders: '⏰ Lembretes',
  local_files: '📂 Arquivos locais',
  screen_agent: '🤖 Agente de tela',
  browser_control: '🧭 Navegador autônomo',
  error_review: '🔎 Revisão de erros',
};

function formatLiveToolLabel(name: string): string {
  return LIVE_TOOL_LABELS[name] ?? `⚙️ ${name}`;
}

function sensToThreshold(sens: number): number {
  const clamped = Math.max(0, Math.min(100, sens));
  return Number((0.5 - (clamped / 100) * 0.44).toFixed(3));
}

function thresholdToSens(threshold: number): number {
  const s = Math.round(((0.5 - threshold) / 0.44) * 100);
  return Math.max(0, Math.min(100, s));
}

function cleanTextForSpeech(raw: string): string {
  return raw
    .replace(/\[([^\]]+)\]\((?:https?:\/\/|mailto:)[^)]+\)/g, '$1')
    .replace(/https?:\/\/\S+/g, '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/[`*_#>~]/g, '')
    .replace(/^\s*[-•]\s+/gm, '')
    .replace(/\s+/g, ' ')
    .trim();
}

function splitSpeechChunks(text: string): string[] {
  const clean = cleanTextForSpeech(text);
  if (!clean) return [];
  const sentences = clean.split(/(?<=[.!?])\s+/).filter(Boolean);
  const chunks: string[] = [];
  let buf = '';

  const pushLongPart = (part: string) => {
    if (part.length <= 220) {
      chunks.push(part);
      return;
    }
    const subParts = part.split(/(?<=[,;:])\s+/).filter(Boolean);
    let subBuf = '';
    for (const sp of subParts) {
      if (subBuf && subBuf.length + sp.length + 1 > 220) {
        chunks.push(subBuf);
        subBuf = sp;
      } else {
        subBuf = subBuf ? `${subBuf} ${sp}` : sp;
      }
    }
    if (subBuf) chunks.push(subBuf);
  };

  for (const s of sentences) {
    if (buf && buf.length + s.length + 1 > 220) {
      chunks.push(buf);
      buf = '';
    }
    if (s.length > 220) {
      if (buf) {
        chunks.push(buf);
        buf = '';
      }
      pushLongPart(s);
    } else {
      buf = buf ? `${buf} ${s}` : s;
    }
  }
  if (buf) chunks.push(buf);
  return chunks;
}

export function StarkHudPage() {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const waveformBarsRef = useRef<(HTMLDivElement | null)[]>([]);
  const quickPopoverRef = useRef<HTMLDivElement | null>(null);

  const selectedModel = useAppStore((s) => s.selectedModel);
  const activeId = useAppStore((s) => s.activeId);
  const createConversation = useAppStore((s) => s.createConversation);
  const addMessage = useAppStore((s) => s.addMessage);
  const setSavings = useAppStore((s) => s.setSavings);
  const activeModel = selectedModel || DEFAULT_MODEL;

  // Core visual & interaction state
  const [visualState, setVisualState] = useState<VisualState>('idle');
  const visualStateRef = useRef<VisualState>('idle');
  const [hudPhase, setHudPhase] = useState<HudPhase>('ready');
  const audioLevelRef = useRef(0);
  const shockwaveRef = useRef(0);
  const spawnBurstRef = useRef<(n: number) => void>(() => {});

  // Minimal floating caption state
  const [replySpeaker, setReplySpeaker] = useState('');
  const [replyText, setReplyText] = useState('');
  const [inputText, setInputText] = useState('');
  const [micLevelPct, setMicLevelPct] = useState(0);

  // Subtle right-edge telemetry card (only visible while vision/tool is active)
  const [visionTelemetry, setVisionTelemetry] = useState<string | null>(null);
  const visionTelemetryTimerRef = useRef<number | null>(null);

  const flashVisionTelemetry = useCallback((text: string, durationMs = 4200) => {
    setVisionTelemetry(text);
    if (visionTelemetryTimerRef.current !== null) {
      window.clearTimeout(visionTelemetryTimerRef.current);
    }
    visionTelemetryTimerRef.current = window.setTimeout(() => {
      visionTelemetryTimerRef.current = null;
      setVisionTelemetry(null);
    }, durationMs);
  }, []);

  useEffect(() => {
    return () => {
      if (visionTelemetryTimerRef.current !== null) {
        window.clearTimeout(visionTelemetryTimerRef.current);
      }
    };
  }, []);

  // UI drawers / popovers
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsTab, setSettingsTab] = useState<SettingsTab>('session');
  const [quickPopoverOpen, setQuickPopoverOpen] = useState(false);
  const [activityOpen, setActivityOpen] = useState(false);
  const [activityLoading, setActivityLoading] = useState(false);
  const [activityReminders, setActivityReminders] = useState<ActivityReminder[]>([]);
  const [activityTasks, setActivityTasks] = useState<ActivityBackgroundTask[]>([]);
  const [activityErrors, setActivityErrors] = useState<ActivityErrorEntry[]>([]);
  const [screenAgentStatus, setScreenAgentStatus] = useState<ScreenAgentStatus | null>(null);
  const [browserAgentStatus, setBrowserAgentStatus] = useState<BrowserAgentStatus | null>(null);
  const [errorReviewState, setErrorReviewState] = useState<ErrorReviewState | null>(null);
  const [reviewRunning, setReviewRunning] = useState(false);
  const [conversationMode, setConversationMode] = useState(false);
  const [conversationSaving, setConversationSaving] = useState(false);
  const [briefingLoading, setBriefingLoading] = useState(false);
  const [newReminderMsg, setNewReminderMsg] = useState('');
  const [newReminderMins, setNewReminderMins] = useState('15');
  const [quickErrOpen, setQuickErrOpen] = useState(false);
  const [quickErrTopic, setQuickErrTopic] = useState('correcao_rapida');
  const [quickErrMistake, setQuickErrMistake] = useState('');
  const [quickErrRule, setQuickErrRule] = useState('');
  const [quickErrSaving, setQuickErrSaving] = useState(false);
  const refreshActivityRef = useRef<() => Promise<void>>(async () => {});

  // Gemini Live instant voice & automatic screen vision settings & refs
  const [liveMode, setLiveMode] = useState(true);
  const liveModeRef = useRef(true);
  const [visionEnabled, setVisionEnabled] = useState(true);
  const visionEnabledRef = useRef(true);
  const [buddyVisible, setBuddyVisible] = useState(false);
  const buddyVisibleRef = useRef(false);
  const [handsFreeMode, setHandsFreeMode] = useState(false);
  const handsFreeModeRef = useRef(false);
  const [liveMuted, setLiveMuted] = useState(false);
  const liveMutedRef = useRef(false);
  const [liveConnected, setLiveConnected] = useState(false);
  const [nativeHelperActive, setNativeHelperActive] = useState(false);
  const nativeHelperActiveRef = useRef(false);
  const liveClientRef = useRef<LiveVoiceClient | null>(null);
  const livePttGenRef = useRef(0);
  const liveTurnDoneRef = useRef(true);
  const liveOutputLevelRef = useRef(0);
  const liveThinkingTimerRef = useRef<number | null>(null);
  const lastSavedCaptionRef = useRef<{ user: string; jarvis: string }>({ user: '', jarvis: '' });
  const lastBgTaskToastRef = useRef<string>('');

  // Voice & conversation settings
  const [ttsEnabled, setTtsEnabled] = useState(true);
  const ttsEnabledRef = useRef(true);
  const [continuousMode, setContinuousMode] = useState(false);
  const continuousModeRef = useRef(false);
  const currentAudioRef = useRef<HTMLAudioElement | null>(null);
  const speechGenRef = useRef(0);

  // Recording refs
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const silenceTimerRef = useRef<number | null>(null);
  const analyserCtxRef = useRef<AudioContext | null>(null);
  const stopRecordingRef = useRef<() => Promise<void>>(async () => {});
  const cancelRecordingRef = useRef<(reason?: string) => Promise<void>>(async () => {});
  const pttActiveRef = useRef(false);
  const pttSourceRef = useRef<'local' | 'global' | null>(null);
  const isStartingRecRef = useRef(false);
  const recordStartRef = useRef(0);

  // Global dictation refs (Ctrl+Shift+V anywhere in Windows)
  const dictatingRef = useRef(false);
  const dictationGenRef = useRef(0);
  const dictationStartingRef = useRef(false);
  const dictationRecorderRef = useRef<MediaRecorder | null>(null);
  const dictationStreamRef = useRef<MediaStream | null>(null);
  const dictationChunksRef = useRef<Blob[]>([]);

  // Clap detector controls
  const [clapEnabled, setClapEnabled] = useState(true);
  const [clapSens, setClapSens] = useState(59);
  const [clapDevice, setClapDevice] = useState<number | ''>('');
  const [clapDevices, setClapDevices] = useState<ClapDevice[]>([]);

  // Browser audio devices (headset/mic input + speaker/headset output)
  const [voiceInputs, setVoiceInputs] = useState<BrowserAudioDevice[]>([]);
  const [voiceOutputs, setVoiceOutputs] = useState<BrowserAudioDevice[]>([]);
  const [selectedVoiceInput, setSelectedVoiceInput] = useState<string>(
    () => localStorage.getItem(VOICE_IN_KEY) || '',
  );
  const [selectedVoiceOutput, setSelectedVoiceOutput] = useState<string>(
    () => localStorage.getItem(VOICE_OUT_KEY) || '',
  );
  const selectedVoiceInputRef = useRef(selectedVoiceInput);
  const selectedVoiceOutputRef = useRef(selectedVoiceOutput);

  useEffect(() => {
    selectedVoiceInputRef.current = selectedVoiceInput;
    localStorage.setItem(VOICE_IN_KEY, selectedVoiceInput);
  }, [selectedVoiceInput]);

  useEffect(() => {
    selectedVoiceOutputRef.current = selectedVoiceOutput;
    localStorage.setItem(VOICE_OUT_KEY, selectedVoiceOutput);
  }, [selectedVoiceOutput]);

  const refreshBrowserAudioDevices = useCallback(async (requestPermission = false) => {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    try {
      if (requestPermission && navigator.mediaDevices.getUserMedia) {
        try {
          const temp = await navigator.mediaDevices.getUserMedia({ audio: true });
          temp.getTracks().forEach((t) => t.stop());
        } catch {
          // permission denied or unavailable
        }
      }
      const list = await navigator.mediaDevices.enumerateDevices();
      const inputs: BrowserAudioDevice[] = [];
      const outputs: BrowserAudioDevice[] = [];
      let inIdx = 1;
      let outIdx = 1;
      for (const dev of list) {
        if (dev.kind === 'audioinput') {
          inputs.push({
            deviceId: dev.deviceId,
            label: dev.label || `Microfone ${inIdx++}`,
          });
        } else if (dev.kind === 'audiooutput') {
          outputs.push({
            deviceId: dev.deviceId,
            label: dev.label || `Saída de áudio ${outIdx++}`,
          });
        }
      }
      setVoiceInputs(inputs);
      setVoiceOutputs(outputs);
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    void refreshBrowserAudioDevices(false);
    const handler = () => {
      void refreshBrowserAudioDevices(false);
    };
    navigator.mediaDevices?.addEventListener?.('devicechange', handler);
    return () => {
      navigator.mediaDevices?.removeEventListener?.('devicechange', handler);
    };
  }, [refreshBrowserAudioDevices]);

  // Modes (Modo Foco, Estudo, Música, Trabalho...)
  const [modes, setModes] = useState<JarvisMode[]>([]);
  const [newModeName, setNewModeName] = useState('');
  const [newModeIcon, setNewModeIcon] = useState('⚡');
  const [newModeApps, setNewModeApps] = useState('');
  const [newModeYt, setNewModeYt] = useState('');

  useEffect(() => {
    visualStateRef.current = visualState;
  }, [visualState]);

  useEffect(() => {
    ttsEnabledRef.current = ttsEnabled;
  }, [ttsEnabled]);

  useEffect(() => {
    continuousModeRef.current = continuousMode;
  }, [continuousMode]);

  useEffect(() => {
    visionEnabledRef.current = visionEnabled;
  }, [visionEnabled]);

  // Close quick popover on outside click
  useEffect(() => {
    if (!quickPopoverOpen) return;
    const handlePointerDown = (e: MouseEvent) => {
      if (quickPopoverRef.current && !quickPopoverRef.current.contains(e.target as Node)) {
        setQuickPopoverOpen(false);
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, [quickPopoverOpen]);

  // Escape closes drawers and popovers cleanly
  useEffect(() => {
    const onEscape = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (quickPopoverOpen) {
        setQuickPopoverOpen(false);
      } else if (settingsOpen) {
        setSettingsOpen(false);
      }
    };
    window.addEventListener('keydown', onEscape);
    return () => window.removeEventListener('keydown', onEscape);
  }, [quickPopoverOpen, settingsOpen]);

  // Chime sound via Web Audio API
  const playChime = useCallback((kind: 'activate' | 'done' = 'activate') => {
    try {
      const AudioCtx =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      const ctx = new AudioCtx();
      const now = ctx.currentTime;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.type = 'sine';
      if (kind === 'activate') {
        osc.frequency.setValueAtTime(520, now);
        osc.frequency.exponentialRampToValueAtTime(1040, now + 0.13);
      } else {
        osc.frequency.setValueAtTime(880, now);
        osc.frequency.exponentialRampToValueAtTime(660, now + 0.1);
      }
      gain.gain.setValueAtTime(0.11, now);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.25);
      osc.start(now);
      osc.stop(now + 0.26);
    } catch {
      // ignore audio context errors
    }
  }, []);

  // Stop any playing TTS audio
  const stopAudio = useCallback(() => {
    speechGenRef.current += 1;
    if (currentAudioRef.current) {
      currentAudioRef.current.pause();
      currentAudioRef.current = null;
    }
  }, []);

  // Speak text using chunked prefetch TTS so long replies play smoothly
  const speakText = useCallback(
    async (text: string, onComplete?: () => void) => {
      const chunks = splitSpeechChunks(text);
      if (!ttsEnabledRef.current || chunks.length === 0) {
        setVisualState('idle');
        setHudPhase('ready');
        onComplete?.();
        return;
      }
      stopAudio();
      const gen = speechGenRef.current;
      setVisualState('speaking');
      setHudPhase('speaking');

      const playBlob = async (blob: Blob): Promise<void> => {
        if (gen !== speechGenRef.current) return;
        const url = URL.createObjectURL(blob);
        const audio = new Audio(url) as HTMLAudioElement & {
          setSinkId?: (id: string) => Promise<void>;
        };
        if (selectedVoiceOutputRef.current && typeof audio.setSinkId === 'function') {
          try {
            await audio.setSinkId(selectedVoiceOutputRef.current);
          } catch {
            // fallback to default audio output
          }
        }
        if (gen !== speechGenRef.current) {
          URL.revokeObjectURL(url);
          return;
        }
        currentAudioRef.current = audio;
        await new Promise<void>((resolve) => {
          const finish = () => {
            URL.revokeObjectURL(url);
            if (currentAudioRef.current === audio) {
              currentAudioRef.current = null;
            }
            resolve();
          };
          audio.onended = finish;
          audio.onerror = finish;
          audio.play().catch(finish);
        });
      };

      try {
        let nextPromise: Promise<Blob> | null = synthesizeSpeech(chunks[0]);
        for (let i = 0; i < chunks.length; i++) {
          if (gen !== speechGenRef.current) return;
          const blob = await nextPromise!;
          if (gen !== speechGenRef.current) return;
          nextPromise = i + 1 < chunks.length ? synthesizeSpeech(chunks[i + 1]) : null;
          await playBlob(blob);
        }
        if (gen === speechGenRef.current) {
          setVisualState('idle');
          setHudPhase('ready');
          onComplete?.();
        }
      } catch {
        if (gen === speechGenRef.current) {
          setVisualState('idle');
          setHudPhase('ready');
          onComplete?.();
        }
      }
    },
    [stopAudio],
  );

  // Forward ref for voice recording (continuous loop / push-to-talk)
  const startRecordingRef = useRef<(opts?: { pushToTalk?: boolean }) => Promise<void>>(
    async () => {},
  );
  const welcomeFiredRef = useRef(false);

  // Send user text to OpenJarvis API (/v1/chat/completions) and speak the reply
  const sendToJarvis = useCallback(
    async (rawText: string) => {
      const clean = rawText.trim();
      if (!clean) return;
      stopAudio();
      const modelToUse = selectedModel || DEFAULT_MODEL;
      setVisualState('thinking');
      setHudPhase('thinking');
      setReplySpeaker('VOCÊ');
      setReplyText(clean);
      spawnBurstRef.current(18);

      let convId = activeId;
      if (!convId) {
        convId = createConversation(modelToUse);
      }

      const userMsg: ChatMessage = {
        id: generateId(),
        role: 'user',
        content: clean,
        timestamp: Date.now(),
      };
      addMessage(convId, userMsg);

      const currentMessages = useAppStore.getState().messages;
      const apiHistory = currentMessages
        .slice(-10)
        .map((m) => ({ role: m.role, content: m.content }));

      try {
        const res = await fetch('/v1/chat/completions', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            model: modelToUse,
            messages: [
              {
                role: 'system',
                content:
                  'Você é o J.A.R.V.I.S., assistente pessoal estilo Tony Stark rodando no Windows do usuário. ' +
                  'Responda sempre em português do Brasil, de forma natural, direta e elegante (sem markdown excessivo, pois suas respostas serão faladas em voz alta). ' +
                  'Para comandos rápidos, dê respostas curtas (1 a 2 frases); para perguntas detalhadas ou conversas, responda de forma natural e completa. ' +
                  'REGRA CRÍTICA: NUNCA diga que abriu um app, site, música, vídeo, modo ou digitou algo na tela sem ANTES chamar a ferramenta windows_control e receber o resultado dela. ' +
                  'Sempre chame windows_control quando o usuário pedir para abrir qualquer app, ativar modos (Modo Foco, Estudo, Música, Trabalho), tocar música/vídeo no YouTube, abrir ou tocar música/playlist no Spotify (use action="spotify" e target="nome da música, artista ou playlist" — nunca use open_app para tocar músicas no Spotify, pois action="spotify" busca e dá play automático), controlar volume/mídia, ou digitar/escrever algo na tela (use action="type_text", target="texto exato a digitar", app="nome do app opcional" e press_enter=true se pedir para enviar/dar enter).',
              },
              ...apiHistory,
            ],
            stream: false,
          }),
        });
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        const data = await res.json();
        const reply: string =
          data?.choices?.[0]?.message?.content?.trim() || 'Comando processado, senhor.';

        const assistantMsg: ChatMessage = {
          id: generateId(),
          role: 'assistant',
          content: reply,
          timestamp: Date.now(),
          usage: data?.usage,
        };
        addMessage(convId, assistantMsg);
        void fetchSavings().then(setSavings).catch(() => {});

        setReplySpeaker('J.A.R.V.I.S.');
        setReplyText(reply);
        spawnBurstRef.current(14);

        await speakText(reply, () => {
          if (continuousModeRef.current) {
            setTimeout(() => {
              void startRecordingRef.current();
            }, 350);
          }
        });
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Erro desconhecido';
        setReplySpeaker('AVISO');
        setReplyText(`Sem resposta do servidor (${msg}). Tente novamente.`);
        setVisualState('idle');
        setHudPhase('ready');
      }
    },
    [activeId, addMessage, createConversation, selectedModel, setSavings, speakText, stopAudio],
  );

  // Cancel recording cleanly (e.g. 6s without speech or quick PTT tap) without calling STT API
  const cancelRecording = useCallback(async (reason?: string) => {
    pttActiveRef.current = false;
    isStartingRecRef.current = false;
    if (silenceTimerRef.current !== null) {
      clearTimeout(silenceTimerRef.current);
      silenceTimerRef.current = null;
    }
    if (analyserCtxRef.current) {
      try {
        await analyserCtxRef.current.close();
      } catch {
        // ignore
      }
      analyserCtxRef.current = null;
    }
    const recorder = mediaRecorderRef.current;
    if (recorder) {
      recorder.ondataavailable = null;
      recorder.onstop = null;
      if (recorder.state === 'recording') {
        try {
          recorder.stop();
        } catch {
          // ignore
        }
      }
      mediaRecorderRef.current = null;
    }
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    chunksRef.current = [];
    visualStateRef.current = 'idle';
    setVisualState('idle');
    setHudPhase('ready');
    if (reason) {
      setReplySpeaker('AVISO');
      setReplyText(reason);
    }
  }, []);

  cancelRecordingRef.current = cancelRecording;

  // Voice recording (Gemini STT -> auto send to Jarvis!)
  const startRecording = useCallback(
    async (opts?: { pushToTalk?: boolean }) => {
      const isPtt = Boolean(opts?.pushToTalk);
      if (visualStateRef.current === 'recording' || isStartingRecRef.current) return;
      isStartingRecRef.current = true;
      stopAudio();
      if (!navigator.mediaDevices?.getUserMedia) {
        isStartingRecRef.current = false;
        toast.error('Microfone não suportado neste navegador.');
        return;
      }
      try {
        const audioConstraint: MediaTrackConstraints = {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          ...(selectedVoiceInputRef.current
            ? { deviceId: { ideal: selectedVoiceInputRef.current } }
            : {}),
        };
        const stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraint });
        if (isPtt && !pttActiveRef.current) {
          stream.getTracks().forEach((t) => t.stop());
          toast.info('Segure o botão ou a tecla V enquanto fala.');
          return;
        }
        streamRef.current = stream;
        void refreshBrowserAudioDevices(false);

        const recorderOptions: MediaRecorderOptions =
          typeof MediaRecorder.isTypeSupported === 'function' &&
          MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
            ? { mimeType: 'audio/webm;codecs=opus', audioBitsPerSecond: 64000 }
            : {};
        const recorder = new MediaRecorder(stream, recorderOptions);
        chunksRef.current = [];
        recorder.ondataavailable = (e) => {
          if (e.data.size > 0) chunksRef.current.push(e.data);
        };
        recorder.start(250);
        mediaRecorderRef.current = recorder;
        recordStartRef.current = performance.now();
        shockwaveRef.current = 1.0;
        spawnBurstRef.current(22);
        playChime('activate');
        visualStateRef.current = 'recording';
        setVisualState('recording');
        setHudPhase('listening');
        setReplySpeaker('VOCÊ');
        setReplyText(isPtt ? 'Ouvindo...' : 'Pode falar...');

        // Live audio level + adaptive VAD (disabled in PTT mode so holding V never cuts off)
        try {
          const AudioCtx =
            window.AudioContext ||
            (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
          const actx = new AudioCtx();
          analyserCtxRef.current = actx;
          const source = actx.createMediaStreamSource(stream);
          const analyser = actx.createAnalyser();
          analyser.fftSize = 512;
          source.connect(analyser);
          const dataArr = new Uint8Array(analyser.fftSize);
          const ambientSamples: number[] = [];
          let ambientRms = 0.006;
          let calibrated = false;
          let heardSpeech = false;
          let firstSpeechAt = 0;
          let silenceStart = 0;
          const recordStart = performance.now();

          const checkSilence = () => {
            if (visualStateRef.current !== 'recording') return;
            analyser.getByteTimeDomainData(dataArr);
            let sum = 0;
            for (let i = 0; i < dataArr.length; i++) {
              const v = (dataArr[i] - 128) / 128;
              sum += v * v;
            }
            const rms = Math.sqrt(sum / dataArr.length);
            audioLevelRef.current = Math.min(1, rms * 5);
            const now = performance.now();

            if (isPtt) {
              silenceTimerRef.current = window.setTimeout(checkSilence, 100);
              return;
            }

            if (!calibrated) {
              if (rms < 0.025) ambientSamples.push(rms);
              if (now - recordStart >= 350) {
                if (ambientSamples.length > 0) {
                  ambientRms = ambientSamples.reduce((a, b) => a + b, 0) / ambientSamples.length;
                }
                calibrated = true;
              }
            }

            const speechThresh = Math.max(0.02, Math.min(0.055, ambientRms * 2.8));
            if (rms > speechThresh) {
              if (!heardSpeech) firstSpeechAt = now;
              heardSpeech = true;
              silenceStart = 0;
            } else if (heardSpeech) {
              if (!silenceStart) silenceStart = now;
              const spokenMs = now - firstSpeechAt;
              const silenceLimit = spokenMs >= 2000 ? 3000 : 2200;
              if (now - silenceStart > silenceLimit) {
                void stopRecordingRef.current();
                return;
              }
            } else if (now - recordStart >= 6000) {
              void cancelRecordingRef.current('Nenhuma fala detectada.');
              return;
            }
            silenceTimerRef.current = window.setTimeout(checkSilence, 100);
          };
          silenceTimerRef.current = window.setTimeout(checkSilence, 100);
        } catch {
          // Fallback to manual stop if AudioContext unavailable
        }
      } catch {
        pttActiveRef.current = false;
        visualStateRef.current = 'idle';
        toast.error('Permita o acesso ao microfone no navegador.');
        setVisualState('idle');
        setHudPhase('ready');
      } finally {
        isStartingRecRef.current = false;
      }
    },
    [playChime, refreshBrowserAudioDevices, stopAudio],
  );

  startRecordingRef.current = startRecording;

  const stopRecordingAndSend = useCallback(async () => {
    pttActiveRef.current = false;
    if (silenceTimerRef.current !== null) {
      clearTimeout(silenceTimerRef.current);
      silenceTimerRef.current = null;
    }
    const recorder = mediaRecorderRef.current;
    if (!recorder || recorder.state !== 'recording') return;
    mediaRecorderRef.current = null;

    visualStateRef.current = 'thinking';
    setVisualState('thinking');
    setHudPhase('thinking');
    playChime('done');

    // Keep capturing 150ms after releasing V so the final syllable isn't cut off
    await new Promise<void>((resolve) => window.setTimeout(resolve, 150));

    if (analyserCtxRef.current) {
      try {
        await analyserCtxRef.current.close();
      } catch {
        // ignore
      }
      analyserCtxRef.current = null;
    }

    const blob: Blob = await new Promise((resolve) => {
      const finish = () => {
        streamRef.current?.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
        const out = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' });
        chunksRef.current = [];
        resolve(out);
      };
      if (recorder.state !== 'recording') {
        finish();
        return;
      }
      recorder.onstop = finish;
      recorder.stop();
    });

    try {
      const result = await transcribeAudio(blob, 'recording.webm', {
        language: 'pt',
        hotwords:
          'Jarvis, Spotify, YouTube, WhatsApp, Chrome, Edge, Obsidian, VS Code, Discord, Modo Foco, Modo Estudo, Modo Música, Modo Trabalho, Matuê',
      });
      const transcript = (result.text || '').trim();
      if (!transcript) {
        setReplySpeaker('AVISO');
        setReplyText('Não ouvi nenhuma fala. Tente novamente.');
        visualStateRef.current = 'idle';
        setVisualState('idle');
        setHudPhase('ready');
        return;
      }
      await sendToJarvis(transcript);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Falha na transcrição';
      toast.error(msg);
      visualStateRef.current = 'idle';
      setVisualState('idle');
      setHudPhase('ready');
    }
  }, [playChime, sendToJarvis]);

  stopRecordingRef.current = stopRecordingAndSend;

  // =========================================================================
  // GEMINI LIVE INSTANT VOICE CLIENT (16 kHz IN / 24 kHz OUT WEBSOCKET)
  // =========================================================================
  const clearLiveThinkingTimer = useCallback(() => {
    if (liveThinkingTimerRef.current !== null) {
      window.clearTimeout(liveThinkingTimerRef.current);
      liveThinkingTimerRef.current = null;
    }
  }, []);

  const armLiveThinkingTimer = useCallback(() => {
    clearLiveThinkingTimer();
    liveThinkingTimerRef.current = window.setTimeout(() => {
      liveThinkingTimerRef.current = null;
      if (!liveModeRef.current) return;
      if (visualStateRef.current === 'thinking' && !liveClientRef.current?.isPlaying()) {
        if (handsFreeModeRef.current && !liveMutedRef.current) {
          visualStateRef.current = 'recording';
          setVisualState('recording');
          setHudPhase('listening');
        } else {
          visualStateRef.current = 'idle';
          setVisualState('idle');
          setHudPhase(handsFreeModeRef.current ? 'muted' : 'ready');
        }
      }
    }, 15000);
  }, [clearLiveThinkingTimer]);

  const saveLiveMessage = useCallback((role: 'user' | 'assistant', rawText: string) => {
    const content = rawText.trim();
    if (!content) return;
    const key = role === 'user' ? 'user' : 'jarvis';
    if (lastSavedCaptionRef.current[key] === content) return;
    lastSavedCaptionRef.current[key] = content;

    const state = useAppStore.getState();
    const convId =
      state.activeId || state.createConversation(state.selectedModel || DEFAULT_MODEL);
    state.addMessage(convId, {
      id: generateId(),
      role,
      content,
      timestamp: Date.now(),
    });
  }, []);

  const notifyDesktopBuddyIdle = useCallback(() => {
    void fetch('/v1/desktop/overlay', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'buddy_state', state: 'idle' }),
    }).catch(() => {});
  }, []);

  const sendNativeLiveControl = useCallback(
    async (payload: Record<string, unknown>): Promise<boolean> => {
      try {
        const res = await fetch('/v1/desktop/live-control', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (!res.ok) return false;
        const data = (await res.json()) as {
          ok?: boolean;
          native_audio_active?: boolean;
        };
        if (typeof data.native_audio_active === 'boolean') {
          nativeHelperActiveRef.current = data.native_audio_active;
          setNativeHelperActive(data.native_audio_active);
        }
        return Boolean(data.ok);
      } catch {
        return false;
      }
    },
    [],
  );

  const disconnectLive = useCallback(() => {
    clearLiveThinkingTimer();
    livePttGenRef.current += 1;
    pttActiveRef.current = false;
    liveOutputLevelRef.current = 0;
    liveTurnDoneRef.current = true;
    lastSavedCaptionRef.current = { user: '', jarvis: '' };
    const client = liveClientRef.current;
    liveClientRef.current = null;
    if (client) {
      client.disconnect();
      notifyDesktopBuddyIdle();
    }
    setLiveConnected(false);
    setLiveMuted(false);
    liveMutedRef.current = false;
  }, [clearLiveThinkingTimer, notifyDesktopBuddyIdle]);

  const ensureLiveConnected = useCallback(async (): Promise<LiveVoiceClient | null> => {
    if (liveClientRef.current?.isConnected()) {
      return liveClientRef.current;
    }
    if (liveClientRef.current) {
      const existing = liveClientRef.current;
      try {
        await existing.connect();
        if (liveClientRef.current === existing && existing.isConnected()) {
          setLiveConnected(true);
          return existing;
        }
      } catch {
        return null;
      }
      return null;
    }

    const client = new LiveVoiceClient({
      inputDeviceId: selectedVoiceInputRef.current || undefined,
      outputDeviceId: selectedVoiceOutputRef.current || undefined,
      onLevel: (level) => {
        if (!liveModeRef.current) return;
        audioLevelRef.current = level;
        setMicLevelPct(Math.min(100, Math.round(level * 100)));
      },
      onOutputLevel: (level) => {
        liveOutputLevelRef.current = level;
      },
      onPlaybackStateChange: (playing) => {
        if (!liveModeRef.current) return;
        if (playing) {
          clearLiveThinkingTimer();
          visualStateRef.current = 'speaking';
          setVisualState('speaking');
          setHudPhase('speaking');
        } else if (liveTurnDoneRef.current) {
          if (pttActiveRef.current) {
            visualStateRef.current = 'recording';
            setVisualState('recording');
            setHudPhase('listening');
          } else if (handsFreeModeRef.current && !liveMutedRef.current) {
            visualStateRef.current = 'recording';
            setVisualState('recording');
            setHudPhase('listening');
          } else {
            visualStateRef.current = 'idle';
            setVisualState('idle');
            setHudPhase(handsFreeModeRef.current ? 'muted' : 'ready');
            notifyDesktopBuddyIdle();
          }
        }
      },
      onState: (st) => {
        if (!liveModeRef.current) return;
        if (st === 'connecting') {
          setHudPhase('connecting');
        } else if (st === 'listening') {
          clearLiveThinkingTimer();
          if (pttActiveRef.current) {
            visualStateRef.current = 'recording';
            setVisualState('recording');
            setHudPhase('listening');
          } else if (handsFreeModeRef.current && !liveMutedRef.current) {
            visualStateRef.current = 'recording';
            setVisualState('recording');
            setHudPhase('listening');
          } else if (!client.isPlaying()) {
            visualStateRef.current = 'idle';
            setVisualState('idle');
            setHudPhase(handsFreeModeRef.current ? 'muted' : 'ready');
            notifyDesktopBuddyIdle();
          }
        } else if (st === 'thinking') {
          liveTurnDoneRef.current = false;
          visualStateRef.current = 'thinking';
          setVisualState('thinking');
          setHudPhase('thinking');
          armLiveThinkingTimer();
        } else if (st === 'speaking') {
          clearLiveThinkingTimer();
          liveTurnDoneRef.current = false;
          visualStateRef.current = 'speaking';
          setVisualState('speaking');
          setHudPhase('speaking');
        } else if (st === 'closed') {
          clearLiveThinkingTimer();
          setLiveConnected(false);
          if (liveClientRef.current === client) {
            liveClientRef.current = null;
          }
          pttActiveRef.current = false;
          if (handsFreeModeRef.current) {
            handsFreeModeRef.current = false;
            setHandsFreeMode(false);
          }
          liveMutedRef.current = false;
          setLiveMuted(false);
          visualStateRef.current = 'idle';
          setVisualState('idle');
          setHudPhase('ready');
        }
      },
      onCaption: ({ who, text, done }) => {
        if (!liveModeRef.current) return;
        const trimmed = text.trim();
        if (!trimmed) return;
        if (who === 'user') {
          setReplySpeaker('VOCÊ');
          setReplyText(trimmed);
          if (done) {
            saveLiveMessage('user', trimmed);
          }
        } else {
          clearLiveThinkingTimer();
          if (!done) {
            liveTurnDoneRef.current = false;
          }
          setReplySpeaker('J.A.R.V.I.S.');
          setReplyText(trimmed);
          if (done) {
            saveLiveMessage('assistant', trimmed);
          }
        }
      },
      onInterrupted: () => {
        if (!liveModeRef.current) return;
        clearLiveThinkingTimer();
        liveTurnDoneRef.current = true;
        lastSavedCaptionRef.current = { user: '', jarvis: '' };
        spawnBurstRef.current(12);
        if (pttActiveRef.current) {
          visualStateRef.current = 'recording';
          setVisualState('recording');
          setHudPhase('listening');
        } else if (handsFreeModeRef.current && !liveMutedRef.current) {
          visualStateRef.current = 'recording';
          setVisualState('recording');
          setHudPhase('listening');
        } else {
          visualStateRef.current = 'idle';
          setVisualState('idle');
          setHudPhase('ready');
          notifyDesktopBuddyIdle();
        }
      },
      onTurnComplete: () => {
        if (!liveModeRef.current) return;
        clearLiveThinkingTimer();
        liveTurnDoneRef.current = true;
        lastSavedCaptionRef.current = { user: '', jarvis: '' };
        if (!handsFreeModeRef.current && !pttActiveRef.current) {
          notifyDesktopBuddyIdle();
        }
        if (!client.isPlaying()) {
          if (pttActiveRef.current) {
            visualStateRef.current = 'recording';
            setVisualState('recording');
            setHudPhase('listening');
          } else if (handsFreeModeRef.current && !liveMutedRef.current) {
            visualStateRef.current = 'recording';
            setVisualState('recording');
            setHudPhase('listening');
          } else {
            visualStateRef.current = 'idle';
            setVisualState('idle');
            setHudPhase(handsFreeModeRef.current ? 'muted' : 'ready');
          }
        }
      },
      onTool: ({ name }) => {
        if (!liveModeRef.current) return;
        const label = formatLiveToolLabel(name);
        flashVisionTelemetry(label, 4800);
        toast.info(label, { duration: 2200 });
        spawnBurstRef.current(16);
        armLiveThinkingTimer();
      },
      onVision: () => {
        if (!liveModeRef.current) return;
        flashVisionTelemetry('Monitor capturado', 3200);
        spawnBurstRef.current(8);
      },
      onError: ({ reason, message }) => {
        clearLiveThinkingTimer();
        const text = message || 'Erro na conexão Gemini Live.';
        if (reason === 'key' || reason === 'quota') {
          toast.error(`${text} Alternando para modo Clássico.`);
          liveModeRef.current = false;
          setLiveMode(false);
          handsFreeModeRef.current = false;
          setHandsFreeMode(false);
          disconnectLive();
          visualStateRef.current = 'idle';
          setVisualState('idle');
          setHudPhase('ready');
          setReplySpeaker('AVISO');
          setReplyText('Modo Clássico ativado por indisponibilidade do Live.');
        } else {
          toast.error(text);
          if (handsFreeModeRef.current) {
            handsFreeModeRef.current = false;
            setHandsFreeMode(false);
          }
          disconnectLive();
          visualStateRef.current = 'idle';
          setVisualState('idle');
          setHudPhase('ready');
          setReplySpeaker('AVISO');
          setReplyText(text);
        }
      },
    });

    client.setOutputMuted(!ttsEnabledRef.current);
    liveClientRef.current = client;

    try {
      await client.connect();
      if (liveClientRef.current !== client || !liveModeRef.current) {
        client.disconnect();
        return null;
      }
      setLiveConnected(true);
      void refreshBrowserAudioDevices(false);
      return client;
    } catch (err) {
      if (liveClientRef.current === client) {
        liveClientRef.current = null;
      }
      client.disconnect();
      setLiveConnected(false);
      const msg = err instanceof Error ? err.message : 'Falha ao conectar ao modo Live.';
      toast.error(msg);
      visualStateRef.current = 'idle';
      setVisualState('idle');
      setHudPhase('ready');
      setReplySpeaker('AVISO');
      setReplyText(msg);
      return null;
    }
  }, [
    armLiveThinkingTimer,
    clearLiveThinkingTimer,
    disconnectLive,
    flashVisionTelemetry,
    notifyDesktopBuddyIdle,
    refreshBrowserAudioDevices,
    saveLiveMessage,
  ]);

  const toggleHandsFreeMode = useCallback(async () => {
    // If Classic mode is active, seamlessly upgrade to Live before starting Conversa Livre
    if (!liveModeRef.current) {
      liveModeRef.current = true;
      setLiveMode(true);
      stopAudio();
      if (visualStateRef.current === 'recording') {
        await cancelRecordingRef.current();
      }
    }

    if (nativeHelperActiveRef.current) {
      stopAudio();
      disconnectLive();
      lastSavedCaptionRef.current = { user: '', jarvis: '' };
      const ok = await sendNativeLiveControl({ action: 'toggle_open_call' });
      if (!ok) {
        toast.error('Orbe desktop não respondeu ao comando de chamada.');
      }
      return;
    }

    if (handsFreeModeRef.current) {
      handsFreeModeRef.current = false;
      setHandsFreeMode(false);
      disconnectLive();
      visualStateRef.current = 'idle';
      setVisualState('idle');
      setHudPhase('ready');
      setReplySpeaker('');
      setReplyText('');
      toast.info('Conversa livre desativada.');
      return;
    }

    stopAudio();
    handsFreeModeRef.current = true;
    setHandsFreeMode(true);
    liveMutedRef.current = false;
    setLiveMuted(false);
    setHudPhase('connecting');
    setReplySpeaker('J.A.R.V.I.S.');
    setReplyText('Conectando conversa livre...');

    const client = await ensureLiveConnected();
    if (!client || !liveModeRef.current || !handsFreeModeRef.current) {
      if (!client && handsFreeModeRef.current) {
        handsFreeModeRef.current = false;
        setHandsFreeMode(false);
      }
      return;
    }
    client.flushPlayback();
    client.setMicGate(true);
    if (visionEnabledRef.current) {
      client.captureScreen('cursor');
      flashVisionTelemetry('Monitor capturado', 3200);
    }
    shockwaveRef.current = 1.0;
    spawnBurstRef.current(22);
    playChime('activate');
    visualStateRef.current = 'recording';
    setVisualState('recording');
    setHudPhase('listening');
    setReplySpeaker('J.A.R.V.I.S.');
    setReplyText('Conversa livre ativa. Pode falar.');
  }, [disconnectLive, ensureLiveConnected, flashVisionTelemetry, playChime, sendNativeLiveControl, stopAudio]);

  const toggleLiveMode = useCallback(() => {
    const next = !liveModeRef.current;
    liveModeRef.current = next;
    setLiveMode(next);

    if (!next) {
      if (nativeHelperActiveRef.current && handsFreeModeRef.current) {
        void sendNativeLiveControl({ action: 'stop_open_call' });
      }
      handsFreeModeRef.current = false;
      setHandsFreeMode(false);
      disconnectLive();
      visualStateRef.current = 'idle';
      setVisualState('idle');
      setHudPhase('ready');
      setReplySpeaker('');
      setReplyText('');
      toast.info('Modo Clássico ativado.');
    } else {
      stopAudio();
      if (visualStateRef.current === 'recording') {
        void cancelRecordingRef.current();
      }
      visualStateRef.current = 'idle';
      setVisualState('idle');
      setHudPhase('ready');
      setReplySpeaker('');
      setReplyText('');
      toast.success('Modo Gemini Live ativado.');
    }
  }, [disconnectLive, sendNativeLiveControl, stopAudio]);

  const handleHandsFreeAction = useCallback(() => {
    if (nativeHelperActiveRef.current && liveModeRef.current) {
      void sendNativeLiveControl({ action: 'hands_free_action' });
      return;
    }
    const client = liveClientRef.current;
    if (!client || !client.isConnected()) {
      void toggleHandsFreeMode();
      return;
    }
    if (visualStateRef.current === 'speaking' || client.isPlaying()) {
      client.flushPlayback();
      liveTurnDoneRef.current = true;
      if (liveMutedRef.current) {
        liveMutedRef.current = false;
        setLiveMuted(false);
      }
      client.setMicGate(true);
      shockwaveRef.current = 1.0;
      spawnBurstRef.current(16);
      visualStateRef.current = 'recording';
      setVisualState('recording');
      setHudPhase('listening');
      return;
    }
    const nextMuted = !liveMutedRef.current;
    liveMutedRef.current = nextMuted;
    setLiveMuted(nextMuted);
    if (nextMuted) {
      client.setMicGate(false);
      visualStateRef.current = 'idle';
      setVisualState('idle');
      setHudPhase('muted');
      setReplySpeaker('AVISO');
      setReplyText('Microfone silenciado.');
      notifyDesktopBuddyIdle();
    } else {
      client.flushPlayback();
      client.setMicGate(true);
      playChime('activate');
      visualStateRef.current = 'recording';
      setVisualState('recording');
      setHudPhase('listening');
      setReplySpeaker('VOCÊ');
      setReplyText('Ouvindo...');
    }
  }, [notifyDesktopBuddyIdle, playChime, sendNativeLiveControl, toggleHandsFreeMode]);

  const toggleHandsFreeRef = useRef(toggleHandsFreeMode);
  toggleHandsFreeRef.current = toggleHandsFreeMode;
  const handleHandsFreeActionRef = useRef(handleHandsFreeAction);
  handleHandsFreeActionRef.current = handleHandsFreeAction;

  // Cleanup LiveVoiceClient on unmount
  useEffect(() => {
    return () => {
      disconnectLive();
    };
  }, [disconnectLive]);

  // Clean up / reconnect LiveVoiceClient when audio input or output changes
  const prevDevicesRef = useRef({
    input: selectedVoiceInput,
    output: selectedVoiceOutput,
  });
  useEffect(() => {
    const prev = prevDevicesRef.current;
    if (prev.input === selectedVoiceInput && prev.output === selectedVoiceOutput) {
      return;
    }
    prevDevicesRef.current = { input: selectedVoiceInput, output: selectedVoiceOutput };

    if (!liveClientRef.current) return;
    const wasHandsFree = liveModeRef.current && handsFreeModeRef.current;
    const wasMuted = liveMutedRef.current;
    disconnectLive();

    if (wasHandsFree) {
      void ensureLiveConnected().then((client) => {
        if (!client || !liveModeRef.current || !handsFreeModeRef.current) return;
        if (!wasMuted) {
          client.setMicGate(true);
          visualStateRef.current = 'recording';
          setVisualState('recording');
          setHudPhase('listening');
        }
      });
    } else if (liveModeRef.current) {
      visualStateRef.current = 'idle';
      setVisualState('idle');
      setHudPhase('ready');
    }
  }, [selectedVoiceInput, selectedVoiceOutput, disconnectLive, ensureLiveConnected]);

  const startPtt = useCallback(
    (source: 'local' | 'global' = 'local') => {
      if (liveModeRef.current) {
        if (handsFreeModeRef.current) {
          handleHandsFreeAction();
          return;
        }
        if (pttActiveRef.current) return;
        pttActiveRef.current = true;
        pttSourceRef.current = source;
        const myGen = ++livePttGenRef.current;

        stopAudio();
        clearLiveThinkingTimer();
        lastSavedCaptionRef.current = { user: '', jarvis: '' };

        if (nativeHelperActiveRef.current) {
          disconnectLive();
          shockwaveRef.current = 1.0;
          spawnBurstRef.current(22);
          visualStateRef.current = 'recording';
          setVisualState('recording');
          setHudPhase('listening');
          setReplySpeaker('VOCÊ');
          setReplyText('Ouvindo...');
          void sendNativeLiveControl({
            action: 'ptt_down',
            vision: visionEnabledRef.current,
          });
          return;
        }

        liveClientRef.current?.flushPlayback();

        shockwaveRef.current = 1.0;
        spawnBurstRef.current(22);
        playChime('activate');
        visualStateRef.current = 'recording';
        setVisualState('recording');

        if (liveClientRef.current?.isConnected()) {
          liveClientRef.current.setMicGate(true);
          if (visionEnabledRef.current) {
            liveClientRef.current.captureScreen('cursor');
            flashVisionTelemetry('Analisando monitor...', 3000);
          }
          setHudPhase('listening');
          setReplySpeaker('VOCÊ');
          setReplyText('Ouvindo...');
          return;
        }

        setHudPhase('connecting');
        setReplySpeaker('J.A.R.V.I.S.');
        setReplyText('Conectando...');

        void ensureLiveConnected().then((client) => {
          if (!client) {
            if (myGen === livePttGenRef.current) {
              pttActiveRef.current = false;
              pttSourceRef.current = null;
            }
            return;
          }
          if (
            myGen !== livePttGenRef.current ||
            !pttActiveRef.current ||
            !liveModeRef.current ||
            handsFreeModeRef.current
          ) {
            client.setMicGate(false);
            if (liveModeRef.current && !handsFreeModeRef.current) {
              visualStateRef.current = 'idle';
              setVisualState('idle');
              setHudPhase('ready');
              setReplySpeaker('');
              setReplyText('');
            }
            return;
          }
          client.flushPlayback();
          client.setMicGate(true);
          if (visionEnabledRef.current) {
            client.captureScreen('cursor');
            flashVisionTelemetry('Analisando monitor...', 3000);
          }
          visualStateRef.current = 'recording';
          setVisualState('recording');
          setHudPhase('listening');
          setReplySpeaker('VOCÊ');
          setReplyText('Ouvindo...');
        });
        return;
      }

      if (visualStateRef.current === 'thinking' || pttActiveRef.current) return;
      pttActiveRef.current = true;
      pttSourceRef.current = source;
      void startRecordingRef.current({ pushToTalk: true });
    },
    [
      clearLiveThinkingTimer,
      disconnectLive,
      ensureLiveConnected,
      flashVisionTelemetry,
      handleHandsFreeAction,
      playChime,
      sendNativeLiveControl,
      stopAudio,
    ],
  );

  const endPtt = useCallback(() => {
    if (liveModeRef.current) {
      if (handsFreeModeRef.current) return;
      if (!pttActiveRef.current) return;
      pttActiveRef.current = false;
      pttSourceRef.current = null;
      livePttGenRef.current += 1;

      if (nativeHelperActiveRef.current) {
        visualStateRef.current = 'thinking';
        setVisualState('thinking');
        setHudPhase('thinking');
        liveTurnDoneRef.current = false;
        armLiveThinkingTimer();
        void sendNativeLiveControl({ action: 'ptt_up' });
        return;
      }

      const client = liveClientRef.current;
      if (client && client.isConnected() && client.isMicGateOpen()) {
        client.setMicGate(false);
        playChime('done');
        liveTurnDoneRef.current = false;
        visualStateRef.current = 'thinking';
        setVisualState('thinking');
        setHudPhase('thinking');
        armLiveThinkingTimer();
      } else {
        visualStateRef.current = 'idle';
        setVisualState('idle');
        setHudPhase('connecting');
      }
      return;
    }

    if (!pttActiveRef.current) return;
    pttActiveRef.current = false;
    pttSourceRef.current = null;
    if (visualStateRef.current !== 'recording') return;
    const heldMs = performance.now() - recordStartRef.current;
    if (heldMs < 250) {
      void cancelRecordingRef.current('Segure um pouco mais enquanto fala.');
    } else {
      void stopRecordingRef.current();
    }
  }, [armLiveThinkingTimer, playChime, sendNativeLiveControl]);

  const handleFormSubmit = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      if (!liveModeRef.current && visualStateRef.current === 'recording') {
        void stopRecordingAndSend();
        return;
      }
      const val = inputText.trim();
      if (!val) return;
      setInputText('');

      if (liveModeRef.current) {
        stopAudio();
        lastSavedCaptionRef.current = { user: '', jarvis: '' };
        setReplySpeaker('VOCÊ');
        setReplyText(val);
        spawnBurstRef.current(18);
        visualStateRef.current = 'thinking';
        setVisualState('thinking');
        setHudPhase('thinking');

        if (nativeHelperActiveRef.current) {
          disconnectLive();
          saveLiveMessage('user', val);
          liveTurnDoneRef.current = false;
          armLiveThinkingTimer();
          const sentOk = await sendNativeLiveControl({
            action: 'send_text',
            text: val,
          });
          if (!sentOk && !liveModeRef.current) {
            void sendToJarvis(val);
          }
          return;
        }

        const client = await ensureLiveConnected();
        if (client && client.sendText(val)) {
          saveLiveMessage('user', val);
          liveTurnDoneRef.current = false;
          armLiveThinkingTimer();
          return;
        }
        if (!liveModeRef.current) {
          void sendToJarvis(val);
        }
        return;
      }

      void sendToJarvis(val);
    },
    [
      armLiveThinkingTimer,
      disconnectLive,
      ensureLiveConnected,
      inputText,
      saveLiveMessage,
      sendNativeLiveControl,
      sendToJarvis,
      stopAudio,
      stopRecordingAndSend,
    ],
  );

  // Push-to-Talk shortcut: hold 'V' to talk, release 'V' to stop and send
  useEffect(() => {
    const isEditableTarget = (target: EventTarget | null) => {
      const el = target as HTMLElement | null;
      if (!el) return false;
      const tag = el.tagName;
      return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable;
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== 'v' && e.code !== 'KeyV') return;
      if (e.repeat || e.ctrlKey || e.altKey || e.metaKey || isEditableTarget(e.target)) return;
      e.preventDefault();
      startPtt();
    };

    const onKeyUp = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== 'v' && e.code !== 'KeyV') return;
      if (pttActiveRef.current) {
        e.preventDefault();
        endPtt();
      }
    };

    const onBlur = () => {
      if (pttActiveRef.current && pttSourceRef.current !== 'global') {
        endPtt();
      }
    };

    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', onBlur);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', onBlur);
    };
  }, [startPtt, endPtt]);

  const refreshActivity = useCallback(async () => {
    setActivityLoading(true);
    try {
      const res = await fetch('/v1/desktop/activity');
      if (!res.ok) return;
      const data = (await res.json()) as {
        reminders?: ActivityReminder[];
        background_tasks?: ActivityBackgroundTask[];
        errors?: ActivityErrorEntry[];
        screen_agent?: ScreenAgentStatus;
        browser_agent?: BrowserAgentStatus;
        error_review?: ErrorReviewState;
        personality?: { conversation_mode?: boolean };
      };
      if (Array.isArray(data.reminders)) setActivityReminders(data.reminders);
      if (Array.isArray(data.background_tasks)) setActivityTasks(data.background_tasks);
      if (Array.isArray(data.errors)) setActivityErrors(data.errors);
      if (data.screen_agent) setScreenAgentStatus(data.screen_agent);
      if (data.browser_agent) setBrowserAgentStatus(data.browser_agent);
      if (data.error_review) setErrorReviewState(data.error_review);
      if (typeof data.personality?.conversation_mode === 'boolean') {
        setConversationMode(data.personality.conversation_mode);
      }
    } catch {
      // ignore activity polling failure
    } finally {
      setActivityLoading(false);
    }
  }, []);

  useEffect(() => {
    refreshActivityRef.current = refreshActivity;
  }, [refreshActivity]);

  useEffect(() => {
    if (activityOpen) {
      void refreshActivity();
    }
  }, [activityOpen, refreshActivity]);

  const handleToggleConversationMode = useCallback(async () => {
    if (conversationSaving) return;
    const nextVal = !conversationMode;
    setConversationMode(nextVal);
    setConversationSaving(true);
    try {
      const res = await fetch('/v1/brain/personality', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ conversation_mode: nextVal }),
      });
      if (!res.ok) throw new Error('Falha ao atualizar Modo Conversa');
      toast.success(
        nextVal
          ? 'Modo Conversa ativado — o Jarvis só vai ouvir e conversar com você.'
          : 'Modo Conversa desativado — Jarvis de volta ao modo completo.'
      );
    } catch {
      setConversationMode(!nextVal);
      toast.error('Não consegui alternar o Modo Conversa.');
    } finally {
      setConversationSaving(false);
    }
  }, [conversationMode, conversationSaving]);

  const handleRunBriefingNow = useCallback(async () => {
    if (briefingLoading) return;
    setBriefingLoading(true);
    try {
      const res = await fetch('/v1/desktop/briefing');
      if (!res.ok) throw new Error('Erro ao gerar briefing');
      const data = (await res.json()) as { summary?: string };
      const summary = String(data.summary || '').trim();
      if (!summary) throw new Error('Briefing vazio');
      const state = useAppStore.getState();
      const convId =
        state.activeId || state.createConversation(state.selectedModel || DEFAULT_MODEL);
      state.addMessage(convId, {
        id: generateId(),
        role: 'assistant',
        content: summary,
        timestamp: Date.now(),
      });
      setReplySpeaker('J.A.R.V.I.S.');
      setReplyText(summary);
      shockwaveRef.current = 0.8;
      spawnBurstRef.current(16);
      if (ttsEnabledRef.current && !nativeHelperActiveRef.current) {
        void speakText(summary);
      }
      toast.success('Briefing diário atualizado!');
    } catch {
      toast.error('Não consegui gerar o briefing diário agora.');
    } finally {
      setBriefingLoading(false);
    }
  }, [briefingLoading, speakText]);

  const handleStartPomodoro = useCallback(async () => {
    try {
      const res = await fetch('/v1/desktop/reminders', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pomodoro: true, in_minutes: 25 }),
      });
      if (!res.ok) throw new Error('Falha ao criar Pomodoro');
      const data = (await res.json()) as { reminder?: ActivityReminder };
      toast.success(
        `Pomodoro de 25 min iniciado (aviso às ${data.reminder?.due_clock || '--:--'}).`
      );
      void refreshActivity();
    } catch {
      toast.error('Não consegui iniciar o Pomodoro.');
    }
  }, [refreshActivity]);

  const handleCreateQuickReminder = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      const msg = newReminderMsg.trim();
      if (!msg) return;
      const mins = Math.max(0.5, Number(newReminderMins) || 15);
      try {
        const res = await fetch('/v1/desktop/reminders', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message: msg, in_minutes: mins }),
        });
        if (!res.ok) throw new Error('Falha ao criar lembrete');
        const data = (await res.json()) as { reminder?: ActivityReminder };
        setNewReminderMsg('');
        toast.success(`Lembrete agendado para ${data.reminder?.due_clock || ''}.`);
        void refreshActivity();
      } catch {
        toast.error('Não consegui criar o lembrete.');
      }
    },
    [newReminderMsg, newReminderMins, refreshActivity]
  );

  const handleCancelReminder = useCallback(
    async (id: string) => {
      try {
        const res = await fetch(`/v1/desktop/reminders/${encodeURIComponent(id)}`, {
          method: 'DELETE',
        });
        if (res.ok) {
          toast.info('Lembrete cancelado.');
          void refreshActivity();
        }
      } catch {
        toast.error('Falha ao cancelar lembrete.');
      }
    },
    [refreshActivity]
  );

  const handleCancelScreenAgent = useCallback(async () => {
    try {
      await fetch('/v1/desktop/screen-agent/cancel', { method: 'POST' });
      setScreenAgentStatus((prev) => (prev ? { ...prev, running: false, status: 'cancelled' } : prev));
      toast.info('Automação de tela interrompida.');
      void refreshActivity();
    } catch {
      toast.error('Não consegui interromper o agente de tela.');
    }
  }, [refreshActivity]);

  const handleCancelBrowserAgent = useCallback(async () => {
    try {
      await fetch('/v1/desktop/browser-agent/cancel', { method: 'POST' });
      setBrowserAgentStatus((prev) =>
        prev ? { ...prev, running: false, status: 'cancelled' } : prev
      );
      toast.info('Navegador autônomo interrompido.');
      void refreshActivity();
    } catch {
      toast.error('Não consegui interromper o navegador autônomo.');
    }
  }, [refreshActivity]);

  const handleCancelAnyAgent = useCallback(async () => {
    const jobs: Promise<void>[] = [];
    if (screenAgentStatus?.running) jobs.push(handleCancelScreenAgent());
    if (browserAgentStatus?.running) jobs.push(handleCancelBrowserAgent());
    if (jobs.length === 0) {
      await Promise.all([handleCancelScreenAgent(), handleCancelBrowserAgent()]);
    } else {
      await Promise.all(jobs);
    }
  }, [screenAgentStatus?.running, browserAgentStatus?.running, handleCancelScreenAgent, handleCancelBrowserAgent]);

  const handleRunErrorReviewNow = useCallback(async () => {
    if (reviewRunning) return;
    setReviewRunning(true);
    try {
      const res = await fetch('/v1/desktop/error-review/run', { method: 'POST' });
      if (!res.ok) throw new Error('Falha ao revisar erros');
      const data = (await res.json()) as { summary?: string };
      toast.success(data.summary || 'Revisão de erros concluída e salva no Obsidian!', {
        duration: 6000,
      });
      void refreshActivity();
    } catch {
      toast.error('Não consegui concluir a revisão automática de erros.');
    } finally {
      setReviewRunning(false);
    }
  }, [reviewRunning, refreshActivity]);

  const handleToggleErrorReviewAuto = useCallback(async () => {
    const nextVal = !(errorReviewState?.enabled ?? true);
    setErrorReviewState((prev) => ({ ...(prev || {}), enabled: nextVal }));
    try {
      const res = await fetch('/v1/desktop/error-review/config', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: nextVal }),
      });
      if (!res.ok) throw new Error('Falha ao salvar configuração');
      const data = (await res.json()) as ErrorReviewState;
      setErrorReviewState((prev) => ({ ...(prev || {}), ...data }));
      toast.info(
        nextVal ? 'Auto-revisão periódica de erros ativada.' : 'Auto-revisão periódica pausada.'
      );
    } catch {
      setErrorReviewState((prev) => ({ ...(prev || {}), enabled: !nextVal }));
      toast.error('Não consegui atualizar a auto-revisão.');
    }
  }, [errorReviewState?.enabled]);

  const openFixErrorForm = useCallback((err?: ActivityErrorEntry) => {
    setQuickErrTopic(err?.category || 'tela');
    setQuickErrMistake(err?.error || err?.mistake || err?.title || '');
    setQuickErrRule(err?.rule || '');
    setQuickErrOpen(true);
  }, []);

  const handleSubmitQuickError = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      if (!quickErrMistake.trim() || !quickErrRule.trim()) {
        toast.error('Descreva o erro e a regra correta.');
        return;
      }
      setQuickErrSaving(true);
      try {
        const res = await fetch('/v1/desktop/quick-error', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            topic: quickErrTopic || 'correcao_rapida',
            mistake: quickErrMistake.trim(),
            rule: quickErrRule.trim(),
            category: quickErrTopic || 'tela',
          }),
        });
        if (!res.ok) throw new Error('Falha ao registrar regra');
        setQuickErrOpen(false);
        setQuickErrMistake('');
        setQuickErrRule('');
        toast.success('Regra salva no Cérebro e no Obsidian!');
        void refreshActivity();
      } catch {
        toast.error('Não consegui salvar a correção.');
      } finally {
        setQuickErrSaving(false);
      }
    },
    [quickErrMistake, quickErrRule, quickErrTopic, refreshActivity]
  );

  // Load clap status & modes from backend
  const loadBackendState = useCallback(async () => {
    try {
      const [clapRes, modesRes, desktopRes] = await Promise.all([
        fetch('/v1/clap/status'),
        fetch('/v1/clap/modes'),
        fetch('/v1/desktop/status'),
      ]);
      if (clapRes.ok) {
        const c = await clapRes.json();
        setClapEnabled(Boolean(c.enabled));
        if (typeof c.threshold === 'number') setClapSens(thresholdToSens(c.threshold));
        if (Array.isArray(c.devices)) setClapDevices(c.devices);
        if (c.device !== null && c.device !== undefined) setClapDevice(c.device);
      }
      if (modesRes.ok) {
        const m = await modesRes.json();
        if (Array.isArray(m.modes)) setModes(m.modes);
      }
      if (desktopRes.ok) {
        const d = (await desktopRes.json()) as {
          native_audio_active?: boolean;
          open_call?: boolean;
        };
        const active = Boolean(d.native_audio_active);
        nativeHelperActiveRef.current = active;
        setNativeHelperActive(active);
        if (active) {
          disconnectLive();
          const inCall = Boolean(d.open_call);
          handsFreeModeRef.current = inCall;
          setHandsFreeMode(inCall);
        }
      }
    } catch {
      // ignore startup error
    }
    void refreshActivity();
  }, [disconnectLive, refreshActivity]);

  useEffect(() => {
    void loadBackendState();
  }, [loadBackendState]);

  // Auto-welcome protocol when launched via 2-clap sentinel (?autowelcome=1)
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get('autowelcome') !== '1' || welcomeFiredRef.current) return;
    welcomeFiredRef.current = true;
    window.history.replaceState({}, '', '/');

    let cancelled = false;
    void (async () => {
      let greeting =
        'Sistemas neurais online. Motores em potência máxima, senhor. Tela principal dividida com Spotify nas suas curtidas e Antigravity pronto para ação. O que vamos construir hoje?';
      try {
        const ctrl = new AbortController();
        const timer = window.setTimeout(() => ctrl.abort(), 5500);
        const res = await fetch('/v1/desktop/briefing', { signal: ctrl.signal });
        window.clearTimeout(timer);
        if (res.ok) {
          const data = (await res.json()) as { summary?: string };
          if (data.summary && data.summary.trim()) {
            greeting = data.summary.trim();
          }
        }
      } catch {
        // use static greeting fallback
      }
      if (cancelled) return;

      const state = useAppStore.getState();
      const convId =
        state.activeId || state.createConversation(state.selectedModel || DEFAULT_MODEL);
      state.addMessage(convId, {
        id: generateId(),
        role: 'assistant',
        content: greeting,
        timestamp: Date.now(),
      });

      shockwaveRef.current = 1.0;
      spawnBurstRef.current(24);
      setReplySpeaker('J.A.R.V.I.S.');
      setReplyText(greeting);

      window.setTimeout(() => {
        if (cancelled) return;
        void speakText(greeting, () => {
          if (!liveModeRef.current) {
            window.setTimeout(() => {
              void startRecordingRef.current();
            }, 350);
          }
        });
      }, 450);
    })();
    return () => {
      cancelled = true;
    };
  }, [speakText]);

  // Connect to SSE stream for live mic level + double-clap activation
  useEffect(() => {
    const es = new EventSource('/v1/clap/events');
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === 'level') {
          if (liveModeRef.current && liveClientRef.current?.isMicGateOpen()) {
            return;
          }
          const val = Number(msg.value) || 0;
          audioLevelRef.current = val;
          setMicLevelPct(Math.min(100, Math.round(val * 100)));
        } else if (msg.type === 'activated') {
          shockwaveRef.current = 1.0;
          spawnBurstRef.current(26);
          if (liveModeRef.current) {
            if (!handsFreeModeRef.current) {
              void toggleHandsFreeRef.current();
            } else {
              handleHandsFreeActionRef.current();
            }
            return;
          }
          if (visualStateRef.current === 'recording') {
            void stopRecordingRef.current();
          } else if (visualStateRef.current !== 'thinking') {
            void startRecordingRef.current();
          }
        }
      } catch {
        // ignore
      }
    };
    return () => es.close();
  }, []);

  // =========================================================================
  // DESKTOP VISION, OVERLAY CONTROLS & GLOBAL WINDOWS HOTKEYS (SSE)
  // =========================================================================
  const handleManualCaptureScreen = useCallback(async () => {
    if (!liveModeRef.current) {
      toast.info('Ative o modo Live em Ajustes para usar a visão de tela.');
      return;
    }
    if (nativeHelperActiveRef.current) {
      const ok = await sendNativeLiveControl({
        action: 'capture_screen',
        monitor: 'cursor',
      });
      if (ok) {
        spawnBurstRef.current(14);
        flashVisionTelemetry('Analisando monitor...', 3800);
        toast.success('Tela enviada ao J.A.R.V.I.S.', { duration: 2000 });
      } else {
        toast.error('Não foi possível capturar a tela agora.');
      }
      return;
    }
    let client = liveClientRef.current;
    if (!client || !client.isConnected()) {
      setHudPhase('connecting');
      client = await ensureLiveConnected();
    }
    if (client && client.captureScreen('cursor')) {
      spawnBurstRef.current(14);
      flashVisionTelemetry('Analisando monitor...', 3800);
      toast.success('Tela enviada ao J.A.R.V.I.S.', { duration: 2000 });
    } else {
      toast.error('Não foi possível capturar a tela agora.');
    }
  }, [ensureLiveConnected, flashVisionTelemetry, sendNativeLiveControl]);

  const handleToggleVision = useCallback(() => {
    const next = !visionEnabledRef.current;
    visionEnabledRef.current = next;
    setVisionEnabled(next);
    if (next) {
      flashVisionTelemetry('Visão automática ativa', 2600);
      toast.info('Visão de tela ativada.', { duration: 1800 });
    } else {
      setVisionTelemetry(null);
      toast.info('Visão de tela pausada.', { duration: 1800 });
    }
  }, [flashVisionTelemetry]);

  const handleClearOverlay = useCallback(async () => {
    try {
      const res = await fetch('/v1/desktop/overlay', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'clear' }),
      });
      if (res.ok) {
        toast.success('Desenhos da tela limpos.', { duration: 1800 });
      } else {
        toast.error('Não foi possível limpar os desenhos.');
      }
    } catch {
      toast.error('Erro ao limpar os desenhos da tela.');
    }
  }, []);

  const handleToggleBuddy = useCallback(async () => {
    const next = !buddyVisibleRef.current;
    buddyVisibleRef.current = next;
    setBuddyVisible(next);
    try {
      const res = await fetch('/v1/desktop/overlay', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'buddy_toggle', visible: next }),
      });
      if (res.ok) {
        toast.info(
          next
            ? 'Orbe fixado sempre visível na tela.'
            : 'Orbe oculto (aparece apenas quando o J.A.R.V.I.S. estiver ativo).',
          {
            duration: 2200,
          },
        );
      } else {
        toast.error('Não foi possível alternar o orbe.');
      }
    } catch {
      toast.error('Erro ao comunicar com o overlay.');
    }
  }, []);

  const restorePostDictationState = useCallback(() => {
    if (dictatingRef.current || pttActiveRef.current) return;
    if (liveModeRef.current && handsFreeModeRef.current && !liveMutedRef.current) {
      visualStateRef.current = 'recording';
      setVisualState('recording');
      setHudPhase('listening');
    } else {
      visualStateRef.current = 'idle';
      setVisualState('idle');
      setHudPhase(liveModeRef.current && handsFreeModeRef.current ? 'muted' : 'ready');
    }
  }, []);

  const startDictation = useCallback(async () => {
    if (dictatingRef.current || dictationStartingRef.current) return;
    if (!navigator.mediaDevices?.getUserMedia) {
      toast.error('Microfone não suportado neste navegador.');
      return;
    }

    dictatingRef.current = true;
    dictationStartingRef.current = true;
    const myGen = ++dictationGenRef.current;

    stopAudio();
    liveClientRef.current?.flushPlayback();
    playChime('activate');
    shockwaveRef.current = 1.0;
    spawnBurstRef.current(18);
    visualStateRef.current = 'recording';
    setVisualState('recording');
    setHudPhase('dictating');
    setReplySpeaker('DITADO');
    setReplyText('Ouvindo ditado...');

    try {
      const audioConstraint: MediaTrackConstraints = {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        ...(selectedVoiceInputRef.current
          ? { deviceId: { ideal: selectedVoiceInputRef.current } }
          : {}),
      };
      const stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraint });
      if (!dictatingRef.current || myGen !== dictationGenRef.current) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }

      dictationStreamRef.current = stream;
      const recorderOptions: MediaRecorderOptions =
        typeof MediaRecorder.isTypeSupported === 'function' &&
        MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
          ? { mimeType: 'audio/webm;codecs=opus', audioBitsPerSecond: 64000 }
          : {};
      const recorder = new MediaRecorder(stream, recorderOptions);
      dictationChunksRef.current = [];
      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) dictationChunksRef.current.push(e.data);
      };
      recorder.start(200);
      dictationRecorderRef.current = recorder;
    } catch {
      if (myGen === dictationGenRef.current) {
        dictatingRef.current = false;
        restorePostDictationState();
      }
      toast.error('Permita o acesso ao microfone para ditar.');
    } finally {
      dictationStartingRef.current = false;
    }
  }, [playChime, restorePostDictationState, stopAudio]);

  const stopDictationAndType = useCallback(async () => {
    if (!dictatingRef.current) return;
    dictatingRef.current = false;
    dictationGenRef.current += 1;

    const recorder = dictationRecorderRef.current;
    if (!recorder || recorder.state !== 'recording') {
      dictationStreamRef.current?.getTracks().forEach((t) => t.stop());
      dictationStreamRef.current = null;
      dictationChunksRef.current = [];
      restorePostDictationState();
      return;
    }
    dictationRecorderRef.current = null;

    visualStateRef.current = 'thinking';
    setVisualState('thinking');
    setHudPhase('thinking');
    playChime('done');

    await new Promise<void>((resolve) => window.setTimeout(resolve, 150));

    const blob: Blob = await new Promise((resolve) => {
      const finish = () => {
        dictationStreamRef.current?.getTracks().forEach((t) => t.stop());
        dictationStreamRef.current = null;
        const out = new Blob(dictationChunksRef.current, {
          type: recorder.mimeType || 'audio/webm',
        });
        dictationChunksRef.current = [];
        resolve(out);
      };
      if (recorder.state !== 'recording') {
        finish();
        return;
      }
      recorder.onstop = finish;
      recorder.stop();
    });

    try {
      const result = await transcribeAudio(blob, 'dictation.webm', { language: 'pt' });
      const transcript = (result.text || '').trim();
      if (!transcript) {
        toast.info('Nenhuma fala detectada no ditado.', { duration: 2000 });
        return;
      }

      const res = await fetch('/v1/desktop/type', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: transcript, press_enter: false }),
      });
      if (res.ok) {
        setReplySpeaker('DITADO');
        setReplyText(transcript);
        toast.success('Texto digitado.', { duration: 2000 });
      } else {
        toast.error('Falha ao digitar no aplicativo ativo.');
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Falha na transcrição do ditado.';
      toast.error(msg);
    } finally {
      restorePostDictationState();
    }
  }, [playChime, restorePostDictationState]);

  const startPttRef = useRef(startPtt);
  startPttRef.current = startPtt;
  const endPttRef = useRef(endPtt);
  endPttRef.current = endPtt;
  const startDictationRef = useRef(startDictation);
  startDictationRef.current = startDictation;
  const stopDictationRef = useRef(stopDictationAndType);
  stopDictationRef.current = stopDictationAndType;
  const saveLiveMessageRef = useRef(saveLiveMessage);
  saveLiveMessageRef.current = saveLiveMessage;
  const disconnectLiveRef = useRef(disconnectLive);
  disconnectLiveRef.current = disconnectLive;
  const clearLiveThinkingTimerRef = useRef(clearLiveThinkingTimer);
  clearLiveThinkingTimerRef.current = clearLiveThinkingTimer;
  const flashVisionTelemetryRef = useRef(flashVisionTelemetry);
  flashVisionTelemetryRef.current = flashVisionTelemetry;
  const sendNativeLiveControlRef = useRef(sendNativeLiveControl);
  sendNativeLiveControlRef.current = sendNativeLiveControl;

  // Cleanup any active global dictation on unmount
  useEffect(() => {
    return () => {
      dictatingRef.current = false;
      dictationGenRef.current += 1;
      const recorder = dictationRecorderRef.current;
      dictationRecorderRef.current = null;
      if (recorder) {
        recorder.ondataavailable = null;
        recorder.onstop = null;
        if (recorder.state === 'recording') {
          try {
            recorder.stop();
          } catch {
            // ignore
          }
        }
      }
      dictationStreamRef.current?.getTracks().forEach((t) => t.stop());
      dictationStreamRef.current = null;
      dictationChunksRef.current = [];
    };
  }, []);

  // Subscribe to global Windows hotkey & unified Live helper mirror SSE events
  useEffect(() => {
    const es = new EventSource('/v1/desktop/events');
    const dispatchDesktopEvent = (raw: string, fallbackEvent?: string) => {
      try {
        const msg = JSON.parse(raw) as {
          event?: string;
          mode?: string;
          handled_natively?: boolean;
          native_audio_active?: boolean;
          type?: string;
          state?: string;
          who?: string;
          text?: string;
          done?: boolean;
          name?: string;
          open_call?: boolean;
          mic_muted?: boolean;
          message?: string;
          task_id?: string;
          status?: string;
          title?: string;
          summary?: string;
          id?: string;
          kind?: string;
          step?: number;
          max_steps?: number;
          goal?: string;
          thought?: string;
          url?: string;
          applied_lessons_count?: number;
          improvements_count?: number;
        };
        const eventName = msg.event || fallbackEvent;

        if (eventName === 'helper_status') {
          const active = Boolean(msg.native_audio_active);
          nativeHelperActiveRef.current = active;
          setNativeHelperActive(active);
          if (active) {
            disconnectLiveRef.current();
            if (!ttsEnabledRef.current) {
              void sendNativeLiveControlRef.current({
                action: 'set_mute_output',
                muted: true,
              });
            }
          }
          if (typeof msg.open_call === 'boolean') {
            handsFreeModeRef.current = msg.open_call;
            setHandsFreeMode(msg.open_call);
          }
          if (typeof msg.mic_muted === 'boolean') {
            liveMutedRef.current = msg.mic_muted;
            setLiveMuted(msg.mic_muted);
          }
          return;
        }

        if (eventName === 'live_mirror') {
          if (typeof msg.open_call === 'boolean') {
            handsFreeModeRef.current = msg.open_call;
            setHandsFreeMode(msg.open_call);
          }
          if (typeof msg.mic_muted === 'boolean') {
            liveMutedRef.current = msg.mic_muted;
            setLiveMuted(msg.mic_muted);
          }
          const evType = String(msg.type || '').toLowerCase();
          if (evType === 'state') {
            const st = String(msg.state || 'idle').toLowerCase();
            if (st === 'listening' || st === 'open_call') {
              clearLiveThinkingTimerRef.current();
              visualStateRef.current = 'recording';
              setVisualState('recording');
              setHudPhase('listening');
              spawnBurstRef.current(12);
            } else if (st === 'thinking') {
              visualStateRef.current = 'thinking';
              setVisualState('thinking');
              setHudPhase('thinking');
            } else if (st === 'speaking') {
              clearLiveThinkingTimerRef.current();
              visualStateRef.current = 'speaking';
              setVisualState('speaking');
              setHudPhase('speaking');
              spawnBurstRef.current(10);
            } else if (st === 'muted') {
              clearLiveThinkingTimerRef.current();
              visualStateRef.current = 'idle';
              setVisualState('idle');
              setHudPhase('muted');
              setReplySpeaker('AVISO');
              setReplyText('Microfone silenciado.');
            } else if (st === 'circling') {
              visualStateRef.current = 'recording';
              setVisualState('recording');
              setHudPhase('listening');
              flashVisionTelemetryRef.current('Circulando área na tela...', 3000);
            } else {
              clearLiveThinkingTimerRef.current();
              const muted = Boolean(msg.mic_muted ?? liveMutedRef.current);
              const inCall = Boolean(msg.open_call ?? handsFreeModeRef.current);
              visualStateRef.current = 'idle';
              setVisualState('idle');
              setHudPhase(inCall && muted ? 'muted' : 'ready');
            }
          } else if (evType === 'caption') {
            const txt = String(msg.text || '').trim();
            if (txt) {
              const role: 'user' | 'assistant' = msg.who === 'user' ? 'user' : 'assistant';
              setReplySpeaker(role === 'user' ? 'VOCÊ' : 'J.A.R.V.I.S.');
              setReplyText(txt);
              if (msg.done) {
                saveLiveMessageRef.current(role, txt);
              }
            }
          } else if (evType === 'tool') {
            const toolName = String(msg.name || '').trim();
            if (toolName) {
              flashVisionTelemetryRef.current(formatLiveToolLabel(toolName), 3500);
              spawnBurstRef.current(10);
            }
          } else if (evType === 'vision') {
            flashVisionTelemetryRef.current('Monitor analisado', 2800);
          } else if (evType === 'turn_complete' || evType === 'interrupted') {
            clearLiveThinkingTimerRef.current();
            liveTurnDoneRef.current = true;
            const inCall = Boolean(msg.open_call ?? handsFreeModeRef.current);
            const muted = Boolean(msg.mic_muted ?? liveMutedRef.current);
            if (inCall && !muted) {
              visualStateRef.current = 'recording';
              setVisualState('recording');
              setHudPhase('listening');
            } else {
              visualStateRef.current = 'idle';
              setVisualState('idle');
              setHudPhase(inCall && muted ? 'muted' : 'ready');
            }
          } else if (evType === 'background_task') {
            const key = String(msg.task_id || msg.title || msg.summary || '');
            if (key && lastBgTaskToastRef.current !== key) {
              lastBgTaskToastRef.current = key;
              const body = msg.summary || msg.title || 'Tarefa em segundo plano concluída.';
              if (msg.status === 'failed') {
                toast.error(body, { duration: 5500 });
              } else {
                toast.success(body, { duration: 5500 });
              }
            }
          } else if (evType === 'error') {
            clearLiveThinkingTimerRef.current();
            handsFreeModeRef.current = false;
            setHandsFreeMode(false);
            visualStateRef.current = 'idle';
            setVisualState('idle');
            setHudPhase('ready');
            toast.error(msg.message || 'Erro na sessão Live.');
          }
          return;
        }

        if (eventName === 'background_task') {
          const key = String(msg.task_id || msg.title || msg.summary || '');
          if (key && lastBgTaskToastRef.current !== key) {
            lastBgTaskToastRef.current = key;
            const body = msg.summary || msg.title || 'Tarefa em segundo plano concluída.';
            if (msg.status === 'failed') {
              toast.error(body, { duration: 5500 });
            } else {
              toast.success(body, { duration: 5500 });
            }
          }
          void refreshActivityRef.current();
          return;
        }

        if (eventName === 'reminder_fired') {
          const remMsg = String(msg.message || msg.title || 'Lembrete atingido!');
          const prefix = msg.kind === 'pomodoro' ? '🍅 Pomodoro' : '⏰ Lembrete';
          toast.info(`${prefix}: ${remMsg}`, { duration: 7500 });
          setReplySpeaker(msg.kind === 'pomodoro' ? 'POMODORO' : 'LEMBRETE');
          setReplyText(remMsg);
          shockwaveRef.current = 0.9;
          spawnBurstRef.current(18);
          void refreshActivityRef.current();
          return;
        }

        if (eventName === 'screen_agent_step') {
          const st = String(msg.status || 'running');
          const stepNum = Number(msg.step || 0);
          const maxNum = Number(msg.max_steps || 0);
          const thought = String(msg.thought || '');
          const isRunning = st === 'running' || st === 'continue';
          setScreenAgentStatus({
            running: isRunning,
            goal: msg.goal,
            step: stepNum,
            max_steps: maxNum,
            status: st,
            last_thought: thought,
          });
          if (isRunning) {
            flashVisionTelemetryRef.current(
              `🤖 Agente ${stepNum}/${maxNum}: ${thought || 'executando'}`,
              4500
            );
          } else {
            if (st === 'need_confirmation') {
              toast.warning(`Agente aguardando confirmação: ${thought}`, { duration: 6500 });
            } else if (st === 'cancelled') {
              toast.info('Agente de tela interrompido.');
            }
            void refreshActivityRef.current();
          }
          return;
        }

        if (eventName === 'browser_agent_step') {
          const st = String(msg.status || 'running');
          const stepNum = Number(msg.step || 0);
          const maxNum = Number(msg.max_steps || 0);
          const thought = String(msg.thought || '');
          const isRunning = st === 'running' || st === 'continue';
          setBrowserAgentStatus({
            running: isRunning,
            goal: msg.goal,
            step: stepNum,
            max_steps: maxNum,
            status: st,
            last_thought: thought,
            url: msg.url,
          });
          if (isRunning) {
            flashVisionTelemetryRef.current(
              `🧭 Web ${stepNum}/${maxNum}: ${thought || 'navegando'}`,
              5000
            );
          } else {
            if (st === 'need_confirmation' || st === 'need_user_input') {
              toast.warning(`Navegador pausado: ${thought}`, { duration: 7000 });
            } else if (st === 'cancelled') {
              toast.info('Navegador autônomo interrompido.');
            }
            void refreshActivityRef.current();
          }
          return;
        }

        if (eventName === 'error_review_done') {
          const summary = String(msg.summary || 'Revisão automática de erros concluída.');
          toast.info(`🔎 ${summary}`, { duration: 6000 });
          void refreshActivityRef.current();
          return;
        }

        if (msg.handled_natively) {
          return;
        }
        if (eventName === 'ptt_down' && msg.mode === 'talk') {
          startPttRef.current('global');
        } else if (eventName === 'ptt_up' && msg.mode === 'talk') {
          endPttRef.current();
        } else if (eventName === 'ptt_down' && msg.mode === 'dictate') {
          void startDictationRef.current();
        } else if (eventName === 'ptt_up' && msg.mode === 'dictate') {
          void stopDictationRef.current();
        }
      } catch {
        // ignore malformed SSE payloads
      }
    };

    const onPttDown = (ev: MessageEvent<string>) => dispatchDesktopEvent(ev.data, 'ptt_down');
    const onPttUp = (ev: MessageEvent<string>) => dispatchDesktopEvent(ev.data, 'ptt_up');

    es.onmessage = (ev) => dispatchDesktopEvent(ev.data);
    es.addEventListener('ptt_down', onPttDown as EventListener);
    es.addEventListener('ptt_up', onPttUp as EventListener);

    return () => {
      es.removeEventListener('ptt_down', onPttDown as EventListener);
      es.removeEventListener('ptt_up', onPttUp as EventListener);
      es.close();
    };
  }, []);

  // Run a preset mode (e.g. Modo Foco)
  const triggerMode = async (mode: JarvisMode) => {
    setQuickPopoverOpen(false);
    shockwaveRef.current = 1.0;
    spawnBurstRef.current(20);
    playChime('activate');
    setReplySpeaker(mode.name.toUpperCase());
    setReplyText(`Ativando ${mode.name}...`);
    try {
      const res = await fetch('/v1/clap/modes/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode_id: mode.id }),
      });
      const data = await res.json();
      const msg = data.message || `${mode.name} ativado, senhor.`;
      setReplyText(msg);
      void speakText(msg);
    } catch {
      toast.error('Erro ao ativar modo.');
    }
  };

  // Quick media control
  const triggerMedia = async (command: string) => {
    try {
      const res = await fetch('/v1/clap/media', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ command }),
      });
      const data = await res.json();
      if (data.message) {
        toast.info(data.message, { duration: 1600 });
      }
    } catch {
      // ignore
    }
  };

  // Save new custom mode
  const handleAddMode = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = newModeName.trim();
    if (!name) return;
    const apps = newModeApps
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    const id = name
      .toLowerCase()
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .replace(/[^a-z0-9]+/g, '_');
    const updated: JarvisMode[] = [
      ...modes,
      {
        id,
        name,
        icon: newModeIcon.trim() || '⚡',
        apps,
        youtube_query: newModeYt.trim(),
        description: apps.join(', ') || newModeYt.trim(),
      },
    ];
    const res = await fetch('/v1/clap/modes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ modes: updated }),
    });
    if (res.ok) {
      setModes(updated);
      setNewModeName('');
      setNewModeApps('');
      setNewModeYt('');
      toast.success(`Modo "${name}" salvo.`);
    }
  };

  const handleDeleteMode = async (id: string) => {
    const updated = modes.filter((m) => m.id !== id);
    const res = await fetch('/v1/clap/modes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ modes: updated }),
    });
    if (res.ok) {
      setModes(updated);
      toast.info('Modo removido.');
    }
  };

  // =========================================================================
  // 3D NEURAL NETWORK + PLASMA AURA ENGINE (JARVIS 2.0 HUD CORE)
  // =========================================================================
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const container = containerRef.current;
    const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
    let animId = 0;
    let W = container ? container.clientWidth : window.innerWidth;
    let H = container ? container.clientHeight : window.innerHeight;
    const DPR = Math.min(window.devicePixelRatio || 1, 2);

    const resize = () => {
      W = container ? container.clientWidth : window.innerWidth;
      H = container ? container.clientHeight : window.innerHeight;
      if (W <= 0 || H <= 0) return;
      canvas.width = W * DPR;
      canvas.height = H * DPR;
      ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
    };
    const ro = container ? new ResizeObserver(resize) : null;
    if (ro && container) ro.observe(container);
    window.addEventListener('resize', resize);
    resize();

    const NODE_COUNT = 124;
    const nodes: {
      bx: number;
      by: number;
      bz: number;
      layer: number;
      phase: number;
      speed: number;
      size: number;
    }[] = [];

    for (let i = 0; i < NODE_COUNT; i++) {
      const phi = Math.acos(1 - (2 * (i + 0.5)) / NODE_COUNT);
      const theta = Math.PI * (1 + Math.sqrt(5)) * i;
      let layer = 1;
      let baseR = 132;
      if (i < 28) {
        layer = 0;
        baseR = 46 + Math.random() * 28;
      } else if (i < 84) {
        layer = 1;
        baseR = 98 + Math.random() * 36;
      } else {
        layer = 2;
        baseR = 144 + Math.random() * 28;
      }
      nodes.push({
        bx: Math.sin(phi) * Math.cos(theta) * baseR,
        by: Math.cos(phi) * baseR,
        bz: Math.sin(phi) * Math.sin(theta) * baseR,
        layer,
        phase: Math.random() * Math.PI * 2,
        speed: 0.65 + Math.random() * 1.25,
        size: layer === 0 ? 3.2 : layer === 1 ? 2.3 : 1.7,
      });
    }

    const edges: { a: number; b: number }[] = [];
    for (let i = 0; i < NODE_COUNT; i++) {
      for (let j = i + 1; j < NODE_COUNT; j++) {
        const dist = Math.hypot(
          nodes[i].bx - nodes[j].bx,
          nodes[i].by - nodes[j].by,
          nodes[i].bz - nodes[j].bz,
        );
        if (dist < 72) edges.push({ a: i, b: j });
      }
    }

    const impulses: { from: number; to: number; t: number; speed: number; hot: boolean }[] = [];
    const spawnImpulse = (burst = 1) => {
      if (edges.length === 0) return;
      for (let k = 0; k < burst; k++) {
        const e = edges[Math.floor(Math.random() * edges.length)];
        const rev = Math.random() > 0.5;
        impulses.push({
          from: rev ? e.b : e.a,
          to: rev ? e.a : e.b,
          t: 0,
          speed: 0.025 + Math.random() * 0.04,
          hot: Math.random() > 0.45,
        });
      }
    };
    spawnBurstRef.current = spawnImpulse;

    let time = 0;
    let rotY = 0;
    let smoothAudio = 0;
    let smoothStateEnergy = 0;

    const getPalette = (st: VisualState) => {
      if (st === 'recording') {
        return {
          primary: [56, 232, 255] as [number, number, number],
          secondary: [148, 244, 255] as [number, number, number],
          core: 'rgba(56, 232, 255, 0.36)',
          outerGlow: 'rgba(14, 165, 233, 0.14)',
        };
      }
      if (st === 'thinking') {
        return {
          primary: [167, 139, 250] as [number, number, number],
          secondary: [56, 232, 255] as [number, number, number],
          core: 'rgba(139, 92, 246, 0.34)',
          outerGlow: 'rgba(56, 232, 255, 0.16)',
        };
      }
      if (st === 'speaking') {
        return {
          primary: [255, 184, 56] as [number, number, number],
          secondary: [56, 232, 255] as [number, number, number],
          core: 'rgba(255, 184, 56, 0.34)',
          outerGlow: 'rgba(192, 132, 252, 0.16)',
        };
      }
      // Idle: calm deep translucent cyan-blue neural network
      return {
        primary: [56, 232, 255] as [number, number, number],
        secondary: [28, 148, 214] as [number, number, number],
        core: 'rgba(24, 160, 224, 0.22)',
        outerGlow: 'rgba(12, 74, 128, 0.10)',
      };
    };

    const drawPlasmaRibbon = (
      cx: number,
      cy: number,
      baseR: number,
      amp: number,
      freq1: number,
      freq2: number,
      phase: number,
      color: string,
      glow: string,
      lineWidth: number,
    ) => {
      const steps = 110;
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = lineWidth;
      ctx.shadowColor = glow;
      ctx.shadowBlur = 16;
      ctx.beginPath();
      for (let i = 0; i <= steps; i++) {
        const a = (i / steps) * Math.PI * 2;
        const wave =
          Math.sin(a * freq1 + phase) * amp +
          Math.cos(a * freq2 - phase * 1.35) * (amp * 0.55) +
          Math.sin(a * (freq1 + 2) + phase * 0.7) * (amp * 0.25);
        const r = baseR + wave;
        const x = cx + Math.cos(a) * r;
        const y = cy + Math.sin(a) * r;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.closePath();
      ctx.stroke();
      ctx.restore();
    };

    const animate = () => {
      animId = requestAnimationFrame(animate);
      const motionScale = reducedMotion ? 0.25 : 1;
      time += 0.016 * motionScale;
      const st = visualStateRef.current;

      const targetAudio =
        st === 'speaking'
          ? liveOutputLevelRef.current > 0.01
            ? Math.max(0.22, liveOutputLevelRef.current)
            : 0.42 + Math.sin(time * 8.5) * 0.18
          : audioLevelRef.current;
      smoothAudio += (targetAudio - smoothAudio) * 0.22;

      const targetEnergy = st === 'idle' ? 0.15 : st === 'recording' ? 0.85 : 1.0;
      smoothStateEnergy += (targetEnergy - smoothStateEnergy) * 0.08;

      // Update left-edge live ENTRADA DE ÁUDIO waveform bars directly via DOM refs (60fps, 0 re-renders)
      const bars = waveformBarsRef.current;
      const waveDrive =
        st === 'recording'
          ? Math.max(0.2, audioLevelRef.current * 1.4)
          : st === 'speaking'
            ? Math.max(0.18, smoothAudio * 0.9)
            : Math.min(0.35, audioLevelRef.current * 0.7);
      for (let i = 0; i < WAVEFORM_BAR_COUNT; i++) {
        const el = bars[i];
        if (!el) continue;
        const centerDist = 1 - Math.abs((i - (WAVEFORM_BAR_COUNT - 1) / 2) / (WAVEFORM_BAR_COUNT / 2));
        const harmonic =
          0.5 + 0.5 * Math.sin(time * (4.5 + (i % 4) * 1.1) + i * 0.75);
        const pct = Math.min(
          100,
          Math.max(12, Math.round(14 + centerDist * 86 * (0.12 + waveDrive * harmonic))),
        );
        el.style.height = `${pct}%`;
        el.style.opacity = st === 'recording' ? '0.95' : st === 'speaking' ? '0.78' : '0.42';
      }

      const speedMult =
        st === 'thinking' ? 2.4 : st === 'recording' ? 1.8 : st === 'speaking' ? 1.45 : 0.85;

      rotY += 0.0048 * speedMult * motionScale;
      const rotX = 0.2 + Math.sin(time * 0.42) * 0.12;

      ctx.clearRect(0, 0, W, H);
      const cx = W * 0.5;
      const cy = H * 0.455;
      const scaleFactor = Math.min(W, H) / 680;
      const pulse = 1 + Math.sin(time * 2.0) * 0.02 + smoothAudio * 0.14;
      const pal = getPalette(st);
      const [pr, pg, pb] = pal.primary;
      const [sr, sg, sb] = pal.secondary;

      // Ambient Core Glow
      const coreR = 205 * scaleFactor * pulse;
      const grad = ctx.createRadialGradient(cx, cy, 8, cx, cy, coreR);
      grad.addColorStop(0, pal.core);
      grad.addColorStop(0.55, pal.outerGlow);
      grad.addColorStop(1, 'rgba(0, 0, 0, 0)');
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
      ctx.fill();

      // Precision HUD Telemetry Rings + Degree Ticks
      const ringR = 176 * scaleFactor * pulse;
      ctx.save();
      ctx.translate(cx, cy);

      // Outer precision degree ticks circle
      ctx.save();
      ctx.rotate(time * 0.08);
      const tickBaseR = ringR * 1.24;
      for (let i = 0; i < 72; i++) {
        const angle = (i / 72) * Math.PI * 2;
        const isMajor = i % 6 === 0;
        const len = isMajor ? 8 * scaleFactor : 4 * scaleFactor;
        ctx.strokeStyle = isMajor
          ? `rgba(${pr}, ${pg}, ${pb}, 0.45)`
          : `rgba(${sr}, ${sg}, ${sb}, 0.22)`;
        ctx.lineWidth = isMajor ? 1.3 : 0.9;
        ctx.beginPath();
        ctx.moveTo(Math.cos(angle) * tickBaseR, Math.sin(angle) * tickBaseR);
        ctx.lineTo(Math.cos(angle) * (tickBaseR + len), Math.sin(angle) * (tickBaseR + len));
        ctx.stroke();
      }
      ctx.restore();

      // Clean thin outer hairline circle
      ctx.strokeStyle = `rgba(${sr}, ${sg}, ${sb}, 0.2)`;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(0, 0, ringR * 1.16, 0, Math.PI * 2);
      ctx.stroke();

      // Inner precision arc segments
      ctx.save();
      ctx.rotate(-time * 0.22);
      ctx.strokeStyle = `rgba(${pr}, ${pg}, ${pb}, ${0.32 + smoothStateEnergy * 0.28})`;
      ctx.lineWidth = 1.6;
      for (let i = 0; i < 4; i++) {
        const start = i * ((Math.PI * 2) / 4);
        ctx.beginPath();
        ctx.arc(0, 0, ringR * 1.07, start, start + 0.52);
        ctx.stroke();
      }
      ctx.restore();

      // Shockwave ring on activation
      if (!reducedMotion && shockwaveRef.current > 0.01) {
        const srWave = ringR * (0.65 + (1 - shockwaveRef.current) * 1.35);
        ctx.strokeStyle = `rgba(56, 232, 255, ${shockwaveRef.current * 0.8})`;
        ctx.lineWidth = 2.5 * shockwaveRef.current;
        ctx.beginPath();
        ctx.arc(0, 0, srWave, 0, Math.PI * 2);
        ctx.stroke();
        shockwaveRef.current *= 0.93;
      }
      ctx.restore();

      // State-Driven Perimeter Plasma Aura (additive glow ribbons)
      ctx.save();
      ctx.globalCompositeOperation = 'lighter';
      if (st === 'speaking') {
        const amp = (8 + smoothAudio * 22) * scaleFactor;
        drawPlasmaRibbon(
          cx,
          cy,
          ringR * 1.04,
          amp,
          5,
          3,
          time * 3.1,
          'rgba(255, 184, 56, 0.82)',
          'rgba(255, 184, 56, 0.9)',
          2.2,
        );
        drawPlasmaRibbon(
          cx,
          cy,
          ringR * 1.08,
          amp * 0.88,
          4,
          6,
          -time * 2.5 + 1.2,
          'rgba(56, 232, 255, 0.72)',
          'rgba(56, 232, 255, 0.85)',
          1.8,
        );
        drawPlasmaRibbon(
          cx,
          cy,
          ringR * 1.12,
          amp * 0.75,
          6,
          4,
          time * 2.0 + 2.4,
          'rgba(192, 132, 252, 0.62)',
          'rgba(192, 132, 252, 0.8)',
          1.6,
        );
      } else if (st === 'thinking') {
        const amp = (7 + Math.sin(time * 3) * 3) * scaleFactor;
        drawPlasmaRibbon(
          cx,
          cy,
          ringR * 1.05,
          amp,
          4,
          6,
          time * 2.9,
          'rgba(167, 139, 250, 0.78)',
          'rgba(167, 139, 250, 0.9)',
          2.0,
        );
        drawPlasmaRibbon(
          cx,
          cy,
          ringR * 1.1,
          amp * 0.82,
          5,
          3,
          -time * 2.3 + 0.9,
          'rgba(56, 232, 255, 0.68)',
          'rgba(56, 232, 255, 0.85)',
          1.6,
        );
      } else if (st === 'recording') {
        const amp = (5 + smoothAudio * 18) * scaleFactor;
        drawPlasmaRibbon(
          cx,
          cy,
          ringR * 1.04,
          amp,
          6,
          4,
          time * 3.4,
          'rgba(56, 232, 255, 0.85)',
          'rgba(56, 232, 255, 0.95)',
          2.1,
        );
        drawPlasmaRibbon(
          cx,
          cy,
          ringR * 1.09,
          amp * 0.6,
          3,
          5,
          -time * 2.1,
          'rgba(148, 244, 255, 0.45)',
          'rgba(56, 232, 255, 0.7)',
          1.3,
        );
      } else {
        // Calm idle soft cyan perimeter aura
        drawPlasmaRibbon(
          cx,
          cy,
          ringR * 1.04,
          2.5 * scaleFactor,
          3,
          5,
          time * 0.9,
          'rgba(56, 232, 255, 0.24)',
          'rgba(56, 232, 255, 0.45)',
          1.2,
        );
      }
      ctx.restore();

      // Project 3D neurons
      const cosY = Math.cos(rotY);
      const sinY = Math.sin(rotY);
      const cosX = Math.cos(rotX);
      const sinX = Math.sin(rotX);
      const fov = 560;

      const projected = nodes.map((n) => {
        const wobble = 1 + Math.sin(time * n.speed + n.phase) * 0.055 + smoothAudio * 0.16;
        const x = n.bx * wobble * scaleFactor;
        const y = n.by * wobble * scaleFactor;
        const z = n.bz * wobble * scaleFactor;
        const x1 = x * cosY - z * sinY;
        const z1 = z * cosY + x * sinY;
        const y2 = y * cosX - z1 * sinX;
        const z2 = z1 * cosX + y * sinX;
        const persp = fov / (fov + z2 + 260);
        return { x: cx + x1 * persp, y: cy + y2 * persp, z: z2, scale: persp, node: n };
      });

      // Interconnected dendritic filaments (synapses)
      ctx.lineWidth = 0.95;
      for (let i = 0; i < edges.length; i++) {
        const e = edges[i];
        const a = projected[e.a];
        const b = projected[e.b];
        const depthAlpha = Math.max(0.05, Math.min(0.46, ((a.scale + b.scale) * 0.5 - 0.48) * 0.72));
        const isCore = a.node.layer === 0 || b.node.layer === 0;
        ctx.strokeStyle = isCore
          ? `rgba(${pr}, ${pg}, ${pb}, ${depthAlpha * 1.2})`
          : `rgba(${sr}, ${sg}, ${sb}, ${depthAlpha * 0.78})`;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
      }

      // Neural electrical impulses
      const spawnChance =
        st === 'thinking'
          ? 0.65
          : st === 'recording'
            ? 0.6
            : st === 'speaking'
              ? 0.52
              : 0.18;
      if (!reducedMotion && Math.random() < spawnChance) {
        spawnImpulse(st === 'thinking' || st === 'recording' ? 2 : 1);
      }

      for (let i = impulses.length - 1; i >= 0; i--) {
        const imp = impulses[i];
        imp.t += imp.speed * speedMult;
        if (imp.t >= 1) {
          impulses.splice(i, 1);
          continue;
        }
        const a = projected[imp.from];
        const b = projected[imp.to];
        const ix = a.x + (b.x - a.x) * imp.t;
        const iy = a.y + (b.y - a.y) * imp.t;
        const r = (imp.hot ? 3.1 : 2.1) * ((a.scale + b.scale) * 0.5);
        const hotFill =
          st === 'speaking'
            ? 'rgba(255, 224, 130, 0.95)'
            : st === 'thinking'
              ? 'rgba(216, 180, 254, 0.95)'
              : 'rgba(180, 250, 255, 0.96)';
        ctx.fillStyle = imp.hot ? hotFill : 'rgba(92, 238, 255, 0.94)';
        ctx.shadowColor = imp.hot ? `rgb(${pr},${pg},${pb})` : `rgb(${sr},${sg},${sb})`;
        ctx.shadowBlur = 10;
        ctx.beginPath();
        ctx.arc(ix, iy, r, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.shadowBlur = 0;

      // Neurons sorted back-to-front
      projected.sort((a, b) => b.z - a.z);
      for (const p of projected) {
        const alpha = Math.max(0.24, Math.min(1, (p.scale - 0.44) * 1.42));
        const r = p.node.size * p.scale * (1 + smoothAudio * 0.4);
        const isPrimary = p.node.layer !== 2;
        ctx.fillStyle = isPrimary
          ? `rgba(${pr}, ${pg}, ${pb}, ${alpha})`
          : `rgba(${sr}, ${sg}, ${sb}, ${alpha})`;
        ctx.beginPath();
        ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
        ctx.fill();

        if (p.node.layer === 0) {
          ctx.fillStyle = `rgba(235, 250, 255, ${alpha * 0.85})`;
          ctx.beginPath();
          ctx.arc(p.x, p.y, r * 0.45, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    };

    animate();
    return () => {
      cancelAnimationFrame(animId);
      ro?.disconnect();
      window.removeEventListener('resize', resize);
    };
  }, []);

  const phaseMeta = HUD_PHASE_META[hudPhase];
  const isHandsFreeActive = liveMode && handsFreeMode;
  const isPttListening = visualState === 'recording' && !isHandsFreeActive;

  const pttButtonLabel = isHandsFreeActive
    ? visualState === 'speaking'
      ? 'INTERROMPER'
      : liveMuted
        ? 'RETOMAR VOZ'
        : 'SILENCIAR'
    : isPttListening
      ? 'OUVINDO...'
      : 'APERTE PARA FALAR';

  const openSettings = (tab: SettingsTab = 'session') => {
    setSettingsTab(tab);
    setSettingsOpen(true);
    setQuickPopoverOpen(false);
    void refreshBrowserAudioDevices(false);
    void loadBackendState();
  };

  return (
    <div
      ref={containerRef}
      className="relative w-full h-full flex-1 overflow-hidden select-none text-slate-100"
      style={{
        background:
          'radial-gradient(circle at 50% 45%, #06182c 0%, #030b16 58%, #020810 100%)',
        fontFamily: '"Geist Variable", "Segoe UI", system-ui, -apple-system, sans-serif',
      }}
    >
      {/* 3D Neural Network + Plasma Aura Canvas */}
      <canvas ref={canvasRef} className="absolute inset-0 w-full h-full z-0" aria-hidden="true" />

      {/* Sleek Chamfered Sci-Fi HUD Frame Overlay (NO scanlines) */}
      <div
        className="pointer-events-none absolute inset-3 md:inset-4 z-10"
        aria-hidden="true"
      >
        <svg
          className="w-full h-full"
          preserveAspectRatio="none"
          viewBox="0 0 1000 600"
          fill="none"
        >
          {/* Thin chamfered outer hairline */}
          <polygon
            points="20,1 980,1 999,20 999,580 980,599 20,599 1,580 1,20"
            stroke="rgba(56, 232, 255, 0.22)"
            strokeWidth="1"
            vectorEffect="non-scaling-stroke"
          />
          {/* Subtle top & bottom center precision ticks */}
          <line
            x1="460"
            y1="1"
            x2="540"
            y2="1"
            stroke="rgba(56, 232, 255, 0.55)"
            strokeWidth="2"
            vectorEffect="non-scaling-stroke"
          />
          <line
            x1="460"
            y1="599"
            x2="540"
            y2="599"
            stroke="rgba(56, 232, 255, 0.55)"
            strokeWidth="2"
            vectorEffect="non-scaling-stroke"
          />
        </svg>

        {/* Crisp glowing corner brackets */}
        <span className="absolute top-0 left-0 w-6 h-6 border-t-2 border-l-2 border-cyan-400/75 rounded-tl-[2px] shadow-[0_0_12px_rgba(56,232,255,0.35)]" />
        <span className="absolute top-0 right-0 w-6 h-6 border-t-2 border-r-2 border-cyan-400/75 rounded-tr-[2px] shadow-[0_0_12px_rgba(56,232,255,0.35)]" />
        <span className="absolute bottom-0 left-0 w-6 h-6 border-b-2 border-l-2 border-cyan-400/75 rounded-bl-[2px] shadow-[0_0_12px_rgba(56,232,255,0.35)]" />
        <span className="absolute bottom-0 right-0 w-6 h-6 border-b-2 border-r-2 border-cyan-400/75 rounded-br-[2px] shadow-[0_0_12px_rgba(56,232,255,0.35)]" />
      </div>

      {/* 4-Corner Symmetric HUD Overlay */}
      <div className="relative z-20 flex flex-col justify-between h-full p-6 md:p-8 pointer-events-none">
        {/* TOP CORNERS */}
        <header className="flex items-start justify-between gap-4">
          {/* TOP-LEFT: Jarvis 2.0 + Audio Dropdowns + Real-Time Waveform */}
          <div className="pointer-events-auto flex flex-col gap-3 w-[224px] max-w-[48vw]">
            <div className="flex items-center gap-2.5">
              <span
                className="w-2.5 h-2.5 rounded-full shrink-0 transition-all duration-300"
                style={{
                  background: phaseMeta.dotColor,
                  boxShadow: `0 0 12px ${phaseMeta.glowColor}`,
                }}
                aria-hidden="true"
              />
              <h1 className="text-base md:text-lg font-semibold tracking-tight text-white">
                Jarvis 2.0
              </h1>
              <span
                className={`text-[10px] font-semibold tracking-[0.14em] uppercase px-2 py-0.5 rounded-full ${phaseMeta.badgeClass}`}
              >
                {phaseMeta.label}
              </span>
            </div>

            <div className="flex flex-col gap-2">
              <div className="flex flex-col gap-1">
                <label
                  htmlFor="hud-audio-input"
                  className="text-[10px] font-medium tracking-[0.14em] uppercase text-slate-400"
                >
                  Entrada de áudio
                </label>
                <select
                  id="hud-audio-input"
                  value={selectedVoiceInput}
                  onChange={(e) => {
                    setSelectedVoiceInput(e.target.value);
                    toast.success('Microfone atualizado.');
                  }}
                  className="h-9 w-full rounded-lg bg-[#061322]/90 border border-cyan-400/25 hover:border-cyan-400/50 px-2.5 text-xs text-slate-100 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 cursor-pointer backdrop-blur-md transition"
                >
                  <option value="" className="bg-[#061322] text-slate-100">
                    Microfone Padrão
                  </option>
                  {voiceInputs.map((d) => (
                    <option key={d.deviceId} value={d.deviceId} className="bg-[#061322] text-slate-100">
                      {d.label}
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex flex-col gap-1">
                <label
                  htmlFor="hud-audio-output"
                  className="text-[10px] font-medium tracking-[0.14em] uppercase text-slate-400"
                >
                  Saída de áudio
                </label>
                <select
                  id="hud-audio-output"
                  value={selectedVoiceOutput}
                  onChange={(e) => {
                    setSelectedVoiceOutput(e.target.value);
                    toast.success('Saída de áudio atualizada.');
                  }}
                  className="h-9 w-full rounded-lg bg-[#061322]/90 border border-cyan-400/25 hover:border-cyan-400/50 px-2.5 text-xs text-slate-100 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 cursor-pointer backdrop-blur-md transition"
                >
                  <option value="" className="bg-[#061322] text-slate-100">
                    Saída de Som
                  </option>
                  {voiceOutputs.map((d) => (
                    <option key={d.deviceId} value={d.deviceId} className="bg-[#061322] text-slate-100">
                      {d.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {/* Real-time animated vertical waveform bars */}
            <div
              className="hidden sm:flex flex-col gap-1.5 pt-1"
              aria-hidden="true"
            >
              <div className="flex items-center justify-between text-[10px] font-medium tracking-[0.14em] uppercase text-slate-400">
                <span>Nível de voz</span>
                <span className="tabular-nums text-cyan-300/80">
                  {liveMode ? (liveConnected ? 'LIVE' : 'STANDBY') : 'CLÁSSICO'}
                </span>
              </div>
              <div className="h-9 flex items-end gap-[3px] px-2.5 py-1.5 rounded-lg bg-[#061322]/70 border border-cyan-400/18 backdrop-blur-md">
                {Array.from({ length: WAVEFORM_BAR_COUNT }).map((_, i) => (
                  <div
                    key={i}
                    ref={(el) => {
                      waveformBarsRef.current[i] = el;
                    }}
                    className="flex-1 rounded-full bg-gradient-to-t from-cyan-500/70 to-cyan-200 transition-[opacity] duration-150"
                    style={{ height: '18%', opacity: 0.4 }}
                  />
                ))}
              </div>
            </div>
          </div>

          {/* TOP-RIGHT: VISÃO DE TELA + Settings + Subtle Vision Telemetry */}
          <div className="pointer-events-auto flex flex-col items-end gap-3">
            <div className="flex items-center gap-2">
              {/* Chamfered split pill: VISÃO DE TELA toggle + quick capture camera */}
              <div
                className={`inline-flex items-center rounded-xl border backdrop-blur-md transition-all ${
                  visionEnabled
                    ? 'bg-cyan-400/15 border-cyan-400/65 text-cyan-100 shadow-[0_0_18px_rgba(56,232,255,0.2)]'
                    : 'bg-[#061322]/80 border-white/12 text-slate-300'
                }`}
              >
                <button
                  type="button"
                  onClick={handleToggleVision}
                  aria-pressed={visionEnabled}
                  title={
                    visionEnabled
                      ? 'Visão automática ligada — clique para pausar'
                      : 'Visão automática pausada — clique para ativar'
                  }
                  className="inline-flex items-center gap-2 min-h-[42px] px-3.5 text-xs font-semibold tracking-[0.08em] uppercase cursor-pointer rounded-l-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                >
                  {visionEnabled ? (
                    <Eye className="w-4 h-4 text-cyan-300 shrink-0" aria-hidden="true" />
                  ) : (
                    <EyeOff className="w-4 h-4 text-slate-400 shrink-0" aria-hidden="true" />
                  )}
                  <span className="hidden sm:inline">Visão de tela</span>
                </button>
                {liveMode && (
                  <button
                    type="button"
                    onClick={() => void handleManualCaptureScreen()}
                    aria-label="Capturar tela agora"
                    title="Capturar tela agora e enviar ao Jarvis"
                    className="inline-flex items-center justify-center min-h-[42px] w-10 border-l border-cyan-400/25 hover:bg-cyan-400/15 text-cyan-200 cursor-pointer rounded-r-xl transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                  >
                    <Camera className="w-4 h-4" aria-hidden="true" />
                  </button>
                )}
              </div>

              {/* Conversa Mode Toggle Pill */}
              <button
                type="button"
                onClick={() => void handleToggleConversationMode()}
                disabled={conversationSaving}
                aria-pressed={conversationMode}
                title={
                  conversationMode
                    ? 'Modo Conversa ativo — clique para voltar ao modo normal'
                    : 'Ativar Modo Conversa (só ouvir e conversar sem executar ações)'
                }
                className={`inline-flex items-center gap-1.5 min-h-[42px] px-3 rounded-xl border backdrop-blur-md text-xs font-semibold tracking-[0.06em] uppercase cursor-pointer transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                  conversationMode
                    ? 'bg-emerald-400/20 border-emerald-400/70 text-emerald-100 shadow-[0_0_16px_rgba(52,211,153,0.22)]'
                    : 'bg-[#061322]/85 border-cyan-400/25 text-slate-300 hover:border-cyan-400/55 hover:text-cyan-100'
                }`}
              >
                <MessageCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
                <span className="hidden md:inline">Conversa</span>
              </button>

              {/* Emergency Screen or Browser Agent Stop (visible ONLY while an autonomous agent is running) */}
              {(screenAgentStatus?.running || browserAgentStatus?.running) && (
                <button
                  type="button"
                  onClick={() => void handleCancelAnyAgent()}
                  title="Parar agente autônomo agora (Esc)"
                  className="inline-flex items-center gap-1.5 min-h-[42px] px-3 rounded-xl bg-red-500/20 border border-red-400/70 text-red-100 hover:bg-red-500/35 text-xs font-semibold uppercase tracking-[0.06em] backdrop-blur-md cursor-pointer transition motion-safe:animate-pulse focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-400"
                >
                  <Square className="w-3.5 h-3.5 fill-current" aria-hidden="true" />
                  <span>Parar (Esc)</span>
                </button>
              )}

              {/* Activity / Reminders / Errors Drawer Button */}
              <button
                type="button"
                onClick={() => {
                  setSettingsOpen(false);
                  setActivityOpen(true);
                }}
                aria-label="Abrir atividades, lembretes e erros"
                aria-expanded={activityOpen}
                title="Atividades, Briefing, Lembretes e Registro de Erros"
                className="relative inline-flex items-center justify-center h-[42px] w-[42px] rounded-xl bg-[#061322]/85 border border-cyan-400/25 hover:border-cyan-400/60 hover:bg-cyan-400/10 text-slate-200 hover:text-cyan-200 backdrop-blur-md cursor-pointer transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
              >
                <Activity className="w-4 h-4" aria-hidden="true" />
                {(activityReminders.some((r) => r.status === 'pending') ||
                  activityTasks.some((t) => t.status === 'running' || t.status === 'queued') ||
                  activityErrors.some((e) => (e.status || '').toLowerCase() === 'ativo')) && (
                  <span
                    aria-hidden="true"
                    className="absolute top-1.5 right-1.5 w-2 h-2 rounded-full bg-cyan-300 shadow-[0_0_8px_#38e8ff]"
                  />
                )}
              </button>

              {/* Single Settings icon button */}
              <button
                type="button"
                onClick={() => {
                  setActivityOpen(false);
                  openSettings('session');
                }}
                aria-label="Abrir ajustes"
                aria-expanded={settingsOpen}
                title="Ajustes (2 Palmas, Modo Live, Orbe, Voz e Modos)"
                className="inline-flex items-center justify-center h-[42px] w-[42px] rounded-xl bg-[#061322]/85 border border-cyan-400/25 hover:border-cyan-400/60 hover:bg-cyan-400/10 text-slate-200 hover:text-cyan-200 backdrop-blur-md cursor-pointer transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
              >
                <Settings className="w-4 h-4" aria-hidden="true" />
              </button>
            </div>

            {/* Subtle Vision / Tool Telemetry Card (ONLY visible when active) */}
            <div
              className={`w-[220px] rounded-xl bg-[#061322]/80 border border-cyan-400/35 px-3.5 py-2.5 backdrop-blur-md transition-all duration-300 ${
                visionTelemetry
                  ? 'opacity-100 translate-y-0'
                  : 'opacity-0 -translate-y-1 pointer-events-none'
              }`}
              aria-live="polite"
            >
              <div className="flex items-center gap-2 text-[10px] font-semibold tracking-[0.14em] uppercase text-cyan-300 mb-1">
                <span className="w-1.5 h-1.5 rounded-full bg-cyan-300 motion-safe:animate-pulse" />
                <span>Visão de tela</span>
              </div>
              <div className="text-xs text-slate-100 leading-snug truncate">
                {visionTelemetry || ''}
              </div>
            </div>
          </div>
        </header>

        {/* CENTER: Minimal Floating Caption right below the Neural Circle */}
        <main className="flex-1 flex flex-col items-center justify-end pb-4 md:pb-5 pointer-events-none">
          <div
            className="w-full max-w-[540px] text-center px-2"
            aria-live="polite"
            aria-atomic="true"
          >
            {replyText ? (
              <div
                className={`pointer-events-auto inline-block max-w-full rounded-2xl px-5 py-3 backdrop-blur-md transition-colors duration-300 bg-[#040e1c]/70 border ${
                  visualState === 'recording'
                    ? 'border-cyan-400/45'
                    : visualState === 'thinking'
                      ? 'border-violet-400/40'
                      : visualState === 'speaking'
                        ? 'border-amber-400/40'
                        : 'border-white/10'
                }`}
              >
                {replySpeaker && (
                  <div className="text-[11px] font-medium tracking-[0.14em] uppercase text-slate-400 mb-1">
                    {replySpeaker}
                  </div>
                )}
                <p className="text-[15px] leading-[1.5] text-slate-100 select-text max-h-28 overflow-y-auto">
                  {replyText}
                </p>
              </div>
            ) : (
              <p className="text-xs text-slate-400/80 tracking-wide">
                Segure V ou Ctrl+Alt para falar
              </p>
            )}
          </div>
        </main>

        {/* BOTTOM CORNERS + CENTER COMMAND DOCK */}
        <footer className="pointer-events-auto flex flex-col lg:flex-row items-stretch lg:items-center justify-between gap-3">
          {/* BOTTOM-LEFT: CONVERSA LIVRE Toggle Switch */}
          <div className="order-2 lg:order-1 flex items-center justify-between lg:justify-start gap-2">
            <button
              type="button"
              role="switch"
              aria-checked={isHandsFreeActive}
              onClick={() => void toggleHandsFreeMode()}
              className={`inline-flex items-center gap-3 min-h-[46px] px-4 rounded-xl border backdrop-blur-md cursor-pointer transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                isHandsFreeActive
                  ? 'bg-cyan-400/15 border-cyan-400/70 text-cyan-100 shadow-[0_0_20px_rgba(56,232,255,0.2)]'
                  : 'bg-[#061322]/85 border-cyan-400/25 hover:border-cyan-400/50 text-slate-200'
              }`}
              title={
                isHandsFreeActive
                  ? 'Conversa livre ativa — clique para voltar a Aperte para Falar'
                  : 'Ativar conversa contínua sem segurar tecla'
              }
            >
              <span
                className={`relative inline-flex items-center w-10 h-5 rounded-full transition-colors ${
                  isHandsFreeActive ? 'bg-cyan-400' : 'bg-slate-700'
                }`}
                aria-hidden="true"
              >
                <span
                  className={`inline-block w-4 h-4 rounded-full bg-white shadow transition-transform ${
                    isHandsFreeActive ? 'translate-x-5' : 'translate-x-0.5'
                  }`}
                />
              </span>
              <span className="text-xs font-semibold tracking-[0.1em] uppercase whitespace-nowrap">
                Conversa livre
              </span>
            </button>

            {/* Mobile-only compact PTT right beside switch on small viewports */}
            <button
              type="button"
              onPointerDown={(e) => {
                if (!liveMode && visualState === 'thinking') return;
                e.preventDefault();
                e.currentTarget.setPointerCapture?.(e.pointerId);
                startPtt();
              }}
              onPointerUp={(e) => {
                e.preventDefault();
                endPtt();
              }}
              onPointerCancel={() => endPtt()}
              onContextMenu={(e) => e.preventDefault()}
              disabled={!liveMode && visualState === 'thinking'}
              className={`lg:hidden inline-flex items-center justify-center gap-2 min-h-[46px] px-4 rounded-xl border text-xs font-semibold tracking-[0.08em] uppercase cursor-pointer select-none transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 disabled:opacity-40 ${
                isPttListening
                  ? 'bg-cyan-400/25 border-cyan-300 text-white shadow-[0_0_24px_rgba(56,232,255,0.45)]'
                  : isHandsFreeActive && !liveMuted
                    ? 'bg-emerald-500/20 border-emerald-400/70 text-emerald-100'
                    : 'bg-[#061322]/85 border-cyan-400/45 text-cyan-200 hover:bg-cyan-400/15'
              }`}
            >
              <span>{pttButtonLabel}</span>
              {isHandsFreeActive && liveMuted ? (
                <MicOff className="w-4 h-4 shrink-0" aria-hidden="true" />
              ) : (
                <Mic className="w-4 h-4 shrink-0" aria-hidden="true" />
              )}
            </button>
          </div>

          {/* BOTTOM-CENTER: Sleek Low-Profile Frosted Input Bar + Quick Modes Popover + Clear */}
          <div className="order-1 lg:order-2 relative flex-1 flex justify-center">
            <form
              onSubmit={(e) => void handleFormSubmit(e)}
              className="w-full max-w-[460px] flex items-center gap-1.5 min-h-[46px] rounded-xl bg-[#061322]/85 border border-cyan-400/22 focus-within:border-cyan-400/60 px-2 py-1 backdrop-blur-xl shadow-[0_8px_28px_rgba(0,0,0,0.4)] transition"
            >
              <input
                type="text"
                value={inputText}
                onChange={(e) => setInputText(e.target.value)}
                placeholder="Digite um comando..."
                aria-label="Digite um comando para o Jarvis"
                className="flex-1 min-w-0 bg-transparent border-none outline-none text-slate-100 text-sm px-2.5 py-1.5 placeholder:text-slate-400"
              />

              {/* Quick Modes Popover Trigger */}
              <div ref={quickPopoverRef} className="relative">
                <button
                  type="button"
                  onClick={() => setQuickPopoverOpen((prev) => !prev)}
                  aria-label="Modos rápidos"
                  aria-expanded={quickPopoverOpen}
                  aria-haspopup="menu"
                  title="Modos rápidos e mídia"
                  className={`inline-flex items-center justify-center h-9 w-9 rounded-lg cursor-pointer transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                    quickPopoverOpen
                      ? 'bg-cyan-400/20 text-cyan-200'
                      : 'text-slate-300 hover:text-cyan-200 hover:bg-white/[0.06]'
                  }`}
                >
                  <Zap className="w-4 h-4" aria-hidden="true" />
                </button>

                {quickPopoverOpen && (
                  <div
                    role="menu"
                    className="absolute bottom-full right-0 mb-3 w-64 rounded-2xl bg-[#061426]/95 border border-cyan-400/30 p-3 shadow-[0_16px_48px_rgba(0,0,0,0.65)] backdrop-blur-xl z-40"
                  >
                    <div className="flex items-center justify-between mb-2 px-1">
                      <span className="text-[11px] font-semibold tracking-[0.12em] uppercase text-slate-400">
                        Modos salvos
                      </span>
                      <button
                        type="button"
                        onClick={() => openSettings('modes')}
                        className="text-[11px] font-medium text-cyan-300 hover:text-cyan-200 cursor-pointer"
                      >
                        Gerenciar
                      </button>
                    </div>

                    {modes.length > 0 ? (
                      <div className="flex flex-col gap-1 max-h-48 overflow-y-auto">
                        {modes.map((m) => (
                          <button
                            key={m.id}
                            type="button"
                            role="menuitem"
                            onClick={() => void triggerMode(m)}
                            className="flex items-center gap-2.5 w-full text-left px-2.5 py-2 rounded-lg text-xs font-medium text-slate-100 hover:bg-cyan-400/15 hover:text-cyan-100 cursor-pointer transition"
                          >
                            <span className="text-sm" aria-hidden="true">
                              {m.icon}
                            </span>
                            <span className="truncate">{m.name}</span>
                          </button>
                        ))}
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => openSettings('modes')}
                        className="w-full text-left px-2.5 py-2 rounded-lg text-xs text-slate-300 hover:bg-white/[0.06] cursor-pointer"
                      >
                        Nenhum modo criado. Criar agora
                      </button>
                    )}

                    <div className="border-t border-white/10 mt-2.5 pt-2.5 flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => {
                          setQuickPopoverOpen(false);
                          void triggerMedia('play_pause');
                        }}
                        className="flex-1 inline-flex items-center justify-center gap-1.5 h-9 rounded-lg bg-white/[0.05] hover:bg-cyan-400/15 text-xs text-slate-200 cursor-pointer transition"
                      >
                        <Play className="w-3.5 h-3.5" aria-hidden="true" />
                        <span>Mídia</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setQuickPopoverOpen(false);
                          void handleClearOverlay();
                        }}
                        className="flex-1 inline-flex items-center justify-center gap-1.5 h-9 rounded-lg bg-white/[0.05] hover:bg-cyan-400/15 text-xs text-slate-200 cursor-pointer transition"
                      >
                        <Eraser className="w-3.5 h-3.5" aria-hidden="true" />
                        <span>Limpar</span>
                      </button>
                    </div>
                  </div>
                )}
              </div>

              {/* Quick Clear Screen Drawings */}
              <button
                type="button"
                onClick={() => void handleClearOverlay()}
                aria-label="Limpar desenhos da tela"
                title="Limpar desenhos da tela"
                className="inline-flex items-center justify-center h-9 w-9 rounded-lg text-slate-300 hover:text-cyan-200 hover:bg-white/[0.06] cursor-pointer transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
              >
                <Eraser className="w-4 h-4" aria-hidden="true" />
              </button>

              {/* Primary Send Button */}
              <button
                type="submit"
                disabled={
                  visualState === 'thinking' ||
                  ((liveMode || visualState !== 'recording') && !inputText.trim())
                }
                aria-label="Enviar comando"
                className="inline-flex items-center justify-center gap-1.5 h-9 px-3.5 rounded-lg bg-cyan-400 hover:bg-cyan-300 text-[#020a14] text-xs font-semibold cursor-pointer disabled:opacity-35 disabled:cursor-not-allowed transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
              >
                <Send className="w-3.5 h-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">Enviar</span>
              </button>
            </form>
          </div>

          {/* BOTTOM-RIGHT: APERTE PARA FALAR Glowing HUD Button (desktop) */}
          <div className="hidden lg:flex order-3 justify-end">
            <button
              type="button"
              onPointerDown={(e) => {
                if (!liveMode && visualState === 'thinking') return;
                e.preventDefault();
                e.currentTarget.setPointerCapture?.(e.pointerId);
                startPtt();
              }}
              onPointerUp={(e) => {
                e.preventDefault();
                endPtt();
              }}
              onPointerCancel={() => endPtt()}
              onContextMenu={(e) => e.preventDefault()}
              disabled={!liveMode && visualState === 'thinking'}
              title={
                isHandsFreeActive
                  ? 'Clique ou aperte V para interromper ou silenciar'
                  : 'Segure este botão, a tecla V ou Ctrl+Alt para falar'
              }
              className={`inline-flex items-center justify-center gap-2.5 min-h-[46px] min-w-[200px] px-5 rounded-xl border text-xs font-semibold tracking-[0.1em] uppercase cursor-pointer select-none backdrop-blur-md transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 disabled:opacity-40 ${
                isPttListening
                  ? 'bg-cyan-400/25 border-cyan-300 text-white shadow-[0_0_28px_rgba(56,232,255,0.5)]'
                  : isHandsFreeActive
                    ? visualState === 'speaking'
                      ? 'bg-amber-400/20 border-amber-400/75 text-amber-100 shadow-[0_0_20px_rgba(255,184,56,0.3)]'
                      : liveMuted
                        ? 'bg-[#061322]/85 border-white/20 text-slate-300'
                        : 'bg-emerald-500/18 border-emerald-400/70 text-emerald-100 shadow-[0_0_20px_rgba(52,211,153,0.28)]'
                    : 'bg-[#061322]/88 border-cyan-400/55 text-cyan-200 hover:bg-cyan-400/15 hover:border-cyan-300 shadow-[0_0_16px_rgba(56,232,255,0.16)]'
              }`}
            >
              <span>{pttButtonLabel}</span>
              {isHandsFreeActive && liveMuted ? (
                <MicOff className="w-4 h-4 shrink-0" aria-hidden="true" />
              ) : (
                <Mic
                  className={`w-4 h-4 shrink-0 ${
                    isPttListening ? 'text-cyan-200 motion-safe:animate-pulse' : ''
                  }`}
                  aria-hidden="true"
                />
              )}
            </button>
          </div>
        </footer>
      </div>

      {/* ACTIVITY, BRIEFING, REMINDERS & OBSIDIAN ERRORS DRAWER */}
      {activityOpen && (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-black/60 backdrop-blur-sm"
          onClick={() => setActivityOpen(false)}
        >
          <aside
            role="dialog"
            aria-modal="true"
            aria-label="Atividades e Registro do Jarvis"
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-[440px] h-full bg-[#05101f]/95 border-l border-cyan-400/25 shadow-2xl flex flex-col text-slate-100"
          >
            <div className="flex items-center justify-between px-6 py-4 border-b border-white/10">
              <div className="flex items-center gap-2">
                <Activity className="w-4 h-4 text-cyan-300" aria-hidden="true" />
                <h2 className="text-base font-semibold text-white">Atividades & Erros</h2>
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => void refreshActivity()}
                  disabled={activityLoading}
                  aria-label="Atualizar atividades"
                  className="inline-flex items-center justify-center h-9 w-9 rounded-lg text-slate-300 hover:text-cyan-200 hover:bg-white/10 cursor-pointer transition"
                >
                  <RefreshCw
                    className={`w-4 h-4 ${activityLoading ? 'animate-spin' : ''}`}
                    aria-hidden="true"
                  />
                </button>
                <button
                  type="button"
                  onClick={() => setActivityOpen(false)}
                  aria-label="Fechar atividades"
                  className="inline-flex items-center justify-center h-9 w-9 rounded-lg text-slate-300 hover:text-white hover:bg-white/10 cursor-pointer transition"
                >
                  <X className="w-5 h-5" aria-hidden="true" />
                </button>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto px-6 py-4 space-y-5">
              {/* Quick Actions Bar */}
              <div className="grid grid-cols-2 gap-2">
                <button
                  type="button"
                  onClick={() => void handleRunBriefingNow()}
                  disabled={briefingLoading}
                  className="inline-flex items-center justify-center gap-2 min-h-[40px] rounded-xl bg-cyan-400/15 border border-cyan-400/45 hover:bg-cyan-400/25 text-xs font-semibold text-cyan-100 cursor-pointer transition"
                >
                  <Zap className="w-3.5 h-3.5" aria-hidden="true" />
                  <span>{briefingLoading ? 'Gerando...' : 'Briefing agora'}</span>
                </button>
                <button
                  type="button"
                  onClick={() => void handleStartPomodoro()}
                  className="inline-flex items-center justify-center gap-2 min-h-[40px] rounded-xl bg-white/[0.05] border border-white/15 hover:border-cyan-400/50 hover:bg-cyan-400/10 text-xs font-semibold text-slate-100 cursor-pointer transition"
                >
                  <Bell className="w-3.5 h-3.5 text-cyan-300" aria-hidden="true" />
                  <span>+ Pomodoro 25m</span>
                </button>
              </div>

              {/* Conversation Mode Switch Card */}
              <div className="flex items-center justify-between gap-3 p-3.5 rounded-xl bg-white/[0.03] border border-white/10">
                <div>
                  <div className="text-sm font-medium text-white flex items-center gap-1.5">
                    <MessageCircle className="w-4 h-4 text-emerald-300" aria-hidden="true" />
                    <span>Modo Conversa</span>
                  </div>
                  <div className="text-xs text-slate-400 mt-0.5">
                    Só conversa e te ouve sem executar comandos no PC.
                  </div>
                </div>
                <button
                  type="button"
                  role="switch"
                  aria-checked={conversationMode}
                  aria-label="Alternar Modo Conversa"
                  onClick={() => void handleToggleConversationMode()}
                  className={`relative inline-flex items-center w-11 h-6 rounded-full cursor-pointer transition-colors shrink-0 ${
                    conversationMode ? 'bg-emerald-400' : 'bg-slate-700'
                  }`}
                >
                  <span
                    className={`inline-block w-5 h-5 rounded-full bg-white shadow transition-transform ${
                      conversationMode ? 'translate-x-5' : 'translate-x-0.5'
                    }`}
                  />
                </button>
              </div>

              {/* Screen Agent Running Card */}
              {screenAgentStatus?.running && (
                <div className="p-3.5 rounded-xl bg-red-500/10 border border-red-400/40 space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold uppercase tracking-[0.08em] text-red-200">
                      Agente em tela ({screenAgentStatus.step}/{screenAgentStatus.max_steps})
                    </span>
                    <button
                      type="button"
                      onClick={() => void handleCancelScreenAgent()}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-red-500/25 hover:bg-red-500/40 text-xs font-semibold text-white cursor-pointer"
                    >
                      <Square className="w-3 h-3 fill-current" aria-hidden="true" />
                      <span>Parar (Esc)</span>
                    </button>
                  </div>
                  <div className="text-xs text-slate-200 truncate">
                    {screenAgentStatus.last_thought || screenAgentStatus.goal}
                  </div>
                </div>
              )}

              {/* Autonomous Browser Agent Running Card */}
              {browserAgentStatus?.running && (
                <div className="p-3.5 rounded-xl bg-cyan-500/10 border border-cyan-400/45 space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold uppercase tracking-[0.08em] text-cyan-200">
                      Navegador autônomo ({browserAgentStatus.step}/{browserAgentStatus.max_steps})
                    </span>
                    <button
                      type="button"
                      onClick={() => void handleCancelBrowserAgent()}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-red-500/25 hover:bg-red-500/40 text-xs font-semibold text-white cursor-pointer"
                    >
                      <Square className="w-3 h-3 fill-current" aria-hidden="true" />
                      <span>Parar (Esc)</span>
                    </button>
                  </div>
                  <div className="text-xs text-slate-200 truncate">
                    {browserAgentStatus.last_thought || browserAgentStatus.goal}
                  </div>
                  {browserAgentStatus.url && (
                    <div className="text-[11px] text-cyan-300/80 truncate">
                      {browserAgentStatus.url}
                    </div>
                  )}
                </div>
              )}

              {/* Reminders & Pomodoro Section */}
              <section className="space-y-2.5">
                <h3 className="text-xs font-semibold uppercase tracking-[0.1em] text-cyan-300">
                  Lembretes & Pomodoro
                </h3>
                <form
                  onSubmit={(e) => void handleCreateQuickReminder(e)}
                  className="flex gap-1.5"
                >
                  <input
                    value={newReminderMsg}
                    onChange={(e) => setNewReminderMsg(e.target.value)}
                    placeholder="Novo lembrete..."
                    aria-label="Mensagem do lembrete"
                    className="flex-1 min-h-[36px] rounded-lg bg-[#081a2e] border border-cyan-400/25 px-2.5 text-xs text-white placeholder:text-slate-400 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                  />
                  <input
                    type="number"
                    min={1}
                    max={1440}
                    value={newReminderMins}
                    onChange={(e) => setNewReminderMins(e.target.value)}
                    aria-label="Minutos"
                    className="w-14 min-h-[36px] rounded-lg bg-[#081a2e] border border-cyan-400/25 px-2 text-xs text-white text-center outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                  />
                  <button
                    type="submit"
                    aria-label="Adicionar lembrete"
                    className="inline-flex items-center justify-center px-3 min-h-[36px] rounded-lg bg-cyan-400 hover:bg-cyan-300 text-[#020a14] text-xs font-semibold cursor-pointer"
                  >
                    <Plus className="w-4 h-4" aria-hidden="true" />
                  </button>
                </form>

                {activityReminders.length === 0 ? (
                  <p className="text-xs text-slate-400">Nenhum lembrete agendado.</p>
                ) : (
                  <div className="space-y-1.5">
                    {activityReminders.map((r) => (
                      <div
                        key={r.id}
                        className="flex items-center justify-between gap-2 px-3 py-2 rounded-lg bg-white/[0.03] border border-white/10"
                      >
                        <div className="min-w-0">
                          <div className="text-xs font-medium text-white truncate">
                            {r.due_clock ? `${r.due_clock} — ` : ''}
                            {r.message}
                          </div>
                          <div className="text-[11px] text-slate-400">
                            {r.kind === 'pomodoro' ? 'Pomodoro' : 'Lembrete'} · {r.status}
                          </div>
                        </div>
                        {r.status === 'pending' && (
                          <button
                            type="button"
                            onClick={() => void handleCancelReminder(r.id)}
                            aria-label={`Cancelar ${r.message}`}
                            className="inline-flex items-center justify-center h-7 w-7 rounded-md text-slate-400 hover:text-red-300 hover:bg-red-500/15 cursor-pointer shrink-0"
                          >
                            <X className="w-3.5 h-3.5" aria-hidden="true" />
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </section>

              {/* Background Tasks Section */}
              <section className="space-y-2 border-t border-white/10 pt-4">
                <h3 className="text-xs font-semibold uppercase tracking-[0.1em] text-cyan-300">
                  Segundo plano ({activityTasks.length})
                </h3>
                {activityTasks.length === 0 ? (
                  <p className="text-xs text-slate-400">Nenhuma pesquisa ou tarefa recente.</p>
                ) : (
                  <div className="space-y-1.5">
                    {activityTasks.slice(0, 5).map((t) => (
                      <div
                        key={t.task_id}
                        className="px-3 py-2 rounded-lg bg-white/[0.03] border border-white/10"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-medium text-white truncate">
                            {t.title || t.task || t.task_id}
                          </span>
                          <span
                            className={`text-[10px] px-1.5 py-0.5 rounded uppercase font-semibold shrink-0 ${
                              t.status === 'completed'
                                ? 'bg-emerald-400/15 text-emerald-200'
                                : t.status === 'failed'
                                ? 'bg-red-400/15 text-red-200'
                                : 'bg-cyan-400/15 text-cyan-200'
                            }`}
                          >
                            {t.status}
                          </span>
                        </div>
                        {t.summary && (
                          <p className="text-[11px] text-slate-400 mt-1 line-clamp-2">{t.summary}</p>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </section>

              {/* Obsidian Error Log + Continuous Review + 1-Click Fix */}
              <section className="space-y-2.5 border-t border-white/10 pt-4">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <h3 className="text-xs font-semibold uppercase tracking-[0.1em] text-amber-300 flex items-center gap-1.5">
                    <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>Erros (Obsidian)</span>
                  </h3>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => void handleRunErrorReviewNow()}
                      disabled={reviewRunning}
                      className="px-2.5 py-1 rounded-lg bg-cyan-400/15 border border-cyan-400/40 hover:bg-cyan-400/25 text-[11px] font-semibold text-cyan-100 cursor-pointer transition disabled:opacity-60"
                    >
                      {reviewRunning ? 'Revisando...' : 'Revisar & Melhorar'}
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        openFixErrorForm(
                          activityErrors.find((e) => (e.status || '').toLowerCase() === 'ativo') ||
                            activityErrors[0]
                        )
                      }
                      className="px-2.5 py-1 rounded-lg bg-amber-400/15 border border-amber-400/40 hover:bg-amber-400/25 text-[11px] font-semibold text-amber-100 cursor-pointer transition"
                    >
                      Corrigir último erro
                    </button>
                  </div>
                </div>

                {/* Auto-review periodic toggle + status summary */}
                <div className="flex items-center justify-between gap-3 px-3 py-2 rounded-xl bg-white/[0.03] border border-white/10">
                  <div className="min-w-0">
                    <div className="text-xs font-medium text-white">
                      Auto-revisão periódica ({errorReviewState?.interval_minutes ?? 60} min)
                    </div>
                    <div className="text-[11px] text-slate-400 truncate">
                      {errorReviewState?.last_reviewed_at
                        ? `Última: ${errorReviewState.last_reviewed_at} · ${
                            errorReviewState.last_report?.applied_lessons_count ?? 0
                          } regras · ${
                            errorReviewState.last_report?.improvements_count ?? 0
                          } pendências`
                        : 'Atualiza Plano de Melhorias do Jarvis.md'}
                    </div>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={errorReviewState?.enabled ?? true}
                    aria-label="Alternar auto-revisão de erros"
                    onClick={() => void handleToggleErrorReviewAuto()}
                    className={`relative inline-flex items-center w-10 h-5 rounded-full cursor-pointer transition-colors shrink-0 ${
                      (errorReviewState?.enabled ?? true) ? 'bg-cyan-400' : 'bg-slate-700'
                    }`}
                  >
                    <span
                      className={`inline-block w-4 h-4 rounded-full bg-white shadow transition-transform ${
                        (errorReviewState?.enabled ?? true) ? 'translate-x-5' : 'translate-x-0.5'
                      }`}
                    />
                  </button>
                </div>

                {quickErrOpen && (
                  <form
                    onSubmit={(e) => void handleSubmitQuickError(e)}
                    className="p-3 rounded-xl bg-[#081a2e] border border-amber-400/35 space-y-2"
                  >
                    <input
                      value={quickErrMistake}
                      onChange={(e) => setQuickErrMistake(e.target.value)}
                      placeholder="O que o Jarvis errou?"
                      aria-label="Descrição do erro"
                      className="w-full min-h-[34px] rounded-lg bg-[#05101f] border border-white/15 px-2.5 text-xs text-white outline-none focus-visible:ring-2 focus-visible:ring-amber-400"
                      required
                    />
                    <input
                      value={quickErrRule}
                      onChange={(e) => setQuickErrRule(e.target.value)}
                      placeholder="Regra correta para seguir sempre..."
                      aria-label="Regra aprendida"
                      className="w-full min-h-[34px] rounded-lg bg-[#05101f] border border-white/15 px-2.5 text-xs text-white outline-none focus-visible:ring-2 focus-visible:ring-amber-400"
                      required
                    />
                    <div className="flex justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setQuickErrOpen(false)}
                        className="px-2.5 py-1 rounded-lg text-xs text-slate-300 hover:bg-white/10 cursor-pointer"
                      >
                        Cancelar
                      </button>
                      <button
                        type="submit"
                        disabled={quickErrSaving}
                        className="px-3 py-1 rounded-lg bg-amber-400 hover:bg-amber-300 text-[#020a14] text-xs font-semibold cursor-pointer"
                      >
                        {quickErrSaving ? 'Salvando...' : 'Salvar regra'}
                      </button>
                    </div>
                  </form>
                )}

                {activityErrors.length === 0 ? (
                  <p className="text-xs text-slate-400">Nenhum erro registrado.</p>
                ) : (
                  <div className="space-y-1.5">
                    {activityErrors.slice(0, 6).map((err, idx) => {
                      const active = (err.status || '').toLowerCase() === 'ativo';
                      return (
                        <div
                          key={`${err.timestamp || ''}-${idx}`}
                          className="p-2.5 rounded-lg bg-white/[0.03] border border-white/10 space-y-1"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-medium text-white truncate">
                              {err.title || err.category || 'Registro'}
                            </span>
                            <span
                              className={`text-[10px] px-1.5 py-0.5 rounded uppercase font-semibold shrink-0 ${
                                active
                                  ? 'bg-amber-400/20 text-amber-200'
                                  : 'bg-emerald-400/15 text-emerald-200'
                              }`}
                            >
                              {err.status || 'ativo'}
                            </span>
                          </div>
                          {(err.error || err.mistake) && (
                            <p className="text-[11px] text-slate-300 line-clamp-2">
                              {err.error || err.mistake}
                            </p>
                          )}
                          {err.rule && (
                            <p className="text-[11px] text-cyan-200/90 line-clamp-2">
                              Regra: {err.rule}
                            </p>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>
            </div>
          </aside>
        </div>
      )}

      {/* SLEEK GLASS SETTINGS DRAWER (ALL SECONDARY CONTROLS, ZERO MAIN-SCREEN CLUTTER) */}
      {settingsOpen && (
        <div
          className="fixed inset-0 z-50 flex justify-end bg-black/60 backdrop-blur-sm"
          onClick={() => setSettingsOpen(false)}
        >
          <aside
            role="dialog"
            aria-modal="true"
            aria-label="Ajustes do Jarvis"
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-[420px] h-full bg-[#05101f]/95 border-l border-cyan-400/25 shadow-2xl flex flex-col text-slate-100"
          >
            {/* Drawer Header */}
            <div className="flex items-center justify-between px-6 py-4 border-b border-white/10">
              <h2 className="text-base font-semibold text-white">Ajustes</h2>
              <button
                type="button"
                onClick={() => setSettingsOpen(false)}
                aria-label="Fechar ajustes"
                className="inline-flex items-center justify-center h-10 w-10 rounded-lg text-slate-300 hover:text-white hover:bg-white/10 cursor-pointer transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>

            {/* Clean Segmented Tabs */}
            <div
              role="tablist"
              aria-label="Categorias de ajustes"
              className="grid grid-cols-4 gap-1 px-6 pt-4 pb-2"
            >
              {(
                [
                  { id: 'session', label: 'Sessão' },
                  { id: 'audio', label: 'Áudio' },
                  { id: 'claps', label: 'Palmas' },
                  { id: 'modes', label: 'Modos' },
                ] as { id: SettingsTab; label: string }[]
              ).map((tab) => {
                const active = settingsTab === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    onClick={() => setSettingsTab(tab.id)}
                    className={`min-h-[40px] rounded-lg text-xs font-semibold cursor-pointer transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                      active
                        ? 'bg-cyan-400/18 text-cyan-200 border border-cyan-400/50'
                        : 'bg-white/[0.03] text-slate-400 border border-transparent hover:text-slate-200 hover:bg-white/[0.06]'
                    }`}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </div>

            {/* Tab Content */}
            <div className="flex-1 overflow-y-auto px-6 py-4 space-y-5">
              {/* TAB 1: SESSÃO & TELA */}
              {settingsTab === 'session' && (
                <div className="space-y-4">
                  <div className="flex items-center justify-between gap-4 p-3.5 rounded-xl bg-white/[0.03] border border-white/10">
                    <div>
                      <div className="text-sm font-medium text-white">Gemini Live</div>
                      <div className="text-xs text-slate-400 mt-0.5">
                        {liveMode
                          ? 'Voz instantânea em tempo real'
                          : `Modo Clássico (${activeModel})`}
                      </div>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={liveMode}
                      aria-label="Alternar Gemini Live"
                      onClick={toggleLiveMode}
                      className={`relative inline-flex items-center w-11 h-6 rounded-full cursor-pointer transition-colors shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                        liveMode ? 'bg-cyan-400' : 'bg-slate-700'
                      }`}
                    >
                      <span
                        className={`inline-block w-5 h-5 rounded-full bg-white shadow transition-transform ${
                          liveMode ? 'translate-x-5' : 'translate-x-0.5'
                        }`}
                      />
                    </button>
                  </div>

                  <div className="flex items-center justify-between gap-4 p-3.5 rounded-xl bg-white/[0.03] border border-white/10">
                    <div>
                      <div className="text-sm font-medium text-white">Orbe sempre visível</div>
                      <div className="text-xs text-slate-400 mt-0.5">
                        {buddyVisible
                          ? 'Fixo sobre a área de trabalho o tempo todo'
                          : 'Desligado: aparece só quando o J.A.R.V.I.S. está ativo'}
                      </div>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={buddyVisible}
                      aria-label="Manter orbe sempre visível na área de trabalho"
                      onClick={() => void handleToggleBuddy()}
                      className={`relative inline-flex items-center w-11 h-6 rounded-full cursor-pointer transition-colors shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                        buddyVisible ? 'bg-cyan-400' : 'bg-slate-700'
                      }`}
                    >
                      <span
                        className={`inline-block w-5 h-5 rounded-full bg-white shadow transition-transform ${
                          buddyVisible ? 'translate-x-5' : 'translate-x-0.5'
                        }`}
                      />
                    </button>
                  </div>

                  <div className="flex items-center justify-between gap-4 p-3.5 rounded-xl bg-white/[0.03] border border-white/10">
                    <div>
                      <div className="text-sm font-medium text-white">Visão automática</div>
                      <div className="text-xs text-slate-400 mt-0.5">
                        Envia a tela atual ao iniciar uma fala
                      </div>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={visionEnabled}
                      aria-label="Alternar visão automática da tela"
                      onClick={handleToggleVision}
                      className={`relative inline-flex items-center w-11 h-6 rounded-full cursor-pointer transition-colors shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                        visionEnabled ? 'bg-cyan-400' : 'bg-slate-700'
                      }`}
                    >
                      <span
                        className={`inline-block w-5 h-5 rounded-full bg-white shadow transition-transform ${
                          visionEnabled ? 'translate-x-5' : 'translate-x-0.5'
                        }`}
                      />
                    </button>
                  </div>

                  <div className="pt-2 space-y-2.5">
                    <h3 className="text-xs font-semibold tracking-[0.1em] uppercase text-slate-400">
                      Ações de tela
                    </h3>
                    <div className="grid grid-cols-2 gap-2.5">
                      <button
                        type="button"
                        onClick={() => void handleManualCaptureScreen()}
                        className="inline-flex items-center justify-center gap-2 min-h-[44px] px-3 rounded-xl bg-white/[0.04] hover:bg-cyan-400/15 border border-cyan-400/30 text-xs font-medium text-slate-100 cursor-pointer transition"
                      >
                        <Camera className="w-4 h-4 text-cyan-300" aria-hidden="true" />
                        <span>Ver tela agora</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleClearOverlay()}
                        className="inline-flex items-center justify-center gap-2 min-h-[44px] px-3 rounded-xl bg-white/[0.04] hover:bg-cyan-400/15 border border-white/15 text-xs font-medium text-slate-100 cursor-pointer transition"
                      >
                        <Eraser className="w-4 h-4 text-slate-300" aria-hidden="true" />
                        <span>Limpar desenhos</span>
                      </button>
                    </div>
                  </div>

                  <div className="pt-2 space-y-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <h3 className="text-xs font-semibold tracking-[0.1em] uppercase text-slate-400">
                        Atalhos globais
                      </h3>
                      <span
                        className={`text-[10px] font-semibold tracking-[0.06em] uppercase px-2 py-0.5 rounded-full border ${
                          nativeHelperActive
                            ? 'bg-emerald-500/15 border-emerald-400/45 text-emerald-300'
                            : 'bg-white/[0.04] border-white/15 text-slate-400'
                        }`}
                      >
                        {nativeHelperActive ? 'Sessão unificada com o Orbe' : 'Orbe offline (modo navegador)'}
                      </span>
                    </div>
                    <div className="p-3 rounded-xl bg-white/[0.03] border border-white/10 space-y-2 text-xs text-slate-300">
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-slate-400">Toque curto em qualquer tela</span>
                        <kbd className="px-2 py-0.5 rounded bg-white/10 border border-white/15 text-[11px] font-mono text-cyan-200">
                          Ctrl+Alt
                        </kbd>
                      </div>
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-slate-400">Segurar para falar / soltar para enviar</span>
                        <kbd className="px-2 py-0.5 rounded bg-white/10 border border-white/15 text-[11px] font-mono text-cyan-200">
                          Segurar Ctrl+Alt
                        </kbd>
                      </div>
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-slate-400">Circular área da tela (Hold &amp; Circle)</span>
                        <kbd className="px-2 py-0.5 rounded bg-white/10 border border-white/15 text-[11px] font-mono text-cyan-200">
                          Ctrl+Alt + Arrastar
                        </kbd>
                      </div>
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-slate-400">Ditar texto onde o cursor estiver</span>
                        <kbd className="px-2 py-0.5 rounded bg-white/10 border border-white/15 text-[11px] font-mono text-cyan-200">
                          Ctrl+Shift+V
                        </kbd>
                      </div>
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-slate-400">Encerrar Chamada Livre</span>
                        <kbd className="px-2 py-0.5 rounded bg-white/10 border border-white/15 text-[11px] font-mono text-cyan-200">
                          Esc 2x
                        </kbd>
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {/* TAB 2: ÁUDIO & VOZ */}
              {settingsTab === 'audio' && (
                <div className="space-y-4">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-semibold tracking-[0.1em] uppercase text-slate-400">
                      Dispositivos
                    </h3>
                    <button
                      type="button"
                      onClick={() => {
                        void refreshBrowserAudioDevices(true);
                        void loadBackendState();
                        toast.success('Dispositivos atualizados.');
                      }}
                      className="inline-flex items-center gap-1.5 min-h-[36px] px-3 rounded-lg bg-cyan-400/12 hover:bg-cyan-400/20 text-xs font-medium text-cyan-200 cursor-pointer transition"
                    >
                      <RefreshCw className="w-3.5 h-3.5" aria-hidden="true" />
                      <span>Atualizar</span>
                    </button>
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="drawer-voice-input"
                      className="block text-xs font-medium text-slate-300"
                    >
                      Microfone de fala
                    </label>
                    <select
                      id="drawer-voice-input"
                      value={selectedVoiceInput}
                      onChange={(e) => {
                        setSelectedVoiceInput(e.target.value);
                        toast.success('Microfone de fala atualizado.');
                      }}
                      className="w-full min-h-[42px] rounded-xl bg-[#081a2e] border border-cyan-400/25 px-3 text-sm text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 cursor-pointer"
                    >
                      <option value="" className="bg-[#061322]">
                        Padrão do sistema
                      </option>
                      {voiceInputs.map((d) => (
                        <option key={d.deviceId} value={d.deviceId} className="bg-[#061322]">
                          {d.label}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="drawer-voice-output"
                      className="block text-xs font-medium text-slate-300"
                    >
                      Saída de áudio
                    </label>
                    <select
                      id="drawer-voice-output"
                      value={selectedVoiceOutput}
                      onChange={(e) => {
                        setSelectedVoiceOutput(e.target.value);
                        toast.success('Saída de áudio atualizada.');
                      }}
                      className="w-full min-h-[42px] rounded-xl bg-[#081a2e] border border-cyan-400/25 px-3 text-sm text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 cursor-pointer"
                    >
                      <option value="" className="bg-[#061322]">
                        Padrão do sistema
                      </option>
                      {voiceOutputs.map((d) => (
                        <option key={d.deviceId} value={d.deviceId} className="bg-[#061322]">
                          {d.label}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div className="flex items-center justify-between gap-4 p-3.5 rounded-xl bg-white/[0.03] border border-white/10">
                    <div>
                      <div className="text-sm font-medium text-white">Resposta por voz</div>
                      <div className="text-xs text-slate-400 mt-0.5">
                        Reproduzir a fala do J.A.R.V.I.S.
                      </div>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={ttsEnabled}
                      aria-label="Ativar ou desativar resposta por voz"
                      onClick={() => {
                        const next = !ttsEnabled;
                        if (!next) stopAudio();
                        liveClientRef.current?.setOutputMuted(!next);
                        if (nativeHelperActiveRef.current) {
                          void sendNativeLiveControl({
                            action: 'set_mute_output',
                            muted: !next,
                          });
                        }
                        setTtsEnabled(next);
                      }}
                      className={`relative inline-flex items-center w-11 h-6 rounded-full cursor-pointer transition-colors shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                        ttsEnabled ? 'bg-cyan-400' : 'bg-slate-700'
                      }`}
                    >
                      <span
                        className={`inline-block w-5 h-5 rounded-full bg-white shadow transition-transform ${
                          ttsEnabled ? 'translate-x-5' : 'translate-x-0.5'
                        }`}
                      />
                    </button>
                  </div>

                  <div className="flex items-center justify-between gap-4 p-3.5 rounded-xl bg-white/[0.03] border border-white/10">
                    <div>
                      <div className="text-sm font-medium text-white">Modo contínuo</div>
                      <div className="text-xs text-slate-400 mt-0.5">
                        Volta a ouvir após responder (Modo Clássico)
                      </div>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={continuousMode}
                      aria-label="Ativar modo contínuo no modo clássico"
                      onClick={() => setContinuousMode((prev) => !prev)}
                      className={`relative inline-flex items-center w-11 h-6 rounded-full cursor-pointer transition-colors shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                        continuousMode ? 'bg-cyan-400' : 'bg-slate-700'
                      }`}
                    >
                      <span
                        className={`inline-block w-5 h-5 rounded-full bg-white shadow transition-transform ${
                          continuousMode ? 'translate-x-5' : 'translate-x-0.5'
                        }`}
                      />
                    </button>
                  </div>
                </div>
              )}

              {/* TAB 3: 2 PALMAS */}
              {settingsTab === 'claps' && (
                <div className="space-y-4">
                  <div className="flex items-center justify-between gap-4 p-3.5 rounded-xl bg-white/[0.03] border border-white/10">
                    <div>
                      <div className="text-sm font-medium text-white">Detectar 2 palmas</div>
                      <div className="text-xs text-slate-400 mt-0.5">
                        Ativa o J.A.R.V.I.S. com duas palmas
                      </div>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={clapEnabled}
                      aria-label="Ativar ou desativar detecção de duas palmas"
                      onClick={async () => {
                        const next = !clapEnabled;
                        setClapEnabled(next);
                        await fetch('/v1/clap/config', {
                          method: 'POST',
                          headers: { 'Content-Type': 'application/json' },
                          body: JSON.stringify({ enabled: next }),
                        });
                      }}
                      className={`relative inline-flex items-center w-11 h-6 rounded-full cursor-pointer transition-colors shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                        clapEnabled ? 'bg-cyan-400' : 'bg-slate-700'
                      }`}
                    >
                      <span
                        className={`inline-block w-5 h-5 rounded-full bg-white shadow transition-transform ${
                          clapEnabled ? 'translate-x-5' : 'translate-x-0.5'
                        }`}
                      />
                    </button>
                  </div>

                  {/* Live clap mic level meter */}
                  <div className="p-3.5 rounded-xl bg-white/[0.03] border border-white/10 space-y-2">
                    <div className="flex items-center justify-between text-xs">
                      <span className="text-slate-300 font-medium">Nível de captação</span>
                      <span className="tabular-nums text-cyan-300">{micLevelPct}%</span>
                    </div>
                    <div className="w-full h-2 rounded-full bg-white/10 overflow-hidden">
                      <div
                        className="h-full bg-gradient-to-r from-cyan-400 to-amber-400 transition-all duration-75"
                        style={{ width: `${micLevelPct}%` }}
                      />
                    </div>
                  </div>

                  {clapDevices.length > 0 && (
                    <div className="space-y-1.5">
                      <label
                        htmlFor="drawer-clap-device"
                        className="block text-xs font-medium text-slate-300"
                      >
                        Microfone das palmas
                      </label>
                      <select
                        id="drawer-clap-device"
                        value={clapDevice}
                        onChange={async (e) => {
                          const id = Number(e.target.value);
                          setClapDevice(id);
                          await fetch('/v1/clap/config', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ device: id }),
                          });
                          toast.success('Microfone das palmas alterado.');
                        }}
                        className="w-full min-h-[42px] rounded-xl bg-[#081a2e] border border-cyan-400/25 px-3 text-sm text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 cursor-pointer"
                      >
                        {clapDevices.map((d) => (
                          <option key={d.id} value={d.id} className="bg-[#061322]">
                            {d.name}
                          </option>
                        ))}
                      </select>
                    </div>
                  )}

                  <div className="space-y-2 p-3.5 rounded-xl bg-white/[0.03] border border-white/10">
                    <div className="flex items-center justify-between text-xs">
                      <label htmlFor="drawer-clap-sens" className="font-medium text-slate-300">
                        Sensibilidade
                      </label>
                      <span className="tabular-nums text-cyan-300">{clapSens}%</span>
                    </div>
                    <input
                      id="drawer-clap-sens"
                      type="range"
                      min={0}
                      max={100}
                      value={clapSens}
                      onChange={async (e) => {
                        const v = Number(e.target.value);
                        setClapSens(v);
                        await fetch('/v1/clap/config', {
                          method: 'POST',
                          headers: { 'Content-Type': 'application/json' },
                          body: JSON.stringify({ threshold: sensToThreshold(v) }),
                        });
                      }}
                      className="w-full accent-cyan-400 cursor-pointer"
                    />
                  </div>
                </div>
              )}

              {/* TAB 4: MODOS & MÍDIA */}
              {settingsTab === 'modes' && (
                <div className="space-y-5">
                  {/* Media Controls */}
                  <div className="space-y-2">
                    <h3 className="text-xs font-semibold tracking-[0.1em] uppercase text-slate-400">
                      Mídia
                    </h3>
                    <div className="grid grid-cols-4 gap-2">
                      <button
                        type="button"
                        onClick={() => void triggerMedia('play_pause')}
                        aria-label="Play ou Pause"
                        title="Play / Pause"
                        className="inline-flex items-center justify-center min-h-[42px] rounded-xl bg-white/[0.04] hover:bg-cyan-400/15 border border-white/10 text-slate-100 cursor-pointer transition"
                      >
                        <Play className="w-4 h-4" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        onClick={() => void triggerMedia('next')}
                        aria-label="Próxima faixa"
                        title="Próxima faixa"
                        className="inline-flex items-center justify-center min-h-[42px] rounded-xl bg-white/[0.04] hover:bg-cyan-400/15 border border-white/10 text-slate-100 cursor-pointer transition"
                      >
                        <SkipForward className="w-4 h-4" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        onClick={() => void triggerMedia('volume_down')}
                        aria-label="Diminuir volume"
                        title="Diminuir volume"
                        className="inline-flex items-center justify-center min-h-[42px] rounded-xl bg-white/[0.04] hover:bg-cyan-400/15 border border-white/10 text-slate-100 cursor-pointer transition"
                      >
                        <Volume1 className="w-4 h-4" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        onClick={() => void triggerMedia('volume_up')}
                        aria-label="Aumentar volume"
                        title="Aumentar volume"
                        className="inline-flex items-center justify-center min-h-[42px] rounded-xl bg-white/[0.04] hover:bg-cyan-400/15 border border-white/10 text-slate-100 cursor-pointer transition"
                      >
                        <Volume2 className="w-4 h-4" aria-hidden="true" />
                      </button>
                    </div>
                  </div>

                  {/* Saved Modes List */}
                  <div className="space-y-2">
                    <h3 className="text-xs font-semibold tracking-[0.1em] uppercase text-slate-400">
                      Seus modos
                    </h3>
                    {modes.length === 0 ? (
                      <p className="text-xs text-slate-400 py-2">
                        Nenhum modo salvo ainda. Crie o primeiro abaixo.
                      </p>
                    ) : (
                      <div className="space-y-2">
                        {modes.map((m) => (
                          <div
                            key={m.id}
                            className="flex items-center justify-between gap-2 rounded-xl bg-white/[0.03] border border-white/10 px-3 py-2.5"
                          >
                            <button
                              type="button"
                              onClick={() => {
                                setSettingsOpen(false);
                                void triggerMode(m);
                              }}
                              className="flex-1 min-w-0 text-left cursor-pointer"
                            >
                              <div className="text-sm font-medium text-white truncate">
                                {m.icon} {m.name}
                              </div>
                              <div className="text-xs text-slate-400 truncate">
                                {m.apps.join(', ') || 'Sem apps'}
                                {m.youtube_query ? ` · ${m.youtube_query}` : ''}
                              </div>
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleDeleteMode(m.id)}
                              aria-label={`Remover ${m.name}`}
                              className="inline-flex items-center justify-center h-9 w-9 rounded-lg text-red-300 hover:bg-red-500/15 cursor-pointer transition shrink-0"
                            >
                              <Trash2 className="w-4 h-4" aria-hidden="true" />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>

                  {/* Create New Mode Form */}
                  <form
                    onSubmit={(e) => void handleAddMode(e)}
                    className="space-y-3 border-t border-white/10 pt-4"
                  >
                    <h3 className="text-xs font-semibold tracking-[0.1em] uppercase text-cyan-300">
                      Novo modo
                    </h3>
                    <div className="flex gap-2">
                      <input
                        value={newModeIcon}
                        onChange={(e) => setNewModeIcon(e.target.value)}
                        aria-label="Ícone do modo"
                        placeholder="⚡"
                        className="w-12 min-h-[40px] text-center rounded-xl bg-[#081a2e] border border-cyan-400/25 px-2 text-sm text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                      />
                      <input
                        value={newModeName}
                        onChange={(e) => setNewModeName(e.target.value)}
                        aria-label="Nome do modo"
                        placeholder="Nome (ex: Modo Foco)"
                        className="flex-1 min-h-[40px] rounded-xl bg-[#081a2e] border border-cyan-400/25 px-3 text-sm text-white placeholder:text-slate-400 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                        required
                      />
                    </div>
                    <input
                      value={newModeApps}
                      onChange={(e) => setNewModeApps(e.target.value)}
                      aria-label="Aplicativos separados por vírgula"
                      placeholder="Apps (ex: Discord, Spotify, VS Code)"
                      className="w-full min-h-[40px] rounded-xl bg-[#081a2e] border border-cyan-400/25 px-3 text-sm text-white placeholder:text-slate-400 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                    />
                    <input
                      value={newModeYt}
                      onChange={(e) => setNewModeYt(e.target.value)}
                      aria-label="Busca opcional no YouTube"
                      placeholder="YouTube opcional (ex: lofi beats)"
                      className="w-full min-h-[40px] rounded-xl bg-[#081a2e] border border-cyan-400/25 px-3 text-sm text-white placeholder:text-slate-400 outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                    />
                    <button
                      type="submit"
                      className="w-full inline-flex items-center justify-center gap-2 min-h-[44px] rounded-xl bg-cyan-400 hover:bg-cyan-300 text-[#020a14] text-sm font-semibold cursor-pointer transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
                    >
                      <Plus className="w-4 h-4" aria-hidden="true" />
                      <span>Salvar modo</span>
                    </button>
                  </form>
                </div>
              )}
            </div>
          </aside>
        </div>
      )}
    </div>
  );
}
