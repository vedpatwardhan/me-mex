import { describe, expect, it } from 'vitest';

import { UtteranceRecorder } from '../src/services/utteranceRecorder';

describe('UtteranceRecorder', () => {
  it('is not recording after construction', () => {
    const rec = new UtteranceRecorder();
    expect(rec.isRecording()).toBe(false);
    rec.dispose();
  });

  it('stop throws when not recording', async () => {
    const rec = new UtteranceRecorder();
    await expect(rec.stop()).rejects.toThrow(/Not recording/);
  });
});
