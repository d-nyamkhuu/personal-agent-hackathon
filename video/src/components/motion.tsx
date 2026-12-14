import React from 'react';
import {interpolate, useCurrentFrame, useVideoConfig} from 'remotion';
import {CLAMP, EASE} from '../theme';

/** Entrance: opacity + rise + blur clearing (3 properties, DESIGN.md). */
export const enter = (frame: number, delay = 0, dist = 40) => {
  const t = frame - delay;
  return {
    opacity: interpolate(t, [0, 12], [0, 1], CLAMP),
    y: interpolate(t, [0, 15], [dist, 0], {...CLAMP, easing: EASE.snappy}),
    blur: interpolate(t, [0, 12], [8, 0], CLAMP),
  };
};

/** Compound exit ending at `end`: fade, shrink to 0.96, blur to 6px. */
export const exit = (frame: number, end: number) => {
  const t = end - frame;
  return {
    opacity: interpolate(t, [0, 9], [0, 1], CLAMP),
    scale: interpolate(t, [0, 12], [0.96, 1], {...CLAMP, easing: EASE.snappy}),
    blur: interpolate(t, [0, 9], [6, 0], CLAMP),
  };
};

type RevealProps = {
  delay?: number;
  /** Local frame at which the compound exit completes. */
  exitAt?: number;
  dist?: number;
  style?: React.CSSProperties;
  children: React.ReactNode;
};

export const Reveal: React.FC<RevealProps> = ({delay = 0, exitAt, dist = 40, style, children}) => {
  const frame = useCurrentFrame();
  const e = enter(frame, delay, dist);
  const x = exitAt === undefined ? {opacity: 1, scale: 1, blur: 0} : exit(frame, exitAt);
  return (
    <div
      style={{
        ...style,
        opacity: e.opacity * x.opacity,
        translate: `0px ${e.y}px`,
        scale: String(x.scale),
        filter: `blur(${e.blur + x.blur}px)`,
      }}
    >
      {children}
    </div>
  );
};

/** Wraps an entire scene so it leaves with a compound exit over its last frames. */
export const SceneExit: React.FC<{children: React.ReactNode}> = ({children}) => {
  const frame = useCurrentFrame();
  const {durationInFrames} = useVideoConfig();
  const x = exit(frame, durationInFrames);
  return (
    <div
      style={{
        position: 'absolute',
        inset: 0,
        opacity: x.opacity,
        scale: String(x.scale),
        filter: x.blur > 0.01 ? `blur(${x.blur}px)` : undefined,
      }}
    >
      {children}
    </div>
  );
};

type WordsProps = {
  text: string;
  delay?: number;
  stagger?: number;
  exitAt?: number;
  style?: React.CSSProperties;
  /** word (exact token) -> color */
  tint?: Record<string, string>;
};

/** Headline revealed word by word. */
export const Words: React.FC<WordsProps> = ({text, delay = 0, stagger = 3, exitAt, style, tint = {}}) => {
  const frame = useCurrentFrame();
  const words = text.split(' ');
  const x = exitAt === undefined ? {opacity: 1, scale: 1, blur: 0} : exit(frame, exitAt);
  return (
    <div style={{...style, opacity: x.opacity, filter: x.blur ? `blur(${x.blur}px)` : undefined}}>
      {words.map((w, i) => {
        const e = enter(frame, delay + i * stagger, 28);
        return (
          <span
            key={i}
            style={{
              display: 'inline-block',
              whiteSpace: 'pre',
              opacity: e.opacity,
              translate: `0px ${e.y}px`,
              filter: `blur(${e.blur}px)`,
              color: tint[w],
            }}
          >
            {w}
            {i < words.length - 1 ? ' ' : ''}
          </span>
        );
      })}
    </div>
  );
};

/** Count from `from` to `to` between frames [start, start+dur]. */
export const useCount = (from: number, to: number, start: number, dur: number) => {
  const frame = useCurrentFrame();
  return interpolate(frame, [start, start + dur], [from, to], {...CLAMP, easing: EASE.snappy});
};
