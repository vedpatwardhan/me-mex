/**
 * Push-to-talk utterance capture for the Voice rail (Free Flow pattern).
 * One utterance = getUserMedia → MediaRecorder → WebM blob on stop.
 * Not shared with LeftRail voiceService.
 */

import {
  UTTERANCE_MIC_AUDIO_CONSTRAINTS,
  UTTERANCE_MIN_PEAK_LEVEL,
} from '../utils/micConstraints';

const RECORDER_TIMESLICE_MS = 250;

function pickMimeType(): string | undefined {
  if (MediaRecorder.isTypeSupported('audio/webm;codecs=opus')) {
    return 'audio/webm;codecs=opus';
  }
  if (MediaRecorder.isTypeSupported('audio/webm')) {
    return 'audio/webm';
  }
  return undefined;
}

export class MicTooQuietError extends Error {
  readonly peakLevel: number;

  constructor(peakLevel: number) {
    super(`Mic level near silence (peak ${peakLevel}/${128})`);
    this.name = 'MicTooQuietError';
    this.peakLevel = peakLevel;
  }
}

export class UtteranceRecorder {
  private stream: MediaStream | null = null;
  private recorder: MediaRecorder | null = null;
  private chunks: Blob[] = [];
  private peakMicLevel = 0;
  private levelAnimationId: number | null = null;
  private audioCtx: AudioContext | null = null;

  isRecording(): boolean {
    return this.recorder?.state === 'recording';
  }

  getPeakMicLevel(): number {
    return this.peakMicLevel;
  }

  private stopLevelMeter(): void {
    if (this.levelAnimationId !== null) {
      cancelAnimationFrame(this.levelAnimationId);
      this.levelAnimationId = null;
    }
    void this.audioCtx?.close();
    this.audioCtx = null;
  }

  private startLevelMeter(stream: MediaStream): void {
    this.stopLevelMeter();
    this.peakMicLevel = 0;
    const Ctx =
      window.AudioContext ||
      (window as typeof window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctx) return;

    const audioCtx = new Ctx();
    this.audioCtx = audioCtx;
    const source = audioCtx.createMediaStreamSource(stream);
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 1024;
    source.connect(analyser);
    const timeDomain = new Uint8Array(analyser.fftSize);

    const tick = () => {
      if (!this.recorder || this.recorder.state !== 'recording') {
        return;
      }
      analyser.getByteTimeDomainData(timeDomain);
      let wavePeak = 0;
      for (let i = 0; i < timeDomain.length; i++) {
        const v = Math.abs(timeDomain[i]! - 128);
        if (v > wavePeak) wavePeak = v;
      }
      if (wavePeak > this.peakMicLevel) this.peakMicLevel = wavePeak;
      this.levelAnimationId = requestAnimationFrame(tick);
    };
    tick();
  }

  async start(): Promise<void> {
    this.dispose();
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: UTTERANCE_MIC_AUDIO_CONSTRAINTS,
    });
    const track = this.stream.getAudioTracks()[0];
    if (import.meta.env.DEV && track) {
      const s = track.getSettings();
      console.debug('[UtteranceRecorder] mic', {
        label: track.label,
        deviceId: s.deviceId,
        sampleRate: s.sampleRate,
        channelCount: s.channelCount,
        muted: track.muted,
        enabled: track.enabled,
      });
    }
    const mimeType = pickMimeType();
    this.recorder = mimeType
      ? new MediaRecorder(this.stream, { mimeType })
      : new MediaRecorder(this.stream);
    this.chunks = [];
    this.recorder.ondataavailable = (e) => {
      if (e.data.size > 0) this.chunks.push(e.data);
    };
    this.recorder.start(RECORDER_TIMESLICE_MS);
    this.startLevelMeter(this.stream);
    if (import.meta.env.DEV) {
      console.debug('[UtteranceRecorder] started', this.recorder.mimeType);
    }
  }

  async stop(): Promise<Blob> {
    const recorder = this.recorder;
    if (!recorder || recorder.state === 'inactive') {
      this.dispose();
      throw new Error('Not recording');
    }

    return new Promise((resolve, reject) => {
      recorder.onerror = () => {
        this.dispose();
        reject(new Error('Recording failed'));
      };
      recorder.onstop = () => {
        this.stopLevelMeter();
        const type = recorder.mimeType || 'audio/webm';
        const chunkCount = this.chunks.length;
        const chunkBytes = this.chunks.map((c) => c.size);
        const peak = this.peakMicLevel;
        const blob = new Blob(this.chunks, { type });
        this.chunks = [];
        this.stream?.getTracks().forEach((t) => t.stop());
        this.stream = null;
        this.recorder = null;
        if (import.meta.env.DEV) {
          console.debug('[UtteranceRecorder] stopped', {
            chunks: chunkCount,
            chunkBytes,
            bytes: blob.size,
            mime: type,
            peakLevel: peak,
          });
        }
        if (blob.size === 0) {
          reject(new Error('Nothing recorded'));
          return;
        }
        if (peak < UTTERANCE_MIN_PEAK_LEVEL) {
          reject(new MicTooQuietError(peak));
          return;
        }
        resolve(blob);
      };

      try {
        if (typeof recorder.requestData === 'function') {
          recorder.requestData();
        }
        recorder.stop();
      } catch (err) {
        this.dispose();
        reject(err instanceof Error ? err : new Error('Recording failed'));
      }
    });
  }

  dispose(): void {
    this.stopLevelMeter();
    if (this.recorder && this.recorder.state !== 'inactive') {
      try {
        if (typeof this.recorder.requestData === 'function') {
          this.recorder.requestData();
        }
        this.recorder.stop();
      } catch {
        /* ignore */
      }
    }
    this.recorder = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.chunks = [];
    this.peakMicLevel = 0;
  }
}
