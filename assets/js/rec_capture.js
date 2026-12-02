/*
 * YouTubeRecorder - "compatibility recorder" (fallback engine).
 * Records what the <video> element is actually showing using
 * HTMLMediaElement.captureStream() + MediaRecorder. Unlike the stream tap this
 * RE-ENCODES inside the browser, so it is only used if the tap cannot work.
 * A (mediaTime, wallClock) sample is logged ~4x/second so the exact moment
 * of the requested start can be found later even if playback stalled.
 */
(() => {
  'use strict';
  const NS = (window.ytr = window.ytr || {});
  const cap = (NS.cap = { rec: null, seq: 0, pending: 0, bytes: 0, chunks: 0, errors: [], wall0: 0, mime: null, stop: false });

  const send = (o) => { try { window.__ytr_chunk(JSON.stringify(o)); } catch (e) { cap.errors.push('send: ' + e); } };
  const toB64 = (blob) => new Promise((res, rej) => {
    const fr = new FileReader();
    fr.onload = () => { const s = fr.result; res(s.substring(s.indexOf('base64,') + 7)); };
    fr.onerror = () => rej(fr.error);
    fr.readAsDataURL(blob);
  });

  NS.capSupported = (mimes) => (mimes || []).filter((m) => { try { return MediaRecorder.isTypeSupported(m); } catch (e) { return false; } });

  NS.capStart = (opts) => {
    const v = NS.video();
    if (!v) return { ok: false, err: 'no video element' };
    const stream = v.captureStream ? v.captureStream() : (v.mozCaptureStream ? v.mozCaptureStream() : null);
    if (!stream) return { ok: false, err: 'captureStream unsupported' };
    const supported = NS.capSupported(opts.mimes);
    if (!supported.length) return { ok: false, err: 'no supported MediaRecorder mime among ' + JSON.stringify(opts.mimes) };
    cap.mime = supported[0];
    const rec = new MediaRecorder(stream, { mimeType: cap.mime, videoBitsPerSecond: opts.vbps, audioBitsPerSecond: opts.abps });
    cap.rec = rec; cap.stop = false;
    rec.ondataavailable = (e) => {
      if (!e.data || !e.data.size) return;
      const seq = ++cap.seq; cap.pending++; cap.chunks++; cap.bytes += e.data.size;
      toB64(e.data).then((b64) => send({ type: 'rec', seq, n: e.data.size, vt: v.currentTime, wall: performance.now(), b64 }))
        .catch((er) => cap.errors.push('b64: ' + er)).finally(() => { cap.pending--; });
    };
    rec.onerror = (e) => cap.errors.push('recorder error: ' + (e && e.error ? e.error.name : 'unknown'));
    rec.onstart = () => { cap.wall0 = performance.now(); send({ type: 'rec_start', wall: cap.wall0, vt: v.currentTime, mime: cap.mime }); };
    rec.start(opts.slice || 1000);
    // media-time <-> wall-clock samples
    let n = 0;
    const tick = (now, meta) => {
      if (cap.stop) return;
      if ((n++ % 8) === 0) send({ type: 'map', mt: meta.mediaTime, wall: now, frames: meta.presentedFrames });
      v.requestVideoFrameCallback(tick);
    };
    if (v.requestVideoFrameCallback) v.requestVideoFrameCallback(tick);
    return { ok: true, mime: cap.mime };
  };

  NS.capStop = () => new Promise((resolve) => {
    cap.stop = true;
    const rec = cap.rec;
    if (!rec || rec.state === 'inactive') return resolve(true);
    rec.onstop = () => resolve(true);
    try { rec.stop(); } catch (e) { resolve(false); }
  });

  NS.capStatus = () => ({ chunks: cap.chunks, bytes: cap.bytes, pending: cap.pending, errors: cap.errors.slice(-5), state: cap.rec ? cap.rec.state : null, mime: cap.mime });
})();
