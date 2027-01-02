/**
 * Voice rail: MediaRecorder WebM → local backend STT → review → conversation/stream SSE.
 */

import type { DockTurnContext } from './dockTurnTypes';

const API_BASE = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000';

export type DockStreamHandler = (ev: Record<string, unknown>) => void;

/** Dev-only: filter console with `[dockTurn]` to trace SSE streaming. */
function logDockSseEvent(
  ev: Record<string, unknown>,
  stats?: { tokenChunks: number; tokenChars: number },
): void {
  if (!import.meta.env.DEV) return;
  const type = String(ev.type ?? 'unknown');
  switch (type) {
    case 'token': {
      const content = typeof ev.content === 'string' ? ev.content : '';
      console.info('[dockTurn] SSE token', {
        chunk: stats?.tokenChunks,
        charsSoFar: stats?.tokenChars,
        chunkLen: content.length,
        preview: content.slice(0, 120),
      });
      break;
    }
    case 'turn_end': {
      const reply = typeof ev.reply === 'string' ? ev.reply : '';
      console.info('[dockTurn] SSE turn_end', {
        turn_id: ev.turn_id,
        replyLen: reply.length,
        worker_kind: ev.worker_kind,
        dispatched: ev.dispatched,
        tokenChunks: stats?.tokenChunks,
        tokenChars: stats?.tokenChars,
      });
      break;
    }
    case 'turn_meta':
      console.info('[dockTurn] SSE turn_meta', { turn_id: ev.turn_id, textLen: String(ev.text ?? '').length });
      break;
    case 'turn_aborted':
      console.info('[dockTurn] SSE turn_aborted', { turn_id: ev.turn_id });
      break;
    case 'custom':
      console.info('[dockTurn] SSE custom', {
        source: ev.source,
        worker: (ev.job as Record<string, unknown> | undefined)?.worker,
        status: (ev.job as Record<string, unknown> | undefined)?.status,
      });
      break;
    default:
      console.info('[dockTurn] SSE', type, ev);
  }
}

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

/** Upload utterance audio to local backend faster-whisper STT. */
export async function transcribeAudio(
  webmBlob: Blob,
): Promise<{ text: string; sttSource: 'local' }> {
  if (import.meta.env.DEV) {
    console.info('[dockTurn] STT upload', webmBlob.size, 'bytes', webmBlob.type || 'audio/webm');
  }
  const form = new FormData();
  form.append('audio', webmBlob, 'utterance.webm');
  const timeoutMs = 120_000;
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/api/voice/stt/transcribe`, {
      method: 'POST',
      body: form,
      signal: controller.signal,
    });
  } catch (err) {
    if (err instanceof Error && err.name === 'AbortError') {
      throw new Error('stt_error:timeout');
    }
    throw err;
  } finally {
    clearTimeout(timeoutId);
  }
  if (res.status === 503) {
    throw new Error('stt_unavailable');
  }
  if (!res.ok) {
    throw new Error(`stt_error:${res.status}`);
  }
  const body = (await res.json()) as { text?: string };
  const text = (body.text || '').trim();
  return { text, sttSource: 'local' };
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
  const context_json = { ...opts.contextJson, turn_id: turnId };
  opts.onEvent({
    type: 'turn_start',
    text: opts.text.slice(0, 8000),
    turn_id: turnId,
  });
  if (import.meta.env.DEV) {
    console.info('[dockTurn] conversation/stream start', {
      turn_id: turnId,
      thread_id: opts.threadId,
      textLen: opts.text.length,
    });
  }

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
  let tokenChunks = 0;
  let tokenChars = 0;
  await consumeSse(
    res,
    (ev) => {
      if (ev.type === 'token') {
        sawToken = true;
        const content = typeof ev.content === 'string' ? ev.content : '';
        tokenChunks += 1;
        tokenChars += content.length;
      }
      logDockSseEvent(ev, { tokenChunks, tokenChars });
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
          if (type === 'completion_token' && typeof raw.content === 'string') {
            onEvent({
              type: 'assistant_followup',
              text: raw.content,
              job_id: raw.job_id,
              stream: true,
              turn_id: raw.turn_id,
            });
            return;
          }
          if (type === 'completion_turn_end') {
            onEvent({ type: 'completion_turn_end', turn_id: raw.turn_id, job_id: raw.job_id });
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
