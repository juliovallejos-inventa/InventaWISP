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
  function hsl([r, g, bb]) {   // oscurecer en HSL mantiene el tono (el naranja sigue naranja, no café)
    r /= 255; g /= 255; bb /= 255;
    const mx = Math.max(r, g, bb), mn = Math.min(r, g, bb), l = (mx + mn) / 2, d = mx - mn;
    if (!d) return [0, 0, l];
    const s = l > .5 ? d / (2 - mx - mn) : d / (mx + mn);
    const h = mx === r ? (g - bb) / d + (g < bb ? 6 : 0) : mx === g ? (bb - r) / d + 2 : (r - g) / d + 4;
    return [h / 6, s, l];
  }
  function rgb(h, s, l) {
    const q = l < .5 ? l * (1 + s) : l + s - l * s, p = 2 * l - q;
    const f = t => { t = (t + 1) % 1; return 255 * (t < 1 / 6 ? p + (q - p) * 6 * t : t < .5 ? q : t < 2 / 3 ? p + (q - p) * (2 / 3 - t) * 6 : p); };
    return [f(h + 1 / 3), f(h), f(h - 1 / 3)];
  }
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
  /* mosaicos de la ficha del cliente (.tile con color en línea): pasan a tarjeta blanca con ícono de color */
  function mosaico(el) {
    let o = el.dataset.tbw;
    if (!o) { if (!el.style.backgroundColor) return; o = el.dataset.tbw = el.style.backgroundColor; el.style.removeProperty('background'); el.style.removeProperty('background-color'); }
    const c = hx(o); if (!c) return;
    const oscuro = b.classList.contains('tm-oscuro'), k = tonos(c, oscuro, oscuro ? [24, 36, 51] : BL);
    el.style.setProperty('--w', css(c)); el.style.setProperty('--wt', k.t); el.style.setProperty('--wb', k.bg);
  }
  /* cualquier otro bloque o botón con fondo en línea y texto blanco: si el blanco no se lee (contraste < 4.5),
     se oscurece ese mismo color lo justo. No toca muestras de color (Diseño y Colores, Mi perfil › Tema). */
  const NO = '#tm-pan,.tm-estilo,.mc-temas,.tm-cols,.jodit-container,.lbl,.badge,.lbl-o,.tile,.widget,.ow,.cr-c';
  function blanco(el) {
    if (el.dataset.tbo || el.closest(NO)) return;
    const st = el.style, img = st.backgroundImage || '', base = hx(st.backgroundColor) || hx((img.match(/rgba?\([^)]*\)/) || [])[0]);
    if (!base) return;
    const al = String(st.backgroundColor || img).match(/rgba\([^)]*,\s*([\d.]+)\)/);
    if (al && +al[1] < .9) return;   // fondos semitransparentes: dependen de lo que hay detrás
    const tx = hx(getComputedStyle(el).color); if (!tx || lum(tx) < .8) return;
    if (cr(BL, base) >= 4.5) return;
    let [h, sa, l] = hsl(base), c = base;
    while (cr(BL, c) < 4.5 && l > .05) { l -= .015; c = rgb(h, Math.min(1, sa * 1.04), l); }
    el.dataset.tbo = css(base);
    st.backgroundImage = 'none'; st.backgroundColor = css(c);
    if (st.borderColor) st.borderColor = css(c);
  }
  const SEL = '.lbl[style*="background"],.badge[style*="background"],.lbl[data-tbc],.badge[data-tbc],.lbl-o[style*="color"]';
  /* SMARTOLT: «PwrFail: 3 · LoS: 5» en el pie de la tarjeta pasa a una píldora por dato, como el Panel de InventaOLT */
  const pildoras = s => {
    if (s.dataset.tbp || !s.textContent.includes(' · ')) return;
    const partes = s.textContent.split(' · ').map(x => x.trim()).filter(Boolean);
    s.dataset.tbp = '1'; s.textContent = partes[0];
    let ant = s;
    for (const x of partes.slice(1)) { const n = document.createElement('span'); n.dataset.tbp = '1'; n.textContent = x; ant.after(n); ant = n; }
  };
  const todo = (r = document) => {
    r.querySelectorAll('.ow .d>span').forEach(pildoras);
    r.querySelectorAll(SEL).forEach(pintar);
    r.querySelectorAll('.tile[style*="background"],.tile[data-tbw]').forEach(mosaico);
    r.querySelectorAll('[style*="background"]').forEach(blanco);
  };
  todo();
  let pend = false;
  new MutationObserver(ms => {
    for (const m of ms) {
      if (m.type === 'attributes') { if (m.target === b) todo(); continue; }   // cambió claro/oscuro (modo Auto)
      if (!pend) { pend = true; requestAnimationFrame(() => { pend = false; todo(); }); }
    }
  }).observe(b, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });  // solo clases: lo que pinta este script (style) no se vuelve a observar
})();
