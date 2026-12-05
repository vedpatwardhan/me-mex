import { describe, expect, it } from 'vitest';
import {
  analyzeLevels,
  encodePcm16Wav,
  normalizePeakInPlace,
  STT_TARGET_SAMPLE_RATE,
} from '../src/utils/sttAudio';

describe('encodePcm16Wav', () => {
  it('writes a minimal RIFF WAV with matching PCM payload size', () => {
    const sampleRate = STT_TARGET_SAMPLE_RATE;
    const durationSec = 0.05;
    const n = Math.ceil(sampleRate * durationSec);
    const samples = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      samples[i] = 0.25 * Math.sin((2 * Math.PI * 440 * i) / sampleRate);
    }
    const blob = encodePcm16Wav(samples, sampleRate);
    expect(blob.type).toBe('audio/wav');
    expect(blob.size).toBe(44 + n * 2);

    return blob.arrayBuffer().then((buf) => {
      const view = new DataView(buf);
      expect(String.fromCharCode(view.getUint8(0), view.getUint8(1), view.getUint8(2), view.getUint8(3))).toBe(
        'RIFF',
      );
      expect(String.fromCharCode(view.getUint8(8), view.getUint8(9), view.getUint8(10), view.getUint8(11))).toBe(
        'WAVE',
      );
      expect(view.getUint32(24, true)).toBe(sampleRate);
      expect(view.getUint32(40, true)).toBe(n * 2);
    });
  });
});

describe('analyzeLevels', () => {
  it('detects non-zero energy on a sine wave', () => {
    const samples = new Float32Array(1600);
    for (let i = 0; i < samples.length; i++) {
      samples[i] = Math.sin((2 * Math.PI * i) / 100);
    }
    const levels = analyzeLevels(samples, STT_TARGET_SAMPLE_RATE);
    expect(levels.peak).toBeGreaterThan(0.5);
    expect(levels.rms).toBeGreaterThan(0.1);
    expect(levels.durationMs).toBeCloseTo(100, 0);
  });

  it('reports silence on a zero buffer', () => {
    const samples = new Float32Array(800);
    const levels = analyzeLevels(samples, STT_TARGET_SAMPLE_RATE);
    expect(levels.peak).toBe(0);
    expect(levels.rms).toBe(0);
  });

  it('does not boost near-silence (avoids Whisper noise hallucinations)', () => {
    const samples = new Float32Array(800);
    for (let i = 0; i < samples.length; i++) {
      samples[i] = 0.0005 * Math.sin((2 * Math.PI * i) / 80);
    }
    normalizePeakInPlace(samples, 0.75);
    const levels = analyzeLevels(samples, STT_TARGET_SAMPLE_RATE);
    expect(levels.peak).toBeLessThan(0.002);
  });

  it('boosts quiet audio toward the normalize target', () => {
    const samples = new Float32Array(800);
    for (let i = 0; i < samples.length; i++) {
      samples[i] = 0.04 * Math.sin((2 * Math.PI * i) / 80);
    }
    normalizePeakInPlace(samples, 0.75);
    const levels = analyzeLevels(samples, STT_TARGET_SAMPLE_RATE);
    expect(levels.peak).toBeGreaterThan(0.15);
  });
});
