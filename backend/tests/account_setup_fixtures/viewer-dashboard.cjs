const { chromium } = require(require.resolve('playwright-core', { paths: [process.cwd()] }));
const assert = require('node:assert/strict');

function listeners() {
  if (process.platform !== 'linux') return [];
  const fs = require('node:fs');
  return ['/proc/net/tcp', '/proc/net/tcp6'].filter(path => fs.existsSync(path))
    .flatMap(path => fs.readFileSync(path, 'utf8').trim().split('\n').slice(1))
    .map(line => line.trim().split(/\s+/)).filter(fields => fields[3] === '0A')
    .map(fields => fields[1]).sort();
}

async function exercise() {
  const browser = await chromium.launch({ executablePath: process.env.GIFTFUL_BROWSER_EXECUTABLE || (process.platform === 'darwin'
    ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : '/usr/bin/chromium') });
  try {
    const page = await browser.newPage();
    const serverPath = '/server/' + process.argv[3];
    await page.goto(process.argv[2] + '/login?next=' + encodeURIComponent(serverPath));
    await page.getByLabel('Admin token').fill(require('node:fs').readFileSync(0, 'utf8'));
    await page.getByRole('button', {name: 'Sign in', exact: true}).click();
    await page.waitForURL(process.argv[2] + serverPath);
    if (process.argv[4] === 'desktop') {
      await page.getByRole('button', {name: 'Sign in', exact: true}).click();
      await page.getByText('signed in', {exact: true}).waitFor({timeout: 30000});
      return;
    }
    const before = listeners();
    const isViewer = method => response =>
      response.url().endsWith('/account-setup/viewer') && response.request().method() === method;
    const opened = page.waitForResponse(isViewer('POST'));
    await page.getByRole('button', {name: 'Sign in here', exact: true}).click();
    const {attempt} = await (await opened).json();
    assert.ok(attempt, 'opening must return an attempt');
    const viewer = page.getByRole('button', {name: 'Interact with private browser'});
    await viewer.waitFor();
    const reconnected = page.waitForResponse(isViewer('GET'));
    await page.reload();
    await viewer.waitFor();
    assert.equal((await (await reconnected).json()).attempt, attempt, 'reload must reconnect to the same attempt');
    assert.deepEqual(listeners(), before, 'viewer opened a TCP listener');
    const done = page.getByRole('status').filter({hasText: /^signed in$/});
    for (let i = 0; i < 30 && !(await done.isVisible()); i++) {
      if (await viewer.isVisible()) {
        try {
          const bounds = await viewer.boundingBox({timeout: 1500});
          if (bounds) await viewer.click({
            position: {x: bounds.width / 3, y: bounds.height / 3}, timeout: 1500
          });
        } catch (error) {
          // The signed-in receipt replaces the frame while Playwright is preparing a click.
          if (error.name === 'TimeoutError' && await done.isVisible()) return;
          throw error;
        }
      }
      await page.waitForTimeout(500);
    }
    if (!await done.isVisible()) {
      const status = await page.getByRole('status').allTextContents();
      throw new Error('Private sign-in did not finish: ' + status.join(' '));
    }
  } finally {
    await browser.close();
  }
}
exercise().catch(error => { console.error(error); process.exitCode = 1; });
