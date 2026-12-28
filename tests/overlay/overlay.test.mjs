/**
 * The Nextcloud app's sphere player (nextcloud-app/src/overlay.ts) in headless Chrome.
 *
 * The page's buttons and keys are real. The sphere, Nextcloud's helpers and the
 * server's answers are stand-ins, and so is the <video>, so its state can be
 * put where a slow or broken connection leaves it.
 *
 * Run by tests/test_overlay.py, or with: node --test tests/overlay/overlay.test.mjs
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';

const app = fileURLToPath(new URL('../../nextcloud-app/', import.meta.url));
const esbuild = createRequire(join(app, 'package.json'))('esbuild');

const stand = {
  '@nextcloud/auth': 'export const getRequestToken = () => "token";',
  '@nextcloud/initial-state': 'export const loadState = (app, key, fallback) => fallback;',
  '@nextcloud/router': 'export const generateUrl = (path) => path;',
  './sphere': `export class SphereView {
    static async create() { return new SphereView(); }
    direction = { longitude: 0, latitude: 0, fov: 75 };
    look() {} attachVideo() {} redraw() {} setShutter() {} setMotion() {} setSteady() {} setLocked() {} destroy() {}
    async upgrade() { return true; }
  }`,
};

/** Runs in the page, before the player's own code. */
function setUp() {
  window.requests = [];
  window.answer = {
    sphere: true, etag: 'e', video: true, videoEtag: 'v', canSetView: true, trim: null, copy: null,
    view: { longitude: 0, latitude: 0, fov: null, chosen: false },
  };
  window.trimStatus = 200;
  window.fetch = async (url, options = {}) => {
    const method = options.method ?? 'GET';
    if (method !== 'GET') window.requests.push([method, url, options.body ? JSON.parse(options.body) : null]);
    if (url.endsWith('/info')) {
      window.asked = (window.asked ?? 0) + 1;
      return new Response(JSON.stringify(window.answer));
    }
    if (url.endsWith('/trim')) return new Response(JSON.stringify(window.trimStatus === 200 ? {} : { error: 'disk full' }), { status: window.trimStatus });
    return new Response('{}', { status: 404 });
  };
  const create = document.createElement.bind(document);
  document.createElement = (tag, options) => {
    const element = create(tag, options);
    if (tag !== 'video') return element;
    const state = { duration: NaN, currentTime: 0, paused: true, readyState: 0, ended: false, seeking: false, error: null };
    for (const name of Object.keys(state)) {
      Object.defineProperty(element, name, {
        get: () => state[name],
        set: (value) => { state[name] = value; if (name === 'currentTime') element.fire('seeked'); },
      });
    }
    Object.defineProperty(element, 'src', { set: () => {} });
    element.state = state;
    element.fire = (type) => element.dispatchEvent(new Event(type));
    element.load = () => {};
    element.starts = () => Promise.resolve();
    element.play = () => { state.paused = false; element.fire('play'); return element.starts(); };
    element.pause = () => { if (!state.paused) { state.paused = true; element.fire('pause'); } };
    /** The clip arrives: 300 frames at 29.97 fps, about 10 s, or as many as asked for. */
    element.arrive = (frames = 300) => {
      Object.assign(state, { duration: frames * 1001 / 30000, readyState: 4 });
      for (const type of ['loadedmetadata', 'durationchange', 'loadeddata', 'canplay']) element.fire(type);
    };
    window.video = element;
    return element;
  };
  window.settle = (ms = 20) => new Promise((done) => { setTimeout(done, ms); });
  window.button = (label) => [...document.querySelectorAll('.golblick-sphere button')]
    .find((b) => b.title === label || b.textContent.trim() === label);
  window.press = (key, target = document.querySelector('.golblick-sphere')) => target
    .dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
  window.screen_ = () => document.querySelector('.golblick-sphere')?.innerText ?? '';
  window.frame = (n) => (n + 0.5) * 1001 / 30000;
  window.show = async (extra = {}) => {
    Object.assign(window.answer, extra);
    await overlay.openSphere(1, 'e', 'clip', true);
  };
}

let chrome;
let profile;
let socket;
let bundle;
let last = 0;
const replies = new Map();

const send = (method, params = {}, sessionId = undefined) => new Promise((resolve, reject) => {
  replies.set(++last, (reply) => (reply.error ? reject(new Error(reply.error.message)) : resolve(reply.result)));
  socket.send(JSON.stringify({ id: last, method, params, sessionId }));
});

