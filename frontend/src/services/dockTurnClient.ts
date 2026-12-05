/**
 * Browser voice turn: mic capture → STT HTTP → conversation/stream SSE → session/events SSE.
 * Replaces the former LiveKit voice_worker bridge.
 */

import { buildSttWavFromPcm, mergePcmChunks, prepareSttUpload } from '../utils/sttAudio';
import type { DockTurnContext } from './dockTurnTypes';

const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000';

export type DockStreamHandler = (ev: Record<string, unknown>) => void;

function parseSseChunk(part: string): Record<string, unknown> | null {
  const line = part.trim();
  if (!line.startsWith('data: ')) return null;
  try {
    return JSON.parse(line.slice(6)) as Record<string, unknown>;
  } catch {
    return null;
  }
}

async function consumeSse(
  res: Response,
  onChunk: (ev: Record<string, unknown>) => void,
  signal?: AbortSignal,
): Promise<void> {
  const reader = res.body?.getReader();
  if (!reader) return;
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    if (signal?.aborted) break;
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split('\n\n');
    buffer = parts.pop() || '';
    for (const part of parts) {
      const ev = parseSseChunk(part);
      if (ev) onChunk(ev);
    }
  }
}

const MIC_CONSTRAINTS: MediaTrackConstraints = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
  channelCount: 1,
  sampleRate: 48_000,
};

/** Capture mic as float32 PCM (avoids flaky WebM decode for Colab STT). */
export class MicCaptureSession {
  private stream: MediaStream | null = null;
  private audioCtx: AudioContext | null = null;
  private processor: ScriptProcessorNode | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private sink: GainNode | null = null;
  private pcmChunks: Float32Array[] = [];
  private captureSampleRate = 48_000;
  private capturing = false;

  async start(): Promise<void> {
    this.dispose();
    this.stream = await navigator.mediaDevices.getUserMedia({ audio: MIC_CONSTRAINTS });
    const Ctor = window.AudioContext ?? (window as typeof window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctor) {
      throw new Error('Web Audio API is not available');
    }
    this.audioCtx = new Ctor({ sampleRate: 48_000 });
    await this.audioCtx.resume();
    this.source = this.audioCtx.createMediaStreamSource(this.stream);
    this.processor = this.audioCtx.createScriptProcessor(4096, 1, 1);
    this.sink = this.audioCtx.createGain();
    this.sink.gain.value = 0;
    this.pcmChunks = [];
    this.capturing = true;
    this.captureSampleRate = this.audioCtx.sampleRate;
    this.processor.onaudioprocess = (ev) => {
      if (!this.capturing) return;
      this.pcmChunks.push(new Float32Array(ev.inputBuffer.getChannelData(0)));
    };
    this.source.connect(this.processor);
    this.processor.connect(this.sink);
    this.sink.connect(this.audioCtx.destination);
  }

  async stop(): Promise<Blob> {
    if (!this.capturing || this.pcmChunks.length === 0) {
      this.dispose();
      throw new Error('Not recording');
    }
    this.capturing = false;
    const sampleRate = this.captureSampleRate;
    const merged = mergePcmChunks(this.pcmChunks);
    this.dispose();
    const { wavBlob } = await buildSttWavFromPcm(merged, sampleRate);
    return wavBlob;
  }

  dispose(): void {
    this.capturing = false;
    this.pcmChunks = [];
    if (this.source) {
      try {
        this.source.disconnect();
      } catch {
        /* ignore */
      }
    }
    if (this.processor) {
      try {
        this.processor.disconnect();
      } catch {
        /* ignore */
      }
    }
    if (this.sink) {
      try {
        this.sink.disconnect();
      } catch {
        /* ignore */
      }
    }
    this.source = null;
    this.processor = null;
    this.sink = null;
    void this.audioCtx?.close();
    this.audioCtx = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
  }
}

