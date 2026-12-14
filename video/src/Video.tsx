import React from 'react';
import {AbsoluteFill, Sequence} from 'remotion';
import {Background, Grain} from './components/Background';
import {Hook} from './scenes/Hook';
import {Title} from './scenes/Title';
import {Demo} from './scenes/Demo';
import {Architecture} from './scenes/Architecture';
import {Sites} from './scenes/Sites';
import {Verifier} from './scenes/Verifier';
import {Loop} from './scenes/Loop';
import {Results} from './scenes/Results';
import {Outro} from './scenes/Outro';
import {C} from './theme';

// Scene lengths in frames @30fps. Total must equal TOTAL_FRAMES (2:00).
export const SCENES = [
  {name: 'Hook', len: 300, C: Hook},
  {name: 'Title', len: 150, C: Title},
  {name: 'Demo', len: 840, C: Demo},
  {name: 'Architecture', len: 420, C: Architecture},
  {name: 'Sites', len: 270, C: Sites},
  {name: 'Verifier', len: 300, C: Verifier},
  {name: 'Loop', len: 720, C: Loop},
  {name: 'Results', len: 360, C: Results},
  {name: 'Outro', len: 240, C: Outro},
] as const;

export const TOTAL_FRAMES = SCENES.reduce((a, s) => a + s.len, 0);

/** Scene start frames, for rendering stills of a given scene. */
export const SCENE_START: Record<string, number> = (() => {
  let at = 0;
  const out: Record<string, number> = {};
  for (const s of SCENES) {
    out[s.name] = at;
    at += s.len;
  }
  return out;
})();

export const CancelGuardDemo: React.FC = () => {
  let at = 0;
  return (
    <AbsoluteFill style={{backgroundColor: C.bg}}>
      <Background />
      {SCENES.map((s) => {
        const from = at;
        at += s.len;
        const Scene = s.C;
        return (
          <Sequence key={s.name} name={s.name} from={from} durationInFrames={s.len}>
            <Scene />
          </Sequence>
        );
      })}
      <Grain />
    </AbsoluteFill>
  );
};