/** Runs `script` in a new page with the player loaded, and returns what it returns. */
async function inPage(script) {
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  const run = async (expression) => {
    const { result, exceptionDetails } = await send('Runtime.evaluate',
      { expression, awaitPromise: true, returnByValue: true, userGesture: true }, sessionId);
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
    return result.value;
  };
  try {
    await run(`(${setUp})()`);
    await run(`${bundle}; window.overlay = overlay; undefined`);
    return await run(`(${script})()`);
  } finally {
    await send('Target.closeTarget', { targetId });
  }
}

before(async () => {
  const built = await esbuild.build({
    entryPoints: [join(app, 'src/overlay.ts')], bundle: true, write: false, format: 'iife', globalName: 'overlay',
    plugins: [{
      name: 'stand-ins',
      setup(build) {
        build.onResolve({ filter: /./ }, ({ path }) => (path in stand ? { path, namespace: 'stand-in' } : undefined));
        build.onLoad({ filter: /./, namespace: 'stand-in' }, ({ path }) => ({ contents: stand[path] }));
      },
    }],
  });
  bundle = built.outputFiles[0].text;
  // A home of its own, and no display or session bus: nothing reaches the desktop it runs on.
  profile = mkdtempSync(join(tmpdir(), 'golblick-chrome-'));
  const env = { PATH: process.env.PATH, HOME: profile };
  chrome = spawn(process.env.CHROME ?? 'google-chrome', ['--headless=new', '--mute-audio', '--no-first-run',
    '--password-store=basic', '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank'],
  { env, stdio: ['ignore', 'ignore', 'pipe'] });
  const address = await new Promise((resolve, reject) => {
    let said = '';
    chrome.stderr.on('data', (data) => {
      said += data;
      const found = /ws:\/\/\S+/.exec(said);
      if (found) resolve(found[0]);
    });
    chrome.on('exit', () => reject(new Error(`Chrome didn't start: ${said}`)));
  });
  socket = new WebSocket(address);
  socket.onmessage = ({ data }) => {
    const reply = JSON.parse(data);
    replies.get(reply.id)?.(reply);
    replies.delete(reply.id);
  };
  await new Promise((resolve) => { socket.onopen = resolve; });
});

