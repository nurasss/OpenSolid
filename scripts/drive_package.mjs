// Drives the interface of an installed (or unpacked) OpenSolid package: new part, STEP and DXF export.
// Stage "crash" kills the server with the command in OPENSOLID_KILL_COMMAND and waits for the restarted one.
// Windows: node drive_package.mjs cdp <debugging port> <out dir> [new|reopen]
// Linux:   node drive_package.mjs webdriver <tauri-driver URL> <out dir> [new|reopen] <application path>
import { execSync } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const [kind, target, out, stage = 'new', application] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function retry(what, fn, seconds = 120) {
  const end = Date.now() + seconds * 1000;
  let last;
  while (Date.now() < end) {
    try {
      const value = await fn();
      if (value) return value;
    } catch (err) {
      last = err;
    }
    await sleep(300);
  }
  throw new Error(`timed out: ${what}${last ? ` (${last.message})` : ''}`);
}

async function cdp() {
  const page = await retry('debugging port', async () => {
    const list = await (await fetch(`http://127.0.0.1:${target}/json/list`)).json();
    return list.find((t) => t.type === 'page' && t.url.includes('tauri'));
  });
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((ok, bad) => { ws.onopen = ok; ws.onerror = bad; });
  let id = 0;
  const waiting = new Map();
  ws.onmessage = (m) => {
    const data = JSON.parse(m.data);
    waiting.get(data.id)?.(data);
  };
  const send = (method, params = {}) => new Promise((ok, bad) => {
    waiting.set(++id, (d) => (d.error ? bad(new Error(d.error.message)) : ok(d.result)));
    ws.send(JSON.stringify({ id, method, params }));
  });
  return {
    evaluate: async (expression) => {
      const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description ?? r.exceptionDetails.text);
      return r.result.value;
    },
    // Real input: without it Chromium saves only the first download of a page
    gesture: async () => {
      for (const type of ['mousePressed', 'mouseReleased']) {
        await send('Input.dispatchMouseEvent', { type, x: 3, y: 3, button: 'left', clickCount: 1 });
      }
    },
    screenshot: async () => (await send('Page.captureScreenshot')).data,
    close: async () => ws.close(),
  };
}

async function webdriver() {
  const call = async (method, path, body) => {
    const res = await fetch(`${target}${path}`, {
      method, headers: { 'content-type': 'application/json' }, body: body && JSON.stringify(body),
    });
    const json = await res.json();
    if (!res.ok) throw new Error(json.value?.message ?? res.statusText);
    return json.value;
  };
  const session = await retry('WebDriver session', () => call('POST', '/session', {
    capabilities: { alwaysMatch: { 'tauri:options': { application } } },
  }), 60);
  const base = `/session/${session.sessionId}`;
  return {
    evaluate: async (expression) => {
      const r = await call('POST', `${base}/execute/async`, {
        script: `const done = arguments[arguments.length - 1];
                 Promise.resolve().then(() => (${expression})).then((v) => done({ v }), (e) => done({ e: String(e) }));`,
        args: [],
      });
      if (r.e) throw new Error(r.e);
      return r.v;
    },
    gesture: () => call('POST', `${base}/actions`, {
      actions: [{ type: 'pointer', id: 'mouse', actions: [
        { type: 'pointerMove', x: 3, y: 3, duration: 0 }, { type: 'pointerDown', button: 0 }, { type: 'pointerUp', button: 0 },
      ] }],
    }),
    screenshot: () => call('GET', `${base}/screenshot`),
    close: () => call('DELETE', base),
  };
}

const driver = await (kind === 'cdp' ? cdp() : webdriver());
const js = (value) => JSON.stringify(value);
const present = (selector) => retry(selector, () => driver.evaluate(`!!document.querySelector(${js(selector)})`));
const click = async (selector) => {
  // A click on a disabled button does nothing: wait until it can be pressed
  await retry(selector, () => driver.evaluate(`document.querySelector(${js(selector)})?.disabled === false
    || (!!document.querySelector(${js(selector)}) && !('disabled' in document.querySelector(${js(selector)})))`));
  await driver.evaluate(
    `document.querySelector(${js(selector)}).dispatchEvent(new MouseEvent('click', { bubbles: true }))`,
  );
  await sleep(500);
};
const clickText = async (text) => {
  const find = `[...document.querySelectorAll('button')].find((b) => b.textContent.trim() === ${js(text)})`;
  await retry(`button ${text}`, () => driver.evaluate(`!!${find}`));
  await driver.evaluate(`${find}.click()`);
  await sleep(500);
};
const text = (selector) => driver.evaluate(`document.querySelector(${js(selector)})?.textContent ?? null`);
const command = async (value) => {
  await present('[data-testid="cmd-input"]');
  await driver.gesture();
  await driver.evaluate(`(() => {
    const input = document.querySelector('[data-testid="cmd-input"]');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, ${js(value)});
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
  await sleep(300);
  await driver.evaluate(`(() => {
    const input = document.querySelector('[data-testid="cmd-input"]');
    if (input.form) input.form.requestSubmit();
    else input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true }));
  })()`);
  await sleep(1500);
};
const shot = async (name) => writeFileSync(join(out, name), Buffer.from(await driver.screenshot(), 'base64'));

try {
  await present('[data-testid="cmd-input"]');
  const report = {
    page: await driver.evaluate('location.href'),
    api: await driver.evaluate('window.__OPENSOLID_API__'),
    health: await driver.evaluate("fetch(window.__OPENSOLID_API__ + '/healthz').then((r) => r.json())"),
  };
  if (stage === 'new') {
    await click('[data-testid="new-empty-project-btn"]');
    await click('[data-testid="empty-start-sketch-btn"]');
    await clickText('L-Polygon');
    await click('[data-testid="sketch-extrude-btn"]');
    report.volume = await retry('volume', () => text('[data-testid="volume-value"]'));
    await command('step');
    await click('[data-face$=":face:top"]');
    await command('dxf');
    await sleep(3000);
    report.status = await driver.evaluate('document.querySelector("footer")?.textContent ?? null');
  } else if (stage === 'crash') {
    execSync(process.env.OPENSOLID_KILL_COMMAND);
    const answers = () => driver.evaluate("fetch(window.__OPENSOLID_API__ + '/healthz').then((r) => r.ok, () => false)");
    await retry('server is down', async () => !(await answers()), 20);
    report.restarted = await retry('server is back', answers, 60);
    report.after = await driver.evaluate("fetch(window.__OPENSOLID_API__ + '/healthz').then((r) => r.json())");
  } else {
    report.volume = await retry('volume', () => text('[data-testid="volume-value"]')).catch(() => null);
    report.body = (await text('body')).slice(0, 600);
  }
  await shot(`${stage}.png`);
  report.alert = await text('[role="alert"]');
  writeFileSync(join(out, `${stage}.json`), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report));
} catch (err) {
  await shot(`${stage}-failed.png`).catch(() => {});
  console.log((await text('body').catch(() => ''))?.slice(0, 800));
  console.error(err.message);
  process.exitCode = 1;
} finally {
  if (kind !== 'cdp') await driver.close().catch(() => {});
  else await driver.close();
}
