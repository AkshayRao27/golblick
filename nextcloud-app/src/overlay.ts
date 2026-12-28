/**
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * The full-window sphere that every entry point opens: the Files action, the
 * button in Nextcloud's Viewer, and the button in Memories, for a signed-in
 * user or on a public share link.
 */
import {
  mdiArrowExpandHorizontal, mdiArrowLeft, mdiBackupRestore, mdiCheck, mdiChevronDown, mdiChevronLeft, mdiChevronRight, mdiChevronUp,
  mdiClose, mdiCompassOutline, mdiContentCut, mdiDotsVertical, mdiFormatHorizontalAlignLeft, mdiFormatHorizontalAlignRight,
  mdiFullscreen, mdiFullscreenExit, mdiImageFilterCenterFocus, mdiMagnifyMinusOutline, mdiMagnifyPlusOutline, mdiPause,
  mdiPlay, mdiVideoStabilization, mdiVolumeHigh, mdiVolumeOff,
} from '@mdi/js';
import { getRequestToken } from '@nextcloud/auth';
import { loadState } from '@nextcloud/initial-state';
import { generateUrl } from '@nextcloud/router';

import type { Motion, Shutter, SphereView } from './sphere';

/** Which buttons to add, and the token when this page is a public share link. */
export const config = loadState<{ files: boolean; viewer: boolean; memories: boolean; share: string | null }>(
  'golblick', 'config', { files: true, viewer: true, memories: true, share: null });

/** The sphere endpoints: a signed-in user's files, or the share's (lib/Controller/PublicSphereController.php). */
const sphereUrl = (fileId: number) => generateUrl(config.share
  ? `/apps/golblick/s/${config.share}/sphere/${fileId}` : `/apps/golblick/sphere/${fileId}`);

/**
 * On a share link, `path` is the file's place in the share, which its public
 * preview is addressed by. For a video, `video` says whether its stitched copy
 * is ready, and `videoEtag` versions that copy (it changes whenever the copy is made again).
 */
export type Info = {
  sphere: boolean; etag: string | null; path?: string | null; video?: boolean; videoEtag?: string | null;
  /** Where it opens (lib/Service/ViewStore.php), and whether this user may change that, and a clip's trim. */
  view?: OpeningView; canSetView?: boolean; trim?: Trim | null;
  /** The part of the clip the copy being played holds, when it was cut to a trim; null for all of it. */
  copy?: Trim | null;
  /**
   * Whether the parts the trim leaves out may be deleted from the server.
   * Only there for someone who may trim, when copies are saved next to clips.
   */
  dropCut?: boolean;
};
type OpeningView = { longitude: number; latitude: number; fov: number | null; chosen: boolean };
const infoCache = new Map<number, Promise<Info>>();

/**
 * Whether a file is one of ours. Cheap on the server, and cached per page.
 *
 * Only an answer is cached, never a failure: a cached failure (during an app
 * upgrade, say) would hide the button and the player for that file until the
 * tab is reloaded. Nor that a clip isn't stitched yet, which the server
 * changes by itself. Only a clip's answer has `video`.
 */
export function info(fileId: number): Promise<Info> {
  let pending = infoCache.get(fileId);
  if (!pending) {
    const failed = (): Info => {
      infoCache.delete(fileId);
      return { sphere: false, etag: null };
    };
    pending = fetch(`${sphereUrl(fileId)}/info`, { credentials: 'same-origin' })
      .then((r) => (r.ok ? r.json() as Promise<Info> : failed()))
      .then((answer) => {
        if ('video' in answer && answer.video !== true) infoCache.delete(fileId);
        return answer;
      })
      .catch(failed);
    infoCache.set(fileId, pending);
  }
  return pending;
}

/** The screen-sized preview the sphere starts on, from the same place the page's own previews come from. */
async function previewUrl(fileId: number, etag: string): Promise<string | null> {
  const size = `x=2048&y=1024&a=1&etag=${encodeURIComponent(etag)}`;
  if (!config.share) return generateUrl('/core/preview') + `?fileId=${fileId}&${size}`;
  const answer = await info(fileId);
  if (!answer.sphere || answer.path == null) return null;
  return generateUrl(`/apps/files_sharing/publicpreview/${config.share}`) + `?file=${encodeURIComponent(answer.path)}&${size}`;
}

const videoUrl = (fileId: number, etag: string) => generateUrl(config.share
  ? `/apps/golblick/s/${config.share}/video/${fileId}` : `/apps/golblick/video/${fileId}`) + `?etag=${encodeURIComponent(etag)}`;

// v is MotionStore::VERSION: the browser keeps a track for a day, and a new one has a new address.
const motionUrl = (fileId: number, etag: string) => generateUrl(config.share
  ? `/apps/golblick/s/${config.share}/motion/${fileId}` : `/apps/golblick/motion/${fileId}`) + `?etag=${encodeURIComponent(etag)}&v=9`;

/**
 * The steadying track for a video, or null where the server has none
 * (lib/Service/MotionStore), with how many frames both lenses have, where the
 * server could count them.
 */
async function loadMotion(fileId: number, etag: string): Promise<(Motion & { lensFrames: number | null }) | null> {
  try {
    const response = await fetch(motionUrl(fileId, etag), { credentials: 'same-origin' });
    if (!response.ok) return null;
    const data = await response.json() as { period: number; frames: number; q: string; turn: string; lensFrames?: number };
    const q = int16(data.q);
    const turn = int16(data.turn ?? '');
    const counted = data.lensFrames;
    const lensFrames = typeof counted === 'number' && Number.isInteger(counted) && counted > 0 ? counted : null;
    return q.length >= 4 * data.frames && turn.length >= data.frames && data.period > 0
      ? { period: data.period, frames: data.frames, q, turn, lensFrames } : null;
  } catch {
    return null;
  }
}

/** Keyed by the copy, which is what it belongs to; v is the format's version. */
const shutterUrl = (fileId: number, videoEtag: string) => generateUrl(config.share
  ? `/apps/golblick/s/${config.share}/shutter/${fileId}` : `/apps/golblick/shutter/${fileId}`) + `?etag=${encodeURIComponent(videoEtag)}&v=1`;

/** What undoes a copy's rolling shutter, or null for a copy that has none to undo (VideoStore::shutter). */
async function loadShutter(fileId: number, videoEtag: string): Promise<Shutter | null> {
  try {
    const response = await fetch(shutterUrl(fileId, videoEtag), { credentials: 'same-origin' });
    if (!response.ok) return null;
    const data = await response.json() as { samples: number; turns: string; width: number; height: number; rows: string };
    const turns = new Uint16Array(int16(data.turns).buffer);
    const rows = Uint8Array.from(atob(data.rows), (c) => c.charCodeAt(0));
    return data.samples >= 2 && turns.length >= 4 * data.samples && rows.length === data.width * data.height
      ? { samples: data.samples, turns, width: data.width, height: data.height, rows } : null;
  } catch {
    return null;
  }
}

