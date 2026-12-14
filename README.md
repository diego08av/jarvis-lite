<div align="center">
  <h1>J.A.R.V.I.S. Lite</h1>
  <p><strong>Assistente Pessoal de IA em Tempo Real para Windows — Voz ao Vivo, HUD Estilo Tony Stark, Orbe 60 FPS, Navegador Autônomo e Second Brain no Obsidian</strong></p>

  <p>
    <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
    <img src="https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white" alt="FastAPI">
    <img src="https://img.shields.io/badge/React-19%20%2B%20TypeScript-61DAFB?logo=react&logoColor=black" alt="React + TypeScript">
    <img src="https://img.shields.io/badge/Gemini-Live%20API%20%2B%20Vision-4285F4?logo=google&logoColor=white" alt="Gemini Live API">
    <img src="https://img.shields.io/badge/Playwright-Navegador%20Aut%C3%B4nomo-2EAD33" alt="Playwright">
    <img src="https://img.shields.io/badge/Obsidian-Second%20Brain-7C3AED?logo=obsidian&logoColor=white" alt="Obsidian">
    <img src="https://img.shields.io/badge/License-Apache%202.0-green" alt="Apache 2.0">
  </p>
</div>

---

O **J.A.R.V.I.S. Lite** transforma o ecossistema local do [Stanford OpenJarvis](https://github.com/open-jarvis/OpenJarvis) em um assistente pessoal completo para Windows, combinando **áudio bidirecional de baixíssima latência via Gemini Live API**, uma **HUD neural estilo Tony Stark**, um **Orbe flutuante 60 FPS transparente sobre qualquer aplicativo**, **controle visual do computador** e **21 ferramentas integradas** — tudo mantendo o controle explícito em ações sensíveis e privacidade local das suas chaves e notas.

---

## Principais Recursos

- **Voz ao vivo em Português do Brasil (Gemini Live API):**
  - Sessão WebSocket unificada compartilhada entre a HUD e o Orbe flutuante (sem duplicidade de áudio).
  - **Conversa Livre (*Open Call*):** conversa contínua sem precisar segurar teclas, com corte instantâneo ao falar por cima (*barge-in*).
  - **Aperte para Falar (`V` ou botão global)** e **Ditado Global (`Ctrl+Shift+V`)** que escreve diretamente onde o cursor estiver no Windows.
  - **Modo Conversa:** botão dedicado na HUD ou comando de voz (*"quero só conversar"*) para papo focado e acolhedor, sem executar comandos no PC sem pedido.
- **HUD Estilo Tony Stark + Gaveta de Atividades & Erros:**
  - Orbe neural reativo por áudio (`idle`, `listening`, `thinking`, `speaking`), legendas em tempo real e acesso rápido aos modos de trabalho (`Foco`, `Estudo`, `Música`, `Trabalho`).
  - Gaveta **Atividades & Erros** com disparo de **Briefing Diário**, botão **+ Pomodoro 25m**, lista de lembretes, tarefas em segundo plano, **Revisar & Melhorar** e formulário rápido **Corrigir último erro**.
- **Orbe Flutuante 60 FPS (Win32 + GDI+ Layered) & Desenhos na Tela:**
  - Acompanha você em qualquer janela ou monitor sem capturar o próprio overlay nos prints enviados à IA (`SetWindowDisplayAffinity`).
  - **Desenhos e Diagramas:** desenha círculos, setas, destaques (*spotlight*), fluxogramas, mapas mentais, passo a passo e gráficos de barras direto sobre a tela, com localização automática de alvo (`target_text` / `target_label`).
  - **Hold & Circle:** circule qualquer região da tela para o J.A.R.V.I.S. enxergar e clicar/responder sobre aquele trecho exato.
- **Navegador Autônomo de Ponta a Ponta (Função 7 — Playwright + Gemini Vision):**
  - Dê **uma única ordem completa** (ex.: *"Abre o site do cinema e vê se tem assentos livres para o filme X hoje à noite"*) e `browser_control(action="run_task")` abre a página, aceita cookies, preenche campos, navega entre etapas, lê mapas visuais de assentos/DOM e devolve a resposta pronta.
  - Possui detector anti-loop, parada imediata por **`Esc`** ou botão **Parar (Esc)**, pausa obrigatória antes de compras/pagamentos e bloqueio automático em CAPTCHAs/logins humanos.
- **Agente Autônomo de Tela (`screen_agent`):**
  - Loop visual **Ver → Agir → Conferir** em aplicativos do Windows fora do navegador, usando UI Automation + localização visual em 2 passos, também com parada por `Esc` e trava em ações destrutivas.
- **Cérebro Evolutivo, Skills e Revisão Automática de Erros (`error_review`):**
  - Personalidade customizável (nome, tratamento, tom de voz, tamanho das respostas), skills em Markdown estilo `SKILL.md`, memória persistente e página única `Jarvis/Notas/Registro de Erros.md` no Obsidian.
  - **Auto-revisão periódica:** analisa erros registrados no Obsidian, destila regras permanentes para evitar repetições no Cérebro e mantém atualizado o backlog técnico `Jarvis/Notas/Plano de Melhorias do Jarvis.md`.
- **Briefing Diário, Lembretes Proativos, Arquivos Locais, Agenda & Gmail:**
  - **Briefing Diário:** combina horário local, clima, Google Agenda, Gmail, lembretes ativos e pendências no Obsidian em uma fala natural em PT-BR.
  - **Lembretes & Pomodoro:** agendador em segundo plano que desperta o J.A.R.V.I.S. por voz e notifica na HUD no horário exato.
  - **Arquivos Locais e `Ctrl+C`:** lê textos, imagens e arquivos copiados da área de transferência Windows, além de `.txt`, `.md`, código, `.docx`, `.xlsx`, `.pdf` (multimodal) e imagens em `Downloads`, `Desktop`, `Documentos` e no cofre Obsidian.
  - **Sentinela de 2 Palmas:** script opcional (`jarvis_sentinel.py`) para acordar o J.A.R.V.I.S. batendo duas palmas, organizar apps na tela e iniciar o briefing automático.

---

## Arquitetura do Sistema

```mermaid
flowchart LR
  User["Usuário (Voz / Teclas / 2 Palmas)"] --> Helper["Desktop Helper 60 FPS\n(jarvis_desktop_helper.py + GDI+ Overlay)"]
  User --> HUD["Stark HUD\n(React 19 + TypeScript)"]
  Helper -->|Áudio 16 kHz / Hotkeys / SSE| Server["FastAPI Backend\n(src/openjarvis/server)"]
  HUD -->|WebSocket + REST| Server
  Server <-->|Bidirecional Ao Vivo| Gemini["Gemini Live & Vision\n(gemini-3.8-live / 3.5-flash-lite)"]
  Server --> Tools["21 Ferramentas Locais & Web\n(Playwright, Win32 UIA, Scheduler, Obsidian)"]
  Tools <--> Vault["Obsidian Vault (Second Brain)\n& Cérebro (~/.openjarvis)"]
```

---

## As 21 Ferramentas Disponíveis ao Vivo

| Categoria | Ferramenta | Capacidades principais |
|---|---|---|
| **Navegação Web Autônoma** | `browser_control` | `run_task` multimodal autônomo de ponta a ponta + `open_url`, `inspect_page`, `click`, `fill`, `select_option`, `list_tabs`, `download_image` |
| **Automação Windows & Tela** | `screen_agent` | Loop autônomo Ver → Agir → Conferir em apps do Windows com `Esc` instantâneo |
| **Controle do Sistema** | `windows_control` | Abrir/fechar apps, janelas (`snap_left`/`snap_right`/foco), Spotify, YouTube, mídia, digitação literal, atalhos, modos, downloads e `local_time` |
| **Visão & Anotação** | `see_screen` | Captura sob demanda por monitor (`cursor`, `primary`, `secondary`) ou por aplicativo (`app="..."`) |
| **Visão & Anotação** | `draw_on_screen` | Marcações com grounding automático (`circle`, `spotlight`, `arrow`, `box`, etc.) + diagramas (`flow`, `mindmap`, `steps`, `bars`) |
| **Visão & Anotação** | `click_screen` | Cliques via Windows UI Automation + visão em 2 passos, com suporte a região circulada (`use_circled_area`) e trava `risky` |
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

## Instalação Rápida (Windows 10/11)

### Pré-requisitos
- **Python 3.11+**
- **Node.js 20+** (para compilar a interface da HUD)
- **Microsoft Edge** ou **Chromium** instalado (usado pelo navegador autônomo via Playwright)
- Uma chave gratuita da **Google Gemini API** ([Google AI Studio](https://aistudio.google.com/))

### Passo a passo

1. **Clone o repositório:**
   ```powershell
   git clone https://github.com/SEU_USUARIO/jarvis-lite.git
   cd jarvis-lite
   ```

2. **Crie o ambiente virtual Python e instale o projeto:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e .
   pip install playwright
   playwright install chromium
   ```
   *(Dependências extras opcionais do desktop helper, se não estiverem instaladas: `pip install sounddevice soundcard numpy pywebview pystray pillow`)*

3. **Compile o frontend da HUD Stark:**
   ```powershell
   cd frontend
   npm install
   npm run build
   cd ..
   ```

4. **Configure seu arquivo de ambiente local (fora do Git):**
   Copie o modelo `.env.example` para `%USERPROFILE%\.openjarvis\.env`:
   ```powershell
   mkdir "$env:USERPROFILE\.openjarvis" -Force
   copy .env.example "$env:USERPROFILE\.openjarvis\.env"
   ```
   Edite `%USERPROFILE%\.openjarvis\.env` e preencha sua `GEMINI_API_KEY` (e opcionalmente `JARVIS_SECOND_BRAIN_ROOT` apontando para o seu cofre Obsidian).

5. **Inicie o J.A.R.V.I.S.:**
   - **Launcher completo (Backend + HUD + Orbe 60 FPS + Tray):** dê dois cliques em `iniciar_openjarvis_gui.bat` ou execute:
     ```powershell
     .\.venv\Scripts\python.exe jarvis_app_launcher.py
     ```
   - **Sentinela de 2 Palmas (opcional):** execute `iniciar_sentinela_palmas.bat` para despertar o J.A.R.V.I.S. batendo palmas.

---

## Segurança e Privacidade

- **Chaves e dados pessoais fora do Git:** `.env`, bancos locais `.sqlite`/`.db`, logs e artefatos de runtime estão bloqueados no `.gitignore`. Use `.env.example` como referência.
- **Proteção SSRF e arquivos sensíveis:** `browser_control` bloqueia acesso a IPs privados/`localhost`, `file://` e esquemas perigosos (`openjarvis.security.ssrf.check_ssrf`); `local_files` bloqueia arquivos como `.env`, `.pem`, `.key`, `credentials.json` e filtra segredos em saídas.
- **Travas de confirmação:** envios de e-mail (`gmail`), cliques destrutivos (`click_screen` / `screen_agent`) e finalizações de compra/pagamento (`browser_control`) param automaticamente aguardando confirmação explícita.
- **Respeito a verificações humanas:** quando um site exibe CAPTCHA ou verificação anti-robô, o agente web interrompe imediatamente sem tentar contornar.

---

## Créditos e Licença

- Baseado originalmente no excelente framework local-first **[Stanford OpenJarvis](https://github.com/open-jarvis/OpenJarvis)** (`open-jarvis/OpenJarvis`).
- Todas as adaptações, HUD Stark, Orbe GDI+ 60 FPS, integração Gemini Live/Vision, agente web Playwright, cérebro evolutivo e integração com Obsidian mantêm a licença original **Apache License 2.0** — veja o arquivo [LICENSE](LICENSE).
