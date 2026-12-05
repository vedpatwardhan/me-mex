/** Browser Whisper helpers for LeftRail voiceService (16 kHz mono decode + normalize). */

export const STT_TARGET_SAMPLE_RATE = 16_000;
export const STT_NORMALIZE_PEAK = 0.75;

export type SttPrepareErrorCode = 'decode_failed' | 'too_short' | 'silent';

export class SttPrepareError extends Error {
  readonly code: SttPrepareErrorCode;

  constructor(code: SttPrepareErrorCode, message: string) {
    super(message);
    this.name = 'SttPrepareError';
    this.code = code;
  }
}

export type AudioLevels = {
  peak: number;
  rms: number;
  durationMs: number;
};

function audioContextCtor(): typeof AudioContext {
  const w = window as typeof window & { webkitAudioContext?: typeof AudioContext };
  const Ctor = window.AudioContext ?? w.webkitAudioContext;
  if (!Ctor) {
    throw new SttPrepareError('decode_failed', 'Web Audio API is not available');
  }
  return Ctor;
}

export function analyzeLevels(samples: Float32Array, sampleRate: number): AudioLevels {
  let peak = 0;
  let sumSq = 0;
  const n = samples.length;
  for (let i = 0; i < n; i++) {
    const v = samples[i]!;
    const a = Math.abs(v);
    if (a > peak) peak = a;
    sumSq += v * v;
  }
  const rms = n > 0 ? Math.sqrt(sumSq / n) : 0;
  const durationMs = sampleRate > 0 ? (n / sampleRate) * 1000 : 0;
  return { peak, rms, durationMs };
}

const MIN_NORMALIZE_PEAK = 0.01;
const MAX_NORMALIZE_GAIN = 8;

export function normalizePeakInPlace(samples: Float32Array, targetPeak = STT_NORMALIZE_PEAK): void {
  let maxVal = 0;
  for (let i = 0; i < samples.length; i++) {
    const a = Math.abs(samples[i]!);
    if (a > maxVal) maxVal = a;
  }
  // Boosting silence/noise floor causes Whisper hallucinations ("thank you very much", "…").
  if (maxVal < MIN_NORMALIZE_PEAK) return;
  const scale = Math.min(targetPeak / maxVal, MAX_NORMALIZE_GAIN);
  for (let i = 0; i < samples.length; i++) {
    samples[i]! *= scale;
  }
}

export function encodePcm16Wav(samples: Float32Array, sampleRate: number): Blob {
  const n = samples.length;
  const dataSize = n * 2;
  const buffer = new ArrayBuffer(44 + dataSize);
  const view = new DataView(buffer);
  const writeStr = (offset: number, s: string) => {
    for (let i = 0; i < s.length; i++) view.setUint8(offset + i, s.charCodeAt(i));
  };
  writeStr(0, 'RIFF');
  view.setUint32(4, 36 + dataSize, true);
  writeStr(8, 'WAVE');
  writeStr(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, 'data');
  view.setUint32(40, dataSize, true);
  let offset = 44;
  for (let i = 0; i < n; i++) {
    const clamped = Math.max(-1, Math.min(1, samples[i]!));
    view.setInt16(offset, Math.round(clamped * 32767), true);
    offset += 2;
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

/** WebM → 16 kHz mono for in-browser Whisper (LeftRail). */
export async function decodeBlobToMono16k(blob: Blob): Promise<Float32Array> {
  if (blob.size < 1) {
    throw new SttPrepareError('decode_failed', 'Recording is empty');
  }
  const Ctor = audioContextCtor();
  let audioBuffer: AudioBuffer;
  try {
    const arrayBuffer = await blob.arrayBuffer();
    const audioCtx = new Ctor();
    try {
      audioBuffer = await audioCtx.decodeAudioData(arrayBuffer.slice(0));
    } finally {
      void audioCtx.close();
    }
  } catch {
    throw new SttPrepareError('decode_failed', 'Could not decode microphone audio');
  }

  const durationSec = audioBuffer.duration;
  const offline = new OfflineAudioContext(
    1,
    Math.max(1, Math.ceil(durationSec * STT_TARGET_SAMPLE_RATE)),
    STT_TARGET_SAMPLE_RATE,
  );
  const source = offline.createBufferSource();
  source.buffer = audioBuffer;
  source.connect(offline.destination);
  source.start(0);
  const rendered = await offline.startRendering();
  return rendered.getChannelData(0).slice();
}
