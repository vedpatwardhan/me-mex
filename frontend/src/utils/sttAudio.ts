/** Normalize mic capture to 16 kHz mono WAV for Colab STT. */

export const STT_TARGET_SAMPLE_RATE = 16_000;
export const STT_MIN_DURATION_MS = 300;
export const STT_MIN_PEAK = 0.008;
export const STT_MIN_RMS = 0.002;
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

export type SttUploadPayload = AudioLevels & {
  wavBlob: Blob;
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

export function normalizePeakInPlace(samples: Float32Array, targetPeak = STT_NORMALIZE_PEAK): void {
  let maxVal = 0;
  for (let i = 0; i < samples.length; i++) {
    const a = Math.abs(samples[i]!);
    if (a > maxVal) maxVal = a;
  }
  if (maxVal <= 0.001) return;
  const scale = Math.min(targetPeak / maxVal, 20);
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

function mergeFloatChunks(chunks: Float32Array[]): Float32Array {
  const total = chunks.reduce((sum, c) => sum + c.length, 0);
  const merged = new Float32Array(total);
  let off = 0;
  for (const chunk of chunks) {
    merged.set(chunk, off);
    off += chunk.length;
  }
  return merged;
}

export async function resampleMonoTo16k(
  samples: Float32Array,
  sampleRate: number,
): Promise<Float32Array> {
  if (samples.length === 0) {
    return new Float32Array(0);
  }
  if (sampleRate === STT_TARGET_SAMPLE_RATE) {
    return samples.slice();
  }
  const Ctor = audioContextCtor();
  const ctx = new Ctor();
  try {
    const buf = ctx.createBuffer(1, samples.length, sampleRate);
    buf.copyToChannel(samples, 0);
    const frameCount = Math.max(1, Math.ceil((samples.length * STT_TARGET_SAMPLE_RATE) / sampleRate));
    const offline = new OfflineAudioContext(1, frameCount, STT_TARGET_SAMPLE_RATE);
    const source = offline.createBufferSource();
    source.buffer = buf;
    source.connect(offline.destination);
    source.start(0);
    const rendered = await offline.startRendering();
    return rendered.getChannelData(0).slice();
  } finally {
    void ctx.close();
  }
}

function assertSpeechLevels(levels: AudioLevels): void {
  if (levels.durationMs < STT_MIN_DURATION_MS) {
    throw new SttPrepareError('too_short', 'Recording is too short');
  }
  if (levels.peak < STT_MIN_PEAK || levels.rms < STT_MIN_RMS) {
    throw new SttPrepareError('silent', 'No speech detected in recording');
  }
}

export async function buildSttWavFromPcm(
  samples: Float32Array,
  sampleRate: number,
): Promise<SttUploadPayload> {
  const resampled = await resampleMonoTo16k(samples, sampleRate);
  normalizePeakInPlace(resampled, STT_NORMALIZE_PEAK);
  const levels = analyzeLevels(resampled, STT_TARGET_SAMPLE_RATE);
  assertSpeechLevels(levels);
  const wavBlob = encodePcm16Wav(resampled, STT_TARGET_SAMPLE_RATE);
  if (import.meta.env.DEV) {
    console.debug('[sttAudio] PCM capture', {
      durationMs: Math.round(levels.durationMs),
      peak: levels.peak.toFixed(4),
      rms: levels.rms.toFixed(4),
      wavBytes: wavBlob.size,
      sourceSampleRate: sampleRate,
    });
  }
  return { wavBlob, ...levels };
}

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

export async function prepareSttUpload(blob: Blob): Promise<SttUploadPayload> {
  const samples = await decodeBlobToMono16k(blob);
  normalizePeakInPlace(samples, STT_NORMALIZE_PEAK);
  const levels = analyzeLevels(samples, STT_TARGET_SAMPLE_RATE);
  assertSpeechLevels(levels);
  const wavBlob = encodePcm16Wav(samples, STT_TARGET_SAMPLE_RATE);
  if (import.meta.env.DEV) {
    console.debug('[sttAudio] WebM decode upload', {
      durationMs: Math.round(levels.durationMs),
      peak: levels.peak.toFixed(4),
      rms: levels.rms.toFixed(4),
      webmBytes: blob.size,
      wavBytes: wavBlob.size,
    });
  }
  return { wavBlob, ...levels };
}

export function mergePcmChunks(chunks: Float32Array[]): Float32Array {
  return mergeFloatChunks(chunks);
}