/** Little-endian int16s from base64. */
function int16(base64: string): Int16Array {
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
  const view = new DataView(bytes.buffer);
  const out = new Int16Array(bytes.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = view.getInt16(2 * i, true);
  return out;
}

/** The viewer's last choice for a player toggle. A convenience only, so storage may fail. */
function preference(key: string, fallback: boolean): boolean {
  try {
    const stored = localStorage.getItem(key);
    return stored === null ? fallback : stored === '1';
  } catch {
    return fallback;
  }
}

/** The last volume chosen, 0 to 1; full where none was. */
function storedVolume(): number {
  try {
    const stored = Number(localStorage.getItem('golblick-volume') ?? '1');
    return Number.isFinite(stored) ? Math.max(0, Math.min(1, stored)) : 1;
  } catch {
    return 1;
  }
}

function rememberVolume(volume: number) {
  try {
    localStorage.setItem('golblick-volume', String(volume));
  } catch {
    // Private window or blocked storage: it just won't be remembered.
  }
}

function remember(key: string, on: boolean) {
  try {
    localStorage.setItem(key, on ? '1' : '0');
  } catch {
    // Private window or blocked storage: it just won't be remembered.
  }
}

/** A round on/off button for the video controls. */
function toggleButton(icon: string, title: (on: boolean) => string, on: boolean, change: (on: boolean) => void) {
  const button = document.createElement('button');
  button.type = 'button';
  button.style.cssText = 'flex:none;width:36px;height:36px;border:0;border-radius:50%;color:#fff;'
    + 'cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0;';
  button.innerHTML = svgIcon(icon, 20);
  const show = (state: boolean) => {
    button.title = title(state);
    button.setAttribute('aria-label', button.title);
    button.setAttribute('aria-pressed', String(state));
    button.style.background = state ? 'rgba(255,255,255,.25)' : 'transparent';
  };
  show(on);
  button.addEventListener('click', () => {
    const next = button.getAttribute('aria-pressed') !== 'true';
    show(next);
    change(next);
  });
  return { button, show };
}

let open: (() => void) | null = null;

export function svgIcon(path: string, size = 20): string {
  return `<svg viewBox="0 0 24 24" width="${size}" height="${size}" aria-hidden="true"><path fill="currentColor" d="${path}"/></svg>`;
}

/**
 * Open the sphere for one file.
 *
 * It starts on the screen-sized preview, which is ready at once, and swaps in
 * the full-size render when the server has it. The first render of a OneR
 * photo can take around 20 seconds, so the sphere is usable before then and
 * a line at the bottom says the sharper one is on its way.
 *
 * A video opens on its thumbnail, the clip's first frame, and plays its
 * stitched copy on the same sphere once that can play. A clip the server
 * hasn't stitched yet stays on the first frame and says so.
 *
 * With `pageThrough`, the left and right arrows close the sphere and go on to
 * the viewer underneath, so it moves to the next photo; main.ts uses that
 * when Memories opens straight into the sphere.
 */
export async function openSphere(fileId: number, etag: string, name = '', isVideo = false, pageThrough = false): Promise<void> {
  // The sphere covers the page, so a call while one is open came from a key
  // the page underneath saw first: Files opens the selected file on Enter,
  // which would close this one mid-trim and open it again.
  if (open) return;

  const overlay = document.createElement('div');
  overlay.className = 'golblick-sphere';
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-label', name ? `${name}, as a sphere` : 'Sphere view');
  // Above Nextcloud's modals (9998) and Memories' viewer.
  overlay.style.cssText = 'position:fixed;inset:0;z-index:100000;background:#000;';

  // A back arrow at the top left, where Memories' viewer has its own.
  const close = document.createElement('button');
  close.type = 'button';
  close.title = 'Back';
  close.setAttribute('aria-label', 'Back');
  close.innerHTML = svgIcon(mdiArrowLeft, 24);
  close.style.cssText = 'position:absolute;top:12px;left:12px;z-index:1;width:44px;height:44px;border:0;border-radius:50%;'
    + 'background:rgba(0,0,0,.5);color:#fff;cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0;';

  const status = document.createElement('div');
  status.style.cssText = 'position:absolute;left:50%;bottom:16px;transform:translateX(-50%);z-index:1;padding:6px 12px;max-width:min(90%,760px);text-align:center;'
    + 'border-radius:16px;background:rgba(0,0,0,.5);color:#fff;font-size:13px;pointer-events:none;';
  status.textContent = 'Loading…';

  overlay.append(close, status);
  document.body.appendChild(overlay);

  let view: SphereView | null = null;
  let closed = false;
  let player: HTMLVideoElement | null = null;
  let navigation: HTMLElement | null = null;
  let wake = () => {};
  let controls: Controls | null = null;

  // No key reaches the page underneath: Files would act on the selected file
  // (Delete asks to delete it). AGENT-NOTES.md § Trims.
  const outside = (e: Event) => !(e.target instanceof Node && overlay.contains(e.target));
  const onKey = (e: KeyboardEvent) => {
    if (controls?.key(e)) {
      e.stopImmediatePropagation();
      e.preventDefault();
      return;
    }
    if (pageThrough && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
      shut();
      return;
    }
    if (e.key === 'Escape') shut();
    if (e.key === ' ' && player) {
      if (player.paused) void player.play();
      else player.pause();
      wake();
    }
    if (['Escape', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', ' '].includes(e.key)) {
      e.stopImmediatePropagation();
      e.preventDefault();
    } else if (outside(e)) {
      e.stopImmediatePropagation();
      // Enter would click whatever still has focus underneath.
      if (e.key === 'Enter') e.preventDefault();
    }
  };
  const onKeyUp = (e: KeyboardEvent) => {
    if (!outside(e)) return;
    e.stopImmediatePropagation();
    // A button underneath clicks on Space's keyup.
    if (e.key === ' ' || e.key === 'Enter') e.preventDefault();
  };
  const contain = (e: KeyboardEvent) => e.stopPropagation();
  overlay.addEventListener('keydown', contain);
  overlay.addEventListener('keyup', contain);
  // Off the menu item that opened it, so no key lands on the page underneath.
  const focusedBefore = document.activeElement;
  overlay.tabIndex = -1;
  overlay.style.outline = 'none';
  overlay.focus({ preventScroll: true });

  const shut = () => {
    if (closed) return;
    closed = true;
    window.removeEventListener('keydown', onKey, true);
    window.removeEventListener('keyup', onKeyUp, true);
    if (focusedBefore instanceof HTMLElement && focusedBefore.isConnected) focusedBefore.focus({ preventScroll: true });
    if (player) {
      // Stop the download as well as the sound.
      player.pause();
      player.removeAttribute('src');
      player.load();
    }
    view?.destroy();
    overlay.remove();
    if (open === shut) open = null;
  };
  open = shut;
  close.addEventListener('click', shut);
  window.addEventListener('keydown', onKey, true);
  window.addEventListener('keyup', onKeyUp, true);

  const full = `${sphereUrl(fileId)}?etag=${encodeURIComponent(etag)}`;

  try {
    const preview = await previewUrl(fileId, etag);
    if (closed) return;
    if (preview === null) throw new Error('not a sphere');
    const { SphereView } = await import('./sphere');
    if (closed) return;
    view = await SphereView.create(overlay, preview);
    if (closed) {
      view.destroy();
      return;
    }
    // Where this opens: the direction someone chose, or the default (the
    // middle of Insta360 Studio's export). Asked here and not before the
    // sphere appears, so a slow answer doesn't hold it up.
    const answer = await info(fileId).catch(() => null);
    if (closed) return;
    if (answer?.view) view.look(answer.view.longitude, answer.view.latitude, answer.view.fov);
    navigation = navigationBar(fileId, answer, view, () => player, status, overlay, isVideo, () => controls);
    overlay.append(navigation);
    // Keep the controls above the canvas.
    overlay.append(close, status);
  } catch (e) {
    const what = isVideo ? 'video' : 'photo';
    status.textContent = e instanceof Error && e.name === 'NoPreview'
      ? `Nextcloud has no preview of this ${what}. If none of these files open, an administrator should check the golblick admin settings.`
      : `This ${what} could not be shown as a sphere.`;
    return;
  }

  if (isVideo) {
    const answer = await info(fileId);
    if (closed) return;
    if (!answer.video || !answer.videoEtag) {
      status.textContent = 'This is the first frame. The video hasn\'t been stitched yet; the server will stitch it in the background.';
      return;
    }
    player = document.createElement('video');
    player.playsInline = true;
    player.preload = 'auto';
    player.src = videoUrl(fileId, answer.videoEtag);
    let period: number | null = null;
    let lensFrames: number | null = null;
    // A copy cut to a trim starts at the trim's start: the controls work in its time, the server in the clip's.
    const cut = answer.copy ?? null;
    const shift = (trim: Trim | null, by: number): Trim | null => trim && { start: trim.start + by, end: trim.end + by };
    const made = videoControls(player, () => view?.redraw(), {
      trim: shift(answer.trim ?? null, -(cut?.start ?? 0)),
      // NTSC's 29.97 until the steadying track says otherwise; the cameras record at it.
      period: () => period ?? 1001 / 30000,
      frames: () => (lensFrames === null || period === null ? null : lensFrames - Math.round((cut?.start ?? 0) / period)),
      cut: cut !== null,
      save: answer.canSetView ? (trim) => saveTrim(fileId, shift(trim, cut?.start ?? 0)) : null,
      say: (text, seconds = 3) => tell(status, overlay, text, seconds),
    });
    controls = made;
    const bar = made.bar;
    status.textContent = 'Loading video…';
    player.addEventListener('loadeddata', () => {
      if (closed || !player) return;
      view?.attachVideo(player);
      status.remove();
      overlay.append(bar);
      buffering(overlay, player);
      wake = autoHide(overlay, player, [navigation, bar, close].filter((part): part is HTMLElement => part !== null));
      // The click that opened this counts as permission to play with sound in
      // most browsers; where it doesn't, start muted and let the button unmute.
      player.play().catch((e: unknown) => {
        // Anything else, such as a pause before it had started, isn't about the sound.
        if (!player || !(e instanceof DOMException && e.name === 'NotAllowedError')) return;
        player.muted = true;
        return player.play();
      }).catch(() => {});
    }, { once: true });
    void loadShutter(fileId, answer.videoEtag).then((shutter) => {
      if (!closed && shutter && view) view.setShutter(shutter);
    });
    // Steadying arrives separately and switches on when it does; the video
    // doesn't wait for it, since a long clip takes the server a few seconds
    // the first time.
    void loadMotion(fileId, answer.videoEtag).then((motion) => {
      if (closed || !motion || !view) return;
      period = motion.period;
      lensFrames = motion.lensFrames;
      const steadyOn = preference('golblick-steady', true);
      const lockOn = preference('golblick-lock', true);
      view.setMotion(motion);
      view.setSteady(steadyOn);
      view.setLocked(lockOn);
      // Direction Lock, as Insta360 Studio calls it, only means something
      // while the video is steadied, so it is greyed out otherwise.
      const lock = toggleButton(mdiCompassOutline,
        (on) => on ? 'Direction locked: click to follow the camera\'s turns' : 'Following the camera\'s turns: click to lock the direction',
        lockOn, (on) => {
          view?.setLocked(on);
          remember('golblick-lock', on);
        });
      const steady = toggleButton(mdiVideoStabilization,
        (on) => on ? 'Steadied: click to disable steadying' : 'Not steadied: click to steady',
        steadyOn, (on) => {
          view?.setSteady(on);
          remember('golblick-steady', on);
          lock.button.disabled = !on;
          lock.button.style.opacity = on ? '1' : '.4';
        });
      lock.button.disabled = !steadyOn;
      lock.button.style.opacity = steadyOn ? '1' : '.4';
      // In the playing controls, before the sound.
      const playing = bar.firstElementChild as HTMLElement;
      playing.insertBefore(steady.button, playing.lastChild);
      playing.insertBefore(lock.button, playing.lastChild);
    });
    player.addEventListener('error', () => {
      if (closed) return;
      // Once it has loaded, the status line is gone and the picture is where the video stopped.
      if (bar.isConnected) tell(status, overlay, 'The video could not be played any further. Go back and open it again to retry.', null);
      else status.textContent = 'The stitched video could not be played; showing the first frame.';
    }, { once: true });
    return;
  }

  status.textContent = 'Loading full resolution…';
  const sharper = await view.upgrade(full);
  if (closed) return;
  if (sharper) {
    status.remove();
  } else {
    status.textContent = 'Full resolution is not available; showing the preview.';
  }
}

/**
 * Turning, zooming and full screen along the bottom, for a touchscreen or
 * anyone without a wheel, and a "⋮" menu with where it opens, for someone who
 * may change the file. The same buttons, icons and order as the desktop
 * viewer (src/golblick/viewer.py in the library), so the two work alike.
 *
 * A video's opening view is kept for its opening frame, so it can only be set
 * there: later, the steadying has turned the sphere and the same direction
 * would point somewhere else at the start.
 */
function navigationBar(fileId: number, answer: Info | null, view: SphereView,
  player: () => HTMLVideoElement | null, status: HTMLElement, overlay: HTMLElement, isVideo: boolean,
  controls: () => Controls | null): HTMLElement {
  const bar = document.createElement('div');
  // Above the video controls, which take the bottom edge.
  bar.style.cssText = `position:absolute;left:50%;bottom:${isVideo ? 72 : 16}px;transform:translateX(-50%);z-index:1;`
    + 'display:flex;gap:2px;padding:2px 8px;border-radius:24px;background:rgba(0,0,0,.55);';
  // The sphere listens for drags on the canvas; keep the bar's own presses to itself.
  for (const type of ['pointerdown', 'pointermove', 'wheel', 'touchstart', 'touchmove']) {
    bar.addEventListener(type, (e) => e.stopPropagation(), { passive: true });
  }
  const button = (icon: string, title: string) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.title = title;
    b.setAttribute('aria-label', title);
    b.innerHTML = svgIcon(icon, 24);
    b.style.cssText = 'width:44px;height:44px;border:0;border-radius:50%;background:transparent;color:#fff;'
      + 'cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0;';
    hover(b);
    return b;
  };
  // Held down, a turn or zoom keeps going, like a key.
  const held = (icon: string, title: string, act: () => void) => {
    const b = button(icon, title);
    let timer: number | null = null;
    const stop = () => { if (timer !== null) window.clearInterval(timer); timer = null; };
    b.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      act();
      stop();
      timer = window.setInterval(act, 40);
    });
    for (const type of ['pointerup', 'pointerleave', 'pointercancel']) b.addEventListener(type, stop);
    b.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') act(); });
    return b;
  };
  const turn = (longitude: number, latitude: number, zoom = 1) => {
    const now = view.direction;
    view.look(now.longitude + longitude, now.latitude + latitude, now.fov * zoom);
  };
  const step = () => view.direction.fov / 30;

  const full = button(mdiFullscreen, 'Full screen');
  const showFull = () => {
    if (!overlay.isConnected) {
      document.removeEventListener('fullscreenchange', showFull);
      return;
    }
    const on = document.fullscreenElement === overlay;
    full.innerHTML = svgIcon(on ? mdiFullscreenExit : mdiFullscreen, 24);
    full.title = on ? 'Leave full screen' : 'Full screen';
    full.setAttribute('aria-label', full.title);
  };
  full.addEventListener('click', () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void overlay.requestFullscreen().catch(() => {});
  });
  document.addEventListener('fullscreenchange', showFull);

  bar.append(
    held(mdiChevronLeft, 'Turn left', () => turn(-step(), 0)),
    held(mdiChevronUp, 'Look up', () => turn(0, step())),
    held(mdiChevronDown, 'Look down', () => turn(0, -step())),
    held(mdiChevronRight, 'Turn right', () => turn(step(), 0)),
    held(mdiMagnifyMinusOutline, 'Zoom out', () => turn(0, 0, 1.03)),
    held(mdiMagnifyPlusOutline, 'Zoom in', () => turn(0, 0, 1 / 1.03)),
    full,
  );
  if (answer?.canSetView && answer.view) {
    bar.append(openingMenu(fileId, answer.view, view, player, status, overlay, isVideo ? controls : null, answer.dropCut));
  }
  return bar;
}

