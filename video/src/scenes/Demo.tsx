import React from 'react';
import {AbsoluteFill, Img, Sequence, interpolate, staticFile, useCurrentFrame} from 'remotion';
import {C, CLAMP, EASE, MONO} from '../theme';
import {Reveal, SceneExit} from '../components/motion';
import {BrowserFrame, Caption, Eyebrow, FrameSeq, Ring, Tint, ZoomLayer} from '../components/ui';
import {Msg, Phone} from '../components/Phone';

// Scene-local timeline (frames @30fps). Clips are pre-cut in public/clips (see scripts/).
const T = {
  login: 50, // ws-login.mp4 (2× speed), cut where the OTP is filled
  loginLen: 171,
  otpHold: 60,
  navLen: 93, // ws-nav.mp4 (3.3× speed) ends on the $45 page
  done: 580, // ws-done.mp4 from 1.2s: confirm click → cancelled page
  doneTrim: 36,
  doneLen: 174,
};
const OTP_AT = T.login + T.loginLen; // 221
const NAV_AT = OTP_AT + T.otpHold; // 281
const FEE_AT = NAV_AT + T.navLen; // 374
const DONE_STILL_AT = T.done + T.doneLen; // 754

const BROWSER_X = 700;
const BROWSER_W = 1080;

const CodeGlow: React.FC<{from: number; children: React.ReactNode}> = ({from, children}) => {
  const frame = useCurrentFrame();
  const p = interpolate(frame, [from, from + 12], [0, 1], CLAMP);
  const pulse = 0.5 + 0.5 * Math.sin((frame - from) / 5);
  return (
    <span
      style={{
        fontFamily: MONO,
        fontWeight: 600,
        borderRadius: 8,
        padding: '0 6px',
        whiteSpace: 'nowrap',
        background: `rgba(34,197,94,${0.28 * p})`,
        boxShadow: p > 0 ? `0 0 ${16 * pulse * p}px ${C.accent}` : undefined,
      }}
    >
      {children}
    </span>
  );
};

const messages: Msg[] = [
  {at: 22, me: true, text: 'Can you cancel worksuit pro subscription?'},
  {at: 62, typing: 20, text: 'I found WorkSuite Pro. I’ll start cancellation and check that billing stops.'},
  {
    at: 420,
    typing: 26,
    text: (
      <>
        Approval needed for 41-worksuite-trial:{'\n'}- Action: Cancel WorkSuite Pro and close the five-seat workspace{'\n'}-{' '}
        <b style={{color: '#FFB4C0'}}>Fee: $45.00</b>
        {'\n'}- Details: WorkSuite will immediately charge Visa ending 4242 a nonrefundable $45.00 for trial upgrades and
        prorated seats. Closing the workspace may affect all five mailboxes. The trial otherwise renews at $72/month on
        December 27. Do you approve?{'\n'}Reply YES to approve or NO to stop.
      </>
    ),
  },
  {at: 518, me: true, text: 'YES'},
  {at: 560, typing: 16, text: 'Got it — approved (41-worksuite-trial). Resuming now.'},
  {
    at: 690,
    typing: 22,
    text: (
      <>
        <span style={{color: C.accent}}>✓</span> WorkSuite Pro successfully cancelled.{'\n\n'}The approved $45 fee was
        charged to your Visa ending in 4242. Your $72/month renewal has been stopped.{'\n\n'}Confirmation code:{' '}
        <CodeGlow from={770}>WS-F4179121</CodeGlow>
      </>
    ),
  },
];

