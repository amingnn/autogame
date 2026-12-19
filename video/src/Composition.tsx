import React from "react";
import { Audio, Sequence, Series, staticFile } from "remotion";
import { CanvasShell } from "./components/CanvasShell";
import timingData from "./generated/timing.json";
import { ClosingScene } from "./scenes/ClosingScene";
import { EntryDepsScene } from "./scenes/EntryDepsScene";
import { LocalIpcScene } from "./scenes/LocalIpcScene";
import { NasHubProtocolScene } from "./scenes/NasHubProtocolScene";
import { OverviewScene } from "./scenes/OverviewScene";
import { RuntimeGuardScene } from "./scenes/RuntimeGuardScene";
import { ScriptAdaptersScene } from "./scenes/ScriptAdaptersScene";
import { ShadowAndRadarScene } from "./scenes/ShadowAndRadarScene";
import { TaskOrchestrationScene } from "./scenes/TaskOrchestrationScene";
import { COLORS } from "./theme";
import type { SceneTiming, TimingConfig } from "./types";

const timing = timingData as TimingConfig;

const SCENE_MAP: Record<string, { component: React.FC<{ scene: SceneTiming }>; accent: string }> = {
  overview: { component: OverviewScene, accent: COLORS.blue },
  entry_and_deps: { component: EntryDepsScene, accent: COLORS.violet },
  local_ipc: { component: LocalIpcScene, accent: COLORS.green },
  task_orchestration: { component: TaskOrchestrationScene, accent: COLORS.blue },
  script_adapters: { component: ScriptAdaptersScene, accent: COLORS.violet },
  runtime_guard: { component: RuntimeGuardScene, accent: COLORS.rose },
  nas_hub_protocol: { component: NasHubProtocolScene, accent: COLORS.amber },
  shadow_and_radar: { component: ShadowAndRadarScene, accent: COLORS.violet },
  closing: { component: ClosingScene, accent: COLORS.green },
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
      <SceneComponent scene={scene} />
      {timing.hasAudio
        ? scene.beats.map((beat) => (
            <Sequence
              key={beat.id}
              from={beat.startFrame}
              durationInFrames={Math.max(1, beat.endFrame - beat.startFrame)}
            >
              <Audio src={staticFile(beat.audioFile)} />
            </Sequence>
          ))
        : null}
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