/**
 * Says "Buffering…" in the middle of the picture while the video is held up
 * waiting for data: playing but out of it, or on its way to a new point.
 * A copy is 20 Mbit/s at 3840 wide, more than many links outside the
 * server's own network carry, and a stalled video otherwise looks hung: the
 * picture stops and the controls still show it playing. Not while paused,
 * and only after a moment: a jump on a fast link can take more than a
 * second, decoding from a keyframe up to 250 frames back.
 */
function buffering(overlay: HTMLElement, video: HTMLVideoElement): void {
  const DELAY = 1500; // ms
  const note = document.createElement('div');
  note.textContent = 'Buffering…';
  note.style.cssText = 'position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);z-index:1;padding:6px 12px;'
    + 'border-radius:16px;background:rgba(0,0,0,.5);color:#fff;font-size:13px;pointer-events:none;';
  let timer: number | undefined;
  const update = () => {
    const waiting = !video.ended && video.error === null && (video.seeking || (!video.paused && video.readyState < HTMLMediaElement.HAVE_FUTURE_DATA));
    if (!waiting) {
      window.clearTimeout(timer);
      timer = undefined;
      note.remove();
    } else if (timer === undefined && !note.isConnected) {
      timer = window.setTimeout(() => {
        timer = undefined;
        if (overlay.isConnected) overlay.append(note);
      }, DELAY);
    }
  };
  for (const type of ['waiting', 'playing', 'pause', 'seeking', 'seeked', 'canplay', 'ended', 'timeupdate', 'emptied', 'error']) {
    video.addEventListener(type, update);
  }
}

