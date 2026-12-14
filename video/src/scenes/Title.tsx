import React from 'react';
import {AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {C, CLAMP, EASE, SANS, SPRING} from '../theme';
import {Reveal, SceneExit} from '../components/motion';
import {Logo} from '../components/ui';

export const Title: React.FC = () => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const p = spring({frame, fps, config: SPRING.premium});
  const sweep = interpolate(frame, [28, 70], [-30, 130], {...CLAMP, easing: EASE.glide});
  const halo = interpolate(frame, [0, 40], [0, 1], CLAMP);
  return (
    <SceneExit>
      <AbsoluteFill style={{justifyContent: 'center', alignItems: 'center', flexDirection: 'column', gap: 36}}>
        <div
          style={{
            position: 'absolute',
            width: 900,
            height: 900,
            borderRadius: 999,
            background: `radial-gradient(circle, ${C.cyan}2A, transparent 62%)`,
            opacity: halo,
            scale: String(0.8 + 0.2 * p),
          }}
        />
        <div style={{scale: String(0.6 + 0.4 * p), opacity: p, filter: `blur(${(1 - p) * 10}px)`}}>
          <Logo size={170} glow={1 + 0.3 * Math.sin(frame / 10)} />
        </div>
        <Reveal delay={10}>
          <div
            style={{
              fontFamily: SANS,
              fontWeight: 600,
              fontSize: 168,
              letterSpacing: '-0.05em',
              lineHeight: 1,
              backgroundImage: `linear-gradient(100deg, ${C.text} ${sweep - 20}%, #ffffff ${sweep}%, ${C.text} ${sweep + 20}%)`,
              WebkitBackgroundClip: 'text',
              backgroundClip: 'text',
              color: 'transparent',
            }}
          >
            CancelGuard
          </div>
        </Reveal>
        <Reveal delay={26}>
          <div style={{fontFamily: SANS, fontWeight: 400, fontSize: 52, color: C.muted, letterSpacing: '-0.02em'}}>
            Text your agent. <span style={{color: C.text}}>It cancels — safely.</span>
          </div>
        </Reveal>
      </AbsoluteFill>
    </SceneExit>
  );
};
