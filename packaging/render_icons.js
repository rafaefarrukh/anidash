// Renders src/anidash/assets/icon.svg into the PNGs and the .ico the app ships.
// Each size is rasterised from the SVG (not downscaled) so 16/24px stay crisp.
// Usage: node packaging/render_icons.js  (needs Playwright's Chromium and python3 with Pillow)
const {chromium} = require('playwright'), fs = require('fs'), path = require('path'), {execFileSync} = require('child_process');
const A = path.join(__dirname, '../src/anidash/assets'), svg = fs.readFileSync(path.join(A, 'icon.svg'), 'utf8');
const ICO = [16, 24, 32, 48, 64, 128, 256], tmp = fs.mkdtempSync('/tmp/anidash-icons-');
(async () => {
  const b = await chromium.launch(), p = await b.newPage();
  const shot = async (s, out) => {
    await p.setViewportSize({width: s, height: s});
    await p.setContent(`<style>*{margin:0}</style>${svg.replace('<svg ', `<svg width="${s}" height="${s}" `)}`);
    await p.screenshot({path: out, omitBackground: true});
  };
  for (const s of ICO) await shot(s, path.join(tmp, `${s}.png`));
  await shot(512, path.join(A, 'icon.png'));
  await shot(64, path.join(A, 'tray.png'));
  await b.close();
  fs.copyFileSync(path.join(A, 'icon.png'), path.join(A, '../web/icon.png'));
  execFileSync('python3', ['-c', `import sys; from PIL import Image
ims=[Image.open(f"${tmp}/{s}.png") for s in ${JSON.stringify(ICO)}]
ims[-1].save(sys.argv[1], sizes=[i.size for i in ims], append_images=ims[:-1])`, path.join(A, 'icon.ico')], {stdio: 'inherit'});
})();
