/** getUserMedia audio constraints shared by dock utterance capture and LeftRail. */
export const STT_MIC_AUDIO_CONSTRAINTS: MediaTrackConstraints = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
};
