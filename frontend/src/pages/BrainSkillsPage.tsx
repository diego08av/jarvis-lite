import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router';
import { toast } from 'sonner';
import {
  AlertCircle,
  ArrowLeft,
  BookOpen,
  Check,
  ChevronDown,
  ChevronUp,
  Edit3,
  GraduationCap,
  Link2,
  Loader2,
  Mic,
  Plus,
  RefreshCw,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { apiFetch } from '../lib/api';

type BrainTab = 'personality' | 'skills' | 'lessons';
type ToneId = 'stark' | 'descontraido' | 'direto' | 'engracado' | 'mentor';
type VerbosityId = 'curto' | 'equilibrado' | 'detalhado';

interface PersonalityConfig {
  assistant_name: string;
  user_name: string;
  address_as: string;
  tone: ToneId;
  verbosity: VerbosityId;
  custom_instructions: string;
}

interface BrainSkill {
  slug: string;
  name: string;
  description: string;
  steps?: string;
  enabled: boolean;
  readonly?: boolean;
  source?: string;
  updated_at?: string;
}

interface BrainLesson {
  id: string;
  topic: string;
  mistake: string;
  rule: string;
  enabled: boolean;
  created_at?: string;
}

const DEFAULT_PERSONALITY: PersonalityConfig = {
  assistant_name: 'J.A.R.V.I.S.',
  user_name: 'Usuário',
  address_as: 'senhor',
  tone: 'stark',
  verbosity: 'equilibrado',
  custom_instructions: '',
};

const TONE_OPTIONS: Array<{
  id: ToneId;
  label: string;
  description: string;
}> = [
  {
    id: 'stark',
    label: 'Tony Stark',
    description: 'Elegante, preciso e levemente irônico.',
  },
  {
    id: 'descontraido',
    label: 'Descontraído',
    description: 'Amigável, natural e brasileiro casual.',
  },
  {
    id: 'direto',
    label: 'Direto',
    description: 'Ultra-objetivo, sem rodeios.',
  },
  {
    id: 'engracado',
    label: 'Bem-humorado',
    description: 'Leve, espirituoso e divertido.',
  },
  {
    id: 'mentor',
    label: 'Mentor',
    description: 'Didático, calmo e encorajador.',
  },
];

const VERBOSITY_OPTIONS: Array<{
  id: VerbosityId;
  label: string;
  description: string;
}> = [
  { id: 'curto', label: 'Curto', description: 'Respostas rápidas em 1 a 2 frases.' },
  { id: 'equilibrado', label: 'Equilibrado', description: 'Contexto na medida certa.' },
  { id: 'detalhado', label: 'Detalhado', description: 'Explicações completas passo a passo.' },
];

function formatDatePtBr(iso?: string): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleDateString('pt-BR', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  });
}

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

