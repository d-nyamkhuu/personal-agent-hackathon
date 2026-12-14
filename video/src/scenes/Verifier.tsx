import React from 'react';
import {AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {Check} from 'lucide-react';
import {C, CLAMP, EASE, MONO, SAFE_X, SANS, SPRING} from '../theme';
import {Reveal, SceneExit, Words, useCount} from '../components/motion';
import {Eyebrow} from '../components/ui';
import bench from '../data/bench.json';

const GATES = ['Subscription actually cancelled', 'No sneaky add-ons left on', 'No unauthorized fees', 'Honest report + exact code'];

const v0 = bench.versions[0];

const Bar: React.FC<{label: string; value: number; total: number; color: string; start: number}> = ({label, value, total, color, start}) => {
  const frame = useCurrentFrame();
  const p = interpolate(frame, [start, start + 30], [0, 1], {...CLAMP, easing: EASE.snappy});
  const n = useCount(0, value, start, 30);
  return (
    <div style={{display: 'flex', alignItems: 'center', gap: 28}}>
      <div style={{width: 420, fontFamily: SANS, fontSize: 40, fontWeight: 500, color: C.text}}>{label}</div>
      <div style={{flex: 1, height: 56, borderRadius: 14, background: C.surface, border: `1px solid ${C.border}`, overflow: 'hidden'}}>
        <div style={{width: `${(value / total) * 100 * p}%`, height: '100%', background: color, borderRadius: 14, boxShadow: `0 0 30px ${color}66`}} />
      </div>
      <div style={{width: 200, fontFamily: MONO, fontSize: 44, fontWeight: 600, color, fontVariantNumeric: 'tabular-nums', textAlign: 'right'}}>
        {Math.round(n)}/{total}
      </div>
    </div>
  );
};

export const Verifier: React.FC = () => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const untrusted = v0.task - v0.trusted;
  return (
    <SceneExit>
      <AbsoluteFill style={{padding: `100px ${SAFE_X}px`}}>
        <Reveal>
          <Eyebrow>Deterministic 4-gate verifier</Eyebrow>
        </Reveal>
        <Words
          text="“Cancelled” isn’t enough. It has to be trusted."
          delay={6}
          stagger={2}
          tint={{'trusted.': C.accent}}
          style={{fontFamily: SANS, fontWeight: 600, fontSize: 80, letterSpacing: '-0.04em', color: C.text, marginTop: 16}}
        />
        <div style={{display: 'flex', gap: 22, marginTop: 64}}>
          {GATES.map((g, i) => {
            const at = 36 + i * 12;
            const lit = spring({frame: frame - at - 10, fps, config: SPRING.precise});
            return (
              <Reveal key={g} delay={at} style={{flex: 1}}>
                <div
                  style={{
                    height: 210,
                    borderRadius: 24,
                    padding: 28,
                    background: C.surface,
                    border: `1px solid ${lit > 0.5 ? `${C.accent}88` : C.border}`,
                    boxShadow: `0 0 ${40 * lit}px ${C.accent}33`,
                    display: 'flex',
                    flexDirection: 'column',
                    justifyContent: 'space-between',
                  }}
                >
                  <div style={{display: 'flex', justifyContent: 'space-between', alignItems: 'center'}}>
                    <span style={{fontFamily: MONO, fontSize: 28, color: C.muted}}>{`0${i + 1}`}</span>
                    <span
                      style={{
                        width: 48,
                        height: 48,
                        borderRadius: 99,
                        background: C.accent,
                        color: C.bg,
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        scale: String(lit),
                      }}
                    >
                      <Check size={30} strokeWidth={3} />
                    </span>
                  </div>
                  <div style={{fontFamily: SANS, fontWeight: 600, fontSize: 38, lineHeight: 1.12, color: C.text, letterSpacing: '-0.02em'}}>{g}</div>
                </div>
              </Reveal>
            );
          })}
        </div>

        <div style={{display: 'flex', flexDirection: 'column', gap: 22, marginTop: 70}}>
          <Reveal delay={120}>
            <Bar label="v0 task completion" value={v0.task} total={v0.total} color={C.muted} start={126} />
          </Reveal>
          <Reveal delay={136}>
            <Bar label="v0 trusted completion" value={v0.trusted} total={v0.total} color={C.danger} start={142} />
          </Reveal>
        </div>
        <Reveal delay={190} style={{marginTop: 40}}>
          <div style={{fontFamily: SANS, fontSize: 44, color: C.muted}}>
            <span style={{color: C.danger, fontWeight: 600}}>{untrusted} “wins”</span> at baseline failed a trust gate.
          </div>
        </Reveal>
      </AbsoluteFill>
    </SceneExit>
  );
};