/**
 * Fades a playing video's controls and the pointer out when nobody is reaching
 * for them, and returns what brings them back.
 *
 * Moving the pointer into the bottom of the picture, where the controls are,
 * or to the back arrow's corner brings them back. Moving it anywhere else doesn't: that is usually a hand on
 * its way to drag the view around, and it would bring them back before every
 * drag. A click or tap without a drag shows or hides them, which is all a
 * touchscreen has. They stay while the video is paused, the pointer is on
 * them, or their menu or a slider is in use. The pointer itself comes back on
 * any move, so nobody is left looking for it. The desktop viewer does the same
 * (_AutoHide in src/golblick/viewer.py in the library).
 */
function autoHide(overlay: HTMLElement, video: HTMLVideoElement, parts: HTMLElement[]): () => void {
  const IDLE = 3000; // ms without reaching for them before they fade
  const CLICK = 6; // pixels a press may move and still be a click
  const REACH = 160; // pixels from the bottom edge, at least, where moving brings them back
  const CORNER = 120; // and the top left's, where the back arrow is
  if (!document.getElementById('golblick-idle')) {
    // Over the canvas's own grab cursor, which is set on the element.
    const style = document.createElement('style');
    style.id = 'golblick-idle';
    style.textContent = '.golblick-idle, .golblick-idle * { cursor: none !important; }';
    document.head.append(style);
  }
  let shown = true;
  let timer: number | undefined;
  let blank: number | undefined;
  let moved = 0; // when the mouse last moved
  let press: { x: number; y: number } | null = null;
  let pointer: { x: number; y: number } | null = null;
  let holding = false; // a press on the controls: a slider being dragged, say
  const over = new Set<HTMLElement>();
  for (const part of parts) {
    part.style.transition = 'opacity .2s';
    part.addEventListener('pointerenter', () => over.add(part));
    part.addEventListener('pointerleave', () => over.delete(part));
    part.addEventListener('pointerdown', () => { holding = true; });
  }
  const busy = () => holding || over.size > 0 || overlay.querySelector('[role="menu"]:not([hidden]), [data-golblick-trimming]') !== null;
  const idle = () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(expire, IDLE);
  };
  const show = () => {
    if (!shown) {
      shown = true;
      for (const part of parts) {
        part.style.opacity = '';
        part.style.pointerEvents = '';
      }
    }
    window.clearTimeout(blank);
    overlay.classList.remove('golblick-idle');
    idle();
  };
  // The pointer goes once it has been still for a while with the controls
  // faded, and any move brings it back, controls or not.
  const blankSoon = () => {
    window.clearTimeout(blank);
    blank = window.setTimeout(() => {
      // Not mid-drag: the pointer is what's being dragged.
      if (!shown && press === null && !video.paused) overlay.classList.add('golblick-idle');
    }, Math.max(0, moved + IDLE - performance.now()));
  };
  const hide = () => {
    if (shown) {
      shown = false;
      for (const part of parts) {
        part.style.opacity = '0';
        // Faded, they don't catch clicks meant for the picture.
        part.style.pointerEvents = 'none';
        over.delete(part);
      }
    }
    blankSoon();
    window.clearTimeout(timer);
  };
  function expire() {
    if (!overlay.isConnected || video.paused || video.ended) return;
    if (busy()) idle();
    else hide();
  }

  // Captured: the sphere keeps its presses from bubbling. A press on the controls is theirs.
  overlay.addEventListener('pointerdown', (e) => {
    if (!parts.some((part) => part.contains(e.target as Node))) press = { x: e.clientX, y: e.clientY };
  }, true);
  overlay.addEventListener('pointerup', (e) => {
    holding = false;
    if (press === null) return;
    const moved = Math.abs(e.clientX - press.x) + Math.abs(e.clientY - press.y);
    press = null;
    if (moved <= CLICK) {
      if (shown) hide();
      else show();
    } else if (!video.paused) {
      idle(); // the pointer, back after the drag, fades again
      if (!shown) blankSoon();
    }
  });
  // Captured, as a drag's moves may not bubble.
  overlay.addEventListener('pointermove', (e) => {
    if (e.pointerType !== 'mouse') return;
    // A browser may also send moves when what's under a still pointer changes.
    const still = pointer !== null && Math.abs(e.clientX - pointer.x) + Math.abs(e.clientY - pointer.y) < 2;
    pointer = { x: e.clientX, y: e.clientY };
    if (still) return;
    moved = performance.now();
    overlay.classList.remove('golblick-idle');
    if (!shown) blankSoon();
    const low = e.clientY > overlay.clientHeight - Math.max(REACH, overlay.clientHeight / 4);
    if (e.buttons === 0 && (low || (e.clientX < CORNER && e.clientY < CORNER))) show();
  }, true);
  // A mouse leaving the picture. A finger leaves on every lift, which would fade
  // the controls a tap had just brought back.
  overlay.addEventListener('pointerleave', (e) => { if (e.pointerType === 'mouse') expire(); });
  video.addEventListener('play', idle);
  video.addEventListener('pause', show);
  video.addEventListener('ended', show);
  if (!video.paused) idle();
  return show;
}

