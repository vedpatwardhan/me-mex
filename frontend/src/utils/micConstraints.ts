/** getUserMedia audio constraints for LeftRail voiceService. */
export const STT_MIC_AUDIO_CONSTRAINTS: MediaTrackConstraints = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
};
