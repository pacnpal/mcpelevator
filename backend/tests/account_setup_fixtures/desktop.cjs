// The serving process and each setup action use the same synthetic account store.
const fs = require('node:fs');
const path = require('node:path');
const store = path.join(__dirname, process.env.LISTS_PROFILE + '.json');
if (process.env.FIXTURE_ACTION_LOG)
  fs.appendFileSync(process.env.FIXTURE_ACTION_LOG, process.argv.slice(2).join(' ') + '\n');
if (process.env.FIXTURE_ERROR) {
  console.error(process.env.FIXTURE_ERROR, 'PRIVATE-UPSTREAM-DATA');
  process.exit(1);
}
function waitForRelease(marker, timeoutMs = 10000) {
  if (!marker) return;
  fs.writeFileSync(marker, '');
  const deadline = Date.now() + timeoutMs;
  while (fs.existsSync(marker) && Date.now() < deadline)
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 10);
}
switch (process.argv[2]) {
  case 'build':
    waitForRelease(process.env.FIXTURE_BUILD_MARKER, 60000);
    break;
  case 'status':
    waitForRelease(process.env.FIXTURE_VERIFY_MARKER);
    if (process.env.FIXTURE_STATUS_REJECTED && fs.existsSync(store)) {
      console.error('Giftful rejected the saved session');
      process.exit(1);
    }
    console.log(JSON.stringify({authenticated: fs.existsSync(store), validated: fs.existsSync(store)}));
    break;
  case 'login-browser':
    waitForRelease(process.env.FIXTURE_LOGIN_MARKER);
    fs.writeFileSync(store, JSON.stringify([process.env.FIXTURE_LIST_NAME || 'Fixture owner list']));
    break;
  case 'logout':
    waitForRelease(process.env.FIXTURE_LOGOUT_MARKER);
    if (!process.env.FIXTURE_LOGOUT_RETAINS_SESSION) fs.rmSync(store, {force: true});
    break;
  default:
    console.log(fs.readFileSync(store, 'utf8'));
}
