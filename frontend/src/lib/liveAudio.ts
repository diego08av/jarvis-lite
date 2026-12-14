export type LiveConnectionState =
  | 'connecting'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'closed';

export type LiveErrorReason = 'key' | 'quota' | 'network' | 'dropped' | (string & {});

export interface LiveCaptionEvent {
  who: 'user' | 'jarvis';
  text: string;
  done: boolean;
}

export interface LiveToolEvent {
  name: string;
  args?: Record<string, unknown>;
  result?: string;
}

export interface LiveErrorEvent {
  reason: LiveErrorReason;
  message: string;
}

export interface LiveVoiceClientOptions {
  url?: string;
  inputDeviceId?: string;
  outputDeviceId?: string;
  onState?: (state: LiveConnectionState) => void;
  onCaption?: (event: LiveCaptionEvent) => void;
  onInterrupted?: () => void;
  onTurnComplete?: () => void;
  onTool?: (event: LiveToolEvent) => void;
  onVision?: (monitor: Record<string, unknown>) => void;
  onError?: (event: LiveErrorEvent) => void;
  onLevel?: (level: number) => void;
  onOutputLevel?: (level: number) => void;
  onPlaybackStateChange?: (playing: boolean) => void;
  onClose?: (code: number, reason: string) => void;
}

type SinkAudioContext = AudioContext & {
  setSinkId?: (sinkId: string) => Promise<void>;
};

const TARGET_INPUT_SAMPLE_RATE = 16000;
const OUTPUT_SAMPLE_RATE = 24000;
const CHUNK_SAMPLES = 1024; // 64 ms at 16 kHz (2048 bytes per Int16 LE frame)
const CONNECT_TIMEOUT_MS = 12000;

/**
 * Inline AudioWorkletProcessor that downsamples from the native AudioContext
 * sample rate (e.g. 48 kHz or 44.1 kHz) to exact 16 kHz mono Int16 LE PCM
 * using a continuous area-averaging box filter (modeled on audio.rs).
 */
const PCM16_DOWNSAMPLER_WORKLET = `
class Pcm16DownsamplerProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = ${TARGET_INPUT_SAMPLE_RATE};
    this.ratio = sampleRate / this.targetRate;
    this.accSum = 0;
    this.accWeight = 0;
    this.chunkSize = ${CHUNK_SAMPLES};
    this.outBuf = new ArrayBuffer(this.chunkSize * 2);
    this.outView = new DataView(this.outBuf);
    this.outIdx = 0;
    this.sumSq = 0;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || input.length === 0) return true;
    const channel = input[0];
    if (!channel || channel.length === 0) return true;

    const ratio = this.ratio;
    for (let i = 0; i < channel.length; i++) {
      const s = channel[i];
      let remaining = 1.0;
      while (remaining > 1e-9) {
        const need = ratio - this.accWeight;
        const take = remaining < need ? remaining : need;
        this.accSum += s * take;
        this.accWeight += take;
        remaining -= take;
        if (this.accWeight >= ratio - 1e-9) {
          const avg = this.accSum / ratio;
          this.sumSq += avg * avg;
          const clamped = avg < -1 ? -1 : avg > 1 ? 1 : avg;
          const int16 =
            clamped < 0
              ? Math.max(-32768, Math.round(clamped * 32768))
              : Math.min(32767, Math.round(clamped * 32767));
          this.outView.setInt16(this.outIdx * 2, int16, true);
          this.outIdx++;
          this.accSum = 0;
          this.accWeight = 0;

          if (this.outIdx >= this.chunkSize) {
            const rms = Math.sqrt(this.sumSq / this.chunkSize);
            const level = Math.min(1, rms * 5.0);
            const transferBuf = this.outBuf;
            this.port.postMessage({ pcm: transferBuf, level }, [transferBuf]);
            this.outBuf = new ArrayBuffer(this.chunkSize * 2);
            this.outView = new DataView(this.outBuf);
            this.outIdx = 0;
            this.sumSq = 0;
          }
        }
      }
    }
    return true;
  }
}
registerProcessor('pcm16-downsampler', Pcm16DownsamplerProcessor);
`;

function getAudioContextConstructor(): typeof AudioContext {
  const ctor =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!ctor) {
    throw new Error('Web Audio API não suportada neste navegador.');
  }
  return ctor;
}

