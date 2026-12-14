import React from 'react';
import {Img, interpolate, spring, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';
import {C, CLAMP, EASE, MONO, SANS, SPRING} from '../theme';
import {enter, exit} from './motion';

/** Uppercase eyebrow label. */
export const Eyebrow: React.FC<{children: React.ReactNode; color?: string; style?: React.CSSProperties}> = ({
  children,
  color = C.accent,
  style,
}) => (
  <div
    style={{
      fontFamily: MONO,
      fontSize: 28,
      fontWeight: 500,
      letterSpacing: '0.12em',
      textTransform: 'uppercase',
      color,
      display: 'flex',
      alignItems: 'center',
      gap: 14,
      ...style,
    }}
  >
    <span style={{width: 10, height: 10, borderRadius: 99, background: color, boxShadow: `0 0 16px ${color}`}} />
    {children}
  </div>
);

/** Lower-third caption pill. Uses local frames: appears at `from`, leaves at `to`. */
export const Caption: React.FC<{
  from: number;
  to: number;
  children: React.ReactNode;
  color?: string;
  style?: React.CSSProperties;
}> = ({from, to, children, color = C.accent, style}) => {
  const frame = useCurrentFrame();
  if (frame < from - 1 || frame > to + 1) return null;
  const e = enter(frame, from, 24);
  const x = exit(frame, to);
  return (
    <div
      style={{
        position: 'absolute',
        display: 'flex',
        alignItems: 'center',
        gap: 18,
        padding: '18px 30px 18px 24px',
        borderRadius: 22,
        background: 'rgba(16,20,27,0.82)',
        border: `1px solid ${C.border}`,
        backdropFilter: 'blur(14px)',
        boxShadow: '0 20px 60px rgba(0,0,0,0.45)',
        fontFamily: SANS,
        fontWeight: 500,
        fontSize: 40,
        letterSpacing: '-0.01em',
        color: C.text,
        whiteSpace: 'nowrap',
        opacity: e.opacity * x.opacity,
        translate: `0px ${e.y}px`,
        scale: String(x.scale),
        filter: `blur(${e.blur + x.blur}px)`,
        ...style,
      }}
    >
      <span style={{width: 12, height: 12, borderRadius: 99, background: color, boxShadow: `0 0 18px ${color}`}} />
      {children}
    </div>
  );
};

export const Tint: React.FC<{c: string; children: React.ReactNode}> = ({c, children}) => (
  <span style={{color: c}}>{children}</span>
);

/** CancelGuard shield mark. */
export const Logo: React.FC<{size?: number; glow?: number}> = ({size = 120, glow = 1}) => (
  <svg width={size} height={size} viewBox="0 0 64 64" style={{filter: `drop-shadow(0 0 ${24 * glow}px ${C.cyan}88)`}}>
    <defs>
      <linearGradient id="lg-shield" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stopColor={C.cyan} />
        <stop offset="1" stopColor={C.accent} />
      </linearGradient>
    </defs>
    <path d="M32 4 L56 13 V30 C56 45 46 55 32 60 C18 55 8 45 8 30 V13 Z" fill="url(#lg-shield)" />
    <path d="M21 32 L29 40 L44 24" fill="none" stroke={C.bg} strokeWidth="5.5" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

/** Browser chrome around a 1152×720 media layer, rendered at `width`. */
export const BrowserFrame: React.FC<{
  width: number;
  url: string;
  badge?: string;
  children: React.ReactNode;
  style?: React.CSSProperties;
}> = ({width, url, badge = 'Notte · live session', children, style}) => {
  const frame = useCurrentFrame();
  const mediaH = (width / 1152) * 720;
  const pulse = 0.55 + 0.45 * Math.sin(frame / 6);
  return (
    <div
      style={{
        width,
        borderRadius: 20,
        overflow: 'hidden',
        background: C.surface,
        border: `1px solid ${C.border}`,
        boxShadow: `0 50px 140px rgba(0,0,0,0.7), 0 0 0 1px rgba(255,255,255,0.02), 0 0 120px ${C.cyan}14`,
        ...style,
      }}
    >
      <div style={{height: 56, display: 'flex', alignItems: 'center', padding: '0 20px', gap: 18}}>
        <div style={{display: 'flex', gap: 9}}>
          {['#FF5F57', '#FEBC2E', '#28C840'].map((c) => (
            <span key={c} style={{width: 13, height: 13, borderRadius: 99, background: c, opacity: 0.9}} />
          ))}
        </div>
        <div
          style={{
            flex: 1,
            height: 34,
            borderRadius: 10,
            background: C.bg,
            border: `1px solid ${C.border}`,
            display: 'flex',
            alignItems: 'center',
            padding: '0 14px',
            gap: 10,
            fontFamily: MONO,
            fontSize: 18,
            color: C.muted,
            overflow: 'hidden',
            whiteSpace: 'nowrap',
          }}
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={C.muted} strokeWidth="2.2">
            <rect x="5" y="11" width="14" height="10" rx="2" />
            <path d="M8 11V7a4 4 0 0 1 8 0v4" />
          </svg>
          {url}
        </div>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 10,
            fontFamily: MONO,
            fontSize: 17,
            color: C.accent,
            padding: '6px 12px',
            borderRadius: 99,
            background: `${C.accent}14`,
            border: `1px solid ${C.accent}33`,
          }}
        >
          <span style={{width: 8, height: 8, borderRadius: 99, background: C.accent, opacity: pulse}} />
          {badge}
        </div>
      </div>
      <div style={{position: 'relative', width, height: mediaH, overflow: 'hidden', background: '#fff'}}>
        {children}
      </div>
    </div>
  );
};

