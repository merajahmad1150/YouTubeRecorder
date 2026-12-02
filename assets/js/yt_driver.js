/*
 * YouTubeRecorder - player driver. Injected after the page loads.
 * Talks to YouTube's own player API (movie_player) - the same calls that
 * "force HD" userscripts use - to pick quality, seek, play and detect ads.
 */
(() => {
  'use strict';
  const NS = (window.ytr = window.ytr || {});
  const LEVELS = { 144: 'tiny', 240: 'small', 360: 'medium', 480: 'large', 720: 'hd720',
                   1080: 'hd1080', 1440: 'hd1440', 2160: 'hd2160', 2880: 'hd2880', 4320: 'highres' };
  const HEIGHTS = {}; Object.keys(LEVELS).forEach((h) => { HEIGHTS[LEVELS[h]] = Number(h); });

  NS.player = () => document.getElementById('movie_player') || document.querySelector('.html5-video-player');
  NS.video = () => document.querySelector('video.html5-main-video') || document.querySelector('video');
  NS.levelForHeight = (h) => LEVELS[h] || null;
  NS.heightForLevel = (l) => HEIGHTS[l] || null;
  NS.adShowing = () => !!document.querySelector('.html5-video-player.ad-showing');

  NS.skipAd = () => {
    const b = document.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern, .ytp-ad-skip-button-container button');
    if (b) { b.click(); return true; }
    return false;
  };

  NS.pageProblem = () => {
    const txt = (document.body && document.body.innerText || '').slice(0, 6000);
    const checks = [
      ['bot_check', /confirm you.?re not a bot|unusual traffic/i],
      ['sign_in_required', /sign in to confirm your age|this video may be inappropriate|sign in to watch/i],
      ['unavailable', /video unavailable|this video isn.?t available|private video/i],
      ['members_only', /members.only|join this channel/i],
      ['consent', /before you continue to youtube|accept all/i],
    ];
    for (const [k, re] of checks) if (re.test(txt)) return k;
    return null;
  };

  NS.acceptConsent = () => {
    const btn = [...document.querySelectorAll('button')].find((b) => /accept all|i agree|reject all/i.test(b.innerText || ''));
    if (btn) { btn.click(); return true; }
    return false;
  };

  NS.info = () => {
    const p = NS.player(), v = NS.video();
    const o = { hasPlayer: !!p, hasVideo: !!v, url: location.href };
    if (p) {
      const g = (fn, ...a) => { try { return typeof p[fn] === 'function' ? p[fn](...a) : undefined; } catch (e) { return undefined; } };
      o.levels = g('getAvailableQualityLevels') || [];
      o.quality = g('getPlaybackQuality');
      o.time = g('getCurrentTime');
      o.duration = g('getDuration');
      o.state = g('getPlayerState');
      const vd = g('getVideoData') || {};
      o.title = vd.title; o.videoId = vd.video_id; o.isLive = vd.isLive;
    }
    o.ad = NS.adShowing();
    if (v) {
      o.vw = v.videoWidth; o.vh = v.videoHeight; o.paused = v.paused; o.rate = v.playbackRate;
      o.readyState = v.readyState; o.vtime = v.currentTime;
      try { const q = v.getVideoPlaybackQuality(); o.dropped = q.droppedVideoFrames; o.total = q.totalVideoFrames; } catch (e) {}
      try { const b = v.buffered; o.bufEnd = b.length ? b.end(b.length - 1) : 0; } catch (e) {}
    }
    return o;
  };

  NS.setQuality = (level) => {
    const p = NS.player(); const out = { ok: false };
    if (!p) { out.err = 'no player'; return out; }
    try {
      if (typeof p.setPlaybackQualityRange === 'function') { p.setPlaybackQualityRange(level, level); out.range = true; }
      if (typeof p.setPlaybackQuality === 'function') { p.setPlaybackQuality(level); out.sq = true; }
      out.ok = !!(out.range || out.sq);
      out.now = typeof p.getPlaybackQuality === 'function' ? p.getPlaybackQuality() : null;
    } catch (e) { out.err = String(e); }
    return out;
  };

  NS.seek = (t) => { const p = NS.player(); if (p && p.seekTo) { p.seekTo(t, true); return true; } const v = NS.video(); if (v) { v.currentTime = t; return true; } return false; };
  NS.play = () => { const p = NS.player(); const v = NS.video(); try { if (p && p.playVideo) p.playVideo(); else if (v) v.play(); } catch (e) {} return true; };
  NS.pause = () => { const p = NS.player(); const v = NS.video(); try { if (p && p.pauseVideo) p.pauseVideo(); else if (v) v.pause(); } catch (e) {} return true; };
  NS.setRate = (r) => { const v = NS.video(); if (v) { try { v.playbackRate = r; const p = NS.player(); if (p && p.setPlaybackRate) p.setPlaybackRate(r); } catch (e) {} return v.playbackRate; } return null; };
  NS.mute = (m) => { const v = NS.video(); if (v) v.muted = !!m; return true; };
})();