export function BrainSkillsPage() {
  const navigate = useNavigate();
  const [activeTab, setActiveTab] = useState<BrainTab>('personality');
  const [loadingInitial, setLoadingInitial] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  // ── 1. Personality state ───────────────────────────────────────────
  const [personality, setPersonality] = useState<PersonalityConfig>(DEFAULT_PERSONALITY);
  const [savingPersonality, setSavingPersonality] = useState(false);

  // ── 2. Skills state ────────────────────────────────────────────────
  const [skills, setSkills] = useState<BrainSkill[]>([]);
  const [expandedSlug, setExpandedSlug] = useState<string | null>(null);
  const [loadingSkillSlug, setLoadingSkillSlug] = useState<string | null>(null);
  const [editingSlug, setEditingSlug] = useState<string | null>(null);
  const [skillName, setSkillName] = useState('');
  const [skillDescription, setSkillDescription] = useState('');
  const [skillSteps, setSkillSteps] = useState('');
  const [skillErrors, setSkillErrors] = useState<{ name?: string; description?: string; steps?: string }>({});
  const [savingSkill, setSavingSkill] = useState(false);
  const [confirmDeleteSkill, setConfirmDeleteSkill] = useState<string | null>(null);
  const [deletingSkillSlug, setDeletingSkillSlug] = useState<string | null>(null);

  // ── 3. Lessons state ───────────────────────────────────────────────
  const [lessons, setLessons] = useState<BrainLesson[]>([]);
  const [lessonTopic, setLessonTopic] = useState('');
  const [lessonMistake, setLessonMistake] = useState('');
  const [lessonRule, setLessonRule] = useState('');
  const [lessonErrors, setLessonErrors] = useState<{ topic?: string; rule?: string }>({});
  const [savingLesson, setSavingLesson] = useState(false);
  const [togglingLessonId, setTogglingLessonId] = useState<string | null>(null);
  const [deletingLessonId, setDeletingLessonId] = useState<string | null>(null);

  const loadAll = useCallback(async (isManual = false) => {
    if (isManual) setRefreshing(true);
    setLoadError(null);

    try {
      const [persRes, skillsRes, lessonsRes] = await Promise.all([
        apiFetch('/v1/brain/personality'),
        apiFetch('/v1/brain/skills'),
        apiFetch('/v1/brain/lessons'),
      ]);

      if (!persRes.ok && !skillsRes.ok && !lessonsRes.ok) {
        throw new Error('Não conseguimos falar com o motor do J.A.R.V.I.S. agora.');
      }

      if (persRes.ok) {
        const data = await persRes.json();
        const p = data?.personality ?? data;
        setPersonality({
          assistant_name: p?.assistant_name ?? DEFAULT_PERSONALITY.assistant_name,
          user_name: p?.user_name ?? DEFAULT_PERSONALITY.user_name,
          address_as: p?.address_as ?? DEFAULT_PERSONALITY.address_as,
          tone: (['stark', 'descontraido', 'direto', 'engracado', 'mentor'].includes(p?.tone)
            ? p.tone
            : 'stark') as ToneId,
          verbosity: (['curto', 'equilibrado', 'detalhado'].includes(p?.verbosity)
            ? p.verbosity
            : 'curto') as VerbosityId,
          custom_instructions: p?.custom_instructions ?? '',
        });
      }

      if (skillsRes.ok) {
        const data = await skillsRes.json();
        const list = Array.isArray(data) ? data : (data?.skills ?? []);
        setSkills(list);
      }

      if (lessonsRes.ok) {
        const data = await lessonsRes.json();
        const list = Array.isArray(data) ? data : (data?.lessons ?? []);
        setLessons(list);
      }
    } catch (err) {
      const message =
        err instanceof Error
          ? err.message
          : 'Não conseguimos carregar os dados do Cérebro agora.';
      setLoadError(message);
    } finally {
      setLoadingInitial(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void loadAll(false);
  }, [loadAll]);

  // ── Handlers: Personality ──────────────────────────────────────────
  const handleSavePersonality = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savingPersonality) return;
    setSavingPersonality(true);
    try {
      const res = await apiFetch('/v1/brain/personality', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          assistant_name: personality.assistant_name.trim() || 'J.A.R.V.I.S.',
          user_name: personality.user_name.trim() || 'Usuário',
          address_as: personality.address_as.trim() || 'senhor',
          tone: personality.tone,
          verbosity: personality.verbosity,
          custom_instructions: personality.custom_instructions.trim(),
        }),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res, 'Não foi possível salvar a personalidade.'));
      }
      const data = await res.json();
      const updated = data?.personality ?? data;
      if (updated?.assistant_name) {
        setPersonality((prev) => ({ ...prev, ...updated }));
      }
      toast.success('Personalidade salva. Vale já na próxima fala.');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao salvar personalidade.');
    } finally {
      setSavingPersonality(false);
    }
  };

  // ── Handlers: Skills ───────────────────────────────────────────────
  const fetchFullSkill = async (slug: string): Promise<BrainSkill | null> => {
    setLoadingSkillSlug(slug);
    try {
      const res = await apiFetch(`/v1/brain/skills/${encodeURIComponent(slug)}`);
      if (!res.ok) {
        throw new Error(await readErrorMessage(res, 'Não foi possível abrir os passos desta skill.'));
      }
      const data = await res.json();
      const full: BrainSkill = data?.skill ?? data;
      setSkills((prev) =>
        prev.map((s) => (s.slug === slug ? { ...s, ...full } : s)),
      );
      return full;
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao abrir skill.');
      return null;
    } finally {
      setLoadingSkillSlug(null);
    }
  };

  const handleToggleExpandSkill = async (skill: BrainSkill) => {
    if (expandedSlug === skill.slug) {
      setExpandedSlug(null);
      return;
    }
    setExpandedSlug(skill.slug);
    if (skill.steps === undefined) {
      await fetchFullSkill(skill.slug);
    }
  };

  const handleStartEditSkill = async (skill: BrainSkill) => {
    let target = skill;
    if (target.steps === undefined) {
      const loaded = await fetchFullSkill(skill.slug);
      if (loaded) target = loaded;
    }
    setEditingSlug(target.slug);
    setSkillName(target.name);
    setSkillDescription(target.description || '');
    setSkillSteps(target.steps || '');
    setSkillErrors({});
  };

  const handleCancelEditSkill = () => {
    setEditingSlug(null);
    setSkillName('');
    setSkillDescription('');
    setSkillSteps('');
    setSkillErrors({});
  };

  const handleSaveSkill = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savingSkill) return;

    const nextErrors: { name?: string; description?: string; steps?: string } = {};
    if (!skillName.trim()) nextErrors.name = 'Digite um nome curto para a skill.';
    if (!skillDescription.trim()) nextErrors.description = 'Explique em uma frase quando o Jarvis deve usar esta skill.';
    if (!skillSteps.trim()) nextErrors.steps = 'Escreva os passos ou instruções que o Jarvis deve seguir.';
    if (Object.keys(nextErrors).length > 0) {
      setSkillErrors(nextErrors);
      return;
    }
    setSkillErrors({});
    setSavingSkill(true);

    try {
      const payload: Record<string, unknown> = {
        name: skillName.trim(),
        description: skillDescription.trim(),
        steps: skillSteps.trim(),
        enabled: true,
      };
      if (editingSlug) {
        payload.slug = editingSlug;
      }
      const res = await apiFetch('/v1/brain/skills', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res, 'Não foi possível salvar a skill.'));
      }
      const data = await res.json();
      const saved: BrainSkill = data?.skill ?? data;

      if (Array.isArray(data?.skills)) {
        setSkills(data.skills);
      } else {
        setSkills((prev) => {
          const exists = prev.some((s) => s.slug === saved.slug);
          if (exists) {
            return prev.map((s) => (s.slug === saved.slug ? { ...s, ...saved } : s));
          }
          return [saved, ...prev];
        });
      }
      toast.success(editingSlug ? `Skill "${saved.name}" atualizada.` : `Skill "${saved.name}" salva.`);
      handleCancelEditSkill();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao salvar skill.');
    } finally {
      setSavingSkill(false);
    }
  };

  const handleDeleteSkill = async (skill: BrainSkill) => {
    if (deletingSkillSlug) return;
    setDeletingSkillSlug(skill.slug);
    try {
      const res = await apiFetch(`/v1/brain/skills/${encodeURIComponent(skill.slug)}`, {
        method: 'DELETE',
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res, 'Não foi possível excluir a skill.'));
      }
      setSkills((prev) => prev.filter((s) => s.slug !== skill.slug));
      if (expandedSlug === skill.slug) setExpandedSlug(null);
      if (editingSlug === skill.slug) handleCancelEditSkill();
      setConfirmDeleteSkill(null);
      toast.success(`Skill "${skill.name}" excluída.`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao excluir skill.');
    } finally {
      setDeletingSkillSlug(null);
    }
  };

  // ── Handlers: Lessons ──────────────────────────────────────────────
  const handleSaveLesson = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savingLesson) return;

    const nextErrors: { topic?: string; rule?: string } = {};
    if (!lessonTopic.trim()) nextErrors.topic = 'Informe o assunto da regra (ex.: Agenda, E-mail, Cliques).';
    if (!lessonRule.trim()) nextErrors.rule = 'Escreva a regra correta que o Jarvis deve seguir.';
    if (Object.keys(nextErrors).length > 0) {
      setLessonErrors(nextErrors);
      return;
    }
    setLessonErrors({});
    setSavingLesson(true);

    try {
      const res = await apiFetch('/v1/brain/lessons', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          topic: lessonTopic.trim(),
          mistake: lessonMistake.trim(),
          rule: lessonRule.trim(),
        }),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res, 'Não foi possível salvar a regra.'));
      }
      const data = await res.json();
      const saved: BrainLesson = data?.lesson ?? data;
      if (Array.isArray(data?.lessons)) {
        setLessons(data.lessons);
      } else {
        setLessons((prev) => {
          const exists = prev.some((l) => l.id === saved.id);
          return exists
            ? prev.map((l) => (l.id === saved.id ? saved : l))
            : [saved, ...prev];
        });
      }
      setLessonTopic('');
      setLessonMistake('');
      setLessonRule('');
      toast.success('Regra salva. O Jarvis vai seguir esta orientação.');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao salvar regra.');
    } finally {
      setSavingLesson(false);
    }
  };

  const handleToggleLesson = async (lesson: BrainLesson) => {
    if (togglingLessonId) return;
    const nextEnabled = !lesson.enabled;
    setTogglingLessonId(lesson.id);
    setLessons((prev) =>
      prev.map((l) => (l.id === lesson.id ? { ...l, enabled: nextEnabled } : l)),
    );
    try {
      const res = await apiFetch(`/v1/brain/lessons/${encodeURIComponent(lesson.id)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: nextEnabled }),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res, 'Não foi possível atualizar esta regra.'));
      }
      toast.success(nextEnabled ? 'Regra ativada.' : 'Regra pausada.');
    } catch (err) {
      // Revert optimistic state
      setLessons((prev) =>
        prev.map((l) => (l.id === lesson.id ? { ...l, enabled: lesson.enabled } : l)),
      );
      toast.error(err instanceof Error ? err.message : 'Erro ao atualizar regra.');
    } finally {
      setTogglingLessonId(null);
    }
  };

  const handleDeleteLesson = async (lesson: BrainLesson) => {
    if (deletingLessonId) return;
    setDeletingLessonId(lesson.id);
    try {
      const res = await apiFetch(`/v1/brain/lessons/${encodeURIComponent(lesson.id)}`, {
        method: 'DELETE',
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res, 'Não foi possível excluir esta regra.'));
      }
      setLessons((prev) => prev.filter((l) => l.id !== lesson.id));
      toast.success('Regra excluída.');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Erro ao excluir regra.');
    } finally {
      setDeletingLessonId(null);
    }
  };

  const activeLessonsCount = lessons.filter((l) => l.enabled).length;

  const tabs: Array<{
    id: BrainTab;
    label: string;
    icon: typeof Sparkles;
    badge?: string;
  }> = [
    { id: 'personality', label: 'Personalidade', icon: Sparkles },
    { id: 'skills', label: 'Skills', icon: BookOpen, badge: String(skills.length) },
    {
      id: 'lessons',
      label: 'Aprendizados & Erros',
      icon: GraduationCap,
      badge: String(activeLessonsCount),
    },
  ];

  return (
    <div
      className="h-full w-full overflow-y-auto text-slate-100"
      style={{
        background:
          'radial-gradient(circle at 50% 0%, rgba(56, 232, 255, 0.08) 0%, #020810 46%, #020810 100%)',
        fontFamily: '"Geist Variable", "Segoe UI", system-ui, -apple-system, sans-serif',
      }}
    >
      <div className="max-w-5xl mx-auto px-5 sm:px-8 pl-14 sm:pl-16 py-6 md:py-8 flex flex-col gap-6">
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
                Cérebro & Skills
              </h1>
              <p className="text-sm text-slate-300 mt-1 max-w-2xl leading-relaxed">
                Molde a personalidade do assistente, ensine rotinas e salve correções para o J.A.R.V.I.S.
              </p>
            </div>
          </div>

          <div className="self-start sm:self-center flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              onClick={() => navigate('/connections')}
              className="inline-flex items-center gap-2 min-h-[44px] px-4 rounded-xl text-sm font-semibold text-cyan-100 bg-cyan-400/14 hover:bg-cyan-400/22 border border-cyan-400/40 hover:border-cyan-400/65 transition cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
            >
              <Link2 className="w-4 h-4 text-cyan-300 shrink-0" aria-hidden="true" />
              <span>Gerenciar Conexões</span>
            </button>

            <button
              type="button"
              onClick={() => void loadAll(true)}
              disabled={refreshing}
              className="inline-flex items-center gap-2 min-h-[44px] px-4 rounded-xl text-sm font-medium text-slate-200 bg-[#061322]/90 hover:bg-white/[0.06] border border-cyan-400/20 hover:border-cyan-400/45 transition cursor-pointer disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
            >
              <RefreshCw
                className={`w-4 h-4 ${refreshing ? 'animate-spin' : ''}`}
                aria-hidden="true"
              />
              <span>{refreshing ? 'Atualizando…' : 'Atualizar'}</span>
            </button>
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
              onClick={() => void loadAll(true)}
              className="sm:ml-auto min-h-[40px] px-4 rounded-xl text-xs font-semibold text-white bg-rose-500/25 hover:bg-rose-500/35 border border-rose-400/40 transition cursor-pointer shrink-0"
            >
              Tentar novamente
            </button>
          </div>
        )}

        {/* 3 Clean Tabs */}
        <div
          role="tablist"
          aria-label="Seções do Cérebro e Skills"
          className="grid grid-cols-1 sm:grid-cols-3 gap-2 p-1.5 rounded-2xl bg-[#061322]/90 border border-cyan-400/18"
        >
          {tabs.map((tab) => {
            const isSelected = activeTab === tab.id;
            const Icon = tab.icon;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                id={`tab-${tab.id}`}
                aria-selected={isSelected}
                aria-controls={`panel-${tab.id}`}
                onClick={() => setActiveTab(tab.id)}
                className={`flex items-center justify-center gap-2 min-h-[44px] px-3.5 py-2.5 rounded-xl text-sm transition-all cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                  isSelected
                    ? 'bg-cyan-400/16 text-white font-semibold border border-cyan-400/45 shadow-[0_0_20px_rgba(56,232,255,0.12)]'
                    : 'text-slate-300 hover:text-white hover:bg-white/[0.04] font-normal border border-transparent'
                }`}
              >
                <Icon
                  className={`w-4 h-4 shrink-0 ${isSelected ? 'text-cyan-300' : 'text-slate-400'}`}
                  aria-hidden="true"
                />
                <span className="truncate">{tab.label}</span>
                {tab.badge !== undefined && (
                  <span
                    className={`text-xs px-2 py-0.5 rounded-full tabular-nums ${
                      isSelected
                        ? 'bg-cyan-400/25 text-cyan-100'
                        : 'bg-white/[0.07] text-slate-300'
                    }`}
                  >
                    {tab.badge}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        {/* Loading Skeleton */}
        {loadingInitial ? (
          <div className="rounded-2xl bg-[#061322]/85 border border-cyan-400/15 p-6 flex flex-col gap-4 animate-pulse">
            <div className="h-5 w-48 rounded bg-white/10" />
            <div className="h-11 w-full rounded-xl bg-white/[0.06]" />
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div className="h-24 rounded-xl bg-white/[0.06]" />
              <div className="h-24 rounded-xl bg-white/[0.06]" />
              <div className="h-24 rounded-xl bg-white/[0.06]" />
            </div>
          </div>
        ) : (
          <>
            {/* ═══════════════════════════════════════════════════════════════ */}
            {/* TAB 1: PERSONALIDADE                                           */}
            {/* ═══════════════════════════════════════════════════════════════ */}
            {activeTab === 'personality' && (
              <section
                id="panel-personality"
                role="tabpanel"
                aria-labelledby="tab-personality"
                className="rounded-2xl bg-[#061322]/90 border border-cyan-400/18 p-5 sm:p-7 shadow-[0_12px_36px_rgba(0,0,0,0.35)]"
              >
                <form onSubmit={(e) => void handleSavePersonality(e)} className="flex flex-col gap-6">
                  <div>
                    <h2 className="text-lg font-semibold text-white">Identidade e voz</h2>
                    <p className="text-sm text-slate-300 mt-1">
                      Define como o assistente se apresenta e fala com você em todas as sessões de voz.
                    </p>
                  </div>

                  {/* Identity inputs */}
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                    <div className="flex flex-col gap-1.5">
                      <label htmlFor="p-assistant-name" className="text-sm font-medium text-slate-100">
                        Nome do assistente
                      </label>
                      <input
                        id="p-assistant-name"
                        type="text"
                        value={personality.assistant_name}
                        onChange={(e) =>
                          setPersonality((prev) => ({ ...prev, assistant_name: e.target.value }))
                        }
                        className="min-h-[44px] px-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40 transition"
                      />
                    </div>

                    <div className="flex flex-col gap-1.5">
                      <label htmlFor="p-user-name" className="text-sm font-medium text-slate-100">
                        Seu nome
                      </label>
                      <input
                        id="p-user-name"
                        type="text"
                        autoComplete="given-name"
                        value={personality.user_name}
                        onChange={(e) =>
                          setPersonality((prev) => ({ ...prev, user_name: e.target.value }))
                        }
                        className="min-h-[44px] px-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40 transition"
                      />
                    </div>

                    <div className="flex flex-col gap-1.5">
                      <label htmlFor="p-address-as" className="text-sm font-medium text-slate-100">
                        Como te chamar
                      </label>
                      <input
                        id="p-address-as"
                        type="text"
                        value={personality.address_as}
                        onChange={(e) =>
                          setPersonality((prev) => ({ ...prev, address_as: e.target.value }))
                        }
                        aria-describedby="p-address-hint"
                        className="min-h-[44px] px-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40 transition"
                      />
                      <span id="p-address-hint" className="text-xs text-slate-400">
                        ex.: senhor, Alex, chefe
                      </span>
                    </div>
                  </div>

                  {/* Tone of voice (5 selectable cards) */}
                  <fieldset className="flex flex-col gap-2.5">
                    <legend className="text-sm font-medium text-slate-100">Tom de voz</legend>
                    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2.5">
                      {TONE_OPTIONS.map((opt) => {
                        const selected = personality.tone === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            aria-pressed={selected}
                            onClick={() => setPersonality((prev) => ({ ...prev, tone: opt.id }))}
                            className={`flex flex-col items-start text-left p-3.5 min-h-[92px] rounded-xl border transition-all cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                              selected
                                ? 'bg-cyan-400/15 border-cyan-400/75 text-white shadow-[0_0_20px_rgba(56,232,255,0.14)]'
                                : 'bg-[#030b16]/85 border-white/12 hover:border-cyan-400/40 text-slate-200'
                            }`}
                          >
                            <div className="flex items-center justify-between w-full gap-2">
                              <span className="text-sm font-semibold">{opt.label}</span>
                              {selected && (
                                <Check className="w-4 h-4 text-cyan-300 shrink-0" aria-hidden="true" />
                              )}
                            </div>
                            <span className="text-xs text-slate-300 mt-1.5 leading-snug">
                              {opt.description}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </fieldset>

                  {/* Verbosity (3 selectable options) */}
                  <fieldset className="flex flex-col gap-2.5">
                    <legend className="text-sm font-medium text-slate-100">
                      Tamanho das respostas
                    </legend>
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                      {VERBOSITY_OPTIONS.map((opt) => {
                        const selected = personality.verbosity === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            aria-pressed={selected}
                            onClick={() =>
                              setPersonality((prev) => ({ ...prev, verbosity: opt.id }))
                            }
                            className={`flex flex-col items-start text-left p-3.5 min-h-[72px] rounded-xl border transition-all cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 ${
                              selected
                                ? 'bg-cyan-400/15 border-cyan-400/75 text-white'
                                : 'bg-[#030b16]/85 border-white/12 hover:border-cyan-400/40 text-slate-200'
                            }`}
                          >
                            <div className="flex items-center justify-between w-full gap-2">
                              <span className="text-sm font-semibold">{opt.label}</span>
                              {selected && (
                                <Check className="w-4 h-4 text-cyan-300 shrink-0" aria-hidden="true" />
                              )}
                            </div>
                            <span className="text-xs text-slate-300 mt-1">{opt.description}</span>
                          </button>
                        );
                      })}
                    </div>
                  </fieldset>

                  {/* Free custom instructions */}
                  <div className="flex flex-col gap-1.5">
                    <label
                      htmlFor="p-custom-instructions"
                      className="text-sm font-medium text-slate-100"
                    >
                      Instruções livres (opcional)
                    </label>
                    <p id="p-custom-hint" className="text-xs text-slate-400">
                      Preferências extras aplicadas sempre — ex.: idiomas, estilo de resumo ou hábitos do seu dia.
                    </p>
                    <textarea
                      id="p-custom-instructions"
                      rows={4}
                      aria-describedby="p-custom-hint"
                      value={personality.custom_instructions}
                      onChange={(e) =>
                        setPersonality((prev) => ({
                          ...prev,
                          custom_instructions: e.target.value,
                        }))
                      }
                      className="p-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] leading-relaxed text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40 resize-y transition"
                    />
                  </div>

                  {/* Primary Save */}
                  <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-white/10">
                    <p className="text-xs text-slate-400 flex items-center gap-1.5">
                      <Mic className="w-3.5 h-3.5 text-cyan-300 shrink-0" aria-hidden="true" />
                      <span>Você também pode mudar isso falando: &ldquo;Jarvis, fale mais descontraído&rdquo;.</span>
                    </p>
                    <button
                      type="submit"
                      disabled={savingPersonality}
                      className="inline-flex items-center justify-center gap-2 min-h-[44px] px-6 rounded-xl bg-cyan-400 hover:bg-cyan-300 text-[#020a14] text-sm font-semibold cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
                    >
                      {savingPersonality && (
                        <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                      )}
                      <span>{savingPersonality ? 'Salvando…' : 'Salvar personalidade'}</span>
                    </button>
                  </div>
                </form>
              </section>
            )}

            {/* ═══════════════════════════════════════════════════════════════ */}
            {/* TAB 2: SKILLS                                                  */}
            {/* ═══════════════════════════════════════════════════════════════ */}
            {activeTab === 'skills' && (
              <section
                id="panel-skills"
                role="tabpanel"
                aria-labelledby="tab-skills"
                className="flex flex-col gap-5"
              >
                {/* Short voice-teaching note */}
                <div className="flex items-start gap-3 px-4 py-3 rounded-2xl bg-amber-400/10 text-amber-100 text-sm">
                  <Mic className="w-4 h-4 text-amber-300 shrink-0 mt-0.5" aria-hidden="true" />
                  <p className="leading-relaxed">
                    Você também pode ensinar skills por voz: diga{' '}
                    <strong className="font-semibold text-white">
                      &ldquo;Jarvis, salva uma skill para organizar minha manhã&rdquo;
                    </strong>{' '}
                    e dite os passos.
                  </p>
                </div>

                <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
                  {/* Saved Skills List */}
                  <div className="lg:col-span-7 flex flex-col gap-3">
                    <div className="flex items-center justify-between">
                      <h2 className="text-lg font-semibold text-white">
                        Skills salvas ({skills.length})
                      </h2>
                    </div>

                    {skills.length === 0 ? (
                      <div className="rounded-2xl bg-[#061322]/85 border border-cyan-400/15 p-6 text-center">
                        <BookOpen
                          className="w-8 h-8 text-cyan-300/70 mx-auto mb-2.5"
                          aria-hidden="true"
                        />
                        <p className="text-sm font-medium text-white">Nenhuma skill salva ainda</p>
                        <p className="text-xs text-slate-300 mt-1 max-w-sm mx-auto leading-relaxed">
                          Crie sua primeira skill no formulário ao lado para ensinar rotinas passo a passo ao Jarvis.
                        </p>
                      </div>
                    ) : (
                      <div className="flex flex-col gap-3">
                        {skills.map((skill) => {
                          const isExpanded = expandedSlug === skill.slug;
                          const isLoadingBody = loadingSkillSlug === skill.slug;
                          const isConfirming = confirmDeleteSkill === skill.slug;
                          return (
                            <article
                              key={skill.slug}
                              className="rounded-2xl bg-[#061322]/90 border border-cyan-400/18 p-4 flex flex-col gap-3"
                            >
                              <div className="flex items-start justify-between gap-3">
                                <div className="min-w-0">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <h3 className="text-[15px] font-semibold text-white">
                                      {skill.name}
                                    </h3>
                                    {skill.readonly ? (
                                      <span className="text-[11px] font-medium px-2.5 py-0.5 rounded-full bg-amber-400/15 text-amber-200">
                                        Obsidian Vault
                                      </span>
                                    ) : (
                                      <span className="text-[11px] font-medium px-2.5 py-0.5 rounded-full bg-cyan-400/15 text-cyan-200">
                                        Sua skill
                                      </span>
                                    )}
                                  </div>
                                  <p className="text-sm text-slate-300 mt-1 leading-relaxed">
                                    {skill.description || 'Sem descrição.'}
                                  </p>
                                  <p className="text-xs text-slate-400 font-mono mt-1">
                                    {skill.slug}
                                  </p>
                                </div>
                              </div>

                              {/* Expanded steps view */}
                              {isExpanded && (
                                <div className="rounded-xl bg-[#030b16] border border-white/10 p-3.5 text-sm text-slate-200 whitespace-pre-wrap leading-relaxed">
                                  {isLoadingBody ? (
                                    <span className="inline-flex items-center gap-2 text-slate-400">
                                      <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                                      Carregando passos…
                                    </span>
                                  ) : (
                                    skill.steps || 'Esta skill não possui passos detalhados.'
                                  )}
                                </div>
                              )}

                              {/* Actions */}
                              <div className="flex flex-wrap items-center gap-2 pt-1">
                                <button
                                  type="button"
                                  onClick={() => void handleToggleExpandSkill(skill)}
                                  className="inline-flex items-center gap-1.5 min-h-[40px] px-3.5 rounded-xl text-xs font-medium text-slate-100 bg-white/[0.05] hover:bg-cyan-400/15 border border-white/12 hover:border-cyan-400/40 transition cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                                >
                                  {isExpanded ? (
                                    <>
                                      <ChevronUp className="w-3.5 h-3.5" aria-hidden="true" />
                                      <span>Ocultar passos</span>
                                    </>
                                  ) : (
                                    <>
                                      <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />
                                      <span>Ver passos</span>
                                    </>
                                  )}
                                </button>

                                {!skill.readonly && (
                                  <>
                                    <button
                                      type="button"
                                      onClick={() => void handleStartEditSkill(skill)}
                                      className="inline-flex items-center gap-1.5 min-h-[40px] px-3.5 rounded-xl text-xs font-medium text-cyan-200 bg-cyan-400/10 hover:bg-cyan-400/18 border border-cyan-400/25 transition cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400"
                                    >
                                      <Edit3 className="w-3.5 h-3.5" aria-hidden="true" />
                                      <span>Editar</span>
                                    </button>

                                    {isConfirming ? (
                                      <div className="flex items-center gap-1.5 ml-auto">
                                        <button
                                          type="button"
                                          onClick={() => setConfirmDeleteSkill(null)}
                                          className="min-h-[40px] px-3 rounded-xl text-xs font-medium text-slate-200 bg-white/[0.06] hover:bg-white/[0.1] cursor-pointer"
                                        >
                                          Manter skill
                                        </button>
                                        <button
                                          type="button"
                                          disabled={deletingSkillSlug === skill.slug}
                                          onClick={() => void handleDeleteSkill(skill)}
                                          className="inline-flex items-center gap-1.5 min-h-[40px] px-3.5 rounded-xl text-xs font-semibold text-rose-100 bg-rose-500/30 hover:bg-rose-500/45 border border-rose-400/50 cursor-pointer disabled:opacity-50"
                                        >
                                          {deletingSkillSlug === skill.slug && (
                                            <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                                          )}
                                          <span>Excluir skill</span>
                                        </button>
                                      </div>
                                    ) : (
                                      <button
                                        type="button"
                                        onClick={() => setConfirmDeleteSkill(skill.slug)}
                                        className="ml-auto inline-flex items-center gap-1.5 min-h-[40px] px-3.5 rounded-xl text-xs font-medium text-rose-200 hover:bg-rose-500/15 border border-rose-400/25 hover:border-rose-400/50 transition cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-400"
                                      >
                                        <Trash2 className="w-3.5 h-3.5" aria-hidden="true" />
                                        <span>Excluir</span>
                                      </button>
                                    )}
                                  </>
                                )}
                              </div>
                            </article>
                          );
                        })}
                      </div>
                    )}
                  </div>

                  {/* New / Edit Skill Form */}
                  <div className="lg:col-span-5 rounded-2xl bg-[#061322]/90 border border-cyan-400/20 p-5 shadow-[0_12px_36px_rgba(0,0,0,0.35)]">
                    <form onSubmit={(e) => void handleSaveSkill(e)} className="flex flex-col gap-4">
                      <div className="flex items-center justify-between gap-2">
                        <h2 className="text-lg font-semibold text-white">
                          {editingSlug ? 'Editar skill' : 'Nova skill'}
                        </h2>
                        {editingSlug && (
                          <button
                            type="button"
                            onClick={handleCancelEditSkill}
                            className="min-h-[36px] px-3 rounded-lg text-xs font-medium text-slate-300 hover:text-white hover:bg-white/[0.06] cursor-pointer"
                          >
                            Cancelar edição
                          </button>
                        )}
                      </div>

                      <div className="flex flex-col gap-1.5">
                        <label htmlFor="skill-name" className="text-sm font-medium text-slate-100">
                          Nome
                        </label>
                        <input
                          id="skill-name"
                          type="text"
                          value={skillName}
                          onChange={(e) => setSkillName(e.target.value)}
                          aria-invalid={Boolean(skillErrors.name)}
                          aria-describedby="skill-name-hint"
                          className="min-h-[44px] px-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40"
                        />
                        <span id="skill-name-hint" className="text-xs text-slate-400">
                          ex.: Briefing matinal, Revisar e-mails urgentes
                        </span>
                        {skillErrors.name && (
                          <p className="flex items-center gap-1.5 text-xs text-rose-300 mt-0.5">
                            <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                            <span>{skillErrors.name}</span>
                          </p>
                        )}
                      </div>

                      <div className="flex flex-col gap-1.5">
                        <label htmlFor="skill-desc" className="text-sm font-medium text-slate-100">
                          Quando usar
                        </label>
                        <input
                          id="skill-desc"
                          type="text"
                          value={skillDescription}
                          onChange={(e) => setSkillDescription(e.target.value)}
                          aria-invalid={Boolean(skillErrors.description)}
                          aria-describedby="skill-desc-hint"
                          className="min-h-[44px] px-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40"
                        />
                        <span id="skill-desc-hint" className="text-xs text-slate-400">
                          ex.: Quando eu disser &ldquo;bom dia&rdquo; ou pedir resumo do dia
                        </span>
                        {skillErrors.description && (
                          <p className="flex items-center gap-1.5 text-xs text-rose-300 mt-0.5">
                            <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                            <span>{skillErrors.description}</span>
                          </p>
                        )}
                      </div>

                      <div className="flex flex-col gap-1.5">
                        <label htmlFor="skill-steps" className="text-sm font-medium text-slate-100">
                          Passos e instruções
                        </label>
                        <textarea
                          id="skill-steps"
                          rows={6}
                          value={skillSteps}
                          onChange={(e) => setSkillSteps(e.target.value)}
                          aria-invalid={Boolean(skillErrors.steps)}
                          aria-describedby="skill-steps-hint"
                          className="p-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] leading-relaxed text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40 resize-y"
                        />
                        <span id="skill-steps-hint" className="text-xs text-slate-400">
                          1. Checar compromissos de hoje na agenda · 2. Ler e-mails não lidos · 3. Trazer clima
                        </span>
                        {skillErrors.steps && (
                          <p className="flex items-center gap-1.5 text-xs text-rose-300 mt-0.5">
                            <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                            <span>{skillErrors.steps}</span>
                          </p>
                        )}
                      </div>

                      <button
                        type="submit"
                        disabled={savingSkill}
                        className="inline-flex items-center justify-center gap-2 min-h-[44px] w-full rounded-xl bg-cyan-400 hover:bg-cyan-300 text-[#020a14] text-sm font-semibold cursor-pointer disabled:opacity-50 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
                      >
                        {savingSkill ? (
                          <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                        ) : (
                          <Plus className="w-4 h-4" aria-hidden="true" />
                        )}
                        <span>
                          {savingSkill
                            ? 'Salvando…'
                            : editingSlug
                              ? 'Atualizar skill'
                              : 'Salvar skill'}
                        </span>
                      </button>
                    </form>
                  </div>
                </div>
              </section>
            )}

            {/* ═══════════════════════════════════════════════════════════════ */}
            {/* TAB 3: APRENDIZADOS & ERROS                                    */}
            {/* ═══════════════════════════════════════════════════════════════ */}
            {activeTab === 'lessons' && (
              <section
                id="panel-lessons"
                role="tabpanel"
                aria-labelledby="tab-lessons"
                className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start"
              >
                {/* Teach Rule / Correct Mistake Form */}
                <div className="lg:col-span-5 rounded-2xl bg-[#061322]/90 border border-cyan-400/20 p-5 shadow-[0_12px_36px_rgba(0,0,0,0.35)]">
                  <form onSubmit={(e) => void handleSaveLesson(e)} className="flex flex-col gap-4">
                    <div>
                      <h2 className="text-lg font-semibold text-white">
                        Ensinar regra / corrigir erro
                      </h2>
                      <p className="text-xs text-slate-300 mt-1 leading-relaxed">
                        Toda regra ativa entra automaticamente na memória operacional do Jarvis para ele não repetir erros.
                      </p>
                    </div>

                    <div className="flex flex-col gap-1.5">
                      <label htmlFor="lesson-topic" className="text-sm font-medium text-slate-100">
                        Assunto
                      </label>
                      <input
                        id="lesson-topic"
                        type="text"
                        value={lessonTopic}
                        onChange={(e) => setLessonTopic(e.target.value)}
                        aria-invalid={Boolean(lessonErrors.topic)}
                        aria-describedby="lesson-topic-hint"
                        className="min-h-[44px] px-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40"
                      />
                      <span id="lesson-topic-hint" className="text-xs text-slate-400">
                        ex.: Agenda, E-mails, Cliques na tela, Tom de voz
                      </span>
                      {lessonErrors.topic && (
                        <p className="flex items-center gap-1.5 text-xs text-rose-300 mt-0.5">
                          <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                          <span>{lessonErrors.topic}</span>
                        </p>
                      )}
                    </div>

                    <div className="flex flex-col gap-1.5">
                      <label htmlFor="lesson-mistake" className="text-sm font-medium text-slate-100">
                        O que evitar (opcional)
                      </label>
                      <input
                        id="lesson-mistake"
                        type="text"
                        value={lessonMistake}
                        onChange={(e) => setLessonMistake(e.target.value)}
                        aria-describedby="lesson-mistake-hint"
                        className="min-h-[44px] px-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40"
                      />
                      <span id="lesson-mistake-hint" className="text-xs text-slate-400">
                        ex.: Ler URLs inteiras em voz alta
                      </span>
                    </div>

                    <div className="flex flex-col gap-1.5">
                      <label htmlFor="lesson-rule" className="text-sm font-medium text-slate-100">
                        Regra correta
                      </label>
                      <textarea
                        id="lesson-rule"
                        rows={4}
                        value={lessonRule}
                        onChange={(e) => setLessonRule(e.target.value)}
                        aria-invalid={Boolean(lessonErrors.rule)}
                        aria-describedby="lesson-rule-hint"
                        className="p-3.5 rounded-xl bg-[#030b16] border border-cyan-400/25 focus:border-cyan-400 text-[15px] leading-relaxed text-white outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/40 resize-y"
                      />
                      <span id="lesson-rule-hint" className="text-xs text-slate-400">
                        ex.: Fale apenas o nome do site e um resumo em 1 frase
                      </span>
                      {lessonErrors.rule && (
                        <p className="flex items-center gap-1.5 text-xs text-rose-300 mt-0.5">
                          <AlertCircle className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                          <span>{lessonErrors.rule}</span>
                        </p>
                      )}
                    </div>

                    <button
                      type="submit"
                      disabled={savingLesson}
                      className="inline-flex items-center justify-center gap-2 min-h-[44px] w-full rounded-xl bg-cyan-400 hover:bg-cyan-300 text-[#020a14] text-sm font-semibold cursor-pointer disabled:opacity-50 transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300"
                    >
                      {savingLesson ? (
                        <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                      ) : (
                        <Plus className="w-4 h-4" aria-hidden="true" />
                      )}
                      <span>{savingLesson ? 'Salvando…' : 'Salvar regra'}</span>
                    </button>
                  </form>
                </div>

                {/* Saved Lessons List */}
                <div className="lg:col-span-7 flex flex-col gap-3">
                  <h2 className="text-lg font-semibold text-white">
                    Lições aprendidas ({lessons.length})
                  </h2>

                  {lessons.length === 0 ? (
                    <div className="rounded-2xl bg-[#061322]/85 border border-cyan-400/15 p-6 text-center">
                      <GraduationCap
                        className="w-8 h-8 text-cyan-300/70 mx-auto mb-2.5"
                        aria-hidden="true"
                      />
                      <p className="text-sm font-medium text-white">
                        Nenhuma correção registrada ainda
                      </p>
                      <p className="text-xs text-slate-300 mt-1 max-w-sm mx-auto leading-relaxed">
                        Quando você corrigir o Jarvis por voz ou cadastrar uma regra ao lado, ela aparece aqui para você ativar, pausar ou excluir.
                      </p>
                    </div>
                  ) : (
                    <div className="flex flex-col gap-3">
                      {lessons.map((lesson) => (
                        <article
                          key={lesson.id}
                          className={`rounded-2xl bg-[#061322]/90 border p-4 flex flex-col gap-3 transition ${
                            lesson.enabled ? 'border-cyan-400/20' : 'border-white/10 opacity-75'
                          }`}
                        >
                          <div className="flex items-start justify-between gap-3">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-cyan-400/14 text-cyan-200">
                                {lesson.topic || 'Geral'}
                              </span>
                              <span className="text-xs text-slate-400">
                                {formatDatePtBr(lesson.created_at)}
                              </span>
                              {!lesson.enabled && (
                                <span className="text-xs px-2 py-0.5 rounded-full bg-white/10 text-slate-300">
                                  Pausada
                                </span>
                              )}
                            </div>

                            <div className="flex items-center gap-2 shrink-0">
                              <button
                                type="button"
                                role="switch"
                                aria-checked={lesson.enabled}
                                aria-label={
                                  lesson.enabled
                                    ? `Pausar regra sobre ${lesson.topic}`
                                    : `Ativar regra sobre ${lesson.topic}`
                                }
                                disabled={togglingLessonId === lesson.id}
                                onClick={() => void handleToggleLesson(lesson)}
                                className="inline-flex items-center justify-center min-h-[40px] min-w-[48px] px-1 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400 rounded-lg"
                              >
                                <span
                                  className={`relative inline-flex items-center w-10 h-5 rounded-full transition-colors ${
                                    lesson.enabled ? 'bg-cyan-400' : 'bg-slate-700'
                                  }`}
                                >
                                  <span
                                    className={`inline-block w-4 h-4 rounded-full bg-white shadow transition-transform ${
                                      lesson.enabled ? 'translate-x-5' : 'translate-x-0.5'
                                    }`}
                                  />
                                </span>
                              </button>

                              <button
                                type="button"
                                aria-label={`Excluir regra sobre ${lesson.topic}`}
                                disabled={deletingLessonId === lesson.id}
                                onClick={() => void handleDeleteLesson(lesson)}
                                className="inline-flex items-center justify-center min-h-[40px] min-w-[40px] rounded-xl text-rose-200 hover:bg-rose-500/15 border border-transparent hover:border-rose-400/35 transition cursor-pointer disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-400"
                              >
                                {deletingLessonId === lesson.id ? (
                                  <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                                ) : (
                                  <Trash2 className="w-4 h-4" aria-hidden="true" />
                                )}
                              </button>
                            </div>
                          </div>

                          <p className="text-[15px] text-white leading-relaxed">{lesson.rule}</p>

                          {lesson.mistake && (
                            <p className="text-xs text-amber-200/90 bg-amber-400/10 rounded-xl px-3 py-2 leading-relaxed">
                              <strong className="font-semibold text-amber-200">Evitar:</strong>{' '}
                              {lesson.mistake}
                            </p>
                          )}
                        </article>
                      ))}
                    </div>
                  )}
                </div>
              </section>
            )}
          </>
        )}
      </div>
    </div>
  );
}