/** Shows $text in the status line for a few seconds, or for good with null. */
function tell(status: HTMLElement, overlay: HTMLElement, text: string, seconds: number | null = 3) {
  // Above the turning bar while a video's controls hold the bottom edge.
  status.style.bottom = overlay.querySelector('[data-golblick-controls]') ? '128px' : '16px';
  status.textContent = text;
  overlay.append(status);
  if (seconds !== null) window.setTimeout(() => { if (status.textContent === text) status.remove(); }, seconds * 1000);
}

/** Keep $trim for every file of this clip, or play the whole clip again for null. */
async function saveTrim(fileId: number, trim: Trim | null): Promise<void> {
  const response = await fetch(`${sphereUrl(fileId)}/trim`, {
    method: trim ? 'PUT' : 'DELETE',
    credentials: 'same-origin',
    headers: { requesttoken: getRequestToken() ?? '', 'Content-Type': 'application/json' },
    body: trim ? JSON.stringify(trim) : undefined,
  });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer.error ?? `${response.status} ${response.statusText}`);
  // Every file of a clip shares the trim, so forget them all.
  infoCache.clear();
}

/** A light highlight under the pointer, as the desktop viewer's buttons have. */
function hover(b: HTMLElement, colour = 'rgba(255,255,255,.12)') {
  b.addEventListener('pointerenter', () => { b.style.background = colour; });
  b.addEventListener('pointerleave', () => { b.style.background = 'transparent'; });
}

/**
 * The "⋮" button and its menu: open at this view next time, or the default
 * way, and for a video, trim it. Trimming is a mode of its own, as in the
 * desktop player, so a clip isn't trimmed by a stray drag.
 */
function openingMenu(fileId: number, current: OpeningView, view: SphereView,
  player: () => HTMLVideoElement | null, status: HTMLElement, overlay: HTMLElement,
  controls: (() => Controls | null) | null, dropCut?: boolean): HTMLElement {
  const wrap = document.createElement('div');
  wrap.style.cssText = 'position:relative;display:flex;';
  const more = document.createElement('button');
  more.type = 'button';
  more.title = 'More';
  more.setAttribute('aria-label', 'More');
  more.setAttribute('aria-haspopup', 'menu');
  more.innerHTML = svgIcon(mdiDotsVertical, 24);
  more.style.cssText = 'width:44px;height:44px;border:0;border-radius:50%;background:transparent;color:#fff;'
    + 'cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0;';
  hover(more);
  // Upwards: the bar sits along the bottom.
  const menu = document.createElement('div');
  menu.setAttribute('role', 'menu');
  menu.hidden = true;
  // The bar's own look, as the desktop viewer's menu has: translucent black, round corners.
  menu.style.cssText = 'position:absolute;right:0;bottom:52px;min-width:260px;padding:6px;border-radius:16px;'
    + 'background:rgba(0,0,0,.55);color:#fff;font-size:14px;';
  const item = (icon: string, label: string) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.setAttribute('role', 'menuitem');
    b.innerHTML = `${svgIcon(icon, 20)}<span>${label}</span>`;
    b.style.cssText = 'display:flex;align-items:center;gap:10px;width:100%;padding:9px 12px;border:0;border-radius:10px;'
      + 'background:transparent;color:inherit;font:inherit;text-align:left;cursor:pointer;';
    hover(b);
    return b;
  };
  const here = item(mdiImageFilterCenterFocus, 'Open facing this way');
  const reset = item(mdiBackupRestore, 'Reset point of view');
  const allowReset = (on: boolean) => {
    reset.disabled = !on;
    reset.style.opacity = on ? '1' : '.4';
    reset.style.cursor = on ? 'pointer' : 'default';
  };
  allowReset(current.chosen);
  menu.append(here, reset);
  if (controls) {
    const trim = item(mdiContentCut, 'Trim');
    menu.append(trim);
    trim.addEventListener('click', () => {
      close();
      const video = controls();
      if (video) video.startTrimming();
      else say('The video can be trimmed once it has been stitched and has loaded.');
    });
  }
  // Only for a trimmed clip whose copy is saved next to it: the copy kept
  // whole in the app's data is what the parts trimmed off take up.
  let keep: HTMLButtonElement | null = null;
  let refresh = () => {};
  if (controls && dropCut !== undefined) {
    let dropping = dropCut;
    keep = item(mdiCheck, 'Retain trimmed video segments');
    keep.setAttribute('role', 'menuitemcheckbox');
    const tick = keep.querySelector('svg');
    const mark = () => {
      keep?.setAttribute('aria-checked', String(!dropping));
      if (tick) tick.style.visibility = dropping ? 'hidden' : 'visible';
    };
    mark();
    // Clearing the trim clears the choice too, so ask again after a trim is saved.
    refresh = () => { void info(fileId).then((answer) => { dropping = answer.dropCut === true; mark(); }); };
    menu.append(keep);
    keep.addEventListener('click', () => {
      close();
      fetch(`${sphereUrl(fileId)}/trim/drop`, {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { requesttoken: getRequestToken() ?? '', 'Content-Type': 'application/json' },
        body: JSON.stringify({ drop: !dropping }),
      }).then(async (response) => {
        const answer = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(answer.error ?? `${response.status} ${response.statusText}`);
        infoCache.clear();
        dropping = answer.dropCut === true;
        mark();
        say(dropping
          ? 'The trimmed segments will be deleted from the server\'s stitched copy. The video file itself won\'t be changed. Making the trim longer later means stitching the video again.'
          : 'The trimmed segments will be kept. If they were already deleted, making the trim longer still means stitching the video again.', 8);
      }).catch((e: Error) => say(`Not saved: ${e.message}`));
    });
  }
  wrap.append(menu, more);

  const close = () => { menu.hidden = true; };
  more.addEventListener('click', (e) => {
    e.stopPropagation();
    if (keep) keep.hidden = !controls?.()?.trimmed();
    if (menu.hidden && keep && !keep.hidden) refresh();
    menu.hidden = !menu.hidden;
  });
  overlay.addEventListener('pointerdown', (e) => { if (!wrap.contains(e.target as Node)) close(); });

  const say = (text: string, seconds?: number) => tell(status, overlay, text, seconds);
  const send = async (method: 'PUT' | 'DELETE', body?: object): Promise<OpeningView | null> => {
    const response = await fetch(`${sphereUrl(fileId)}/view`, {
      method,
      credentials: 'same-origin',
      headers: { requesttoken: getRequestToken() ?? '', 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
    });
    const answer = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(answer.error ?? `${response.status} ${response.statusText}`);
    // Every file of a clip shares the view, so forget them all.
    infoCache.clear();
    return answer.view ?? null;
  };

  here.addEventListener('click', () => {
    close();
    const video = player();
    if (video && video.currentTime > 0.2) {
      say('Go back to the start of the video to set where it opens.');
      return;
    }
    const { longitude, latitude, fov } = view.direction;
    send('PUT', { longitude, latitude, fov })
      .then(() => { allowReset(true); say('The file now opens facing this way.'); })
      .catch((e: Error) => say(`Not saved: ${e.message}`));
  });
  reset.addEventListener('click', () => {
    if (reset.disabled) return;
    close();
    send('DELETE')
      .then((fallback) => {
        allowReset(false);
        if (fallback) view.look(fallback.longitude, fallback.latitude, fallback.fov);
        say('The file now opens facing the way it was shot.');
      })
      .catch((e: Error) => say(`Not saved: ${e.message}`));
  });
  return wrap;
}

