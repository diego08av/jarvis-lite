<div align="center">
  <h1>J.A.R.V.I.S. Lite</h1>
  <p><strong>Assistente Pessoal de IA em Tempo Real para Windows — Voz ao Vivo, HUD Estilo Tony Stark, Orbe Flutuante 60 FPS, Navegador Autônomo e Second Brain no Obsidian</strong></p>

  <p>
    <img src="https://img.shields.io/badge/Python-3.11%E2%80%933.13-3776AB?logo=python&logoColor=white" alt="Python 3.11–3.13">
    <img src="https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white" alt="FastAPI">
    <img src="https://img.shields.io/badge/React-19%20%2B%20TypeScript-61DAFB?logo=react&logoColor=black" alt="React 19 + TypeScript">
    <img src="https://img.shields.io/badge/Gemini-Live%20API%20%2B%20Vision-4285F4?logo=google&logoColor=white" alt="Gemini Live API + Vision">
    <img src="https://img.shields.io/badge/Playwright-Navegador%20Aut%C3%B4nomo-2EAD33" alt="Playwright">
    <img src="https://img.shields.io/badge/Win32%20%2B%20GDI%2B-Orbe%2060%20FPS-0078D6?logo=windows&logoColor=white" alt="Win32 + GDI+ 60 FPS">
    <img src="https://img.shields.io/badge/Obsidian-Second%20Brain-7C3AED?logo=obsidian&logoColor=white" alt="Obsidian">
    <img src="https://img.shields.io/badge/License-Apache%202.0-green" alt="Apache 2.0">
  </p>
</div>

---

## Sumário

