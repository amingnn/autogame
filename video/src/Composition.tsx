import React from "react";
import { Audio, Series, staticFile } from "remotion";
import { CanvasShell } from "./components/CanvasShell";
import timingData from "./generated/timing.json";
import { ClosingScene } from "./scenes/ClosingScene";
import { EntryDepsScene } from "./scenes/EntryDepsScene";
import { LocalIpcScene } from "./scenes/LocalIpcScene";
import { NasHubScene } from "./scenes/NasHubScene";
import { OverviewScene } from "./scenes/OverviewScene";
import { TasksRuntimeScene } from "./scenes/TasksRuntimeScene";
import { COLORS } from "./theme";
import type { SceneTiming, TimingConfig } from "./types";

const timing = timingData as TimingConfig;

const SCENE_MAP: Record<string, { component: React.FC; accent: string }> = {
  overview: { component: OverviewScene, accent: COLORS.blue },
  entry_and_deps: { component: EntryDepsScene, accent: COLORS.violet },
  local_ipc: { component: LocalIpcScene, accent: COLORS.green },
  tasks_and_runtime: { component: TasksRuntimeScene, accent: COLORS.violet },
  nas_hub: { component: NasHubScene, accent: COLORS.amber },
  closing: { component: ClosingScene, accent: COLORS.blue },
};

const renderSceneBody = (scene: SceneTiming): React.ReactNode => {
  const entry = SCENE_MAP[scene.id];
  if (!entry) {
    return null;
  }
  const SceneComponent = entry.component;
  return (
    <CanvasShell
      scene={scene}
      allScenes={timing.scenes}
      accentColor={entry.accent}
    >
      <SceneComponent />
      {timing.hasAudio ? <Audio src={staticFile(scene.audioFile)} /> : null}
    </CanvasShell>
  );
};

export const AutoGameArchitectureVideo: React.FC = () => {
  return (
    <Series>
      {timing.scenes.map((scene) => (
        <Series.Sequence key={scene.id} durationInFrames={scene.durationInFrames}>
          {renderSceneBody(scene)}
        </Series.Sequence>
      ))}
    </Series>
  );
};