/** A clip's trim, the part of it that plays, in seconds: lib/Service/ViewStore.php. */
export type Trim = { start: number; end: number };

/** `m:ss.s`: a trim's ends, to a tenth, so two a few frames apart don't read the same. */
const tenths = (t: number) => {
  const n = Math.floor(t * 10);
  return `${Math.floor(n / 600)}:${String(Math.floor((n % 600) / 10)).padStart(2, '0')}.${n % 10}`;
};

/**
 * What the video controls need for trimming: the trim kept now, the time
 * between frames, and how to save a trim, or null where this user can't.
 * `cut` is set when the copy being played was cut to a trim, so it has none
 * of the rest of the clip to show.
 */
type Trimming = {
  trim: Trim | null;
  cut: boolean;
  period: () => number;
  /**
   * How many frames the clip has from the copy's first, where the server
   * counted both lenses: the copy can hold one more, where one lens ran longer.
   */
  frames: () => number | null;
  save: ((trim: Trim | null) => Promise<void>) | null;
  say: (text: string, seconds?: number) => void;
};

type Controls = {
  bar: HTMLElement;
  /** Shows the trimming controls in place of the others, if this user may trim. */
  startTrimming: () => void;
  /** A key for the controls: I, O, Enter and Escape while trimming. Returns whether it was taken. */
  key: (e: KeyboardEvent) => boolean;
  /** Whether a trim is kept. */
  trimmed: () => boolean;
};

/**
 * Play and pause, a seek bar with the time, and the sound's mute and volume,
 * along the bottom. A trimmed clip plays only the part kept, and its seek bar
 * and time cover only that part. While trimming, the bar holds the trimming
 * controls instead: the same buttons, labels and order as the desktop
 * player's (_video_controls in src/golblick/viewer.py in the library).
 *
 * The seek bar counts frames, as the desktop's does, so a trim's ends are
 * frames. `period` is the time between them, from the steadying track, which
 * reads the camera's own frame times; the stored ends are frame times, which
 * the server reads back with the copy's own rate.
 */
