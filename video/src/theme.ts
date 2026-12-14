import {Easing} from 'remotion';
import {loadFont} from '@remotion/google-fonts/Geist';
import {loadFont as loadMono} from '@remotion/google-fonts/GeistMono';

export const {fontFamily: SANS} = loadFont('normal', {
  weights: ['400', '500', '600'],
  subsets: ['latin'],
});
export const {fontFamily: MONO} = loadMono('normal', {
  weights: ['400', '500', '600'],
  subsets: ['latin'],
});

// See DESIGN.md — keep in sync.
export const C = {
  bg: '#07090D',
  surface: '#10141B',
  surface2: '#161B24',
  border: '#1E2430',
  text: '#EDEFF3',
  muted: '#8A93A6',
  accent: '#22C55E',
  cyan: '#2DD4BF',
  danger: '#F43F5E',
  warn: '#F59E0B',
  imsg: '#0A84FF',
  imsgGray: '#26252A',
} as const;

export const EASE = {
  snappy: Easing.bezier(0.16, 1, 0.3, 1),
  dramatic: Easing.bezier(0.7, 0, 0.3, 1),
  glide: Easing.bezier(0.25, 0.1, 0.25, 1),
};

export const SPRING = {
  precise: {damping: 200, stiffness: 300, mass: 1},
  premium: {damping: 200, stiffness: 80, mass: 2},
  slam: {damping: 15, stiffness: 300, mass: 0.8},
};

export const CLAMP = {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'} as const;

export const FPS = 30;
export const W = 1920;
export const H = 1080;
export const SAFE_X = 140;
