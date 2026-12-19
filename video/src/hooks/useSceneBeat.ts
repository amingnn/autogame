import { useCurrentFrame } from "remotion";
import type { BeatTiming, SceneTiming } from "../types";

export type FocusState = "hidden" | "active" | "done" | "dim";

export interface SceneBeatState {
  frame: number;
  beatIndex: number;
  activeStep: number;
  activeBeat: BeatTiming | null;
  beatFrame: number;
  beatProgress: number;
  inGap: boolean;
  getStepState: (step: number, mode?: "progressive" | "spotlight") => FocusState;
  isStepActive: (step: number) => boolean;
  isStepReached: (step: number) => boolean;
}

/**
 * 将场景当前帧映射到分镜节拍（beat），供卡片高亮、连线发光与设备状态流转共用。
 */
export function useSceneBeat(scene: SceneTiming): SceneBeatState {
  const frame = useCurrentFrame();
  const beats = scene.beats;

  if (beats.length === 0) {
    return {
      frame,
      beatIndex: 0,
      activeStep: 0,
      activeBeat: null,
      beatFrame: frame,
      beatProgress: 0,
      inGap: false,
      getStepState: (step) => (step === 0 ? "active" : "dim"),
      isStepActive: (step) => step === 0,
      isStepReached: (step) => step === 0,
    };
  }

  let beatIndex = 0;
  let inGap = false;

  if (frame < beats[0].startFrame) {
    beatIndex = 0;
    inGap = true;
  } else {
    for (let i = 0; i < beats.length; i++) {
      const beat = beats[i];
      if (frame >= beat.startFrame && frame <= beat.endFrame) {
        beatIndex = i;
        inGap = false;
        break;
      }
      if (frame > beat.endFrame) {
        beatIndex = i;
        inGap = true;
      }
    }
  }

  const activeBeat = beats[beatIndex];
  const duration = Math.max(1, activeBeat.endFrame - activeBeat.startFrame);
  const rawBeatFrame = Math.max(0, frame - activeBeat.startFrame);
  const beatProgress = Math.max(0, Math.min(1, rawBeatFrame / duration));
  const activeStep = activeBeat.step;

  const getStepState = (
    step: number,
    mode: "progressive" | "spotlight" = "spotlight",
  ): FocusState => {
    if (step === activeStep) {
      return "active";
    }
    if (mode === "progressive") {
      return step < activeStep ? "done" : "hidden";
    }
    return step < activeStep ? "done" : "dim";
  };

  return {
    frame,
    beatIndex,
    activeStep,
    activeBeat,
    beatFrame: rawBeatFrame,
    beatProgress,
    inGap,
    getStepState,
    isStepActive: (step) => step === activeStep,
    isStepReached: (step) => step <= activeStep,
  };
}
