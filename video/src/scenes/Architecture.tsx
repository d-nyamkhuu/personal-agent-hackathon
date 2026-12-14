import React from 'react';
import {AbsoluteFill, interpolate, useCurrentFrame} from 'remotion';
import {Activity, Bot, CircleDollarSign, EyeOff, Globe, Hand, KeyRound, Mail, MessageCircle, ScanSearch} from 'lucide-react';
import {C, CLAMP, EASE, MONO, SAFE_X, SANS} from '../theme';
import {Reveal, SceneExit, Words} from '../components/motion';
import {Eyebrow} from '../components/ui';

type Pt = [number, number];
const bez = (a: Pt, b: Pt, t: number): Pt => {
  const mx = (a[0] + b[0]) / 2;
  const c1: Pt = [mx, a[1]];
  const c2: Pt = [mx, b[1]];
  const u = 1 - t;
  return [
    u * u * u * a[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t * t * t * b[0],
    u * u * u * a[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t * t * t * b[1],
  ];
};
const pathD = (a: Pt, b: Pt) => {
  const mx = (a[0] + b[0]) / 2;
  return `M${a[0]},${a[1]} C${mx},${a[1]} ${mx},${b[1]} ${b[0]},${b[1]}`;
};

const Node: React.FC<{
  x: number;
  y: number;
  w: number;
  h: number;
  icon: React.ReactNode;
  title: string;
  sub: string;
  color: string;
  delay: number;
  lit: number;
}> = ({x, y, w, h, icon, title, sub, color, delay, lit}) => (
  <Reveal delay={delay} style={{position: 'absolute', left: x, top: y}}>
    <div
      style={{
        width: w,
        height: h,
        borderRadius: 22,
        background: C.surface,
        border: `1px solid ${lit > 0.01 ? color : C.border}`,
        boxShadow: `0 24px 70px rgba(0,0,0,0.5), 0 0 ${50 * lit}px ${color}55`,
        display: 'flex',
        alignItems: 'center',
        gap: 22,
        padding: '0 26px',
      }}
    >
      <div
        style={{
          width: 64,
          height: 64,
          borderRadius: 16,
          background: `${color}1A`,
          border: `1px solid ${color}44`,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          color,
          flexShrink: 0,
        }}
      >
        {icon}
      </div>
      <div>
        <div style={{fontFamily: SANS, fontWeight: 600, fontSize: 34, color: C.text, letterSpacing: '-0.02em'}}>{title}</div>
        <div style={{fontFamily: MONO, fontSize: 21, color: C.muted, marginTop: 4}}>{sub}</div>
      </div>
    </div>
  </Reveal>
);

// Layout (px)
const PHOTON = {x: SAFE_X, y: 430, w: 400, h: 130};
const VM = {x: 640, y: 300, w: 560, h: 390};
const AGENT = {x: 700, y: 430, w: 440, h: 130};
const RIGHT_X = 1340;
const RIGHT_W = 440;
const NOTTE = {x: RIGHT_X, y: 290, w: RIGHT_W, h: 120};
const PRIM = {x: RIGHT_X, y: 435, w: RIGHT_W, h: 120};
const TRACE = {x: RIGHT_X, y: 580, w: RIGHT_W, h: 120};

const right = (n: {x: number; y: number; w: number; h: number}): Pt => [n.x + n.w, n.y + n.h / 2];
const left = (n: {x: number; y: number; w: number; h: number}): Pt => [n.x, n.y + n.h / 2];

const EDGES: {a: Pt; b: Pt; start: number; color: string}[] = [
  {a: right(PHOTON), b: left(AGENT), start: 40, color: C.imsg},
  {a: right(AGENT), b: left(NOTTE), start: 70, color: C.cyan},
  {a: right(AGENT), b: left(PRIM), start: 92, color: C.warn},
  {a: right(AGENT), b: left(TRACE), start: 114, color: C.accent},
];

const Packet: React.FC<{a: Pt; b: Pt; start: number; color: string}> = ({a, b, start, color}) => {
  const frame = useCurrentFrame();
  const period = 54;
  const t = frame - start - 18;
  if (t < 0) return null;
  const phase = (t % period) / period;
  const [x, y] = bez(a, b, EASE.glide(phase));
  const o = interpolate(phase, [0, 0.1, 0.85, 1], [0, 1, 1, 0]);
  return (
    <circle cx={x} cy={y} r={7} fill={color} opacity={o} style={{filter: `drop-shadow(0 0 10px ${color})`}} />
  );
};

const GUARDS = [
  {icon: <CircleDollarSign size={30} />, text: '$100 / $200 hard fee caps'},
  {icon: <ScanSearch size={30} />, text: 'Fees checked against page text'},
  {icon: <Hand size={30} />, text: 'Fail-closed YES / NO approval'},
  {icon: <KeyRound size={30} />, text: 'Secrets stay in Notte Vault'},
  {icon: <EyeOff size={30} />, text: 'Redacted traces'},
];

export const Architecture: React.FC = () => {
  const frame = useCurrentFrame();
  const lit = (start: number) => interpolate(frame, [start + 16, start + 26, start + 60, start + 80], [0, 1, 1, 0.35], CLAMP);
  const vmP = interpolate(frame, [20, 44], [0, 1], {...CLAMP, easing: EASE.snappy});
  return (
    <SceneExit>
      <AbsoluteFill>
        <div style={{position: 'absolute', left: SAFE_X, top: 100}}>
          <Reveal>
            <Eyebrow color={C.cyan}>Under the hood</Eyebrow>
          </Reveal>
          <Words
            text="One text. Six layers. Zero secrets in the prompt."
            delay={6}
            stagger={2}
            style={{fontFamily: SANS, fontWeight: 600, fontSize: 64, letterSpacing: '-0.035em', color: C.text, marginTop: 18}}
          />
        </div>

        {/* SmolVM container */}
        <div
          style={{
            position: 'absolute',
            left: VM.x,
            top: VM.y,
            width: VM.w,
            height: VM.h,
            borderRadius: 30,
            border: `2px dashed ${C.cyan}66`,
            background: `${C.cyan}08`,
            opacity: vmP,
            scale: String(0.96 + 0.04 * vmP),
          }}
        >
          <div style={{position: 'absolute', left: 28, top: 22, fontFamily: MONO, fontSize: 22, color: C.cyan, letterSpacing: '0.06em'}}>
            SMOLVM MICROVM · ISOLATED
          </div>
          <div style={{position: 'absolute', left: 28, bottom: 24, fontFamily: MONO, fontSize: 20, color: C.muted}}>
            keys injected via --secret-env
          </div>
        </div>

        <svg width={1920} height={1080} style={{position: 'absolute', inset: 0}}>
          {EDGES.map((e, i) => {
            const p = interpolate(frame, [e.start, e.start + 20], [0, 1], {...CLAMP, easing: EASE.snappy});
            return (
              <g key={i}>
                <path d={pathD(e.a, e.b)} stroke={e.color} strokeOpacity={0.55} strokeWidth={3} fill="none" pathLength={1} strokeDasharray="1 1" strokeDashoffset={1 - p} />
                <Packet {...e} />
              </g>
            );
          })}
        </svg>

        <Node {...PHOTON} icon={<MessageCircle size={34} />} title="Photon" sub="iMessage in / out" color={C.imsg} delay={12} lit={lit(40)} />
        <Node {...AGENT} icon={<Bot size={34} />} title="Codex SDK agent" sub="persistent threads + MCP" color={C.text} delay={30} lit={lit(56) * 0.6} />
        <Node {...NOTTE} icon={<Globe size={32} />} title="Notte + Vault" sub="cloud browser" color={C.cyan} delay={62} lit={lit(70)} />
        <Node {...PRIM} icon={<Mail size={32} />} title="Primitive" sub="email · OTP codes" color={C.warn} delay={84} lit={lit(92)} />
        <Node {...TRACE} icon={<Activity size={32} />} title="TraceRoot" sub="spans · self-learning" color={C.accent} delay={106} lit={lit(114)} />

        {/* Guardrails strip */}
        <div style={{position: 'absolute', left: SAFE_X, right: SAFE_X, top: 790}}>
          <Reveal delay={190}>
            <Eyebrow color={C.accent} style={{fontSize: 24}}>
              Guardrails
            </Eyebrow>
          </Reveal>
          <div style={{display: 'flex', gap: 18, marginTop: 20}}>
            {GUARDS.map((g, i) => (
              <Reveal key={g.text} delay={200 + i * 6} style={{flex: 1}}>
                <div
                  style={{
                    height: 104,
                    borderRadius: 18,
                    background: C.surface,
                    border: `1px solid ${C.border}`,
                    display: 'flex',
                    alignItems: 'center',
                    gap: 14,
                    padding: '0 20px',
                    color: C.accent,
                  }}
                >
                  {g.icon}
                  <span style={{fontFamily: SANS, fontWeight: 500, fontSize: 27, color: C.text, lineHeight: 1.15}}>{g.text}</span>
                </div>
              </Reveal>
            ))}
          </div>
        </div>
      </AbsoluteFill>
    </SceneExit>
  );
};
