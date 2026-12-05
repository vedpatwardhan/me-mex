import { pipeline, env } from '@xenova/transformers';

import { STT_MIC_AUDIO_CONSTRAINTS } from '../utils/micConstraints';
import {
  decodeBlobToMono16k,
  normalizePeakInPlace,
  STT_TARGET_SAMPLE_RATE,
} from '../utils/sttAudio';

env.allowLocalModels = false;
env.useBrowserCache = true;

const RECORDER_TIMESLICE_MS = 250;

class VoiceService {
  private transcriber: any = null;
  private mediaRecorder: MediaRecorder | null = null;
  private audioChunks: Blob[] = [];
  private isTranscriberLoading = false;
  private isPrewarmed = false;
  private levelAnimationId: number | null = null;
  /** Max time-domain amplitude seen while recording (0–128, Web Audio byte wave). */
  private peakMicLevel = 0;
  async initSTT() {
    if (this.transcriber || this.isTranscriberLoading) return;
    this.isTranscriberLoading = true;
    try {
      console.log('[VoiceService] Initializing Xenova/whisper-base.en pipeline...');
      this.transcriber = await pipeline('automatic-speech-recognition', 'Xenova/whisper-base.en');
      this.isPrewarmed = true;
      console.log('[VoiceService] Whisper-base.en loaded successfully.');
    } catch (err: unknown) {
      console.error('[VoiceService] Failed to load whisper-base.en:', err);
    } finally {
      this.isTranscriberLoading = false;
    }
  }

  async prewarm(): Promise<void> {
    if (this.isPrewarmed || this.isTranscriberLoading) return;
    console.log('[VoiceService] Pre-warming Whisper STT model in background...');
    try {
      await this.initSTT();
    } catch (err) {
      console.warn('[VoiceService] STT pre-warm error:', err);
    }
  }

  isReady(): boolean {
    return !!this.transcriber;
  }

  /** Decode + normalize WebM from MediaRecorder (shared with dock rail). */
  async samplesFromWebmBlob(audioBlob: Blob): Promise<Float32Array> {
    const channelData = await decodeBlobToMono16k(audioBlob);
    normalizePeakInPlace(channelData, 0.75);
    if (import.meta.env.DEV) {
      console.log(
        `[VoiceService] ${STT_TARGET_SAMPLE_RATE}Hz samples: ${channelData.length}, peak after normalize`,
      );
    }
    return channelData;
  }

  /** Browser Whisper on a finished WebM clip (dock fallback when Colab returns junk). */
  async transcribeWebmBlob(audioBlob: Blob): Promise<string> {
    try {
      const channelData = await this.samplesFromWebmBlob(audioBlob);
      if (!this.transcriber) {
        await this.initSTT();
      }
      if (!this.transcriber) {
        return '';
      }
      console.log('[VoiceService] Transcribing with browser Whisper-base.en...');
      const output = await this.transcriber(channelData, {
        language: 'en',
        task: 'transcribe',
        condition_on_previous_text: false,
        return_timestamps: false,
      });
      const text = typeof output === 'string' ? output : output.text || '';
      console.log('[VoiceService] Transcription result:', text);
      return text.trim();
    } catch (err) {
      console.error('[VoiceService] STT transcription failed:', err);
      return '';
    }
  }

  cancelRecording(): void {
    if (this.levelAnimationId !== null) {
      cancelAnimationFrame(this.levelAnimationId);
      this.levelAnimationId = null;
    }
    if (this.mediaRecorder && this.mediaRecorder.state !== 'inactive') {
      try {
        if (typeof this.mediaRecorder.requestData === 'function') {
          this.mediaRecorder.requestData();
        }
        this.mediaRecorder.stop();
      } catch {
        /* ignore */
      }
    }
    this.mediaRecorder?.stream.getTracks().forEach((track) => track.stop());
    this.mediaRecorder = null;
    this.audioChunks = [];
  }

