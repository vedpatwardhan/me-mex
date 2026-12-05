/**
 * Push-to-talk utterance capture for the Voice rail (Free Flow pattern).
 * One utterance = getUserMedia → MediaRecorder → WebM blob on stop.
 * Not shared with LeftRail voiceService.
 */

import { STT_MIC_AUDIO_CONSTRAINTS } from '../utils/micConstraints';

/** Omit timeslice so stop() yields one WebM cluster (more reliable decode/ffmpeg). */

function pickMimeType(): string | undefined {
  if (MediaRecorder.isTypeSupported('audio/webm;codecs=opus')) {
    return 'audio/webm;codecs=opus';
  }
  if (MediaRecorder.isTypeSupported('audio/webm')) {
    return 'audio/webm';
  }
  return undefined;
}

export class UtteranceRecorder {
  private stream: MediaStream | null = null;
  private recorder: MediaRecorder | null = null;
  private chunks: Blob[] = [];

  isRecording(): boolean {
    return this.recorder?.state === 'recording';
  }

  async start(): Promise<void> {
    this.dispose();
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: STT_MIC_AUDIO_CONSTRAINTS,
    });
    const track = this.stream.getAudioTracks()[0];
    if (import.meta.env.DEV && track) {
      const s = track.getSettings();
      console.debug('[UtteranceRecorder] mic', {
        label: track.label,
        deviceId: s.deviceId,
        sampleRate: s.sampleRate,
        channelCount: s.channelCount,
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
    this.recorder.start();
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
        const type = recorder.mimeType || 'audio/webm';
        const chunkCount = this.chunks.length;
        const blob = new Blob(this.chunks, { type });
        this.chunks = [];
        this.stream?.getTracks().forEach((t) => t.stop());
        this.stream = null;
        this.recorder = null;
        if (import.meta.env.DEV) {
          console.debug('[UtteranceRecorder] stopped', {
            chunks: chunkCount,
            bytes: blob.size,
            mime: type,
          });
        }
        if (blob.size === 0) {
          reject(new Error('Nothing recorded'));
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
  }
}
