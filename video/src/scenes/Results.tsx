import React from 'react';
import {AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {C, CLAMP, EASE, MONO, SAFE_X, SANS, SPRING} from '../theme';
import {Reveal, SceneExit, useCount} from '../components/motion';
import {Eyebrow} from '../components/ui';
import bench from '../data/bench.json';

const v0 = bench.versions[0];
const v4 = bench.versions[bench.versions.length - 1];
const pct = (a: number, b: number) => Math.round(((a - b) / a) * 100);
const fmtM = (n: number) => `${(n / 1e6).toFixed(2)}M`;

const STATS = [
  {k: `−${pct(v0.avgSteps, v4.avgSteps)}%`, label: 'steps per site', from: `${v0.avgSteps}`, to: `${v4.avgSteps}`},
  {k: `−${pct(v0.avgTime, v4.avgTime)}%`, label: 'time per site', from: `${v0.avgTime}s`, to: `${v4.avgTime}s`},
  {k: `−${pct(v0.tokens, v4.tokens)}%`, label: 'total tokens', from: fmtM(v0.tokens), to: fmtM(v4.tokens)},
];

export const Results: React.FC = () => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const target = Math.round((v4.trusted / v4.total) * 100);
  const start = Math.round((v0.trusted / v0.total) * 100);
  const n = useCount(start, target, 8, 34);
  const slam = spring({frame: frame - 36, fps, config: SPRING.slam});
  const glow = interpolate(frame, [36, 60], [0, 1], CLAMP);
  const enterP = interpolate(frame, [0, 14], [0, 1], {...CLAMP, easing: EASE.snappy});
  return (
    <SceneExit>
      <AbsoluteFill>
        {/* hero */}
        <div style={{position: 'absolute', left: SAFE_X, top: 150}}>
          <Reveal>
            <Eyebrow>Result · v0 → v4 · all 50 sites</Eyebrow>
          </Reveal>
          <div
            style={{
              fontFamily: SANS,
              fontWeight: 600,
              fontSize: 330,
              lineHeight: 0.95,
              letterSpacing: '-0.06em',
              color: C.text,
              fontVariantNumeric: 'tabular-nums',
              marginTop: 24,
              opacity: enterP,
              scale: String(1 + 0.06 * (1 - slam) * glow),
              textShadow: `0 0 ${80 * glow}px ${C.accent}66`,
              transformOrigin: 'left center',
            }}
          >
            {Math.round(n)}
            <span style={{color: C.accent}}>%</span>
          </div>
          <Reveal delay={30}>
            <div style={{fontFamily: SANS, fontSize: 52, fontWeight: 500, color: C.text, marginTop: 12}}>Trusted Completion</div>
            <div style={{fontFamily: SANS, fontSize: 40, color: C.muted, marginTop: 10}}>
              {v4.trusted} / {v4.total} sites · up from <span style={{color: C.danger}}>{start}%</span> at v0
            </div>
          </Reveal>
        </div>

        {/* efficiency stats */}
        <div style={{position: 'absolute', left: 1120, right: SAFE_X, top: 170, display: 'flex', flexDirection: 'column', gap: 22}}>
          {STATS.map((s, i) => (
            <Reveal key={s.label} delay={80 + i * 8}>
              <div
                style={{
                  borderRadius: 24,
                  background: C.surface,
                  border: `1px solid ${C.border}`,
                  padding: '24px 32px',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                }}
              >
                <div>
                  <div style={{fontFamily: SANS, fontWeight: 600, fontSize: 84, letterSpacing: '-0.04em', color: C.accent, lineHeight: 1}}>{s.k}</div>
                  <div style={{fontFamily: SANS, fontSize: 34, color: C.text, marginTop: 6}}>{s.label}</div>
                </div>
                <div style={{fontFamily: MONO, fontSize: 28, color: C.muted, textAlign: 'right'}}>
                  {s.from}
                  <br />→ <span style={{color: C.text}}>{s.to}</span>
                </div>
              </div>
            </Reveal>
          ))}
        </div>

        {/* generalization + honesty */}
        <div style={{position: 'absolute', left: SAFE_X, right: SAFE_X, top: 860, display: 'flex', gap: 22}}>
          <Reveal delay={150} style={{flex: 1}}>
            <div style={{borderRadius: 20, border: `1px solid ${C.cyan}55`, background: `${C.cyan}0F`, padding: '22px 30px', fontFamily: SANS, fontSize: 36, color: C.text}}>
              <span style={{fontFamily: MONO, fontWeight: 600, color: C.cyan}}>{v4.valTrusted}/25</span> on held-out sites never used for tuning
            </div>
          </Reveal>
          <Reveal delay={162} style={{flex: 1}}>
            <div style={{borderRadius: 20, border: `1px solid ${C.border}`, background: C.surface, padding: '22px 30px', fontFamily: SANS, fontSize: 36, color: C.text}}>
              The last miss reports <span style={{fontFamily: MONO, color: C.warn}}>blocked</span> — never a fake cancel
            </div>
          </Reveal>
        </div>
      </AbsoluteFill>
    </SceneExit>
  );
};