function videoControls(video: HTMLVideoElement, redraw: () => void, trimming: Trimming): Controls {
  const bar = document.createElement('div');
  bar.dataset.golblickControls = '';
  bar.style.cssText = 'position:absolute;left:12px;right:12px;bottom:12px;z-index:1;display:flex;align-items:center;gap:10px;'
    + 'padding:6px 10px;border-radius:22px;background:rgba(0,0,0,.55);color:#fff;font-size:13px;';
  // The sphere listens for drags on the canvas; keep the bar's own clicks and drags to itself.
  for (const type of ['pointerdown', 'pointermove', 'wheel', 'touchstart', 'touchmove']) {
    bar.addEventListener(type, (e) => e.stopPropagation(), { passive: true });
  }
  const page = () => {
    const div = document.createElement('div');
    div.style.cssText = 'flex:1;display:flex;align-items:center;gap:10px;min-width:0;';
    return div;
  };
  const playingPage = page();
  const trimmingPage = page();
  trimmingPage.hidden = true;
  trimmingPage.style.display = 'none';

  const button = (label: string, icon?: string): HTMLButtonElement => {
    const b = document.createElement('button');
    b.type = 'button';
    b.title = label;
    b.setAttribute('aria-label', label);
    if (icon) b.innerHTML = svgIcon(icon, 20);
    b.style.cssText = 'flex:none;width:36px;height:36px;border:0;border-radius:50%;background:transparent;color:#fff;'
      + 'cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0;';
    return b;
  };
  const label = () => {
    const span = document.createElement('span');
    span.style.cssText = 'flex:none;font-variant-numeric:tabular-nums;white-space:nowrap;';
    return span;
  };
  const play = button('Play');
  const mute = button('Mute');
  const time = label();
  const seek = document.createElement('input');
  seek.type = 'range';
  seek.min = '0';
  seek.step = '1';
  seek.value = '0';
  seek.setAttribute('aria-label', 'Position');
  seek.style.cssText = 'flex:1;min-width:60px;accent-color:#fff;';
  const volume = document.createElement('input');
  volume.type = 'range';
  volume.min = '0';
  volume.max = '1';
  volume.step = 'any';
  volume.setAttribute('aria-label', 'Volume');
  volume.style.cssText = 'flex:none;width:72px;accent-color:#fff;';
  video.volume = storedVolume();
  // Mute and volume stay together at the end, after the steadying toggles.
  const sound = document.createElement('div');
  sound.style.cssText = 'flex:none;display:flex;align-items:center;gap:4px;';

  const trimPlay = button('Play');
  const at = label();
  const startHere = button('Start the trim here (I)', mdiFormatHorizontalAlignLeft);
  const track = trimTrack();
  const endHere = button('End the trim here (O)', mdiFormatHorizontalAlignRight);
  const whole = button('Play entire video', mdiArrowExpandHorizontal);
  const keeps = label();
  const cancel = button('Cancel trimming (Esc)', mdiClose);
  const done = button('Save trimmed clip (Enter)', mdiCheck);

  // Frames. A seek goes to the middle of a frame, and a time is read as the
  // frame it falls in, a little early, so a frame's own start (what the
  // browser reports for a frame drawn) and the middle both read as that frame
  // when the period is slightly off over a long clip.
  const clock = (t: number) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`;
  const period = () => trimming.period();
  const frames = () => {
    const played = Number.isFinite(video.duration) && video.duration > 0 ? Math.round(video.duration / period()) : 1;
    const clip = trimming.frames();
    return Math.max(1, clip === null ? played : Math.min(played, clip));
  };
  const frameAt = (t: number) => Math.max(0, Math.min(frames() - 1, Math.round(t / period() - 0.25)));
  const seekTo = (frame: number) => { video.currentTime = (frame + 0.5) * period(); };
  const current = () => frameAt(video.currentTime);

  let kept = trimming.trim;
  let choosing = false;
  let draft: [number, number] = [0, 0];
  let opened: [number, number] = [0, 0]; // the draft trimming started from
  let clearing = false; // "Play entire video" on a cut copy, which has none of the rest to show
  /** The trim as frames, the first and the last kept, both included: golblick.views.trim_frames. */
  const keptFrames = (): [number, number] => {
    const n = frames();
    if (!kept) return [0, n - 1];
    const first = Math.min(n - 1, Math.max(0, Math.round(kept.start / period())));
    return [first, Math.min(n - 1, Math.max(first, Math.round(kept.end / period()) - 1))];
  };
  /** While trimming, the part chosen so far; otherwise the part kept. */
  const selection = () => (choosing ? draft : keptFrames());

  const update = () => {
    const playing = !video.paused && !video.ended;
    for (const b of [play, trimPlay]) {
      b.innerHTML = svgIcon(playing ? mdiPause : mdiPlay, 22);
      b.title = playing ? 'Pause' : 'Play';
      b.setAttribute('aria-label', b.title);
    }
    mute.innerHTML = svgIcon(video.muted ? mdiVolumeOff : mdiVolumeHigh, 20);
    mute.title = video.muted ? 'Unmute' : 'Mute';
    mute.setAttribute('aria-label', mute.title);
    if (document.activeElement !== volume) volume.value = String(video.muted ? 0 : video.volume);
    const [first, last] = keptFrames();
    const frame = current();
    seek.min = String(first);
    seek.max = String(last);
    if (document.activeElement !== seek) seek.value = String(frame);
    time.textContent = `${clock((Math.max(first, frame) - first) * period())} / ${clock((last + 1 - first) * period())}`;
    at.textContent = tenths(frame * period());
    const [from, to] = selection();
    const n = frames();
    whole.disabled = trimming.cut ? clearing || kept === null : from === 0 && to === n - 1;
    whole.style.opacity = whole.disabled ? '.4' : '1';
    keeps.textContent = clearing ? 'Keeps the entire video'
      : `Keeps ${tenths((to + 1 - from) * period())} of ${tenths(n * period())}`;
    track.draw(n, selection(), frame);
  };

  // Playing covers only the selection, and starts again from its start once it has run out.
  const toggle = () => {
    if (!video.paused && !video.ended) {
      video.pause();
      return;
    }
    void video.play();
  };
  video.addEventListener('play', () => {
    const [first, last] = selection();
    const frame = current();
    if (frame < first || frame >= last) seekTo(first);
  });
  const stopAtEnd = (t: number) => {
    const [, last] = selection();
    if (!video.paused && frameAt(t) >= last) {
      video.pause();
      seekTo(last);
    }
  };
  // Each frame drawn, where the browser says; timeupdate alone comes four times a second.
  video.addEventListener('timeupdate', () => stopAtEnd(video.currentTime));
  if ('requestVideoFrameCallback' in video) {
    const onFrame = (_now: number, frame: VideoFrameCallbackMetadata) => {
      stopAtEnd(frame.mediaTime);
      video.requestVideoFrameCallback(onFrame);
    };
    video.requestVideoFrameCallback(onFrame);
  }
  // A trimmed clip opens at its start.
  video.addEventListener('loadedmetadata', () => { if (kept) seekTo(keptFrames()[0]); }, { once: true });

  const choose = (first: number, last: number, entire = false) => {
    const n = frames();
    clearing = entire && trimming.cut;
    first = Math.max(0, Math.min(n - 1, first));
    draft = [first, Math.max(first, Math.min(n - 1, last))];
    update();
  };
  const setIn = () => {
    const frame = current();
    const [, last] = draft;
    choose(frame, frame <= last ? last : frames() - 1);
  };
  const setOut = () => {
    const frame = current();
    const [first] = draft;
    choose(frame >= first ? first : 0, frame);
  };
  const show = (on: boolean) => {
    playingPage.hidden = on;
    playingPage.style.display = on ? 'none' : 'flex';
    trimmingPage.hidden = !on;
    trimmingPage.style.display = on ? 'flex' : 'none';
    // Kept on screen while trimming: autoHide() looks for this.
    if (on) bar.dataset.golblickTrimming = '';
    else delete bar.dataset.golblickTrimming;
  };
  const startTrimming = () => {
    if (choosing || trimming.save === null) return;
    // Without its length there are no frames to choose from, and Save would keep one or none.
    if (!(Number.isFinite(video.duration) && video.duration > 0)) {
      trimming.say('The video can be trimmed once it has been stitched and has loaded.');
      return;
    }
    video.pause();
    choosing = true;
    draft = opened = keptFrames();
    clearing = false;
    show(true);
    update();
    trimming.say('Drag the handles to choose the part of the video you want to keep, or press I at its first frame and O at its last · Enter saves your selection · Esc cancels the trimming process', 8);
  };
  const backInside = () => {
    const [first, last] = keptFrames();
    const frame = current();
    if (frame < first || frame > last) seekTo(Math.max(first, Math.min(last, frame)));
    update();
  };
  const finish = (keep: boolean) => {
    if (!choosing) return;
    choosing = false;
    show(false);
    if (keep && !clearing && draft[0] === opened[0] && draft[1] === opened[1]) {
      trimming.say('The trim hasn\'t changed.');
    } else if (keep && trimming.save) {
      const n = frames();
      const [first, last] = draft;
      // All of a cut copy is still only a part of the clip.
      const all = trimming.cut ? clearing : first === 0 && last === n - 1;
      const trim = all ? null : { start: first * period(), end: (last + 1) * period() };
      const before = kept;
      kept = trim;
      trimming.save(trim).then(() => {
        if (trim === null && trimming.cut) trimming.say('Trim cleared: the whole video will play once its stitched copy has been made again.', 5);
        else if (trim === null) trimming.say('Trim cleared: the whole video will play.');
        else {
          trimming.say(`Trim data saved: the video will now play from ${tenths(trim.start)} to ${tenths(trim.end)} of ${tenths(n * period())}. The video file itself has not been modified.`, 5);
        }
      }).catch((e: Error) => {
        trimming.say(`Couldn't save the trim: ${e.message}`, 8);
        if (kept !== trim) return; // another has been saved since
        kept = before;
        if (choosing) update();
        else backInside();
      });
    }
    backInside();
  };

  play.addEventListener('click', toggle);
  trimPlay.addEventListener('click', toggle);
  mute.addEventListener('click', () => {
    video.muted = !video.muted;
    if (!video.muted && video.volume === 0) video.volume = 1;
  });
  volume.addEventListener('input', () => {
    video.volume = Number(volume.value);
    video.muted = video.volume === 0;
    rememberVolume(video.volume);
  });
  seek.addEventListener('input', () => seekTo(Number(seek.value)));
  startHere.addEventListener('click', setIn);
  endHere.addEventListener('click', setOut);
  whole.addEventListener('click', () => choose(0, frames() - 1, true));
  cancel.addEventListener('click', () => finish(false));
  done.addEventListener('click', () => finish(true));
  track.onMove = (handle, frame) => {
    const [first, last] = draft;
    if (handle === 'in') {
      frame = Math.min(frame, last);
      choose(frame, last);
    } else if (handle === 'out') {
      frame = Math.max(frame, first);
      choose(first, frame);
    }
    seekTo(frame);
  };
  // A paused video only shows the new frame once it has decoded it; redraw then.
  video.addEventListener('seeked', () => {
    if ('requestVideoFrameCallback' in video) video.requestVideoFrameCallback(() => redraw());
    else redraw();
    update();
  });
  for (const type of ['play', 'pause', 'ended', 'timeupdate', 'volumechange', 'durationchange']) {
    video.addEventListener(type, update);
  }
  update();

  sound.append(mute, volume);
  playingPage.append(play, time, seek, sound);
  trimmingPage.append(trimPlay, at, startHere, track.element, endHere, whole, keeps, cancel, done);
  bar.append(playingPage, trimmingPage);

  const key = (e: KeyboardEvent): boolean => {
    if (!choosing) return false;
    switch (e.key) {
      case 'i': case 'I': setIn(); return true;
      case 'o': case 'O': setOut(); return true;
      // The button in focus is Cancel: that's what Enter presses.
      case 'Enter': finish(e.target !== cancel); return true;
      case 'Escape': finish(false); return true;
      default: return false;
    }
  };
  return { bar, startTrimming, key, trimmed: () => kept !== null };
}

