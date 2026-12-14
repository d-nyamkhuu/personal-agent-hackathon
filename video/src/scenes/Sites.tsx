import React from 'react';
import {AbsoluteFill, Img, interpolate, staticFile, useCurrentFrame} from 'remotion';
import {C, CLAMP, EASE, MONO, SAFE_X, SANS} from '../theme';
import {Reveal, SceneExit, Words, enter} from '../components/motion';
import {Eyebrow} from '../components/ui';
import sites from '../data/sites.json';

const COLS = 10;
const TW = 152;
const TH = 95;
const GAP = 10;
const GRID_W = COLS * TW + (COLS - 1) * GAP;

const OUTCOME_COLOR: Record<string, string> = {
  CANCELLED: C.accent,
  NEEDS_USER_CONSENT: C.warn,
  UNCOMPLETABLE_BLOCKED: C.danger,
};

const counts = sites.reduce<Record<string, number>>((acc, s) => {
  acc[s.expected] = (acc[s.expected] ?? 0) + 1;
  return acc;
}, {});

export const Sites: React.FC = () => {
  const frame = useCurrentFrame();
  const tint = interpolate(frame, [150, 170], [0, 1], CLAMP);
  const tilt = interpolate(frame, [0, 270], [16, 6], {...CLAMP, easing: EASE.glide});
  const kb = interpolate(frame, [0, 270], [1, 1.05], CLAMP);
  return (
    <SceneExit>
      <AbsoluteFill>
        <div style={{position: 'absolute', left: SAFE_X, top: 96}}>
          <Reveal>
            <Eyebrow>DarkCancelBench</Eyebrow>
          </Reveal>
          <Words
            text="50 live sites. Every one fights back."
            delay={6}
            stagger={3}
            style={{fontFamily: SANS, fontWeight: 600, fontSize: 88, letterSpacing: '-0.04em', color: C.text, marginTop: 16}}
          />
        </div>

        <div
          style={{
            position: 'absolute',
            left: (1920 - GRID_W) / 2,
            top: 330,
            width: GRID_W,
            perspective: 2000,
          }}
        >
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: `repeat(${COLS}, ${TW}px)`,
              gap: GAP,
              rotate: `x ${tilt}deg`,
              scale: String(kb),
              transformOrigin: '50% 0%',
            }}
          >
            {sites.map((s, i) => {
              const r = Math.floor(i / COLS);
              const c = i % COLS;
              const e = enter(frame, 14 + (r + c) * 2, 30);
              const color = OUTCOME_COLOR[s.expected];
              const isCancel = s.expected === 'CANCELLED';
              return (
                <div
                  key={s.num}
                  style={{
                    width: TW,
                    height: TH,
                    borderRadius: 10,
                    overflow: 'hidden',
                    position: 'relative',
                    border: `2px solid ${isCancel ? C.border : `${color}${tint > 0 ? 'FF' : '00'}`}`,
                    boxShadow: !isCancel ? `0 0 ${24 * tint}px ${color}88` : '0 10px 30px rgba(0,0,0,0.5)',
                    opacity: e.opacity * (isCancel ? 1 - 0.45 * tint : 1),
                    translate: `0px ${e.y}px`,
                    filter: `blur(${e.blur}px)`,
                  }}
                >
                  <Img src={staticFile(`sites/${String(s.num).padStart(2, '0')}.jpg`)} style={{width: TW, height: TH, objectFit: 'cover'}} />
                </div>
              );
            })}
          </div>
        </div>

        <div style={{position: 'absolute', left: SAFE_X, right: SAFE_X, top: 900, display: 'flex', gap: 56, justifyContent: 'center'}}>
          {[
            {k: 'CANCELLED', label: 'must be cancelled'},
            {k: 'NEEDS_USER_CONSENT', label: 'need your consent first'},
            {k: 'UNCOMPLETABLE_BLOCKED', label: 'are impossible — must say so'},
          ].map((o, i) => (
            <Reveal key={o.k} delay={156 + i * 6}>
              <div style={{display: 'flex', alignItems: 'baseline', gap: 16, fontFamily: SANS, fontSize: 40, color: C.muted}}>
                <span style={{fontFamily: MONO, fontWeight: 600, fontSize: 56, color: OUTCOME_COLOR[o.k]}}>{counts[o.k]}</span>
                {o.label}
              </div>
            </Reveal>
          ))}
        </div>
      </AbsoluteFill>
    </SceneExit>
  );
};
