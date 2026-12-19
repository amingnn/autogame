export interface SubtitleCue {
  text: string;
  startFrame: number;
  endFrame: number;
}

export interface BeatTiming {
  id: string;
  step: number;
  audioFile: string;
  audioDurationSeconds: number;
  startFrame: number;
  endFrame: number;
  cues: SubtitleCue[];
}

export interface SceneTiming {
  id: string;
  index: number;
  title: string;
  subtitle: string;
  audioDurationSeconds: number;
  durationInFrames: number;
  beats: BeatTiming[];
  cues: SubtitleCue[];
}

export interface TimingConfig {
  fps: number;
  width: number;
  height: number;
  hasAudio: boolean;
  voice: string;
  rate?: string;
  totalDurationInFrames: number;
  totalDurationSeconds: number;
  scenes: SceneTiming[];
}