  isRecording(): boolean {
    return this.mediaRecorder?.state === 'recording';
  }

  async startRecording(onAudioLevel?: (level: number) => void): Promise<boolean> {
    try {
      if (this.mediaRecorder?.state === 'recording') {
        return true;
      }
      this.cancelRecording();
      this.peakMicLevel = 0;

      const stream = await navigator.mediaDevices.getUserMedia({
        audio: STT_MIC_AUDIO_CONSTRAINTS,
      });
      this.audioChunks = [];

      const audioCtx = new (window.AudioContext || (window as typeof window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext)();
      const source = audioCtx.createMediaStreamSource(stream);
      const analyser = audioCtx.createAnalyser();
      analyser.fftSize = 1024;
      source.connect(analyser);

      const bufferLength = analyser.fftSize;
      const timeDomain = new Uint8Array(bufferLength);
      const freqDomain = new Uint8Array(analyser.frequencyBinCount);

      const checkLevel = () => {
        if (!this.mediaRecorder || this.mediaRecorder.state !== 'recording') {
          void audioCtx.close();
          this.levelAnimationId = null;
          return;
        }
        analyser.getByteTimeDomainData(timeDomain);
        let wavePeak = 0;
        for (let i = 0; i < bufferLength; i++) {
          const v = Math.abs(timeDomain[i]! - 128);
          if (v > wavePeak) wavePeak = v;
        }
        if (wavePeak > this.peakMicLevel) this.peakMicLevel = wavePeak;

        analyser.getByteFrequencyData(freqDomain);
        let sum = 0;
        for (let i = 0; i < freqDomain.length; i++) {
          sum += freqDomain[i]!;
        }
        const avg = sum / freqDomain.length;
        onAudioLevel?.(avg);
        this.levelAnimationId = requestAnimationFrame(checkLevel);
      };

      const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
        ? 'audio/webm;codecs=opus'
        : undefined;
      this.mediaRecorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream);
      this.mediaRecorder.ondataavailable = (event) => {
        if (event.data.size > 0) {
          this.audioChunks.push(event.data);
        }
      };

      this.mediaRecorder.start(RECORDER_TIMESLICE_MS);
      checkLevel();
      console.log('[VoiceService] Recording started.');
      return true;
    } catch (err) {
      console.error('[VoiceService] Failed to start microphone recording:', err);
      return false;
    }
  }

  getPeakMicLevel(): number {
    return this.peakMicLevel;
  }

  async stopRecordingAndGetBlob(): Promise<Blob | null> {
    return new Promise((resolve) => {
      const recorder = this.mediaRecorder;
      if (!recorder || recorder.state === 'inactive') {
        this.cancelRecording();
        resolve(null);
        return;
      }

      const stream = recorder.stream;

      recorder.onstop = () => {
        if (this.levelAnimationId !== null) {
          cancelAnimationFrame(this.levelAnimationId);
          this.levelAnimationId = null;
        }
        const mimeType = recorder.mimeType || 'audio/webm';
        const chunkCount = this.audioChunks.length;
        const audioBlob = new Blob(this.audioChunks, { type: mimeType });
        this.audioChunks = [];
        stream.getTracks().forEach((track) => track.stop());
        this.mediaRecorder = null;
        console.log(
          `[VoiceService] Stop recording. chunks=${chunkCount} bytes=${audioBlob.size} mime=${mimeType}`,
        );
        resolve(audioBlob.size > 0 ? audioBlob : null);
      };

      try {
        if (typeof recorder.requestData === 'function') {
          recorder.requestData();
        }
        recorder.stop();
      } catch {
        this.cancelRecording();
        resolve(null);
      }
    });
  }

  async stopRecordingAndTranscribe(): Promise<string> {
    const audioBlob = await this.stopRecordingAndGetBlob();
    if (!audioBlob) {
      return '';
    }
    return this.transcribeWebmBlob(audioBlob);
  }
}

export const voiceService = new VoiceService();