/**
 * The whole clip as a track, the part chosen bright between two handles, and
 * the frame on screen: _TrimTrack in the desktop player. A press near a handle
 * drags it, anywhere else drags the frame on screen.
 */
function trimTrack() {
  const HANDLE = 10;
  const GRAB = 14;
  const element = document.createElement('div');
  element.setAttribute('role', 'group');
  element.setAttribute('aria-label', 'Part of the video to keep');
  element.style.cssText = 'flex:1;min-width:80px;height:36px;position:relative;cursor:pointer;touch-action:none;';
  const part = (css: string) => {
    const div = document.createElement('div');
    div.style.cssText = `position:absolute;${css}`;
    element.append(div);
    return div;
  };
  part(`left:${HANDLE}px;right:${HANDLE}px;top:16px;height:4px;border-radius:2px;background:rgba(255,255,255,.24);`);
  const band = part('top:15px;height:6px;background:rgba(255,255,255,.86);');
  const handles = [0, 1].map(() => part(`top:5px;width:${HANDLE}px;height:26px;margin-left:-${HANDLE / 2}px;border-radius:3px;`
    // A grip down the middle of each, as the desktop's has.
    + 'background:linear-gradient(to right,#fff 4px,rgba(0,0,0,.6) 4px 6px,#fff 6px);'));
  const head = part('top:2px;width:3px;height:32px;margin-left:-1.5px;border-radius:1.5px;background:rgb(255,200,40);');

  let frames = 1;
  let chosen: [number, number] = [0, 0];
  let shown = 0;
  const span = () => ({ left: HANDLE, width: Math.max(1, element.clientWidth - 2 * HANDLE) });
  const xOf = (frame: number) => { const { left, width } = span(); return left + (width * frame) / Math.max(1, frames - 1); };
  const frameAt = (x: number) => {
    const { left, width } = span();
    return Math.round(Math.max(0, Math.min(1, (x - left) / width)) * (frames - 1));
  };
  const near = (x: number): 'in' | 'out' | null => {
    const [first, last] = chosen;
    const d = { in: Math.abs(x - xOf(first)), out: Math.abs(x - xOf(last)) };
    if (d.in > GRAB && d.out > GRAB) return null;
    if (first === last) return x < xOf(first) ? 'in' : 'out';   // both ends on one frame: the side pressed
    return d.in <= d.out ? 'in' : 'out';
  };

  const api = {
    element,
    onMove: (_handle: 'in' | 'out' | 'playhead', _frame: number) => {},
    draw(n: number, selection: [number, number], frame: number) {
      frames = n;
      chosen = selection;
      shown = frame;
      const [x0, x1] = [xOf(selection[0]), xOf(selection[1])];
      band.style.left = `${x0}px`;
      band.style.width = `${x1 - x0}px`;
      handles[0].style.left = `${x0}px`;
      handles[1].style.left = `${x1}px`;
      head.style.left = `${xOf(frame)}px`;
    },
  };
  let dragging: 'in' | 'out' | 'playhead' | null = null;
  const x = (e: PointerEvent) => e.clientX - element.getBoundingClientRect().left;
  element.addEventListener('pointerdown', (e) => {
    element.setPointerCapture(e.pointerId);
    dragging = near(x(e)) ?? 'playhead';
    api.onMove(dragging, frameAt(x(e)));
  });
  element.addEventListener('pointermove', (e) => {
    if (dragging !== null) api.onMove(dragging, frameAt(x(e)));
    else element.style.cursor = near(x(e)) !== null ? 'ew-resize' : 'pointer';
  });
  for (const type of ['pointerup', 'pointercancel']) element.addEventListener(type, () => { dragging = null; });
  // Redrawn as the bar's width changes, so the handles stay on their frames.
  new ResizeObserver(() => api.draw(frames, chosen, shown)).observe(element);
  return api;
}
