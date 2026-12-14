import React from 'react';
import {AbsoluteFill, Img, staticFile, useCurrentFrame} from 'remotion';
import {C} from '../theme';

/** Persistent layered background: base, drifting glows, faint grid, vignette, grain. */
export const Background: React.FC<{tint?: string}> = ({tint = C.cyan}) => {
  const frame = useCurrentFrame();
  const t = frame / 30;
  const g1x = 22 + Math.sin(t * 0.21) * 8;
  const g1y = 18 + Math.cos(t * 0.17) * 6;
  const g2x = 80 + Math.cos(t * 0.13) * 7;
  const g2y = 85 + Math.sin(t * 0.19) * 6;
  return (
    <AbsoluteFill style={{backgroundColor: C.bg, overflow: 'hidden'}}>
      <AbsoluteFill
        style={{
          background: `radial-gradient(900px 700px at ${g1x}% ${g1y}%, ${tint}1F, transparent 70%),
            radial-gradient(1000px 800px at ${g2x}% ${g2y}%, ${C.accent}17, transparent 70%)`,
        }}
      />
      <AbsoluteFill
        style={{
          backgroundImage: `linear-gradient(${C.text}08 1px, transparent 1px), linear-gradient(90deg, ${C.text}08 1px, transparent 1px)`,
          backgroundSize: '48px 48px',
          backgroundPosition: `${(t * 4) % 48}px 0px`,
          maskImage: 'radial-gradient(ellipse 70% 60% at 50% 45%, black, transparent 85%)',
        }}
      />
      <AbsoluteFill
        style={{background: 'radial-gradient(ellipse 85% 75% at 50% 50%, transparent 55%, rgba(0,0,0,0.65))'}}
      />
    </AbsoluteFill>
  );
};

/** Film grain overlay — pre-rendered noise frames, overlay blend (cheap to render). */
export const Grain: React.FC = () => {
  const frame = useCurrentFrame();
  const i = Math.floor(frame / 2) % 3;
  return (
    <AbsoluteFill style={{pointerEvents: 'none', mixBlendMode: 'overlay', opacity: 0.05}}>
      <Img src={staticFile(`img/grain${i}.png`)} style={{width: 1920, height: 1080}} />
    </AbsoluteFill>
  );
};