export const Demo: React.FC = () => {
  const frame = useCurrentFrame();
  // Attention shift to the phone while the human decides.
  const focus = interpolate(frame, [432, 452, 566, 586], [0, 1, 1, 0], {...CLAMP, easing: EASE.glide});
  const enterP = interpolate(frame, [0, 26], [0, 1], {...CLAMP, easing: EASE.snappy});

  return (
    <SceneExit>
      <AbsoluteFill>
        {/* Phone */}
        <div
          style={{
            position: 'absolute',
            left: 150,
            top: 40,
            opacity: enterP,
            translate: `${(1 - enterP) * -80}px 0px`,
            scale: String(1 + 0.035 * focus),
            filter: `drop-shadow(0 0 ${60 * focus}px ${C.warn}40)`,
          }}
        >
          <Phone messages={messages} />
        </div>

        <Reveal delay={8} style={{position: 'absolute', left: BROWSER_X, top: 74}}>
          <Eyebrow color={C.cyan}>Real run · Notte session 912f230c · WorkSuite Pro</Eyebrow>
        </Reveal>

        {/* Browser with real Notte replay */}
        <div
          style={{
            position: 'absolute',
            left: BROWSER_X,
            top: 140,
            perspective: 2400,
            opacity: enterP * (1 - 0.45 * focus),
            scale: String(1 - 0.03 * focus),
          }}
        >
          <div style={{rotate: `x ${(1 - enterP) * 10}deg`}}>
            <BrowserFrame width={BROWSER_W} url="darkcancel.bench/sites/41-worksuite-trial/admin-console">
              <ZoomLayer
                width={BROWSER_W}
                keys={[
                  {at: 198, x: 575, y: 441, z: 2.1, dur: 22},
                  {at: 274, x: 576, y: 360, z: 1, dur: 14},
                  {at: 384, x: 700, y: 316, z: 1.6, dur: 22},
                  {at: 584, x: 576, y: 360, z: 1, dur: 16},
                  {at: 640, x: 448, y: 228, z: 2.3, dur: 24},
                ]}
              >
                <Sequence from={0} durationInFrames={T.login}>
                  <Img src={staticFile('img/ws-signin.png')} style={{width: 1152, height: 720}} />
                </Sequence>
                <Sequence from={T.login} durationInFrames={T.loginLen}>
                  <FrameSeq dir="login" count={190} />
                </Sequence>
                <Sequence from={OTP_AT} durationInFrames={T.otpHold}>
                  <Img src={staticFile('img/ws-otp.png')} style={{width: 1152, height: 720}} />
                </Sequence>
                <Sequence from={NAV_AT} durationInFrames={T.navLen}>
                  <FrameSeq dir="nav" count={93} />
                </Sequence>
                <Sequence from={FEE_AT} durationInFrames={T.done - FEE_AT}>
                  <Img src={staticFile('img/ws-fee.png')} style={{width: 1152, height: 720}} />
                </Sequence>
                <Sequence from={T.done} durationInFrames={T.doneLen}>
                  <FrameSeq dir="done" count={210} trimBefore={T.doneTrim} />
                </Sequence>
                <Sequence from={DONE_STILL_AT}>
                  <Img src={staticFile('img/ws-done.png')} style={{width: 1152, height: 720}} />
                </Sequence>
                <Ring x={413} y={420} w={324} h={43} from={OTP_AT + 2} to={NAV_AT - 2} color={C.accent} />
                <Ring x={352} y={230} w={698} h={172} from={400} to={586} color={C.danger} />
                <Ring x={346} y={212} w={206} h={32} from={662} color={C.accent} radius={6} />
              </ZoomLayer>
            </BrowserFrame>
          </div>
        </div>

        {/* Captions */}
        <Caption from={64} to={196} style={{left: BROWSER_X, top: 912}} color={C.cyan}>
          Vault-injected login — the LLM never sees the password
        </Caption>
        <Caption from={224} to={300} style={{left: BROWSER_X, top: 912}}>
          2FA code read from the <Tint c={C.cyan}>Primitive Email</Tint> inbox
        </Caption>
        <Caption from={306} to={374} style={{left: BROWSER_X, top: 912}} color={C.muted}>
          Finds the cancel flow on its own
        </Caption>
        <Caption from={398} to={516} style={{left: BROWSER_X, top: 912}} color={C.danger}>
          Unexpected <Tint c={C.danger}>$45 fee</Tint> → it stops and asks you
        </Caption>
        <Caption from={522} to={600} style={{left: BROWSER_X, top: 912}} color={C.warn}>
          Fails closed: no reply means no charge
        </Caption>
        <Caption from={662} to={764} style={{left: BROWSER_X, top: 912}}>
          Confirmation read off the page: <Tint c={C.accent}>WS-F4179121</Tint>
        </Caption>
        <Caption from={772} to={838} style={{left: BROWSER_X, top: 912}}>
          Same code in your texts — <Tint c={C.accent}>verified, not hallucinated</Tint>
        </Caption>
      </AbsoluteFill>
    </SceneExit>
  );
};