export type ZoomKey = {at: number; x: number; y: number; z: number; dur?: number};

/**
 * Camera over a 1152×720 source layer displayed at `width`.
 * Keys move the camera to focus (x,y) in source px at zoom z, with dramatic easing.
 */
export const ZoomLayer: React.FC<{width: number; keys: ZoomKey[]; children: React.ReactNode}> = ({
  width,
  keys,
  children,
}) => {
  const frame = useCurrentFrame();
  let cur = {x: 576, y: 360, z: 1};
  for (const k of keys) {
    const d = k.dur ?? 22;
    if (frame < k.at) break;
    const p = interpolate(frame, [k.at, k.at + d], [0, 1], {...CLAMP, easing: EASE.dramatic});
    cur = {x: cur.x + (k.x - cur.x) * p, y: cur.y + (k.y - cur.y) * p, z: cur.z + (k.z - cur.z) * p};
  }
  const s = width / 1152;
  const Wd = width;
  const Hd = 720 * s;
  const k = cur.z * s;
  let tx = Wd / 2 - cur.x * k;
  let ty = Hd / 2 - cur.y * k;
  tx = Math.min(0, Math.max(Wd - 1152 * k, tx));
  ty = Math.min(0, Math.max(Hd - 720 * k, ty));
  return (
    <div
      style={{
        position: 'absolute',
        left: 0,
        top: 0,
        width: 1152,
        height: 720,
        transformOrigin: '0 0',
        translate: `${tx}px ${ty}px`,
        scale: String(k),
      }}
    >
      {children}
    </div>
  );
};

/** Highlight ring in source coordinates (inside a ZoomLayer). */
export const Ring: React.FC<{
  x: number;
  y: number;
  w: number;
  h: number;
  from: number;
  to?: number;
  color?: string;
  radius?: number;
}> = ({x, y, w, h, from, to = 99999, color = C.accent, radius = 10}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  if (frame < from) return null;
  const p = spring({frame: frame - from, fps, config: SPRING.precise});
  const out = interpolate(frame, [to - 8, to], [1, 0], CLAMP);
  const pulse = 0.5 + 0.5 * Math.sin((frame - from) / 5);
  const pad = 8 + (1 - p) * 30;
  return (
    <div
      style={{
        position: 'absolute',
        left: x - pad,
        top: y - pad,
        width: w + pad * 2,
        height: h + pad * 2,
        borderRadius: radius + pad / 2,
        border: `3px solid ${color}`,
        boxShadow: `0 0 ${18 + pulse * 18}px ${color}, inset 0 0 ${10 + pulse * 10}px ${color}55`,
        opacity: p * out,
      }}
    />
  );
};

/**
 * Plays a pre-extracted JPEG sequence (public/frames/<dir>/0000.jpg…) frame-accurately.
 * Used instead of <OffthreadVideo> so rendering needs no compositor/video decoding.
 */
export const FrameSeq: React.FC<{dir: string; count: number; trimBefore?: number}> = ({dir, count, trimBefore = 0}) => {
  const frame = useCurrentFrame();
  const i = Math.min(count - 1, Math.max(0, frame + trimBefore));
  return <Img src={staticFile(`frames/${dir}/${String(i).padStart(4, '0')}.jpg`)} style={{width: 1152, height: 720}} />;
};
