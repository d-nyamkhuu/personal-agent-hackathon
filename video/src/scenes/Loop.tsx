import React from 'react';
import {AbsoluteFill, interpolate, useCurrentFrame} from 'remotion';
import {ArrowRight} from 'lucide-react';
import {C, CLAMP, EASE, MONO, SAFE_X, SANS} from '../theme';
import {Reveal, SceneExit, Words, enter} from '../components/motion';
import {Eyebrow} from '../components/ui';
import bench from '../data/bench.json';

const V_AT = [100, 220, 340, 460, 580];
const versions = bench.versions;
const sites = bench.sites;

const COLS = 10;
const TILE = 82;
const GAP = 10;

const versionIndexAt = (frame: number, offset = 0) => {
  let k = -1;
  V_AT.forEach((at, i) => {
    if (frame >= at + offset) k = i;
  });
  return k;
};

const Tile: React.FC<{i: number; num: number; pass: boolean[]}> = ({i, num, pass}) => {
  const frame = useCurrentFrame();
  const k = versionIndexAt(frame, i);
  const ok = k >= 0 ? pass[k] : null;
  const prevOk = k > 0 ? pass[k - 1] : null;
  const changedAt = k >= 0 ? V_AT[k] + i : 0;
  const changed = k >= 0 && (k === 0 || ok !== prevOk);
  const bump = changed ? interpolate(frame - changedAt, [0, 4, 12], [0, 1, 0], CLAMP) : 0;
  const e = enter(frame, 20 + Math.floor(i / COLS) * 3 + (i % COLS), 20);
  const color = ok === null ? C.muted : ok ? C.accent : C.danger;
  return (
    <div
      style={{
        width: TILE,
        height: TILE,
        borderRadius: 14,
        background: ok === null ? C.surface : `${color}${ok ? '2E' : '1F'}`,
        border: `1.5px solid ${ok === null ? C.border : `${color}${ok ? 'AA' : '55'}`}`,
        boxShadow: ok ? `0 0 ${10 + bump * 30}px ${C.accent}${bump > 0.05 ? '99' : '33'}` : undefined,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        fontFamily: MONO,
        fontSize: 26,
        fontWeight: 500,
        color: ok === null ? C.muted : ok ? '#C9F7D8' : '#F7A9B8',
        scale: String(1 + 0.18 * bump),
        opacity: e.opacity,
        translate: `0px ${e.y}px`,
        filter: `blur(${e.blur}px)`,
      }}
    >
      {String(num).padStart(2, '0')}
    </div>
  );
};

const STEPS = ['Run 50 sites', 'Trace in TraceRoot', 'Distill a lesson', 'Ship next version'];

export const Loop: React.FC = () => {
  const frame = useCurrentFrame();
  const k = versionIndexAt(frame);
  const cur = k >= 0 ? versions[k] : null;
  const prevTrusted = k > 0 ? versions[k - 1].trusted : 0;
  const count = cur ? interpolate(frame, [V_AT[k], V_AT[k] + 36], [prevTrusted, cur.trusted], {...CLAMP, easing: EASE.snappy}) : 0;
  const stepHi = Math.floor(((frame - 40) / 30) % 4);
  const labelE = cur ? enter(frame, V_AT[k], 24) : {opacity: 0, y: 0, blur: 0};

  return (
    <SceneExit>
      <AbsoluteFill>
        <div style={{position: 'absolute', left: SAFE_X, top: 96}}>
          <Reveal>
            <Eyebrow>Trace-driven self-improvement</Eyebrow>
          </Reveal>
          <Words
            text="Every failure becomes a lesson."
            delay={6}
            stagger={3}
            style={{fontFamily: SANS, fontWeight: 600, fontSize: 84, letterSpacing: '-0.04em', color: C.text, marginTop: 16}}
          />
        </div>

        {/* loop chain */}
        <div style={{position: 'absolute', left: SAFE_X, top: 268, display: 'flex', alignItems: 'center', gap: 16}}>
          {STEPS.map((s, i) => {
            const hi = frame > 40 && stepHi === i;
            return (
              <Reveal key={s} delay={24 + i * 5} style={{display: 'flex', alignItems: 'center', gap: 16}}>
                <div
                  style={{
                    padding: '12px 22px',
                    borderRadius: 99,
                    fontFamily: SANS,
                    fontWeight: 500,
                    fontSize: 30,
                    color: hi ? C.bg : C.text,
                    background: hi ? C.accent : C.surface,
                    border: `1px solid ${hi ? C.accent : C.border}`,
                    boxShadow: hi ? `0 0 30px ${C.accent}66` : undefined,
                  }}
                >
                  {s}
                </div>
                {i < STEPS.length - 1 ? <ArrowRight size={28} color={C.muted} /> : null}
              </Reveal>
            );
          })}
        </div>

        {/* 50-site grid */}
        <div
          style={{
            position: 'absolute',
            left: SAFE_X,
            top: 390,
            display: 'grid',
            gridTemplateColumns: `repeat(${COLS}, ${TILE}px)`,
            gap: GAP,
          }}
        >
          {sites.map((s, i) => (
            <Tile key={s.num} i={i} num={s.num} pass={s.pass} />
          ))}
        </div>

        {/* right column: version + counter + bars */}
        <div style={{position: 'absolute', left: 1180, right: SAFE_X, top: 380}}>
          <div style={{opacity: labelE.opacity, translate: `0px ${labelE.y}px`, filter: `blur(${labelE.blur}px)`}}>
            <div style={{fontFamily: MONO, fontSize: 34, color: C.accent, fontWeight: 500}}>{cur ? cur.id : ''}</div>
            <div style={{fontFamily: SANS, fontSize: 34, fontWeight: 500, color: C.text, marginTop: 6, height: 92, lineHeight: 1.2}}>
              {cur ? (k === 0 ? cur.lesson : `+ ${cur.lesson}`) : ''}
            </div>
          </div>
          <div style={{display: 'flex', alignItems: 'baseline', gap: 16, marginTop: 4}}>
            <span style={{fontFamily: SANS, fontWeight: 600, fontSize: 150, letterSpacing: '-0.05em', color: C.text, fontVariantNumeric: 'tabular-nums', lineHeight: 1}}>
              {Math.round(count)}
            </span>
            <span style={{fontFamily: SANS, fontSize: 56, color: C.muted}}>/ 50 trusted</span>
          </div>

          <div style={{display: 'flex', alignItems: 'flex-end', gap: 22, height: 200, marginTop: 20}}>
            {versions.map((v, i) => {
              const p = interpolate(frame, [V_AT[i], V_AT[i] + 30], [0, 1], {...CLAMP, easing: EASE.snappy});
              const active = i === k;
              return (
                <div key={v.id} style={{flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 10}}>
                  <div style={{fontFamily: MONO, fontSize: 24, color: active ? C.accent : C.muted, opacity: p}}>
                    {Math.round((v.trusted / v.total) * 100)}%
                  </div>
                  <div
                    style={{
                      width: '100%',
                      height: (v.trusted / v.total) * 150 * p,
                      borderRadius: 10,
                      background: active ? C.accent : `${C.accent}55`,
                      boxShadow: active ? `0 0 30px ${C.accent}77` : undefined,
                    }}
                  />
                  <div style={{fontFamily: MONO, fontSize: 26, color: active ? C.text : C.muted}}>{v.id}</div>
                </div>
              );
            })}
          </div>
        </div>
      </AbsoluteFill>
    </SceneExit>
  );
};
