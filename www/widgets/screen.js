import { API, PANEL_HEADERS, PREVIEW, curPage, h, haptic, pages, t } from '../main.js';
import { W } from '../registry.js';

// Live Laptop Screen Mirror + Full Touch & Keyboard Remote Control widget.
W.screen = {
  needs: ['tick'],
  create(box, { o, page }) {
    box.classList.add('cam', 'pb-screen');
    box.style.cssText += ';display:flex;flex-direction:column;padding:0;overflow:hidden;position:relative;background:#05070b;';

    const stage = h('div', 'pb-screen-stage');
    stage.style.cssText = 'position:relative;flex:1;min-height:0;display:flex;align-items:center;justify-content:center;overflow:hidden;touch-action:none;user-select:none;';

    const img = h('img', 'pb-screen-img');
    img.alt = 'Laptop screen';
    img.draggable = false;
    img.style.cssText = 'max-width:100%;max-height:100%;width:100%;height:100%;object-fit:contain;display:block;pointer-events:none;';

    const status = h('div', 'empty', 'Connecting to laptop screen...');
    status.style.cssText = 'position:absolute;inset:0;display:flex;align-items:center;justify-content:center;background:rgba(5,7,11,.75);font-size:13px;pointer-events:none;';

    const ripple = h('div');
    ripple.style.cssText = 'position:absolute;width:22px;height:22px;border-radius:50%;border:2px solid #2dd4bf;transform:translate(-50%,-50%) scale(0);opacity:0;pointer-events:none;transition:transform .22s ease-out,opacity .22s ease-out;';

    stage.append(img, ripple, status);

    const bar = h('div', 'pb-screen-bar');
    bar.style.cssText = 'display:flex;align-items:center;gap:6px;padding:6px 8px;background:rgba(15,20,28,.94);border-top:1px solid rgba(255,255,255,.08);flex-wrap:nowrap;overflow-x:auto;';

    const controlOn = o.control !== false;
    let rightMode = false;
    let fps = Math.max(2, Math.min(15, Number(o.fps) || 8));

    const mkBtn = (label, onClick, cls = '') => {
      const b = h('button', cls, label);
      b.type = 'button';
      b.style.cssText = 'flex:none;background:rgba(255,255,255,.08);color:#eef2f6;border:1px solid rgba(255,255,255,.12);border-radius:8px;padding:5px 9px;font:600 11.5px/1.2 system-ui,sans-serif;cursor:pointer;white-space:nowrap;';
      b.addEventListener('click', (e) => { e.stopPropagation(); haptic(); onClick(b); });
      return b;
    };

    let inputWs = null;
    const getInputWsUrl = () => {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      if (location.host && !location.host.includes('androidplatform.net')) return `${proto}//${location.host}/api/trackpad`;
      return 'ws://127.0.0.1:8765/api/trackpad';
    };

    const sendInput = (payload) => {
      if (!controlOn || PREVIEW) return;
      if (inputWs && inputWs.readyState === WebSocket.OPEN) {
        inputWs.send(JSON.stringify(payload));
      } else {
        fetch('/api/trackpad', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...PANEL_HEADERS },
          body: JSON.stringify(payload),
          cache: 'no-store',
        }).catch(() => {});
      }
    };

    const connectInputWs = () => {
      if (!controlOn || PREVIEW || (inputWs && inputWs.readyState <= 1)) return;
      try {
        inputWs = new WebSocket(getInputWsUrl());
      } catch (_) {}
    };

    const textInput = h('input');
    textInput.type = 'text';
    textInput.placeholder = controlOn ? 'Type to laptop…' : 'View only';
    textInput.disabled = !controlOn;
    textInput.autocomplete = 'off';
    textInput.style.cssText = 'flex:1;min-width:105px;background:rgba(0,0,0,.35);color:#eef2f6;border:1px solid rgba(255,255,255,.14);border-radius:8px;padding:5px 8px;font:12px/1.2 system-ui,sans-serif;outline:none;';
    textInput.addEventListener('keydown', (e) => {
      e.stopPropagation();
      if (e.key === 'Enter') {
        if (textInput.value) {
          sendInput({ type: 'type', text: textInput.value });
          textInput.value = '';
        }
        sendInput({ type: 'key', key: 'enter' });
        e.preventDefault();
      } else if (e.key === 'Backspace' && !textInput.value) {
        sendInput({ type: 'key', key: 'backspace' });
      }
    });

    const sendBtn = mkBtn('Send', () => {
      if (textInput.value) {
        sendInput({ type: 'type', text: textInput.value });
        textInput.value = '';
      }
    });
    const modeBtn = mkBtn('L-Click', (b) => {
      rightMode = !rightMode;
      b.textContent = rightMode ? 'R-Click' : 'L-Click';
      b.style.borderColor = rightMode ? '#f59e0b' : 'rgba(255,255,255,.12)';
      b.style.color = rightMode ? '#fbbf24' : '#eef2f6';
    });
    const winBtn = mkBtn('Win', () => sendInput({ type: 'key', key: 'win' }));
    const altTabBtn = mkBtn('Alt+Tab', () => sendInput({ type: 'hotkey', keys: ['alt', 'tab'] }));
    const escBtn = mkBtn('Esc', () => sendInput({ type: 'key', key: 'esc' }));
    const enterBtn = mkBtn('↵', () => sendInput({ type: 'key', key: 'enter' }));
    const backBtn = mkBtn('⌫', () => sendInput({ type: 'key', key: 'backspace' }));
    const upBtn = mkBtn('↑', () => sendInput({ type: 'scroll', delta: -12 }));
    const downBtn = mkBtn('↓', () => sendInput({ type: 'scroll', delta: 12 }));

    if (controlOn) {
      bar.append(modeBtn, textInput, sendBtn, enterBtn, backBtn, escBtn, winBtn, altTabBtn, upBtn, downBtn);
    } else {
      bar.append(h('span', 'hint', 'View-only mode (enable Control in widget settings)'));
    }

    box.append(stage, bar);

    // Map touch/click coordinates onto the rendered contain-fitted image rect
    const toNorm = (clientX, clientY) => {
      const rect = img.getBoundingClientRect();
      const nw = img.naturalWidth || 16;
      const nh = img.naturalHeight || 9;
      const boxRatio = rect.width / Math.max(1, rect.height);
      const imgRatio = nw / Math.max(1, nh);
      let rw = rect.width, rh = rect.height, ox = rect.left, oy = rect.top;
      if (imgRatio > boxRatio) {
        rh = rect.width / imgRatio;
        oy = rect.top + (rect.height - rh) / 2;
      } else {
        rw = rect.height * imgRatio;
        ox = rect.left + (rect.width - rw) / 2;
      }
      const nx = Math.max(0, Math.min(1, (clientX - ox) / Math.max(1, rw)));
      const ny = Math.max(0, Math.min(1, (clientY - oy) / Math.max(1, rh)));
      return { nx, ny, localX: clientX - rect.left, localY: clientY - rect.top };
    };

    const showRipple = (lx, ly, color = '#2dd4bf') => {
      ripple.style.borderColor = color;
      ripple.style.left = `${lx}px`;
      ripple.style.top = `${ly}px`;
      ripple.style.transition = 'none';
      ripple.style.transform = 'translate(-50%,-50%) scale(.2)';
      ripple.style.opacity = '1';
      requestAnimationFrame(() => {
        ripple.style.transition = 'transform .24s ease-out,opacity .24s ease-out';
        ripple.style.transform = 'translate(-50%,-50%) scale(1.6)';
        ripple.style.opacity = '0';
      });
    };

    let holdTimer = null, downPos = null, longPressed = false;
    stage.addEventListener('pointerdown', (e) => {
      if (!controlOn || PREVIEW) return;
      e.stopPropagation();
      connectInputWs();
      downPos = { x: e.clientX, y: e.clientY, t: Date.now() };
      longPressed = false;
      holdTimer = setTimeout(() => {
        longPressed = true;
        const p = toNorm(e.clientX, e.clientY);
        showRipple(p.localX, p.localY, '#f59e0b');
        haptic();
        sendInput({ type: 'screen_rightclick', nx: p.nx, ny: p.ny });
      }, 480);
    });
    stage.addEventListener('pointermove', (e) => {
      if (!downPos) return;
      if (Math.hypot(e.clientX - downPos.x, e.clientY - downPos.y) > 10) {
        clearTimeout(holdTimer);
      }
    });
    stage.addEventListener('pointerup', (e) => {
      clearTimeout(holdTimer);
      if (!downPos || !controlOn || PREVIEW) { downPos = null; return; }
      const moved = Math.hypot(e.clientX - downPos.x, e.clientY - downPos.y);
      downPos = null;
      if (longPressed || moved > 14) return;
      e.stopPropagation();
      const p = toNorm(e.clientX, e.clientY);
      showRipple(p.localX, p.localY, rightMode ? '#f59e0b' : '#2dd4bf');
      haptic();
      sendInput({ type: rightMode ? 'screen_rightclick' : 'screen_click', nx: p.nx, ny: p.ny });
    });
    stage.addEventListener('pointercancel', () => { clearTimeout(holdTimer); downPos = null; });
    stage.addEventListener('contextmenu', (e) => e.preventDefault());

    let alive = true, running = false, currentUrl = null, inflight = null;
    const visible = () => alive && box.isConnected && !document.hidden && !document.body.classList.contains('night')
      && pages[curPage] === page && !box.closest('.stack-item:not(.active)');

    const fetchFrame = async () => {
      const ctl = new AbortController();
      inflight = ctl;
      try {
        const r = await fetch(`${API}/screen/frame?q=62&w=1280`, { cache: 'no-store', headers: PANEL_HEADERS, signal: ctl.signal });
        if (!r.ok) {
          status.textContent = 'Screen stream unavailable';
          status.hidden = false;
          return 1500;
        }
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        if (!visible()) { URL.revokeObjectURL(url); return 500; }
        if (currentUrl) URL.revokeObjectURL(currentUrl);
        currentUrl = url;
        img.src = url;
        status.hidden = true;
        return 1000 / fps;
      } catch (_) {
        if (alive) {
          status.textContent = t('w.offline') || 'Offline';
          status.hidden = false;
        }
        return 1500;
      } finally {
        inflight = null;
      }
    };

    const loop = async () => {
      if (running) return;
      running = true;
      connectInputWs();
      try {
        while (visible()) {
          const started = Date.now();
          const wait = await fetchFrame();
          if (!visible()) break;
          await new Promise((r) => setTimeout(r, Math.max(15, wait - (Date.now() - started))));
        }
      } finally {
        running = false;
      }
    };

    return {
      update() { if (visible()) loop(); },
      destroy() {
        alive = false;
        clearTimeout(holdTimer);
        if (inflight) inflight.abort();
        if (inputWs) try { inputWs.close(); } catch (_) {}
        if (currentUrl) URL.revokeObjectURL(currentUrl);
      },
    };
  },
};
