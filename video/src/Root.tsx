import React from 'react';
import {Composition} from 'remotion';
import {CancelGuardDemo, TOTAL_FRAMES} from './Video';
import {FPS, H, W} from './theme';

export const RemotionRoot: React.FC = () => (
  <Composition id="CancelGuardDemo" component={CancelGuardDemo} durationInFrames={TOTAL_FRAMES} fps={FPS} width={W} height={H} />
);
