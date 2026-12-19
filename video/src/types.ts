export interface SubtitleCue {
  text: string;
  startFrame: number;
  endFrame: number;
}

export interface SceneTiming {
  id: string;
  index: number;
  title: string;
  subtitle: string;
  audioFile: string;
  audioDurationSeconds: number;
  durationInFrames: number;
  cues: SubtitleCue[];
}

export interface TimingConfig {
  fps: number;
  width: number;
  height: number;
  hasAudio: boolean;
  voice: string;
  totalDurationInFrames: number;
  totalDurationSeconds: number;
  scenes: SceneTiming[];
}
