import React from 'react';
import {AbsoluteFill, interpolate, useCurrentFrame, useVideoConfig} from 'remotion';
import {C, CLAMP, MONO, SANS} from '../theme';
import {Reveal} from '../components/motion';
import {Logo} from '../components/ui';

const STACK = ['OpenAI Codex SDK', 'Photon', 'SmolVM', 'Notte', 'Primitive', 'TraceRoot'];

export const Outro: React.FC = () => {
  const frame = useCurrentFrame();
  const {durationInFrames} = useVideoConfig();
  const fadeOut = interpolate(frame, [durationInFrames - 24, durationInFrames], [1, 0], CLAMP);
  return (
    <AbsoluteFill style={{opacity: fadeOut, justifyContent: 'center', alignItems: 'center', flexDirection: 'column'}}>
      <Reveal>
        <div style={{display: 'flex', alignItems: 'center', gap: 30}}>
          <Logo size={120} />
          <span style={{fontFamily: SANS, fontWeight: 600, fontSize: 128, letterSpacing: '-0.05em', color: C.text}}>CancelGuard</span>
        </div>
      </Reveal>
      <Reveal delay={12} style={{marginTop: 34}}>
        <div style={{fontFamily: SANS, fontSize: 48, color: C.muted, textAlign: 'center'}}>
          Try all 50 dark-pattern sites live in your browser
        </div>
      </Reveal>
      <Reveal delay={20} style={{marginTop: 30}}>
        <div style={{display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 14, fontFamily: MONO, fontSize: 36}}>
          <span style={{color: C.accent}}>d-nyamkhuu.github.io/personal-agent-hackathon</span>
          <span style={{color: C.text}}>github.com/d-nyamkhuu/personal-agent-hackathon</span>
        </div>
      </Reveal>
      <div style={{position: 'absolute', bottom: 110, display: 'flex', gap: 16, alignItems: 'center'}}>
        <Reveal delay={34}>
          <span style={{fontFamily: MONO, fontSize: 24, color: C.muted, letterSpacing: '0.12em', marginRight: 10}}>BUILT WITH</span>
        </Reveal>
        {STACK.map((s, i) => (
          <Reveal key={s} delay={38 + i * 4}>
            <span
              style={{
                fontFamily: SANS,
                fontWeight: 500,
                fontSize: 30,
                color: C.text,
                padding: '10px 20px',
                borderRadius: 99,
                border: `1px solid ${C.border}`,
                background: C.surface,
              }}
            >
              {s}
            </span>
          </Reveal>
        ))}
      </div>
    </AbsoluteFill>
  );
};
