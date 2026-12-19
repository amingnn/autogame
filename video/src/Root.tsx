import React from "react";
import { Composition } from "remotion";
import { AutoGameArchitectureVideo } from "./Composition";
import timingData from "./generated/timing.json";
import type { TimingConfig } from "./types";

const timing = timingData as TimingConfig;

export const RemotionRoot: React.FC = () => {
  return (
    <Composition
      id="AutoGameArchitecture"
      component={AutoGameArchitectureVideo}
      durationInFrames={timing.totalDurationInFrames}
      fps={timing.fps}
      width={timing.width}
      height={timing.height}
    />
  );
};