function buildDefaultLiveWsUrl(): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${window.location.host}/v1/live`;
}

export class LiveVoiceClient {
  private readonly opts: LiveVoiceClientOptions;

  private ws: WebSocket | null = null;
  private connectPromise: Promise<void> | null = null;
  private sessionGen = 0;
  private micGate = false;
  private outputMuted = false;

  // Capture pipeline
  private mediaStream: MediaStream | null = null;
  private captureCtx: AudioContext | null = null;
  private captureSource: MediaStreamAudioSourceNode | null = null;
  private captureProcessor: AudioNode | null = null;
  private captureSinkGain: GainNode | null = null;

  // Fallback ScriptProcessor resampler state
  private fallbackAccSum = 0;
  private fallbackAccWeight = 0;
  private fallbackOutBuf = new ArrayBuffer(CHUNK_SAMPLES * 2);
  private fallbackOutView = new DataView(this.fallbackOutBuf);
  private fallbackOutIdx = 0;
  private fallbackSumSq = 0;

  // Gapless 24 kHz playback pipeline
  private playbackCtx: SinkAudioContext | null = null;
  private playbackAnalyser: AnalyserNode | null = null;
  private playbackGain: GainNode | null = null;
  private playbackTimeDomain: Uint8Array<ArrayBuffer> | null = null;
  private outputLevelTimer: number | null = null;
  private nextPlayTime = 0;
  private readonly activeSources = new Set<AudioBufferSourceNode>();

  constructor(options: LiveVoiceClientOptions = {}) {
    this.opts = options;
  }

  public isConnected(): boolean {
    return this.ws !== null && this.ws.readyState === WebSocket.OPEN;
  }

  public isMicGateOpen(): boolean {
    return this.micGate;
  }

  public isPlaying(): boolean {
    return this.activeSources.size > 0;
  }

  public setOutputMuted(muted: boolean): void {
    this.outputMuted = muted;
    if (this.playbackGain) {
      this.playbackGain.gain.value = muted ? 0 : 1;
    }
  }

  public async setOutputDevice(deviceId: string): Promise<void> {
    this.opts.outputDeviceId = deviceId;
    if (this.playbackCtx && typeof this.playbackCtx.setSinkId === 'function') {
      try {
        await this.playbackCtx.setSinkId(deviceId || '');
      } catch {
        // Fallback to default output sink if browser rejects deviceId
      }
    }
  }

  public async connect(): Promise<void> {
    if (this.isConnected()) return;
    if (this.connectPromise) return this.connectPromise;

    const gen = ++this.sessionGen;
    const promise = this.openSession(gen).finally(() => {
      if (this.connectPromise === promise) {
        this.connectPromise = null;
      }
    });
    this.connectPromise = promise;
    return promise;
  }

  private async openSession(gen: number): Promise<void> {
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error('Microfone não suportado neste navegador.');
    }

    this.opts.onState?.('connecting');

    let stream: MediaStream | null = null;
    try {
      const audioConstraint: MediaTrackConstraints = {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        ...(this.opts.inputDeviceId
          ? { deviceId: { ideal: this.opts.inputDeviceId } }
          : {}),
      };
      stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraint });
      if (gen !== this.sessionGen) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      this.mediaStream = stream;

      await this.initPlaybackPipeline(gen);
      if (gen !== this.sessionGen) {
        this.cleanupAudioPipelines();
        return;
      }

      await this.initCapturePipeline(stream, gen);
      if (gen !== this.sessionGen) {
        this.cleanupAudioPipelines();
        return;
      }

      await this.openWebSocket(gen);
    } catch (err) {
      if (gen === this.sessionGen) {
        this.cleanupAll();
      } else if (stream) {
        stream.getTracks().forEach((t) => t.stop());
      }
      throw err;
    }
  }

  private async initPlaybackPipeline(gen: number): Promise<void> {
    const AudioCtx = getAudioContextConstructor();
    let ctx: SinkAudioContext;
    try {
      ctx = new AudioCtx({ sampleRate: OUTPUT_SAMPLE_RATE }) as SinkAudioContext;
    } catch {
      ctx = new AudioCtx() as SinkAudioContext;
    }

    if (gen !== this.sessionGen) {
      await ctx.close().catch(() => {});
      return;
    }

    if (this.opts.outputDeviceId && typeof ctx.setSinkId === 'function') {
      try {
        await ctx.setSinkId(this.opts.outputDeviceId);
      } catch {
        // Fallback to default output sink
      }
    }

    if (gen !== this.sessionGen) {
      await ctx.close().catch(() => {});
      return;
    }

    const analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    const gain = ctx.createGain();
    gain.gain.value = this.outputMuted ? 0 : 1;

    analyser.connect(gain);
    gain.connect(ctx.destination);

    this.playbackCtx = ctx;
    this.playbackAnalyser = analyser;
    this.playbackGain = gain;
    this.playbackTimeDomain = new Uint8Array(new ArrayBuffer(analyser.fftSize));
    this.nextPlayTime = ctx.currentTime;

    if (ctx.state === 'suspended') {
      await ctx.resume().catch(() => {});
    }
  }

  private async initCapturePipeline(stream: MediaStream, gen: number): Promise<void> {
    const AudioCtx = getAudioContextConstructor();
    const ctx = new AudioCtx();
    if (gen !== this.sessionGen) {
      await ctx.close().catch(() => {});
      return;
    }

    this.captureCtx = ctx;
    const source = ctx.createMediaStreamSource(stream);
    const silentSink = ctx.createGain();
    silentSink.gain.value = 0;
    silentSink.connect(ctx.destination);

    this.captureSource = source;
    this.captureSinkGain = silentSink;

    let workletReady = false;
    if (ctx.audioWorklet && typeof AudioWorkletNode !== 'undefined') {
      const blob = new Blob([PCM16_DOWNSAMPLER_WORKLET], {
        type: 'application/javascript',
      });
      const blobUrl = URL.createObjectURL(blob);
      try {
        await ctx.audioWorklet.addModule(blobUrl);
        if (gen !== this.sessionGen) return;
        const workletNode = new AudioWorkletNode(ctx, 'pcm16-downsampler', {
          numberOfInputs: 1,
          numberOfOutputs: 1,
          channelCount: 1,
        });
        workletNode.port.onmessage = (event: MessageEvent<{ pcm: ArrayBuffer; level: number }>) => {
          if (gen !== this.sessionGen) return;
          const payload = event.data;
          if (!payload || !payload.pcm) return;
          this.handleCapturedFrame(payload.pcm, payload.level);
        };
        source.connect(workletNode);
        workletNode.connect(silentSink);
        this.captureProcessor = workletNode;
        workletReady = true;
      } catch {
        workletReady = false;
      } finally {
        URL.revokeObjectURL(blobUrl);
      }
    }

    if (!workletReady && gen === this.sessionGen) {
      this.attachScriptProcessorFallback(ctx, source, silentSink, gen);
    }

    if (ctx.state === 'suspended' && gen === this.sessionGen) {
      await ctx.resume().catch(() => {});
    }
  }

  private attachScriptProcessorFallback(
    ctx: AudioContext,
    source: MediaStreamAudioSourceNode,
    silentSink: GainNode,
    gen: number,
  ): void {
    this.fallbackAccSum = 0;
    this.fallbackAccWeight = 0;
    this.fallbackOutBuf = new ArrayBuffer(CHUNK_SAMPLES * 2);
    this.fallbackOutView = new DataView(this.fallbackOutBuf);
    this.fallbackOutIdx = 0;
    this.fallbackSumSq = 0;

    const ratio = ctx.sampleRate / TARGET_INPUT_SAMPLE_RATE;
    const processor = ctx.createScriptProcessor(4096, 1, 1);

    processor.onaudioprocess = (ev: AudioProcessingEvent) => {
      if (gen !== this.sessionGen) return;
      const channel = ev.inputBuffer.getChannelData(0);
      for (let i = 0; i < channel.length; i++) {
        const s = channel[i];
        let remaining = 1.0;
        while (remaining > 1e-9) {
          const need = ratio - this.fallbackAccWeight;
          const take = remaining < need ? remaining : need;
          this.fallbackAccSum += s * take;
          this.fallbackAccWeight += take;
          remaining -= take;
          if (this.fallbackAccWeight >= ratio - 1e-9) {
            const avg = this.fallbackAccSum / ratio;
            this.fallbackSumSq += avg * avg;
            const clamped = avg < -1 ? -1 : avg > 1 ? 1 : avg;
            const int16 =
              clamped < 0
                ? Math.max(-32768, Math.round(clamped * 32768))
                : Math.min(32767, Math.round(clamped * 32767));
            this.fallbackOutView.setInt16(this.fallbackOutIdx * 2, int16, true);
            this.fallbackOutIdx++;
            this.fallbackAccSum = 0;
            this.fallbackAccWeight = 0;

            if (this.fallbackOutIdx >= CHUNK_SAMPLES) {
              const rms = Math.sqrt(this.fallbackSumSq / CHUNK_SAMPLES);
              const level = Math.min(1, rms * 5.0);
              const frame = this.fallbackOutBuf;
              this.fallbackOutBuf = new ArrayBuffer(CHUNK_SAMPLES * 2);
              this.fallbackOutView = new DataView(this.fallbackOutBuf);
              this.fallbackOutIdx = 0;
              this.fallbackSumSq = 0;
              this.handleCapturedFrame(frame, level);
            }
          }
        }
      }
    };

    source.connect(processor);
    processor.connect(silentSink);
    this.captureProcessor = processor;
  }

  private handleCapturedFrame(pcmBuffer: ArrayBuffer, level: number): void {
    if (!this.micGate) return;
    this.opts.onLevel?.(level);
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      try {
        this.ws.send(pcmBuffer);
      } catch {
        // Socket closing/closed; onclose handles teardown
      }
    }
  }

  private openWebSocket(gen: number): Promise<void> {
    const url = this.opts.url || buildDefaultLiveWsUrl();
    return new Promise<void>((resolve, reject) => {
      if (gen !== this.sessionGen) {
        resolve();
        return;
      }

      const ws = new WebSocket(url);
      ws.binaryType = 'arraybuffer';
      this.ws = ws;

      let settled = false;
      const timeoutId = window.setTimeout(() => {
        if (settled) return;
        settled = true;
        try {
          ws.close();
        } catch {
          // ignore
        }
        reject(new Error('Tempo limite ao conectar ao servidor Gemini Live.'));
      }, CONNECT_TIMEOUT_MS);

      ws.onopen = () => {
        window.clearTimeout(timeoutId);
        if (gen !== this.sessionGen) {
          try {
            ws.close();
          } catch {
            // ignore
          }
          if (!settled) {
            settled = true;
            resolve();
          }
          return;
        }
        if (!settled) {
          settled = true;
          resolve();
        }
      };

      ws.onmessage = (event: MessageEvent) => {
        if (gen !== this.sessionGen) return;
        if (event.data instanceof ArrayBuffer) {
          this.enqueuePcm24k(event.data);
          return;
        }
        if (event.data instanceof Blob) {
          void event.data
            .arrayBuffer()
            .then((ab) => {
              if (gen === this.sessionGen) {
                this.enqueuePcm24k(ab);
              }
            })
            .catch(() => {});
          return;
        }
        if (typeof event.data === 'string') {
          this.handleServerJson(event.data);
        }
      };

      ws.onerror = () => {
        window.clearTimeout(timeoutId);
        if (gen !== this.sessionGen) return;
        if (!settled) {
          settled = true;
          reject(new Error('Falha ao conectar ao WebSocket /v1/live.'));
        }
      };

      ws.onclose = (ev: CloseEvent) => {
        window.clearTimeout(timeoutId);
        if (gen !== this.sessionGen) return;

        if (!settled) {
          settled = true;
          reject(
            new Error(ev.reason || `Conexão Live fechada (código ${ev.code}).`),
          );
        }

        if (this.ws === ws) {
          this.ws = null;
        }
        this.micGate = false;
        this.cleanupAudioPipelines();
        this.opts.onState?.('closed');
        this.opts.onClose?.(ev.code, ev.reason);
      };
    });
  }

  private handleServerJson(raw: string): void {
    let msg: Record<string, unknown>;
    try {
      msg = JSON.parse(raw) as Record<string, unknown>;
    } catch {
      return;
    }

    const type = typeof msg.type === 'string' ? msg.type : '';
    switch (type) {
      case 'state': {
        const st = msg.state;
        if (
          st === 'connecting' ||
          st === 'listening' ||
          st === 'thinking' ||
          st === 'speaking' ||
          st === 'closed'
        ) {
          this.opts.onState?.(st);
        }
        break;
      }
      case 'caption': {
        const who = msg.who === 'user' ? 'user' : 'jarvis';
        const text = typeof msg.text === 'string' ? msg.text : '';
        const done = Boolean(msg.done);
        this.opts.onCaption?.({ who, text, done });
        break;
      }
      case 'interrupted': {
        this.flushPlayback();
        this.opts.onInterrupted?.();
        break;
      }
      case 'turn_complete': {
        this.opts.onTurnComplete?.();
        break;
      }
      case 'tool': {
        const name = typeof msg.name === 'string' ? msg.name : 'tool';
        const args =
          msg.args && typeof msg.args === 'object'
            ? (msg.args as Record<string, unknown>)
            : undefined;
        const result = typeof msg.result === 'string' ? msg.result : undefined;
        this.opts.onTool?.({ name, args, result });
        break;
      }
      case 'vision': {
        const monitor =
          msg.monitor && typeof msg.monitor === 'object'
            ? (msg.monitor as Record<string, unknown>)
            : {};
        this.opts.onVision?.(monitor);
        break;
      }
      case 'error': {
        const reason =
          typeof msg.reason === 'string' && msg.reason
            ? (msg.reason as LiveErrorReason)
            : 'network';
        const message =
          typeof msg.message === 'string' && msg.message
            ? msg.message
            : 'Erro na sessão Gemini Live.';
        this.opts.onError?.({ reason, message });
        break;
      }
      default:
        break;
    }
  }

  private enqueuePcm24k(buffer: ArrayBuffer): void {
    const ctx = this.playbackCtx;
    if (!ctx || buffer.byteLength < 2) return;

    if (ctx.state === 'suspended') {
      void ctx.resume().catch(() => {});
    }

    const sampleCount = Math.floor(buffer.byteLength / 2);
    if (sampleCount === 0) return;

    const view = new DataView(buffer);
    const float32 = new Float32Array(sampleCount);
    for (let i = 0; i < sampleCount; i++) {
      float32[i] = view.getInt16(i * 2, true) / 32768;
    }

    const audioBuffer = ctx.createBuffer(1, sampleCount, OUTPUT_SAMPLE_RATE);
    audioBuffer.copyToChannel(float32, 0);

    const src = ctx.createBufferSource();
    src.buffer = audioBuffer;
    src.connect(this.playbackAnalyser ?? this.playbackGain ?? ctx.destination);

    const startAt = Math.max(ctx.currentTime + 0.02, this.nextPlayTime);
    this.nextPlayTime = startAt + audioBuffer.duration;

    const wasIdle = this.activeSources.size === 0;
    this.activeSources.add(src);
    if (wasIdle) {
      this.startOutputLevelMonitor();
      this.opts.onPlaybackStateChange?.(true);
    }

    src.onended = () => {
      try {
        src.disconnect();
      } catch {
        // ignore
      }
      this.activeSources.delete(src);
      if (this.activeSources.size === 0) {
        this.stopOutputLevelMonitor();
        this.opts.onPlaybackStateChange?.(false);
      }
    };

    try {
      src.start(startAt);
    } catch {
      this.activeSources.delete(src);
      if (this.activeSources.size === 0) {
        this.stopOutputLevelMonitor();
        this.opts.onPlaybackStateChange?.(false);
      }
    }
  }

  private startOutputLevelMonitor(): void {
    if (this.outputLevelTimer !== null) return;
    this.outputLevelTimer = window.setInterval(() => {
      if (!this.playbackAnalyser || !this.playbackTimeDomain || this.activeSources.size === 0) {
        return;
      }
      this.playbackAnalyser.getByteTimeDomainData(this.playbackTimeDomain);
      let sum = 0;
      for (let i = 0; i < this.playbackTimeDomain.length; i++) {
        const v = (this.playbackTimeDomain[i] - 128) / 128;
        sum += v * v;
      }
      const rms = Math.sqrt(sum / this.playbackTimeDomain.length);
      this.opts.onOutputLevel?.(Math.min(1, rms * 5.0));
    }, 50);
  }

  private stopOutputLevelMonitor(): void {
    if (this.outputLevelTimer !== null) {
      window.clearInterval(this.outputLevelTimer);
      this.outputLevelTimer = null;
    }
    this.opts.onOutputLevel?.(0);
  }

  public setMicGate(open: boolean): void {
    if (open) {
      if (this.captureCtx && this.captureCtx.state === 'suspended') {
        void this.captureCtx.resume().catch(() => {});
      }
      if (this.playbackCtx && this.playbackCtx.state === 'suspended') {
        void this.playbackCtx.resume().catch(() => {});
      }
      this.micGate = true;
      return;
    }

    const wasOpen = this.micGate;
    this.micGate = false;
    this.opts.onLevel?.(0);

    if (wasOpen && this.ws && this.ws.readyState === WebSocket.OPEN) {
      try {
        this.ws.send(JSON.stringify({ type: 'audio_end' }));
      } catch {
        // ignore if socket closed concurrently
      }
    }
  }

  public sendJson(payload: Record<string, unknown>): boolean {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      return false;
    }
    try {
      this.ws.send(JSON.stringify(payload));
      return true;
    } catch {
      return false;
    }
  }

  public captureScreen(monitor: 'cursor' | 'primary' | 'secondary' = 'cursor'): boolean {
    return this.sendJson({ type: 'capture_screen', monitor });
  }

  public sendText(text: string): boolean {
    const clean = text.trim();
    if (!clean || !this.ws || this.ws.readyState !== WebSocket.OPEN) {
      return false;
    }
    this.flushPlayback();
    if (this.playbackCtx && this.playbackCtx.state === 'suspended') {
      void this.playbackCtx.resume().catch(() => {});
    }
    try {
      this.ws.send(JSON.stringify({ type: 'text', text: clean }));
      return true;
    } catch {
      return false;
    }
  }

  public flushPlayback(): void {
    for (const src of this.activeSources) {
      src.onended = null;
      try {
        src.stop();
      } catch {
        // ignore
      }
      try {
        src.disconnect();
      } catch {
        // ignore
      }
    }
    this.activeSources.clear();
    this.nextPlayTime = this.playbackCtx ? this.playbackCtx.currentTime : 0;
    this.stopOutputLevelMonitor();
    this.opts.onPlaybackStateChange?.(false);
  }

  public disconnect(): void {
    this.sessionGen++;
    this.connectPromise = null;
    this.cleanupAll();
  }

  private cleanupAll(): void {
    this.micGate = false;
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      ws.onopen = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      try {
        ws.close();
      } catch {
        // ignore
      }
    }
    this.cleanupAudioPipelines();
  }

  private cleanupAudioPipelines(): void {
    this.flushPlayback();
    this.opts.onLevel?.(0);

    if (this.captureProcessor) {
      try {
        if ('port' in this.captureProcessor && this.captureProcessor instanceof AudioWorkletNode) {
          this.captureProcessor.port.onmessage = null;
        } else if ('onaudioprocess' in this.captureProcessor) {
          (this.captureProcessor as ScriptProcessorNode).onaudioprocess = null;
        }
        this.captureProcessor.disconnect();
      } catch {
        // ignore
      }
      this.captureProcessor = null;
    }

    if (this.captureSource) {
      try {
        this.captureSource.disconnect();
      } catch {
        // ignore
      }
      this.captureSource = null;
    }

    if (this.captureSinkGain) {
      try {
        this.captureSinkGain.disconnect();
      } catch {
        // ignore
      }
      this.captureSinkGain = null;
    }

    if (this.mediaStream) {
      this.mediaStream.getTracks().forEach((t) => t.stop());
      this.mediaStream = null;
    }

    if (this.captureCtx) {
      const ctx = this.captureCtx;
      this.captureCtx = null;
      void ctx.close().catch(() => {});
    }

    if (this.playbackAnalyser) {
      try {
        this.playbackAnalyser.disconnect();
      } catch {
        // ignore
      }
      this.playbackAnalyser = null;
    }

    if (this.playbackGain) {
      try {
        this.playbackGain.disconnect();
      } catch {
        // ignore
      }
      this.playbackGain = null;
    }

    this.playbackTimeDomain = null;

    if (this.playbackCtx) {
      const ctx = this.playbackCtx;
      this.playbackCtx = null;
      void ctx.close().catch(() => {});
    }
  }
}
