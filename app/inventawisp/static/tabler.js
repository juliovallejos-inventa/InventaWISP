/* Inventa ISP · Tema «Tabler»: etiquetas que traen su color escrito en la página (style="background:#…" o .lbl-o con color)
   se pasan al estilo suave del tema con un texto que siempre cumple contraste AA (≥ 4.5) en claro y en oscuro.
   Solo corre con el tema Tabler; guarda el color original en data-tbc para recalcular si cambia el modo. */
(function () {
  const b = document.body;
  if (!b.classList.contains('tm-tabler')) return;
  const hx = s => { const m = String(s).match(/rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/); return m ? [+m[1], +m[2], +m[3]] : null; };
  const lin = v => { v /= 255; return v <= .03928 ? v / 12.92 : Math.pow((v + .055) / 1.055, 2.4); };
  const lum = c => .2126 * lin(c[0]) + .7152 * lin(c[1]) + .0722 * lin(c[2]);
  const cr = (a, c) => { const x = lum(a), y = lum(c); return (Math.max(x, y) + .05) / (Math.min(x, y) + .05); };
  const mix = (a, c, t) => a.map((v, i) => v * t + c[i] * (1 - t));
  const css = c => `rgb(${c.map(v => Math.round(v)).join(',')})`;
  const BL = [255, 255, 255], NG = [11, 18, 32];
  function tonos(c, oscuro, sup) {
    const bg = mix(c, sup, oscuro ? .22 : .12), lado = oscuro ? BL : NG;
    let t = c, s = 0;
    while (cr(t, bg) < 4.6 && s < 1) { s += .04; t = mix(lado, c, s); }
    return { bg: css(bg), t: css(t), borde: css(mix(t, bg, .3)) };
  }
  function pintar(el) {
    const oscuro = b.classList.contains('tm-oscuro'), sup = oscuro ? [24, 36, 51] : BL;
    let o = el.dataset.tbc;
    if (el.classList.contains('lbl-o')) {
      if (!o) { if (!el.style.color) return; o = el.dataset.tbc = el.style.color; }
      const c = hx(o); if (!c) return;
      const k = tonos(c, oscuro, sup); el.style.color = k.t; el.style.borderColor = k.borde; return;
    }
    if (!o) { if (!el.style.backgroundColor) return; o = el.dataset.tbc = el.style.backgroundColor; }
    const c = hx(o); if (!c) return;
    const k = tonos(c, oscuro, sup);
    el.style.backgroundColor = k.bg; el.style.color = k.t; el.style.borderColor = k.borde;
  }
  const SEL = '.lbl[style*="background"],.badge[style*="background"],.lbl[data-tbc],.badge[data-tbc],.lbl-o[style*="color"]';
  const todo = (r = document) => r.querySelectorAll(SEL).forEach(pintar);
  todo();
  let pend = false;
  new MutationObserver(ms => {
    for (const m of ms) {
      if (m.type === 'attributes') { if (m.target === b) todo(); continue; }   // cambió claro/oscuro (modo Auto)
      if (!pend) { pend = true; requestAnimationFrame(() => { pend = false; todo(); }); }
    }
  }).observe(b, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });  // solo clases: lo que pinta este script (style) no se vuelve a observar
})();
