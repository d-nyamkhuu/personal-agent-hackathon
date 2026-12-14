import React from 'react';
import {interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import {C, CLAMP, SANS, SPRING} from '../theme';
import {Logo} from './ui';

export type Msg = {
  at: number;
  me?: boolean;
  /** frames of typing indicator shown before the bubble (agent only) */
  typing?: number;
  text: React.ReactNode;
};

const TypingDots: React.FC<{start: number}> = ({start}) => {
  const frame = useCurrentFrame();
  return (
    <div style={{display: 'flex', gap: 7, padding: '20px 22px'}}>
      {[0, 1, 2].map((i) => {
        const t = (frame - start - i * 4) / 6;
        const o = 0.35 + 0.65 * Math.max(0, Math.sin(t));
        return <span key={i} style={{width: 11, height: 11, borderRadius: 99, background: '#9a9aa0', opacity: o}} />;
      })}
    </div>
  );
};

const Bubble: React.FC<{msg: Msg}> = ({msg}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const typingStart = msg.at - (msg.typing ?? 0);
  if (frame < typingStart) return null;
  const isTyping = frame < msg.at;
  const local = frame - (isTyping ? typingStart : msg.at);
  const p = spring({frame: local, fps, config: SPRING.precise});
  // grid-row trick animates height without measuring
  const grow = interpolate(local, [0, 8], [0, 1], CLAMP);
  return (
    <div style={{display: 'grid', gridTemplateRows: `${grow}fr`}}>
      <div style={{minHeight: 0, overflow: 'visible'}}>
        <div
          style={{
            display: 'flex',
            justifyContent: msg.me ? 'flex-end' : 'flex-start',
            paddingTop: 10,
          }}
        >
          <div
            style={{
              maxWidth: '80%',
              background: msg.me ? C.imsg : C.imsgGray,
              color: '#fff',
              borderRadius: 26,
              padding: isTyping ? 0 : '13px 19px',
              fontFamily: SANS,
              fontSize: 23,
              lineHeight: 1.32,
              whiteSpace: 'pre-wrap',
              transformOrigin: msg.me ? 'bottom right' : 'bottom left',
              scale: String(0.85 + 0.15 * p),
              opacity: p,
            }}
          >
            {isTyping ? <TypingDots start={typingStart} /> : msg.text}
          </div>
        </div>
      </div>
    </div>
  );
};

/** iMessage-style phone, 480×1000. */
export const Phone: React.FC<{messages: Msg[]; style?: React.CSSProperties}> = ({messages, style}) => (
  <div
    style={{
      width: 480,
      height: 1000,
      borderRadius: 72,
      padding: 12,
      background: 'linear-gradient(160deg, #2a2d33, #121418 40%, #1d2026)',
      boxShadow: '0 60px 140px rgba(0,0,0,0.75), inset 0 0 0 2px #3a3e46',
      ...style,
    }}
  >
    <div
      style={{
        width: '100%',
        height: '100%',
        borderRadius: 60,
        background: '#000',
        overflow: 'hidden',
        display: 'flex',
        flexDirection: 'column',
        position: 'relative',
      }}
    >
      {/* status bar + dynamic island */}
      <div
        style={{
          height: 58,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '0 38px',
          fontFamily: SANS,
          fontWeight: 600,
          fontSize: 21,
          color: '#fff',
        }}
      >
        <span>16:09</span>
        <span style={{width: 118, height: 34, borderRadius: 99, background: '#0c0c0c', border: '1px solid #1a1a1a'}} />
        <span style={{fontSize: 17, letterSpacing: '0.02em'}}>LTE ▮</span>
      </div>
      {/* contact header */}
      <div
        style={{
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          gap: 8,
          paddingBottom: 14,
          borderBottom: '1px solid #1c1c1e',
          background: 'rgba(22,22,24,0.9)',
        }}
      >
        <div
          style={{
            width: 74,
            height: 74,
            borderRadius: 99,
            background: '#15181d',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
        >
          <Logo size={50} glow={0.4} />
        </div>
        <div
          style={{
            fontFamily: SANS,
            fontSize: 19,
            fontWeight: 500,
            color: '#fff',
            padding: '5px 14px',
            borderRadius: 99,
            background: '#1f1f22',
          }}
        >
          CancelGuard ›
        </div>
      </div>
      {/* thread */}
      <div
        style={{
          flex: 1,
          display: 'flex',
          flexDirection: 'column',
          justifyContent: 'flex-end',
          padding: '0 18px 12px',
          overflow: 'hidden',
        }}
      >
        {messages.map((m, i) => (
          <Bubble key={i} msg={m} />
        ))}
      </div>
      {/* input bar */}
      <div style={{display: 'flex', alignItems: 'center', gap: 12, padding: '10px 18px 30px'}}>
        <div
          style={{
            width: 42,
            height: 42,
            borderRadius: 99,
            background: '#1c1c1e',
            color: '#aaa',
            fontSize: 28,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontFamily: SANS,
          }}
        >
          +
        </div>
        <div
          style={{
            flex: 1,
            height: 44,
            borderRadius: 99,
            border: '1px solid #2c2c2e',
            color: '#5d5d62',
            fontFamily: SANS,
            fontSize: 20,
            display: 'flex',
            alignItems: 'center',
            padding: '0 18px',
          }}
        >
          iMessage
        </div>
      </div>
    </div>
  </div>
);
