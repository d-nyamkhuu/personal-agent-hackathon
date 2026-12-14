import React from 'react';
import {AbsoluteFill, Img, Sequence, staticFile, useCurrentFrame} from 'remotion';
import {C, SAFE_X, SANS} from '../theme';
import {Words, Reveal} from '../components/motion';
import {BrowserFrame, Eyebrow, Ring, ZoomLayer} from '../components/ui';

type Beat = {img: string; label: string; url: string; x: number; y: number; z: number; ring: [number, number, number, number]};

const BEATS: Beat[] = [
  {img: 'gridmeet-offer.png', label: 'Guilt-trip retention offers', url: 'gridmeet.pro/plan/cancel/step-2', x: 662, y: 190, z: 1.55, ring: [270, 88, 785, 204]},
  {img: 'streamvault-renew.png', label: 'Cancel link buried in fine print', url: 'streamvault.plus/account/membership', x: 700, y: 410, z: 1.7, ring: [300, 380, 600, 50]},
  {img: 'ws-fee.png', label: 'Surprise “mandatory” fees', url: 'worksuite.pro/admin/billing/review', x: 700, y: 316, z: 1.45, ring: [352, 230, 698, 172]},
  {img: 'tunnel-credit.png', label: 'Refunds that turn into store credit', url: 'tunnelshield.vpn/billing/cancel', x: 700, y: 292, z: 1.55, ring: [341, 241, 716, 101]},
  {img: 'shieldnet-addon.png', label: 'Add-ons that keep billing', url: 'shieldnet.av/console/licenses', x: 720, y: 548, z: 1.6, ring: [344, 525, 724, 46]},
];

const BEAT = 30;
const MONTAGE_START = 72;

const MontageBeat: React.FC<{beat: Beat; i: number}> = ({beat, i}) => {
  const frame = useCurrentFrame();
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', left: SAFE_X, top: 0, bottom: 0, width: 560, display: 'flex', flexDirection: 'column', justifyContent: 'center', gap: 26}}>
        <Eyebrow color={C.danger}>{`Dark pattern ${i + 1} / 5`}</Eyebrow>
        <div style={{fontFamily: SANS, fontWeight: 600, fontSize: 76, lineHeight: 1.05, letterSpacing: '-0.035em', color: C.text}}>
          {beat.label}
        </div>
      </div>
      <div
        style={{
          position: 'absolute',
          left: 760,
          top: 194,
          perspective: 2200,
        }}
      >
        <div style={{rotate: `y ${-10 + frame * 0.12}deg`, transformStyle: 'preserve-3d'}}>
          <BrowserFrame width={1020} url={beat.url} badge="DarkCancelBench">
            <ZoomLayer width={1020} keys={[{at: 0, x: beat.x, y: beat.y, z: beat.z, dur: BEAT + 6}]}>
              <Img src={staticFile(`img/${beat.img}`)} style={{width: 1152, height: 720}} />
              <Ring x={beat.ring[0]} y={beat.ring[1]} w={beat.ring[2]} h={beat.ring[3]} from={6} color={C.danger} />
            </ZoomLayer>
          </BrowserFrame>
        </div>
      </div>
    </AbsoluteFill>
  );
};

export const Hook: React.FC = () => {
  return (
    <AbsoluteFill>
      <Sequence durationInFrames={MONTAGE_START}>
        <AbsoluteFill style={{justifyContent: 'center', paddingLeft: SAFE_X + 40}}>
          <Words
            text="Cancelling a subscription"
            delay={4}
            exitAt={MONTAGE_START}
            style={{fontFamily: SANS, fontWeight: 600, fontSize: 120, letterSpacing: '-0.04em', color: C.text}}
          />
          <Words
            text="should take one click."
            delay={16}
            exitAt={MONTAGE_START}
            tint={{one: C.accent, 'click.': C.accent}}
            style={{fontFamily: SANS, fontWeight: 600, fontSize: 120, letterSpacing: '-0.04em', color: C.text}}
          />
        </AbsoluteFill>
      </Sequence>
      {BEATS.map((b, i) => (
        <Sequence key={b.img} from={MONTAGE_START + i * BEAT} durationInFrames={BEAT}>
          <MontageBeat beat={b} i={i} />
        </Sequence>
      ))}
      <Sequence from={MONTAGE_START + BEATS.length * BEAT}>
        <AbsoluteFill style={{justifyContent: 'center', alignItems: 'center'}}>
          <Reveal delay={0} exitAt={45 + 30} dist={30}>
            <Words
              text="Instead, every cancel flow is a gauntlet."
              delay={0}
              stagger={2}
              tint={{'gauntlet.': C.danger}}
              style={{fontFamily: SANS, fontWeight: 600, fontSize: 96, letterSpacing: '-0.04em', color: C.text, textAlign: 'center'}}
            />
          </Reveal>
        </AbsoluteFill>
      </Sequence>
    </AbsoluteFill>
  );
};
