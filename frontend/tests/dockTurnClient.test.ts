import { afterEach, describe, expect, it, vi } from 'vitest';

import { transcribeAudio } from '../src/services/dockTurnClient';

describe('transcribeAudio', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('POSTs WebM to local backend STT and returns text', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ text: 'hello there' }),
    });
    vi.stubGlobal('fetch', fetchMock);

    const webm = new Blob([new Uint8Array([1, 2, 3])], { type: 'audio/webm' });
    const result = await transcribeAudio(webm);

    expect(result.text).toBe('hello there');
    expect(result.sttSource).toBe('local');
    expect(fetchMock).toHaveBeenCalledOnce();
    const url = String(fetchMock.mock.calls[0]![0]);
    expect(url).toContain('/api/voice/stt/transcribe');
    const form = fetchMock.mock.calls[0]![1]?.body as FormData;
    const uploaded = form.get('audio') as Blob;
    expect(uploaded).toBeInstanceOf(Blob);
    expect(uploaded.type).toBe('audio/webm');
  });
});
