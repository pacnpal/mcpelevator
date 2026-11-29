// The serving process and each setup action use the same synthetic account store.
const fs = require('node:fs');
const path = require('node:path');
const store = path.join(__dirname, process.env.LISTS_PROFILE + '.json');
if (process.env.FIXTURE_ERROR) {
  console.error(process.env.FIXTURE_ERROR, 'PRIVATE-UPSTREAM-DATA');
  process.exit(1);
}
switch (process.argv[2]) {
  case 'status':
    console.log(JSON.stringify({authenticated: fs.existsSync(store), validated: fs.existsSync(store)}));
    break;
  case 'login-browser':
    if (process.env.FIXTURE_LOGIN_MARKER) {
      const marker = process.env.FIXTURE_LOGIN_MARKER;
      fs.writeFileSync(marker, '');
      const deadline = Date.now() + 2000;
      while (fs.existsSync(marker) && Date.now() < deadline)
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 10);
    }
    fs.writeFileSync(store, '["Fixture owner list"]');
    break;
  case 'logout':
    fs.rmSync(store, {force: true});
    break;
  default:
    console.log(fs.readFileSync(store, 'utf8'));
}
