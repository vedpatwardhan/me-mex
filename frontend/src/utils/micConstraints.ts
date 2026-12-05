/** getUserMedia audio constraints for LeftRail voiceService. */
export const STT_MIC_AUDIO_CONSTRAINTS: MediaTrackConstraints = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
};

/** Dock utterance capture — disable browser DSP that often zeros USB interfaces. */
export const UTTERANCE_MIC_AUDIO_CONSTRAINTS: MediaTrackConstraints = {
  echoCancellation: false,
  noiseSuppression: false,
  autoGainControl: true,
  channelCount: 1,
};

/** Web Audio time-domain peak (0–128) below which utterances are treated as silence. */
export const UTTERANCE_MIN_PEAK_LEVEL = 8;
