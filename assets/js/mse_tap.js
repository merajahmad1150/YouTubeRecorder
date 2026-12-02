/*
 * YouTubeRecorder - MSE "stream tap" (runs inside the page BEFORE any page script).
 *
 * What it does: the YouTube player feeds the browser's decoder through the
 * Media Source Extensions API (SourceBuffer.appendBuffer). Those buffers are
 * the ORIGINAL encoded video/audio segments YouTube sends. We copy every
 * appended buffer out to the recorder (via the CDP binding window.__ytr_chunk)
 * together with the time range the browser itself reports for it. Nothing is
 * re-encoded, so the recording is bit-exact to the stream that was played,
 * and video/audio stay on YouTube's own shared timeline (sync is preserved).
 *
 * It also (optionally) hides VP9/AV1 from the player (like the h264ify
 * extension) so a modest laptop can use hardware H.264 decoding.
 */
(() => {
  'use strict';
  if (window.__ytr_tap_installed) return;
  window.__ytr_tap_installed = true;

  const CFG = window.__ytr_cfg || {};
  const NS = (window.ytr = window.ytr || {});
  const tap = (NS.tap = {
    enabled: true, seq: 0, sbs: [], pending: 0, bytes: 0, chunks: 0,
    errors: [], lastAppendAt: 0, firstAppendAt: 0, hookedMediaSource: false,
  });

  // ---------------------------------------------------------------- helpers
  const nowMs = () => performance.now();
  const adShowing = () => !!document.querySelector('.html5-video-player.ad-showing');
  const mainVideo = () => document.querySelector('video.html5-main-video') || document.querySelector('video');

  const send = (obj) => {
    try {
      if (typeof window.__ytr_chunk === 'function') window.__ytr_chunk(JSON.stringify(obj));
      else tap.errors.push('binding __ytr_chunk missing');
    } catch (e) { tap.errors.push('send: ' + e); }
  };

  const toB64 = (u8) => new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => { const s = fr.result; resolve(s.substring(s.indexOf('base64,') + 7)); };
    fr.onerror = () => reject(fr.error);
    fr.readAsDataURL(new Blob([u8]));
  });

  const ranges = (sb) => {
    const out = [];
    try { const b = sb.buffered; for (let i = 0; i < b.length; i++) out.push([b.start(i), b.end(i)]); } catch (e) {}
    return out;
  };

  // portions of `cur` not covered by `pre`
  const addedRange = (pre, cur) => {
    let lo = Infinity, hi = -Infinity;
    for (const [s, e] of cur) {
      let pieces = [[s, e]];
      for (const [ps, pe] of pre) {
        const next = [];
        for (const [a, b] of pieces) {
          if (pe <= a || ps >= b) { next.push([a, b]); continue; }
          if (ps > a) next.push([a, ps]);
          if (pe < b) next.push([pe, b]);
        }
        pieces = next;
      }
      for (const [a, b] of pieces) if (b - a > 0.001) { lo = Math.min(lo, a); hi = Math.max(hi, b); }
    }
    return lo === Infinity ? null : [lo, hi];
  };

  // ------------------------------------------------ codec filter (h264ify)
  const block = (CFG.blockCodecs || []).map((s) => String(s).toLowerCase());
  const isBlocked = (type) => {
    if (!block.length) return false;
    const t = String(type || '').toLowerCase();
    return block.some((b) => t.indexOf(b) !== -1);
  };
  try {
    if (block.length) {
      const origITS = MediaSource.isTypeSupported.bind(MediaSource);
      MediaSource.isTypeSupported = (t) => (isBlocked(t) ? false : origITS(t));
      const origCPT = HTMLMediaElement.prototype.canPlayType;
      HTMLMediaElement.prototype.canPlayType = function (t) { return isBlocked(t) ? '' : origCPT.call(this, t); };
      if (navigator.mediaCapabilities && navigator.mediaCapabilities.decodingInfo) {
        const origDI = navigator.mediaCapabilities.decodingInfo.bind(navigator.mediaCapabilities);
        navigator.mediaCapabilities.decodingInfo = (cfg) => {
          const ct = cfg && ((cfg.video && cfg.video.contentType) || (cfg.audio && cfg.audio.contentType));
          if (isBlocked(ct)) return Promise.resolve({ supported: false, smooth: false, powerEfficient: false });
          return origDI(cfg);
        };
      }
    }
  } catch (e) { tap.errors.push('codec filter: ' + e); }

  // ------------------------------------------------------------- MSE hooks
  try {
    const MS = window.MediaSource || window.ManagedMediaSource;
    if (!MS) { tap.errors.push('no MediaSource in this context'); return; }

    const origAdd = MS.prototype.addSourceBuffer;
    MS.prototype.addSourceBuffer = function (mime) {
      const sb = origAdd.apply(this, arguments);
      try {
        const id = tap.sbs.length + 1;
        const kind = /^audio/i.test(String(mime)) ? 'audio' : 'video';
        sb.__ytr = { id, mime: String(mime), kind, queue: [] };
        tap.sbs.push({ id, mime: String(mime), kind });
        sb.addEventListener('updateend', () => onUpdateEnd(sb));
        sb.addEventListener('error', () => tap.errors.push('sb' + id + ' error event'));
        send({ type: 'sb', id, mime: String(mime), kind, wall: Date.now() });
      } catch (e) { tap.errors.push('addSourceBuffer hook: ' + e); }
      return sb;
    };
    tap.hookedMediaSource = true;

    const origAppend = SourceBuffer.prototype.appendBuffer;
    SourceBuffer.prototype.appendBuffer = function (data) {
      const info = this.__ytr;
      let queued = null;
      if (info && tap.enabled) {
        try {
          let u8;
          if (data instanceof ArrayBuffer) u8 = new Uint8Array(data.slice(0));
          else u8 = new Uint8Array(data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength));
          const v = mainVideo();
          queued = {
            seq: ++tap.seq, u8, vt: v ? v.currentTime : -1, ad: adShowing(),
            to: this.timestampOffset, pre: ranges(this), at: nowMs(),
          };
          info.queue.push(queued);
          tap.pending++;
        } catch (e) { tap.errors.push('copy: ' + e); }
      }
      try {
        return origAppend.apply(this, arguments);
      } catch (e) {
        if (queued && info) { const i = info.queue.indexOf(queued); if (i >= 0) info.queue.splice(i, 1); tap.pending--; }
        throw e;
      }
    };

    const onUpdateEnd = (sb) => {
      const info = sb.__ytr;
      if (!info) return;
      const item = info.queue.shift();
      if (!item) return;
      const added = addedRange(item.pre, ranges(sb));
      tap.chunks++; tap.bytes += item.u8.length;
      if (!tap.firstAppendAt) tap.firstAppendAt = nowMs();
      tap.lastAppendAt = nowMs();
      toB64(item.u8).then((b64) => {
        send({
          type: 'chunk', seq: item.seq, sb: info.id, kind: info.kind, mime: info.mime,
          n: item.u8.length, bs: added ? added[0] : null, be: added ? added[1] : null,
          vt: item.vt, ad: item.ad, to: item.to, wall: Date.now(), b64,
        });
      }).catch((e) => tap.errors.push('b64: ' + e)).finally(() => { tap.pending--; });
    };
  } catch (e) {
    tap.errors.push('install failed: ' + e);
  }

  NS.tapStatus = () => ({
    installed: true, chunks: tap.chunks, bytes: tap.bytes, pending: tap.pending,
    sbs: tap.sbs, errors: tap.errors.slice(-5), hooked: tap.hookedMediaSource,
    msAvailable: !!(window.MediaSource || window.ManagedMediaSource),
  });
  NS.tapEnable = (on) => { tap.enabled = !!on; return tap.enabled; };
})();