- [Visão Geral](#visão-geral)
- [Principais Recursos](#principais-recursos)
- [Arquitetura do Sistema](#arquitetura-do-sistema)
- [Atalhos e Controles Rápidos](#atalhos-e-controles-rápidos)
- [As 21 Ferramentas Integradas ao Vivo](#as-21-ferramentas-integradas-ao-vivo)
- [Estrutura do Projeto](#estrutura-do-projeto)
- [Stack Tecnológica — Tudo o Que Foi Usado](#stack-tecnológica--tudo-o-que-foi-usado)
- [Instalação e Configuração (Windows 10/11)](#instalação-e-configuração-windows-1011)
- [Variáveis de Ambiente](#variáveis-de-ambiente)
- [Modos de Execução e Launchers (.bat)](#modos-de-execução-e-launchers-bat)
- [Segurança, Privacidade e Limitações](#segurança-privacidade-e-limitações)
- [Referências, Inspirações e Créditos](#referências-inspirações-e-créditos)
- [Licença](#licença)

---

## Visão Geral

O **J.A.R.V.I.S. Lite** adapta e estende a base modular do **[Stanford OpenJarvis](https://github.com/open-jarvis/OpenJarvis)** para criar um assistente pessoal multimodal nativo no **Windows**, combinando:

- **Conversa por voz em tempo real (PT-BR)** com baixíssima latência via **Gemini Live API**;
- **Interface neural estilo Tony Stark (Stark HUD)** construída em React 19 + TypeScript;
- **Orbe flutuante e camada visual 60 FPS** sobre qualquer janela do Windows via Win32 + GDI+;
- **Automação real do navegador (Função 7)** e **controle visual da área de trabalho**, executando tarefas completas de ponta a ponta com uma única ordem;
- **Cérebro evolutivo conectado ao Obsidian**, que registra aprendizados, skills em Markdown e realiza revisões contínuas dos próprios erros.

Tudo roda localmente na sua máquina, mantendo suas chaves, histórico e notas fora do repositório Git e exigindo confirmação explícita antes de ações sensíveis.

---

## Principais Recursos

### 1. Voz ao Vivo em Português do Brasil (Gemini Live API)
- **Sessão unificada HUD + Orbe:** o WebSocket Live (`live_routes.py`) unifica o canal entre a interface Stark HUD e o helper nativo do desktop, evitando dois assistentes falando ao mesmo tempo.
- **Conversa Livre (*Open Call*):** diálogo contínuo sem precisar segurar teclas, com interrupção instantânea quando você fala por cima (*barge-in*).
- **Aperte para Falar e Ditado Global:** segure `Ctrl + Alt` em qualquer programa para conversar com o J.A.R.V.I.S., ou `Ctrl + Shift + V` para ditar texto limpo direto no cursor ativo.
- **Modo Conversa (`conversation_mode`):** botão dedicado na HUD ou pedido por voz (*"quero só conversar"*) para papo focado, acolhedor e reflexivo — sem sair executando automações no PC sem necessidade.

### 2. HUD Estilo Tony Stark, Conexões e Gaveta de Atividades
- **Stark HUD (`StarkHudPage.tsx`):** anéis orbitais animados, orbe reativo aos estados de áudio (`idle`, `connecting`, `listening`, `thinking`, `speaking`), legendas ao vivo e chips de modos rápidos (`Foco`, `Estudo`, `Música`, `Trabalho`).
- **Gaveta Atividades & Erros:** acesso rápido ao **Briefing Diário**, botão **+ Pomodoro 25m**, fila de lembretes, tarefas em segundo plano, botão **Revisar & Melhorar** e formulário **Corrigir último erro**.
- **Central de Conexões (`ConnectionsPage.tsx`):** configuração guiada para Google Calendar, Gmail, Obsidian (Second Brain) e chaves de provedores.
- **Cérebro & Skills (`BrainSkillsPage.tsx`):** edição de personalidade (nome, tratamento, tom, tamanho das respostas), regras aprendidas e biblioteca de rotinas `SKILL.md`.

### 3. Orbe Flutuante 60 FPS (Win32 + GDI+) & Desenhos na Tela
- **Overlay nativo sem bordas (`jarvis_gdiplus_overlay.py` + `jarvis_desktop_helper.py`):** acompanha o mouse com física suave de mola entre múltiplos monitores em camadas transparentes GDI+ *click-through*.
- **Invisível às capturas da IA:** usa `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` para que os prints da tela nunca capturem o próprio orbe nem os desenhos de marcação.
- **Desenhos e Diagramas sobre a tela:** marca botões/áreas (`circle`, `spotlight`, `arrow`, `box`) com localização automática por texto/rótulo e projeta diagramas completos (`flow`, `mindmap`, `steps`, `bars`).
- **Hold & Circle (`InkCircleDetector`):** circule qualquer elemento na tela para o J.A.R.V.I.S. enxergar o recorte exato, clicar ou explicar o conteúdo.

### 4. Navegador Autônomo de Ponta a Ponta (Função 7 — Playwright + Gemini Vision)
- Dê uma ordem de objetivo único (ex.: *"Abre o site do cinema e vê se tem assentos bons disponíveis para o filme X hoje à noite"*).
- `browser_control(action="run_task")` abre o navegador com Playwright, aceita cookies, navega, preenche formulários, troca abas e analisa tanto o DOM estruturado quanto capturas visuais de mapas/assentos com o Gemini.
- Inclui detector anti-loop, cancelamento imediato por `Esc` ou botão **Parar (Esc)**, pausa antes de pagamentos/compras e parada imediata diante de CAPTCHAs.

### 5. Agente Autônomo de Tela (`screen_agent`)
- Loop visual **Ver → Agir → Conferir** em aplicativos nativos do Windows fora do navegador (Playwright).
- Combina **Windows UI Automation (UIA)** com localização visual em 2 passos para cliques precisos, digitação e atalhos, com proteção `risky` e cancelamento por `Esc`.

### 6. Cérebro Evolutivo, Skills e Auto-Revisão Contínua (`error_review`)
- Registra falhas operacionais em uma única nota contínua `Jarvis/Notas/Registro de Erros.md` no Obsidian (`[ERROR_ID]` estruturado + status).
- O módulo `error_reviewer.py` roda revisões periódicas (e sob demanda) para extrair regras permanentes no Cérebro e atualizar o backlog técnico em `Jarvis/Notas/Plano de Melhorias do Jarvis.md`.

### 7. Produtividade, Arquivos Locais, Google Workspace e Sentinela de 2 Palmas
- **Briefing Diário & Lembretes/Pomodoro:** resume hora local, clima, agenda do dia, e-mails não lidos, lembretes e erros recentes em fala natural, além de agendar timers em segundo plano com despertar por voz.
- **Área de Transferência (`Ctrl+C`) e Arquivos:** lê textos, imagens DIB copiadas e arquivos selecionados no Explorer, além de `.txt`, `.md`, código, `.docx`, `.xlsx`, `.pdf` (análise multimodal) e imagens em pastas padrão do usuário e no Obsidian.
- **Sentinela de 2 Palmas (`jarvis_sentinel.py`):** escuta palmas em segundo plano mesmo com tudo fechado para disparar a rotina multi-monitor (Spotify, editor e HUD do J.A.R.V.I.S.).

---

## Arquitetura do Sistema

```mermaid
flowchart LR
  User["Usuário<br/>(Voz / Teclas / Hold & Circle / 2 Palmas)"] --> Helper["Desktop Helper 60 FPS<br/>(jarvis_desktop_helper.py + Win32 GDI+)"]
  User --> HUD["Stark HUD<br/>(React 19 + TypeScript + Zustand)"]
  Helper -->|Áudio PCM 16 kHz / Hotkeys / SSE| Server["Backend FastAPI<br/>(src/openjarvis/server, 127.0.0.1:8010)"]
  HUD -->|WebSocket Live + REST| Server
  Server <-->|Áudio Bidirecional + Visão| Gemini["Google Gemini API<br/>(gemini-3.8-live / gemini-3.5-flash-lite)"]
  Server --> Tools["21 Ferramentas Locais & Web<br/>(Playwright, Win32 UIA, Scheduler, Obsidian)"]
  Tools <--> Vault["Obsidian Vault (Second Brain)<br/>& Cérebro Local (~/.openjarvis)"]
```

### Ciclo de Vida como App Desktop (`jarvis_app_launcher.py`)
1. Garante instância única via mutex Win32 (`OpenJarvisDesktopAppLauncherMutex`) e limpa portas antigas (`8010` / `5173`).
2. Sobe o servidor FastAPI em `127.0.0.1:8010` servindo o build estático da HUD e aguarda `/health` retornar `200`.
3. Inicia o `jarvis_desktop_helper.py --replace` (Orbe 60 FPS, overlay de desenhos e hotkeys globais).
4. Abre uma janela isolada de aplicativo Chromium (`msedge.exe` ou `chrome.exe` com `--app`) usando perfil próprio em `~/.openjarvis/app-profile`.
5. Ao fechar a janela do J.A.R.V.I.S., encerra automaticamente o `jarvis_desktop_helper.py` (removendo o Orbe e overlays) e a árvore de processos da API.

---

## Atalhos e Controles Rápidos

| Controle / Gatilho | Contexto | Ação |
|---|---|---|
| `Ctrl + Alt` *(segurar ≥ 100 ms)* | Global (qualquer janela do Windows) | Aperte para Falar nativo conectado à sessão Gemini Live |
| `Ctrl + Shift + V` *(segurar ≥ 220 ms)* | Global (qualquer campo de texto) | Ditado global: transcreve sua fala e cola/digita direto no app ativo |
| `V` | Janela da Stark HUD | Aperte para Falar rápido dentro da interface web |
| `Esc` | Durante automação web/tela | Interrompe imediatamente `browser_control` e `screen_agent` |
| **Hold & Circle** | Tela do desktop (helper ativo) | Circule uma área da tela para análise visual ou clique preciso |
| **2 Palmas** | Sentinela em segundo plano | Desperta o J.A.R.V.I.S. e executa a rotina multi-monitor |

---

## As 21 Ferramentas Integradas ao Vivo

| Categoria | Ferramenta | Capacidades principais |
|---|---|---|
| **Navegação Web Autônoma** | `browser_control` | `run_task` multimodal autônomo de ponta a ponta + `open_url`, `inspect_page`, `click`, `fill`, `select_option`, `list_tabs`, `download_image` |
| **Automação Windows & Tela** | `screen_agent` | Loop autônomo Ver → Agir → Conferir em apps do Windows com `Esc` instantâneo |
| **Controle do Sistema** | `windows_control` | Abrir/fechar apps, janelas (`snap_left`/`snap_right`/foco), Spotify, YouTube, mídia, digitação literal, atalhos, modos, downloads e `local_time` |
| **Visão & Anotação** | `see_screen` | Captura sob demanda por monitor (`cursor`, `primary`, `secondary`) ou por aplicativo (`app="..."`) |
| **Visão & Anotação** | `draw_on_screen` | Marcações com grounding automático (`circle`, `spotlight`, `arrow`, `box`, etc.) + diagramas (`flow`, `mindmap`, `steps`, `bars`) |
| **Visão & Anotação** | `click_screen` | Cliques via Windows UI Automation + visão em 2 passos, suporte a região circulada (`use_circled_area`) e trava `risky` |
| **Produtividade** | `daily_briefing` | Resumo falado unindo hora local, clima, agenda, Gmail, lembretes e erros do Obsidian |
| **Produtividade** | `reminders` | Lembretes por horário/minutos, repetição (`daily`/`weekdays`) e timers Pomodoro com alerta ativo por voz |
| **Produtividade** | `local_files` | Leitura de `Ctrl+C` (texto, print DIB→PNG, Explorer), pastas Windows e `.txt`, `.md`, código, `.docx`, `.xlsx`, `.pdf`, imagens |
| **Google Workspace** | `google_calendar` | Consultar compromissos do dia, próximos eventos, buscar e criar eventos (iCal ou OAuth2) |
| **Google Workspace** | `gmail` | Ler não lidos, buscar e-mails e enviar com **confirmação por voz obrigatória** (`confirmed=True`) |
| **Pesquisa & Segundo Plano** | `web_search` | Pesquisa web com fontes e síntese em PT-BR |
| **Pesquisa & Segundo Plano** | `background_task` | Pesquisas profundas assíncronas que salvam relatório Markdown no Obsidian e avisam ao terminar |
| **Clima** | `get_weather` | Clima atual e previsão via Open-Meteo (sem chave) ou OpenWeatherMap |
| **Cérebro & Obsidian** | `second_brain` | Busca inteligente no cofre Obsidian, leitura segura, notas em `Jarvis/Notas/` e log único em `Registro de Erros.md` |
| **Cérebro & Obsidian** | `error_review` | Auditoria contínua dos erros no Obsidian, destilação de lições e geração do `Plano de Melhorias do Jarvis.md` |
| **Cérebro & Obsidian** | `update_personality` | Alterar nome, tratamento, tom de voz, tamanho de resposta e `conversation_mode` |
| **Cérebro & Obsidian** | `learn_lesson` | Salvar regras e correções duráveis no Cérebro + Obsidian |
| **Cérebro & Obsidian** | `jarvis_skills` | Criar, listar e executar rotinas `SKILL.md` personalizadas |
| **Memória** | `memory_manage` | Gravar e consultar fatos rápidos persistentes (`MEMORY.md`) |
| **Perfil** | `user_profile_manage` | Ler e atualizar preferências do usuário (`USER.md`) |

---

## Estrutura do Projeto

```text
jarvis-lite/
├── jarvis_app_launcher.py         # Launcher silencioso desktop (API 8010 + helper + janela --app)
├── jarvis_desktop_helper.py       # Orbe flutuante 60 FPS, overlay SSE, hotkeys globais e ponte de áudio Live
├── jarvis_gdiplus_overlay.py      # Camada nativa Win32 + GDI+ layered windows + detector Hold & Circle
├── jarvis_sentinel.py             # Sentinela de 2 palmas e rotina multi-monitor automática
├── jarvis_icon.ico                # Ícone da janela do aplicativo
├── iniciar_openjarvis_gui.bat     # Inicia API + helper + frontend Vite (modo desenvolvimento 5173)
├── iniciar_openjarvis_voz.bat     # Inicia chat por voz no terminal (--voice)
├── iniciar_openjarvis_cli.bat     # Abre a CLI padrão do OpenJarvis
├── iniciar_sentinela_palmas.bat   # Inicia o Sentinela de 2 Palmas em segundo plano
├── ativar_sentinela_no_boot.bat   # Registra o Sentinela na inicialização silenciosa do Windows
├── testar_rotina_palmas.bat       # Executa imediatamente a rotina do Sentinela (--run-now)
├── .env.example                   # Modelo de configuração local (~/.openjarvis/.env)
├── LICENSE                        # Licença Apache 2.0
├── src/openjarvis/
│   ├── server/
│   │   ├── live_routes.py         # WebSocket Gemini Live + registro e despacho das 21 ferramentas
│   │   ├── desktop_routes.py      # SSE do overlay, atividades, erros rápidos, lembretes e cancelamento Esc
│   │   ├── brain_routes.py        # Rotas REST do Cérebro, personalidade e skills
│   │   └── clap_routes.py         # Controle de status e testes do Sentinela de palmas
│   ├── speech/
│   │   ├── gemini_stt.py          # Transcrição de fala e ditado via Gemini
│   │   └── edge_tts.py            # Síntese de voz neural PT-BR (Edge TTS)
│   └── tools/
│       ├── browser_control.py     # Função 7: navegador autônomo Playwright + Gemini Vision
│       ├── screen_agent.py        # Agente visual autônomo Ver -> Agir -> Conferir
│       ├── desktop_vision.py      # Captura multi-monitor, grounding visual, UIA, cliques e desenhos
│       ├── windows_control.py     # Controle de apps, janelas, mídia, Spotify, YouTube e modos
│       ├── second_brain.py        # Integração segura com o cofre Obsidian e Registro de Erros.md
│       ├── error_reviewer.py      # Auto-revisão periódica de erros e Plano de Melhorias
│       ├── jarvis_brain.py        # Personalidade, memória de erros, lições e skills SKILL.md
│       ├── google_workspace.py    # Conexões Google Agenda e Gmail (OAuth2/iCal) + trava de envio
│       ├── briefing_and_reminders.py # Briefing diário, scheduler de lembretes e Pomodoro
│       ├── background_research.py # Pesquisas assíncronas em segundo plano para o Obsidian
│       └── local_files.py         # Leitura segura de Ctrl+C, pastas locais, PDF/DOCX/XLSX e código
└── frontend/src/
    ├── pages/StarkHudPage.tsx     # Interface principal HUD Stark, modos rápidos e gaveta de atividades
    ├── pages/ConnectionsPage.tsx  # Painel de conexões (Google Calendar, Gmail, Obsidian, chaves)
    ├── pages/BrainSkillsPage.tsx  # Editor de personalidade, regras aprendidas e Skills
    └── lib/liveAudio.ts           # Captura/playback PCM WebAudio em tempo real com Gemini Live
```

---

## Stack Tecnológica — Tudo o Que Foi Usado

### Modelos de IA, Voz e Serviços Externos
| Tecnologia | Uso no J.A.R.V.I.S. Lite |
|---|---|
| `gemini-3.8-live` *(fallback `gemini-2.5-flash-native-audio-latest`)* | Sessão bidirecional de áudio em tempo real (*WebSocket Gemini Live API*) |
| `gemini-3.5-flash-lite` / `gemini-3.5-flash` / `gemini-3.6-flash` | Planejamento do agente web/tela, visão computacional, ditado e análise de erros |
| Google Gemini API (`google-genai`) | Visão multimodal (prints e PDFs), busca/grounding visual e geração de texto |
| Microsoft Edge TTS (`edge-tts`) | Voz neural alternativa PT-BR no modo CLI/voz e avisos |
| Open-Meteo & OpenWeatherMap *(opcional)* | Clima atual e previsão para o Briefing Diário e ferramenta `get_weather` |
| DuckDuckGo (`ddgs`) | Pesquisas web e pesquisas assíncronas em segundo plano |
| Google Workspace | Google Calendar (iCal privado ou OAuth2) e Gmail (OAuth2/SMTP-IMAP) |
| Obsidian (Markdown Vault) | Second Brain local, skills somente leitura, relatórios de pesquisa e logs de erro |
| ElevenLabs, NVIDIA NIM, OpenAI, Ollama *(opcionais)* | Motores e vozes adicionais herdados da arquitetura modular OpenJarvis |

### Backend, Áudio Nativo e Automação Windows/Web
| Tecnologia | Uso no J.A.R.V.I.S. Lite |
|---|---|
| **Python 3.11–3.13** | Runtime principal do backend, desktop helper e ferramentas |
| **FastAPI + Uvicorn + Pydantic** | API REST, streaming SSE de eventos na tela e validação de schemas |
| **WebSockets + HTTPX** | Ponte full-duplex entre o browser/helper e a API Live + requisições assíncronas |
| **Playwright** *(Chromium / Edge)* | Automação completa do navegador (Função 7) com leitura de DOM e visão |
| **Win32 API + GDI+ (`ctypes`)** | Orbe 60 FPS, overlay *click-through*, `SetWindowDisplayAffinity` e `GetAsyncKeyState` |
| **Windows UI Automation (UIA)** | Identificação estrutural de botões, campos e janelas para cliques precisos |
| **`sounddevice` + `numpy`** | Captura e reprodução de áudio PCM 16 kHz sem travar a interface e detecção de 2 palmas |
| **`psutil`** | Isolamento de processos filhos, detecção de perfil de janela e teardown limpo ao fechar |

### Frontend HUD
| Tecnologia | Uso no J.A.R.V.I.S. Lite |
|---|---|
| **React 19 + TypeScript + Vite 8** | Aplicação SPA da Stark HUD compilada para `src/openjarvis/server/static/` |
| **Tailwind CSS 4 + Base UI + Geist** | Estilização, componentes acessíveis e tipografia |
| **Zustand + React Router 8** | Estado global da aplicação e navegação entre HUD, Cérebro e Conexões |
| **Motion + Lucide React + Recharts** | Animações orbitais/HUD, iconografia e visualizações de métricas/telemetria |
| **React Markdown + KaTeX + Highlight + Sonner** | Renderização rica de notas/relatórios Markdown, fórmulas matemáticas e notificações |

---

## Instalação e Configuração (Windows 10/11)

### Pré-requisitos
- **Windows 10 ou 11** (módulos de overlay GDI+, UIA, hotkeys e launchers são voltados ao desktop Windows)
- **Python 3.11, 3.12 ou 3.13** (`requires-python = ">=3.11,<3.14"`)
- **Node.js 22+** (definido em `frontend/package.json`)
- **Microsoft Edge** ou **Google Chrome / Chromium** instalado
- Uma chave da **Google Gemini API** ([Google AI Studio](https://aistudio.google.com/))

### Passo a passo

1. **Clone o repositório:**
   ```powershell
   git clone https://github.com/diego08av/jarvis-lite.git
   cd jarvis-lite
   ```

2. **Crie o ambiente virtual Python e instale backend + automação:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e ".[server,desktop,inference-google]"
   pip install playwright edge-tts
   playwright install chromium
   ```

3. **Compile a interface Stark HUD:**
   ```powershell
   cd frontend
   npm install
   npm run build
   cd ..
   ```
   *(O build gera os arquivos estáticos em `src/openjarvis/server/static/` para o launcher abrir sem precisar de servidor dev.)*

4. **Configure o arquivo `.env` local (fora do Git):**
   ```powershell
   mkdir "$env:USERPROFILE\.openjarvis" -Force
   copy .env.example "$env:USERPROFILE\.openjarvis\.env"
   ```
   Edite `%USERPROFILE%\.openjarvis\.env` e informe sua `GEMINI_API_KEY` (e o caminho do seu cofre Obsidian em `JARVIS_SECOND_BRAIN_ROOT`, se desejar).

5. **Execute o J.A.R.V.I.S.:**
   ```powershell
   .\.venv\Scripts\pythonw.exe jarvis_app_launcher.py
   ```
   Ou, em modo de desenvolvimento com hot reload na porta `5173`, dê dois cliques em `iniciar_openjarvis_gui.bat`.

---

## Variáveis de Ambiente

Todas as chaves ficam isoladas em `~/.openjarvis/.env` (`%USERPROFILE%\.openjarvis\.env` no Windows), usando [`.env.example`](.env.example) como referência:

| Variável | Obrigatória | Descrição |
|---|---|---|
| `GEMINI_API_KEY` | Sim | Chave da Google Gemini API para voz Live, visão, ditado e agentes autônomos |
| `JARVIS_SECOND_BRAIN_ROOT` | Não | Pasta raiz do seu cofre Obsidian (padrão automático: `~/Obsidian`) |
| `JARVIS_DEFAULT_CITY` | Não | Cidade padrão usada no Briefing Diário e consultas de clima (`São Paulo`) |
| `GEMINI_LIVE_MODEL` | Não | Modelo de voz em tempo real (padrão: `gemini-3.8-live`) |
| `GEMINI_LIVE_VOICE` | Não | Voz do assistente no Gemini Live (padrão: `Charon`) |
| `ELEVENLABS_API_KEY` | Não | Chave opcional caso queira usar síntese de voz ElevenLabs |
| `OPENWEATHERMAP_API_KEY` | Não | Chave opcional para previsão estendida (sem ela usa Open-Meteo gratuito) |
| `NVIDIA_API_KEY` | Não | Chave opcional para modelos via NVIDIA NIM |

---

## Modos de Execução e Launchers (.bat)

| Arquivo | Quando usar | O que faz |
|---|---|---|
| `jarvis_app_launcher.py` | **Uso diário recomendado** | Sobe API (`8010`) + Helper (`Orbe 60 FPS`) + janela isolada `--app` sem janelas pretas de terminal; fecha tudo ao encerrar a janela |
| `iniciar_openjarvis_gui.bat` | **Desenvolvimento da HUD** | Limpa portas `8010`/`5173`, inicia API + helper e abre o Vite dev server em `http://127.0.0.1:5173` |
| `iniciar_openjarvis_voz.bat` | **Terminal em modo voz** | Executa `jarvis.exe chat --voice --skip-runtime-panel` com Gemini + Edge TTS |
| `iniciar_openjarvis_cli.bat` | **Terminal texto / CLI** | Abre a CLI padrão do OpenJarvis |
| `iniciar_sentinela_palmas.bat` | **Ativação por 2 palmas** | Inicia `jarvis_sentinel.py --replace` silenciosamente em segundo plano |
| `ativar_sentinela_no_boot.bat` | **Iniciar junto com o Windows** | Cria `OpenJarvis_Sentinela_Palmas.vbs` na pasta Inicializar do Windows e ativa o Sentinela |
| `testar_rotina_palmas.bat` | **Teste rápido da rotina** | Executa `jarvis_sentinel.py --run-now` diretamente sem precisar bater palmas |

---

## Segurança, Privacidade e Limitações

- **Segredos e dados pessoais fora do Git:** `.env`, bancos locais `.sqlite`/`.db`, logs (`*.log`), build estático (`src/openjarvis/server/static/`) e perfis de navegador estão ignorados no `.gitignore`.
- **Proteção SSRF e arquivos sensíveis:** `browser_control` valida destinos via `openjarvis.security.ssrf.check_ssrf` (bloqueando IPs privados, `localhost` e `file://`); `local_files` bloqueia leitura de arquivos `.env`, `.pem`, `.key`, `credentials*.json` e aplica redação de tokens.
- **Travas de confirmação obrigatórias:** envio de e-mail (`gmail`), cliques classificados como destrutivos (`risky`) e finalização de compras/pagamentos (`browser_control`) param automaticamente aguardando confirmação humana explícita.
- **Respeito a CAPTCHAs e autenticação humana:** diante de CAPTCHAs ou login humano obrigatório, o agente web interrompe o fluxo imediatamente sem tentar burlar verificações.
- **Escopo e plataforma:** o projeto tem finalidade pessoal/experimental; os módulos nativos de Orbe 60 FPS, `GetAsyncKeyState`, UI Automation e launchers `.bat` são específicos para **Windows 10/11**.

---

## Referências, Inspirações e Créditos

- **[Stanford OpenJarvis](https://github.com/open-jarvis/OpenJarvis)** ([site oficial](https://openjarvis.stanford.edu/)) — base arquitetural modular local-first, CLI, servidor, sistema de memória/ferramentas e licença Apache 2.0 sobre a qual o J.A.R.V.I.S. Lite foi construído.
- **[EricTechPro/jarvis](https://github.com/EricTechPro/jarvis)** — referência inspiradora para a experiência visual de assistente de desktop em tempo real, overlay interativo e estruturação de skills.
- **[Google Gemini Live API & SDK `google-genai`](https://ai.google.dev/gemini-api/docs/live)** — modelo de voz bidirecional em tempo real, visão multimodal e function calling.
- **[Playwright for Python](https://playwright.dev/python/)** — base do navegador autônomo (Função 7).
- **[FastAPI](https://fastapi.tiangolo.com/)** & **[Uvicorn](https://www.uvicorn.org/)** — servidor assíncrono REST, SSE e WebSockets.
- **[React](https://react.dev/)**, **[Vite](https://vite.dev/)**, **[Tailwind CSS](https://tailwindcss.com/)**, **[Zustand](https://zustand-demo.pmnd.rs/)**, **[Motion](https://motion.dev/)**, **[Lucide](https://lucide.dev/)** e **[Recharts](https://recharts.org/)** — stack da interface Stark HUD.
- **[Microsoft Edge TTS (`edge-tts`)](https://github.com/rany2/edge-tts)** — síntese de voz neural utilizada no modo voz.
- **[python-sounddevice](https://python-sounddevice.readthedocs.io/)** — captura e reprodução de áudio em baixa latência no Windows.
- **[Open-Meteo](https://open-meteo.com/)** — API meteorológica gratuita usada em `get_weather` e no Briefing Diário.
- **[DuckDuckGo Search (`ddgs`)](https://github.com/deedy5/ddgs)** — pesquisa web e pesquisas assíncronas.
- **[Obsidian](https://obsidian.md/)** — cofre local em Markdown utilizado como Second Brain e registro contínuo de aprendizados e erros.

---

## Licença

Este projeto mantém a licença **Apache License 2.0** do projeto base **Stanford OpenJarvis** — consulte o arquivo completo em [LICENSE](LICENSE).
