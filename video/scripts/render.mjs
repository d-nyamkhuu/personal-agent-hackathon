// Full render without Remotion's compositor (system glibc too old):
// Chrome renders JPEG frames -> system ffmpeg stitches. node scripts/render.mjs
import path from 'node:path';
import fs from 'node:fs';
import {bundle} from '@remotion/bundler';
import {renderFrames, selectComposition} from '@remotion/renderer';

const outDir = path.resolve('out/frames');
fs.rmSync(outDir, {recursive: true, force: true});
fs.mkdirSync(outDir, {recursive: true});
const serveUrl = await bundle({entryPoint: path.resolve('src/index.ts')});
const composition = await selectComposition({serveUrl, id: 'CancelGuardDemo'});
let last = 0;
await renderFrames({
  composition,
  serveUrl,
  outputDir: outDir,
  imageFormat: 'jpeg',
  jpegQuality: 90,
  scale: Number(process.env.SCALE ?? 1),
  concurrency: Number(process.env.CONCURRENCY ?? 8),
  onFrameUpdate: (n) => {
    if (n - last >= 150) {
      last = n;
      console.log(`frames ${n}/${composition.durationInFrames}`);
    }
  },
  onStart: () => console.log('render started'),
});
console.log('frames done');
