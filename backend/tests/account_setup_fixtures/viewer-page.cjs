// Replace the external website only. Keep the pinned CLI, Chromium, display,
// input, browser storage and OS credential vault in the actual sign-in path.
const fs = require('node:fs');
const fault = process.env.FIXTURE_FAULT_FILE;
const failure = fault && fs.existsSync(fault) ? fs.readFileSync(fault, 'utf8') : '';
if (failure === 'vault') {
  process.env.DBUS_SESSION_BUS_ADDRESS = 'unix:path=' + fault + '.absent';
}
if (failure === 'browser' && process.argv.includes('login-browser')) {
  const fsPromises = require('node:fs/promises');
  const access = fsPromises.access;
  fsPromises.access = async (path, ...args) => {
    if (typeof path === 'string' && /\/(?:chrome|google-chrome(?:-stable)?|microsoft-edge(?:-stable)?|brave-browser(?:-stable)?|chromium(?:-browser)?)$/i.test(path)) {
      throw Object.assign(new Error('Browser executable absent in fixture'), {code: 'ENOENT'});
    }
    return access(path, ...args);
  };
  require('node:module').syncBuiltinESMExports();
}

if (process.argv.includes('login-browser')) {
  const { chromium } = require(require.resolve('playwright-core', { paths: [process.cwd()] }));
  const launch = chromium.launchPersistentContext.bind(chromium);
  chromium.launchPersistentContext = async (...args) => {
    const browser = await launch(...args);
    const refreshToken = process.env.FIXTURE_OWNER === 'second' ? 'synthetic-second-refresh' : 'synthetic-refresh';
    await browser.route('**/*', route => {
      if (route.request().url() !== 'https://giftful.com/login') return route.abort();
      return route.fulfill({ contentType: 'text/html', body: `
        <button style="position:fixed;inset:0" autofocus onclick='localStorage.setItem("refreshToken", JSON.stringify({id:17, token:"${refreshToken}"}))'>
          Confirm synthetic sign-in
        </button>` });
    });
    if (process.env.FIXTURE_DESKTOP === '1') {
      const confirm = page => page.getByRole('button', {name: 'Confirm synthetic sign-in'})
        .click({ timeout: 30000 }).catch(() => {});
      browser.pages().forEach(confirm);
      browser.on('page', confirm);
    }
    return browser;
  };
}