after(async () => {
  if (chrome && chrome.exitCode === null) {
    const gone = new Promise((resolve) => { chrome.on('exit', resolve); });
    if (socket) void send('Browser.close');   // its helpers finish writing first
    else chrome.kill();
    await gone;
  }
  socket?.close();
  if (profile) rmSync(profile, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
});

test('a trim is saved, in the clip\'s time', async () => {
  const requests = await inPage(async () => {
    await show();
    video.arrive();
    button('Trim').click();
    video.currentTime = frame(30);
    press('i');
    video.currentTime = frame(89);
    press('o');
    press('Enter');
    await settle();
    return window.requests;
  });
  assert.equal(requests.length, 1);
  const [method, url, { start, end }] = requests[0];
  assert.deepEqual([method, url], ['PUT', '/apps/golblick/sphere/1/trim']);
  assert.ok(Math.abs(start - 1.001) < 1e-6 && Math.abs(end - 3.003) < 1e-6, `${start} to ${end}`);
});

test('saving a trim nobody changed sends nothing, on a copy cut to it too', async () => {
  const trim = { start: 1.001, end: 3.003 };
  for (const [copy, frames] of [[null, 300], [trim, 60]]) {
    const requests = await inPage(`async () => {
      await show({ trim: ${JSON.stringify(trim)}, copy: ${JSON.stringify(copy)} });
      video.arrive(${frames});
      button('Trim').click();
      press('Enter');
      await settle();
      return window.requests;
    }`);
    assert.deepEqual(requests, [], `copy ${JSON.stringify(copy)}`);
  }
});

test('"Play entire video" clears the trim of a copy cut to it', async () => {
  const [offered, keeps, requests, said] = await inPage(async () => {
    await show({ trim: { start: 1.001, end: 3.003 }, copy: { start: 1.001, end: 3.003 } });
    video.arrive(60);
    button('Trim').click();
    const whole = button('Play entire video');
    const can = !whole.disabled;
    whole.click();
    const label = screen_();
    press('Enter');
    await settle();
    return [can, label, window.requests, screen_()];
  });
  assert.ok(offered);
  assert.match(keeps, /Keeps the entire video/);
  assert.deepEqual(requests, [['DELETE', '/apps/golblick/sphere/1/trim', null]]);
  assert.match(said, /the whole video will play once its stitched copy has been made again/);
});

test('widening the trim to all of a cut copy keeps the part the copy holds', async () => {
  const requests = await inPage(async () => {
    await show({ trim: { start: 1.5015, end: 3.003 }, copy: { start: 1.001, end: 3.003 } });
    video.arrive(60);
    button('Trim').click();
    video.currentTime = frame(0);
    press('i');
    press('Enter');
    await settle();
    return window.requests;
  });
  assert.equal(requests.length, 1);
  assert.equal(requests[0][0], 'PUT');
  assert.ok(Math.abs(requests[0][2].start - 1.001) < 1e-6 && Math.abs(requests[0][2].end - 3.003) < 1e-6);
});

test('a clip can\'t be trimmed before it has loaded', async () => {
  const [early, requests, later] = await inPage(async () => {
    await show({ trim: { start: 1.001, end: 3.003 } });
    button('Trim').click();
    const text = screen_();
    press('Enter');
    await settle();
    const sent = [...window.requests];
    video.arrive();
    button('Trim').click();
    return [text, sent, screen_()];
  });
  assert.match(early, /can be trimmed once it has been stitched and has loaded/);
  assert.deepEqual(requests, []);
  assert.match(later, /Keeps 0:02\.0 of 0:10\.0/);
});

test('a trim that couldn\'t be saved isn\'t played', async () => {
  const [said, again] = await inPage(async () => {
    await show();
    video.arrive();
    window.trimStatus = 500;
    button('Trim').click();
    video.currentTime = frame(30);
    press('i');
    press('Enter');
    await settle();
    const text = screen_();
    button('Trim').click();
    return [text, screen_()];
  });
  assert.match(said, /Couldn't save the trim: disk full/);
  assert.match(again, /Keeps 0:10\.0 of 0:10\.0/);
});

test('a video that breaks off while playing says so, and not that it is buffering', async () => {
  const text = await inPage(async () => {
    await show();
    video.arrive();
    await settle();
    Object.assign(video.state, { readyState: 1 });
    video.fire('waiting');
    await settle(1700);
    const held = screen_().includes('Buffering');
    Object.assign(video.state, { error: { code: 2 } });
    video.fire('error');
    await settle();
    return [held, screen_()];
  });
  assert.equal(text[0], true);
  assert.match(text[1], /could not be played any further/);
  assert.doesNotMatch(text[1], /Buffering/);
});

test('pausing before the video has started leaves it paused, with its sound', async () => {
  const pausing = await inPage(async () => {
    await show();
    let refuse;
    video.starts = () => new Promise((_, reject) => { refuse = reject; });
    video.arrive();
    press(' ');
    refuse(new DOMException('The play() request was interrupted by a call to pause().', 'AbortError'));
    await settle();
    return { paused: video.paused, muted: video.muted };
  });
  assert.deepEqual(pausing, { paused: true, muted: false });
});

test('a browser that won\'t start a video with sound gets it muted', async () => {
  const state = await inPage(async () => {
    await show();
    video.starts = () => {
      if (video.muted) return Promise.resolve();
      video.state.paused = true;
      return Promise.reject(new DOMException('play() failed because the user didn\'t interact.', 'NotAllowedError'));
    };
    video.arrive();
    await settle();
    return { paused: video.paused, muted: video.muted };
  });
  assert.deepEqual(state, { paused: false, muted: true });
});

test('a clip stitched since it was last opened plays without reloading the page', async () => {
  const [first, played] = await inPage(async () => {
    await show({ video: false, videoEtag: null });
    const text = screen_();
    press('Escape');
    await show({ video: true, videoEtag: 'v' });
    return [text, window.video !== undefined];
  });
  assert.match(first, /hasn't been stitched yet/);
  assert.ok(played);
});

test('Enter on the Cancel button cancels', async () => {
  const [requests, trimming] = await inPage(async () => {
    await show();
    video.arrive();
    button('Trim').click();
    video.currentTime = frame(30);
    press('i');
    const cancel = button('Cancel trimming (Esc)');
    cancel.focus();
    // A real key: the browser clicks a focused button on Enter unless the page took the key.
    if (press('Enter', cancel)) cancel.click();
    await settle();
    return [window.requests, document.querySelector('[data-golblick-trimming]') !== null];
  });
  assert.deepEqual(requests, []);
  assert.equal(trimming, false);
});
