// Replace the external website only. Keep the pinned CLI, Chromium, display,
// input, browser storage and OS credential vault in the actual sign-in path.
if (process.argv.includes('login-browser')) {
  const { chromium } = require(require.resolve('playwright-core', { paths: [process.cwd()] }));
  const launch = chromium.launchPersistentContext.bind(chromium);
  chromium.launchPersistentContext = async (...args) => {
    const browser = await launch(...args);
    await browser.route('**/*', route => {
      if (route.request().url() !== 'https://giftful.com/login') return route.abort();
      return route.fulfill({ contentType: 'text/html', body: `
        <button style="position:fixed;inset:0" autofocus onclick='localStorage.setItem("refreshToken", JSON.stringify({id:17, token:"synthetic-refresh"}))'>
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