export async function transcribeAudio(blob: Blob): Promise<{ text: string; segments?: unknown[] }> {
  const upload =
    blob.type.includes('wav') && blob.size > 44
      ? { wavBlob: blob }
      : await prepareSttUpload(blob);
  const form = new FormData();
  form.append('audio', upload.wavBlob, 'utterance.wav');
  const res = await fetch(`${API_BASE}/api/voice/stt/transcribe`, {
    method: 'POST',
    body: form,
  });
  if (res.status === 503) {
    throw new Error('speech_disabled');
  }
  if (!res.ok) {
    throw new Error(`stt_error:${res.status}`);
  }
  const body = (await res.json()) as { text?: string; segments?: unknown[] };
  return { text: (body.text || '').trim(), segments: body.segments };
}

export type StreamVoiceConversationOptions = {
  text: string;
  threadId: string;
  contextJson: Record<string, unknown>;
  turnId?: string;
  onEvent: DockStreamHandler;
  signal?: AbortSignal;
};

export async function streamVoiceConversation(
  opts: StreamVoiceConversationOptions,
): Promise<{ turnId: string; turnEnd?: Record<string, unknown> }> {
  const turnId = opts.turnId || `turn_${Date.now().toString(36)}`;
  const context_json = { ...opts.contextJson, dock_turn: true, turn_id: turnId };
  opts.onEvent({
    type: 'turn_start',
    text: opts.text.slice(0, 8000),
    turn_id: turnId,
  });

  const res = await fetch(`${API_BASE}/api/conversation/turn/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      text: opts.text,
      thread_id: opts.threadId,
      context_json,
    }),
    signal: opts.signal,
  });
  if (!res.ok) {
    throw new Error(`dock turn stream failed: ${res.status}`);
  }

  let turnEnd: Record<string, unknown> | undefined;
  let sawToken = false;
  await consumeSse(
    res,
    (ev) => {
      if (ev.type === 'token') {
        sawToken = true;
      }
      opts.onEvent(ev);
      if (ev.type === 'turn_end') turnEnd = ev;
      if (ev.type === 'turn_aborted') turnEnd = ev;
    },
    opts.signal,
  );
  if (sawToken) {
    /* streaming state handled by CaptureRail */
  }
  return { turnId, turnEnd };
}

export async function abortVoiceTurn(turnId: string, threadId: string): Promise<void> {
  await fetch(`${API_BASE}/api/conversation/turn/abort`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ turn_id: turnId, thread_id: threadId }),
  });
}

export type SessionEventsSubscription = {
  stop: () => void;
};

export function subscribeSessionEvents(
  projectId: string,
  threadId: string,
  onEvent: DockStreamHandler,
): SessionEventsSubscription {
  const q = new URLSearchParams({ project_id: projectId, thread_id: threadId });
  const controller = new AbortController();
  const url = `${API_BASE}/api/agent/session/events?${q}`;

  void (async () => {
    try {
      const res = await fetch(url, { signal: controller.signal });
      if (!res.ok) return;
      await consumeSse(
        res,
        (raw) => {
          const type = String(raw.type || '');
          if (type === 'proactive' && typeof raw.text === 'string') {
            onEvent({ type: 'assistant_followup', text: raw.text, job_id: raw.job_id });
            return;
          }
          if (type === 'assistant_followup') {
            onEvent(raw);
            return;
          }
          if (type === 'job_update' || type === 'job_delete' || type === 'recommendation') {
            onEvent(raw);
          }
        },
        controller.signal,
      );
    } catch {
      /* aborted or network */
    }
  })();

  return {
    stop: () => controller.abort(),
  };
}

export function voiceContextToJson(ctx: DockTurnContext): Record<string, unknown> {
  return {
    active_project_id: ctx.active_project_id,
    muted: ctx.muted,
    custom_fields: ctx.custom_fields,
    selected_node_ids: ctx.selected_node_ids,
    thread_id: ctx.thread_id,
  };
}
