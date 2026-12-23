/* Código común de todas las páginas (antes iba dentro de base.html): el navegador lo guarda en caché. */
/* tablas anchas: se desplazan dentro de su panel (no empujan la página ni se montan sobre la columna de acciones) */
document.querySelectorAll('#cont table').forEach(t=>{let p=t.parentElement;for(let i=0;i<3&&p&&p.id!=='cont';i++,p=p.parentElement){const o=getComputedStyle(p).overflowX;if(o==='auto'||o==='scroll')return}
 if(t.closest('.cal'))return;const w=document.createElement('div');w.className='t-scroll';t.before(w);w.append(t)});
;
(function(){
 const paneles=[...document.querySelectorAll('#cont .panel')].filter(p=>p.querySelector(':scope>.panel-cab'));
 paneles.forEach((p,i)=>{const cab=p.querySelector(':scope>.panel-cab');let der=cab.querySelector('.der');
  const b=document.createElement('span');b.className='pbtns';
  b.innerHTML='<button type="button" class="pbtn" data-tip="Expand / Compress"><i class="fa-solid fa-expand"></i></button><button type="button" class="pbtn" data-tip="Reload"><i class="fa-solid fa-rotate"></i></button><button type="button" class="pbtn" data-tip="Collapse / Expand"><i class="fa-solid fa-minus"></i></button>';
  if(der){der.querySelectorAll('a[title="Recargar"],a[title="Recargar"] *').forEach(x=>x.closest('a')&&x.closest('a').remove());der.after(b);der.style.marginLeft='auto';b.style.marginLeft='10px'}else cab.appendChild(b);
  const [bx,br,bc]=b.querySelectorAll('button');
  bx.onclick=()=>{p.classList.toggle('full');bx.querySelector('i').className=p.classList.contains('full')?'fa-solid fa-compress':'fa-solid fa-expand'};
  // cada panel recuerda si quedó plegado (por página y por título del panel)
  const kc='iw_pcol:'+location.pathname+':'+(p.dataset.p||cab.textContent.trim().slice(0,60)),icono=()=>bc.querySelector('i').className=p.classList.contains('colapsado')?'fa-solid fa-plus':'fa-solid fa-minus';
  try{if(localStorage.getItem(kc)==='1'){p.classList.add('colapsado');icono()}}catch(e){}
  bc.onclick=()=>{p.classList.toggle('colapsado');icono();try{p.classList.contains('colapsado')?localStorage.setItem(kc,'1'):localStorage.removeItem(kc)}catch(e){}};
  br.onclick=async()=>{p.classList.add('cargando');br.querySelector('i').classList.add('fa-spin');
   try{const r=await fetch(location.href,{credentials:'same-origin'});const d=new DOMParser().parseFromString(await r.text(),'text/html');
    const nuevos=[...d.querySelectorAll('#cont .panel')].filter(x=>x.querySelector(':scope>.panel-cab'));const n=p.dataset.p?d.querySelector('#cont .panel[data-p="'+p.dataset.p+'"]'):nuevos[i];
    if(n){[...p.children].forEach(c=>{if(!c.classList.contains('panel-cab'))c.remove()});[...n.children].forEach(c=>{if(!c.classList.contains('panel-cab'))p.appendChild(c)})}
   }finally{p.classList.remove('cargando');br.querySelector('i').classList.remove('fa-spin')}};
 });
})();
;
/* Etiquetas (varios correos/números) y selects con buscador, como en MikroWISP */
document.querySelectorAll('input[data-tags]').forEach(inp=>{
  const box=document.createElement('div');box.className='tagbox';inp.type='hidden';inp.after(box);
  const ed=document.createElement('input');ed.className='tagin';
  const lista=()=>inp.value.split(',').map(x=>x.trim()).filter(Boolean);
  const pintar=()=>{box.innerHTML='';lista().forEach((t,i)=>{const c=document.createElement('span');c.className='tag';c.textContent=t;
    const x=document.createElement('b');x.textContent='×';x.onclick=()=>{const l=lista();l.splice(i,1);inp.value=l.join(',');pintar()};c.append(x);box.append(c)});box.append(ed)};
  const add=()=>{const t=ed.value.replace(/,/g,'').trim();if(t&&!lista().includes(t)){inp.value=[...lista(),t].join(',')}ed.value='';pintar();ed.focus()};
  ed.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===','){e.preventDefault();add()}else if(e.key==='Backspace'&&!ed.value){const l=lista();l.pop();inp.value=l.join(',');pintar();ed.focus()}});
  ed.addEventListener('blur',()=>{if(ed.value.trim())add()});box.onclick=()=>ed.focus();pintar();
});
document.querySelectorAll('select[data-buscar]').forEach(sel=>{
  sel.style.display='none';const w=document.createElement('div');w.className='sbusca';sel.after(w);
  const cab=document.createElement('div');cab.className='f sb-cab';w.append(cab);
  const dd=document.createElement('div');dd.className='sb-dd';dd.innerHTML='<input class="f" placeholder="">';const ul=document.createElement('div');ul.className='sb-ul';dd.append(ul);w.append(dd);
  const q=dd.querySelector('input');const txt=()=>cab.textContent=sel.options[sel.selectedIndex]?.text||'';
  const llenar=()=>{const f=q.value.toLowerCase();ul.innerHTML='';let gr=null;[...sel.options].filter(o=>(o.value!==''||!sel.options[0]||o!==sel.options[0])&&o.text.toLowerCase().includes(f)).forEach(o=>{const g=o.parentNode.tagName=='OPTGROUP'?o.parentNode.label:null;if(g&&g!==gr){gr=g;const h=document.createElement('div');h.className='sb-gr';h.textContent=g;ul.append(h)}const d=document.createElement('div');d.textContent=o.text;if(o.selected)d.className='sel';
    d.onmousedown=e=>{e.preventDefault();sel.value=o.value;sel.dispatchEvent(new Event('change',{bubbles:true}));txt();w.classList.remove('abierto')};ul.append(d)});const s=ul.querySelector('.sel');if(s)s.scrollIntoView({block:'nearest'})};
  const ubicar=()=>{const r=cab.getBoundingClientRect(),abajo=innerHeight-r.bottom;dd.style.position='fixed';dd.style.left=r.left+'px';dd.style.width=r.width+'px';dd.style.right='auto';
   if(abajo<220&&r.top>abajo){dd.style.top='auto';dd.style.bottom=(innerHeight-r.top)+'px'}else{dd.style.bottom='auto';dd.style.top=r.bottom+'px'}};
  if(sel.disabled){cab.classList.add('dis');sel.addEventListener('change',txt);txt();return}
  cab.onclick=()=>{w.classList.toggle('abierto');if(w.classList.contains('abierto')){ubicar();q.value='';llenar();q.focus()}};
  addEventListener('scroll',()=>{if(w.classList.contains('abierto'))ubicar()},true);addEventListener('resize',()=>{if(w.classList.contains('abierto'))ubicar()});
  // data-remoto: las opciones vienen del servidor mientras se escribe (listas de miles, p. ej. clientes); quedan la primera y la elegida
  let tq=null;const remoto=sel.dataset.remoto;if(remoto)q.placeholder='Escribe nombre, DNI o Nº para buscar…';
  const buscarRemoto=()=>{clearTimeout(tq);const t=q.value.trim();if(t.length<2){llenar();return}
   tq=setTimeout(async()=>{let xs=[];try{xs=await (await fetch(remoto+(remoto.includes('?')?'&':'?')+'q='+encodeURIComponent(t))).json()}catch(e){}
    if(q.value.trim()!==t)return;const fijas=new Set([sel.options[0]?.value,sel.value]);[...sel.options].forEach(o=>{if(!fijas.has(o.value))o.remove()});
    xs.forEach(x=>{const v=String(x.id);if([...sel.options].some(o=>o.value===v))return;const o=new Option((x.nombre||'')+' (Nº '+v+')'+(x.estado&&x.estado!=='ACTIVO'?' · '+x.estado:'')+(x.router?' · '+x.router:''),v);sel.add(o)});
    const g=q.value;q.value='';llenar();q.value=g;[...ul.children].forEach(d=>{if(d.textContent===sel.options[0]?.text&&!sel.options[0].text.toLowerCase().includes(g.toLowerCase()))d.remove()})},250)};
  q.oninput=remoto?buscarRemoto:llenar;q.addEventListener('blur',()=>setTimeout(()=>w.classList.remove('abierto'),150));sel.addEventListener('change',txt);txt();
});

document.querySelectorAll('select[multiple][data-tagsel]').forEach(sel=>{
  sel.style.display='none';const w=document.createElement('div');w.className='sbusca';sel.after(w);
  const box=document.createElement('div');box.className='tagbox';w.append(box);const dd=document.createElement('div');dd.className='sb-dd';
  const q=document.createElement('input');q.className='f';q.placeholder='Buscar…';dd.append(q);const ul=document.createElement('div');ul.className='sb-ul';dd.append(ul);w.append(dd);
  const ubicar=()=>{const r=box.getBoundingClientRect(),abajo=innerHeight-r.bottom;dd.style.position='fixed';dd.style.left=r.left+'px';dd.style.width=Math.max(r.width,180)+'px';dd.style.right='auto';
   if(abajo<220&&r.top>abajo){dd.style.top='auto';dd.style.bottom=(innerHeight-r.top)+'px'}else{dd.style.bottom='auto';dd.style.top=r.bottom+'px'}};
  const lista=()=>{const f=q.value.toLowerCase();ul.innerHTML='';[...sel.options].filter(o=>!o.selected&&o.text.toLowerCase().includes(f)).forEach(o=>{const d=document.createElement('div');d.textContent=o.text;d.onmousedown=e=>{e.preventDefault();
      if(o.value==='%%'){[...sel.options].forEach(x=>x.selected=false)}else{const t=[...sel.options].find(x=>x.value==='%%');if(t)t.selected=false}o.selected=true;sel.dispatchEvent(new Event('change',{bubbles:true}));q.value='';pintar();ubicar();q.focus()};ul.append(d)})};
  const pintar=()=>{box.innerHTML='';[...sel.selectedOptions].forEach(o=>{const c=document.createElement('span');c.className='tag tag-cl';c.textContent=o.text;const x=document.createElement('b');x.textContent='×';
    x.onclick=e=>{e.stopPropagation();o.selected=false;sel.dispatchEvent(new Event('change',{bubbles:true}));pintar()};c.prepend(x);box.append(c)});lista()};
  box.onclick=()=>{w.classList.toggle('abierto');if(w.classList.contains('abierto')){ubicar();q.value='';lista();q.focus()}};
  document.addEventListener('click',e=>{if(!w.contains(e.target))w.classList.remove('abierto')});
  addEventListener('scroll',()=>{if(w.classList.contains('abierto'))ubicar()},true);addEventListener('resize',()=>{if(w.classList.contains('abierto'))ubicar()});
  q.oninput=lista;pintar();
});
;
function esc(t){const d=document.createElement('div');d.textContent=t==null?'':t;return d.innerHTML}
let VC=null;async function vcCargar(){if(VC)return;try{VC=await (await fetch('/admin/ver-como/lista')).json()}catch(e){VC=[]}vcPintar();setTimeout(()=>{const q=document.getElementById('vc-q');q&&q.focus()},50)}
function vcPintar(){const l=document.getElementById('vc-l');if(!l||!VC)return;const q=(document.getElementById('vc-q').value||'').toLowerCase();const xs=VC.filter(x=>!q||(x.usuario+' '+x.nombre+' '+x.tipo).toLowerCase().includes(q));
 l.innerHTML=xs.map(x=>`<a class="ni" href="/admin/ver-como/${x.id}" style="padding:7px 14px${x.actual?';background:#fff4e5':''}"><span><b>${esc(x.nombre)}</b><small>${esc(x.usuario)} · ${esc(x.tipo)}${x.actual?' · <i>viendo ahora</i>':''}</small></span></a>`).join('')||'<div class="dd-vacio">Sin usuarios</div>'}
function ddToggle(a){const w=a.closest('.dd-w');const on=!w.classList.contains('on');document.querySelectorAll('.dd-w.on').forEach(x=>x.classList.remove('on'));if(on)w.classList.add('on')}
document.addEventListener('click',e=>{if(!e.target.closest('.dd-w'))document.querySelectorAll('.dd-w.on').forEach(x=>x.classList.remove('on'))});
let NOTI=null;
async function notiCargar(){try{NOTI=await (await fetch('/notificaciones.json')).json()}catch(e){return}
 const cnt=(id,n)=>{const e=document.getElementById(id);e.textContent=n;e.hidden=!n};cnt('n-gen',NOTI.general.total);alCampana();cnt('n-sop',NOTI.soporte.total);
 document.getElementById('l-sop').innerHTML=NOTI.soporte.items.map(x=>`<a class="ni" href="${x.url}"><span class="ni-ic"><i class="fa-solid fa-life-ring"></i></span><span><b>${esc(x.titulo)}</b><small>${esc(x.detalle)}</small><em>${esc(x.hace)}</em></span></a>`).join('')||'<div class="dd-vacio">Sin notificaciones</div>';
 document.getElementById('l-gen').innerHTML=NOTI.general.items.map(x=>`<div class="gi"><b><span class="gi-ic ${x.conectado?'ok':'err'}"><i class="fa-solid fa-wifi"></i></span>${esc(x.titulo)}</b><div>${esc(x.detalle)}</div><em>${esc(x.hace)}</em></div>`).join('')||'<div class="dd-vacio">Sin notificaciones</div>';}
function notiGeneral(){document.body.classList.add('dr-on')}
async function notiEliminar(){if(!await iwSiNo('¿Eliminar todas las notificaciones?'))return;await fetch('/notificaciones/eliminar',{method:'POST'});notiCargar()}
function modalClave(){document.querySelectorAll('.dd-w.on').forEach(x=>x.classList.remove('on'));document.getElementById('c-ant').value='';document.getElementById('c-nue').value='';document.getElementById('c-msg').innerHTML='';document.getElementById('m-clave').classList.add('on')}
async function guardarClave(){const fd=new FormData();fd.append('antigua',document.getElementById('c-ant').value);fd.append('nueva',document.getElementById('c-nue').value);
 const r=await (await fetch('/mi-cuenta/clave',{method:'POST',body:fd})).json();document.getElementById('c-msg').innerHTML='<div class="aviso '+(r.ok?'ok':'err')+'">'+esc(r.msg)+'</div>';if(r.ok)setTimeout(()=>document.getElementById('m-clave').classList.remove('on'),1200)}
notiCargar();setInterval(notiCargar,120000);
/* Alertas por persona en la campana de notificaciones; al ingresar se muestran y quedan hasta que las cierres; todo queda registrado (Julio 18/12) */
const AL_C={rojo:'#e05545',ambar:'#f0a020',azul:'#348fe2',verde:'#00acac'};let AL=null;
async function alAcc(a,clave,nivel,titulo){const fd=new FormData();fd.append('clave',clave);fd.append('nivel',nivel||'');fd.append('titulo',titulo||'');try{await fetch('/erp/alertas/'+a,{method:'POST',body:fd})}catch(e){}}
function alItem(x,boton){return `<div class="al-i" style="--c:${AL_C[x.nivel]}"><span class="al-ic"><i class="fa-solid ${x.icono}"></i></span><a href="${x.url||'/erp/alertas'}" onclick="alAcc('abrir',this.parentNode.dataset.c,'${x.nivel}',this.querySelector('b').textContent)"><b>${esc(x.titulo)}</b><small>${esc(x.detalle)}</small></a>${boton||''}</div>`}
function alCampana(){const n=document.getElementById('n-gen');if(!n)return;const t=((NOTI&&NOTI.general&&NOTI.general.total)||0)+((AL&&AL.n)||0);n.textContent=t;n.hidden=!t}
async function alQuitar(b,c,n,t){await alAcc('quitar',decodeURIComponent(c),n,t);b.closest('.al-i').remove();alCargar(true)}
async function alCargar(sinPop){if(!sinPop){if(window.alPopHecho)sinPop=true;window.alPopHecho=1}let d;try{const r=await fetch('/erp/alertas.json');if(!r.ok)return;d=await r.json()}catch(e){return}AL=d;alCampana();
 const w=document.getElementById('dr-al');if(w){w.innerHTML='<div class="dr-sub">Mis alertas <a href="/erp/alertas">Ver todas</a></div>'+(d.items.map(x=>{const h=alItem(x,x.nivel=='rojo'||x.nivel=='ambar'?`<button title="Quitar de la campana" onclick="event.stopPropagation();alQuitar(this,'${encodeURIComponent(x.clave)}','${x.nivel}',this.parentNode.querySelector('b').textContent)">×</button>`:'');return h.replace('<div class="al-i"',`<div data-c="${esc(x.clave)}" class="al-i"`)}).join('')||'<div class="dd-vacio">Todo en orden 👍</div>')}
 if(sinPop||localStorage.alIngreso==d.sesion)return;localStorage.alIngreso=d.sesion;
 const pops=d.items.filter(x=>x.popup);if(!pops.length||document.getElementById('al-modal'))return;
 const m=document.createElement('div');m.id='al-modal';m.innerHTML=`<div class="al-mc"><div class="al-mh"><i class="fa-regular fa-bell"></i> Tienes ${pops.length} alerta${pops.length>1?'s':''} para revisar</div><div class="al-ml">${pops.map(x=>alItem(x,`<button title="Cerrar esta" data-c="${encodeURIComponent(x.clave)}" data-n="${x.nivel}">×</button>`).replace('<div class="al-i"',`<div data-c="${esc(x.clave)}" class="al-i"`)).join('')}</div><div class="al-mf"><small>Siguen disponibles en la campana de notificaciones.</small><button class="btn prim" id="al-ok">Cerrar y continuar</button></div></div>`;
 document.body.appendChild(m);fetch('/erp/alertas/log/mostradas',{method:'POST',body:new URLSearchParams({claves:JSON.stringify(pops.map(x=>[x.clave,x.nivel,x.titulo]))})});
 const fin=()=>{if(!m.querySelector('.al-i'))m.remove()};
 m.querySelectorAll('.al-ml button').forEach(b=>b.onclick=()=>{const it=b.closest('.al-i');alAcc('cerrar',decodeURIComponent(b.dataset.c),b.dataset.n,it.querySelector('b').textContent);it.remove();fin()});
 m.querySelector('#al-ok').onclick=()=>{m.querySelectorAll('.al-ml .al-i').forEach(it=>{const b=it.querySelector('button');alAcc('cerrar',decodeURIComponent(b.dataset.c),b.dataset.n,it.querySelector('b').textContent)});m.remove()};const alEsc=e=>{if(e.key==='Escape'){if(document.body.contains(m))m.querySelector('#al-ok').click();document.removeEventListener('keydown',alEsc)}};document.addEventListener('keydown',alEsc)}
setTimeout(alCargar,800);setInterval(()=>alCargar(true),300000);
(async()=>{try{const t=(await (await fetch('/mi-cuenta/timeout.json')).json()).timeout;if(!t)return;let h;const r=()=>{clearTimeout(h);h=setTimeout(()=>location='/salir',t*60000)};['mousemove','keydown','click','scroll'].forEach(e=>document.addEventListener(e,r,{passive:true}));r()}catch(e){}})();
;
/* Ordenar (asc/desc) y filtrar por columna en todas las tablas con contenido */
/* Búsqueda en servidor mientras se escribe: recarga solo el cuerpo del panel de la tabla */
let _bsT=null,_bsC=null;
function buscarServidor(el,url,inmediato){clearTimeout(_bsT);_bsT=setTimeout(async()=>{
 const cu=el.closest('.panel-cuerpo')||document.getElementById('cont');const todos=[...document.querySelectorAll('#cont .panel-cuerpo')];const idx=todos.indexOf(cu);
 const sel=el.dataset.k?'[data-k="'+el.dataset.k+'"]':(el.name?'[name="'+el.name+'"]':null);const pos=el.selectionStart;
 if(_bsC)_bsC.abort();_bsC=new AbortController();cu.classList.add('buscando');
 try{const t=await (await fetch(url,{signal:_bsC.signal})).text();const d=new DOMParser().parseFromString(t,'text/html');
  const nu=idx>=0?d.querySelectorAll('#cont .panel-cuerpo')[idx]:d.getElementById('cont');if(!nu)return;
  cu.innerHTML=nu.innerHTML;history.replaceState(null,'',url);iniciarTablas(cu);document.dispatchEvent(new Event('iw:recarga'));
  const f=sel&&cu.querySelector(sel);if(f){f.focus();try{f.setSelectionRange(pos,pos)}catch(e){}}
 }catch(e){}finally{cu.classList.remove('buscando')}},inmediato?0:450)}
/* Menú Guardar como MikroWISP: Imprimir, Exportar csv, Exportar a Excel, Exportar a PDF */
window.iwExportMenu=function(btn,datosFn){let m=document.getElementById('iw-exp');if(!m){m=document.createElement('div');m.id='iw-exp';m.className='iw-exp';document.body.append(m);
  document.addEventListener('click',e=>{if(!e.target.closest('#iw-exp')&&!e.target.closest('.dt-exp,.exp-btn'))m.style.display='none'})}
 m.innerHTML=[['imprimir','fa-solid fa-print','Imprimir'],['csv','fa-regular fa-file-excel','Exportar csv'],['excel','fa-regular fa-file-excel','Exportar a Excel'],['pdf','fa-regular fa-file-pdf','Exportar a PDF']].map(([f,i,t])=>'<a href="javascript:;" data-f="'+f+'"><i class="'+i+'"></i> '+t+'</a>').join('');
 const r=btn.getBoundingClientRect();m.style.left=(r.left+scrollX)+'px';m.style.top=(r.bottom+scrollY+4)+'px';m.style.display='block';
 m.querySelectorAll('a').forEach(a=>a.onclick=async()=>{m.style.display='none';let d=datosFn();if(d&&d.then)d=await d;const t=document.title.split(' · ')[0];
  d.titulo=d.titulo||(/^lista/i.test(t)?t:'Lista de '+t);const f=document.createElement('form');f.method='post';f.action='/exportar';f.target=a.dataset.f==='imprimir'?'_blank':'_self';
  f.innerHTML='<input type="hidden" name="formato"><input type="hidden" name="datos">';f.formato.value=a.dataset.f;f.datos.value=JSON.stringify(d);document.body.append(f);f.submit();f.remove()})};
window.iniciarTablas=function(raiz){
 const num=t=>{const s=t.replace(/S\/\.?|\s|,/g,'');return /^-?\d+(\.\d+)?$/.test(s)?parseFloat(s):null};
 const fec=t=>{let m=t.match(/^(\d{2})\/(\d{2})\/(\d{4})(.*)$/);if(m)return m[3]+'-'+m[2]+'-'+m[1]+m[4];m=t.match(/^\d{4}-\d{2}-\d{2}/);return m?t:null};
 const clave=t=>{t=t.trim();const n=num(t);if(n!==null)return [0,n];const f=fec(t);if(f)return [1,f];return [2,t.toLowerCase()]};
 raiz.querySelectorAll('table.t:not(.no-dt)').forEach(tb=>{
  if(tb.dataset.dtOk)return;tb.dataset.dtOk=1;
  const filas=[...tb.rows];const cab=filas.find(r=>r.querySelector('th'));if(!cab)return;
  const ths=[...cab.cells];if(ths.length<2)return;
  const tieneFiltro=!!tb.querySelector('tr.filtro');
  const datos=()=>[...tb.rows].filter(r=>r!==cab&&!r.classList.contains('filtro')&&!r.classList.contains('dt-filtro')&&!r.classList.contains('detalle')&&!r.classList.contains('dt-total')&&r.querySelector('td')&&!(r.cells.length==1&&r.cells[0].colSpan>1));
  if(datos().length<1&&!tb.dataset.orden&&tb.dataset.dt!=='1')return;
  const grupo=r=>{const g=[r];let n=r.nextElementSibling;while(n&&n.classList.contains('detalle')){g.push(n);n=n.nextElementSibling}return g};
  if(tb.querySelector('tr.filtro')){const ff=document.getElementById('ff');if(ff){const ir=(el,inm)=>{const u=new URL(ff.action||location.href,location.href);const fd=new URLSearchParams();for(const [k,v] of new FormData(ff))if(String(v).trim())fd.set(k,v);u.search=fd.toString();u.searchParams.set('pagina_n',1);buscarServidor(el,u.toString(),inm)};
   document.querySelectorAll('#ff input[name], input[form="ff"]').forEach(i=>{if(i.type=='hidden'||i.dataset.vivo)return;i.dataset.vivo=1;i.addEventListener('input',()=>ir(i,false));i.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();ir(i,true)}})})}}
  if(tb.dataset.orden){ths.forEach(th=>{const k=th.dataset.sort;if(!k)return;th.classList.add('ord');if(k==tb.dataset.orden)th.classList.add(tb.dataset.dir);
   th.addEventListener('click',()=>{const u=new URL(location.href);u.searchParams.set('orden',k);u.searchParams.set('dir',k==tb.dataset.orden&&tb.dataset.dir=='asc'?'desc':'asc');u.searchParams.set('pagina_n',1);location=u})});
   if(tb.dataset.servidor&&!tb.querySelector('tr.filtro')){const fc=JSON.parse(tb.dataset.fc||'{}');const fr=document.createElement('tr');fr.className='dt-filtro';
    ths.forEach(th=>{const c=document.createElement('th');const k=th.dataset.sort;if(k){const inp=document.createElement('input');inp.placeholder='Buscar';inp.value=fc[k]||'';inp.dataset.k=k;
     const ir=inm=>{const u=new URL(location.href);fr.querySelectorAll('input').forEach(x=>{if(x.value.trim())u.searchParams.set('c_'+x.dataset.k,x.value.trim());else u.searchParams.delete('c_'+x.dataset.k)});u.searchParams.set('pagina_n',1);buscarServidor(inp,u.toString(),inm)};
     inp.addEventListener('input',()=>ir(false));inp.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();ir(true)}});c.append(inp)}fr.append(c)});
    cab.after(fr)}
   return}
  ths.forEach((th,i)=>{if(!th.textContent.trim()||th.querySelector('input'))return;th.classList.add('ord');
   th.addEventListener('click',()=>{const dir=th.classList.contains('asc')&&!th.dataset.ini?'desc':'asc';ths.forEach(x=>delete x.dataset.ini);ths.forEach(x=>x.classList.remove('asc','desc'));th.classList.add(dir);
    const ds=datos(),padre=ds[0].parentNode,ult=grupo(ds[ds.length-1]),fin=ult[ult.length-1].nextElementSibling;
    const gs=ds.map(r=>{const c=r.cells[i]||{};return {k:clave((c.dataset&&c.dataset.orden!=null)?c.dataset.orden:(c.innerText||'')),g:grupo(r)}});
    gs.sort((a,b)=>{if(a.k[0]!==b.k[0])return a.k[0]-b.k[0];const r=a.k[1]<b.k[1]?-1:a.k[1]>b.k[1]?1:0;return dir=='asc'?r:-r});
    gs.forEach(x=>x.g.forEach(r=>padre.insertBefore(r,fin)));if(tb._aplicar)tb._aplicar()})});
  {const pri=ths.find(th=>th.classList.contains('ord'));if(pri&&tb.dataset.dt==='1'){pri.classList.add('asc');pri.dataset.ini=1}} /* indicador inicial como MikroWISP (los datos vienen ya ordenados del servidor) */
  if(tieneFiltro)return;
  const fr=document.createElement('tr');fr.className='dt-filtro';
  ths.forEach((th,i)=>{const c=document.createElement('th');if(th.textContent.trim()&&datos().length>1){const inp=document.createElement('input');inp.placeholder='Buscar';inp.oninput=aplicar;c.append(inp)}fr.append(c)});
  cab.after(fr);
  /* Barra tipo DataTables de MikroWISP (por página, columnas, exportar, buscar y paginación) en las listas */
  let pag=1,por=15,gq='';const dt=tb.dataset.dt==='1';
  const sinT=t=>(t||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase().trim(); /* «si» encuentra «Sí» */
  function aplicar(){const fs=[...fr.cells].map(c=>sinT((c.querySelector('input')||{}).value));
   const pasa=tb._pasa=datos().filter(r=>{const ok=fs.every((f,i)=>!f||sinT((r.cells[i]||{}).innerText).includes(f))&&(!gq||sinT(r.innerText).includes(gq));grupo(r).forEach(x=>x.style.display='none');return ok});
   const ini=dt?(pag-1)*por:0,fin=dt?ini+por:pasa.length;pasa.forEach((r,k)=>{if(k>=ini&&k<fin)r.style.display=''});if(dt){pie(pasa.length);let v=tb.querySelector('tr.dt-vacio');if(!pasa.length&&!v&&!tb.querySelector('td[colspan]')){v=document.createElement('tr');v.className='dt-vacio';v.innerHTML='<td colspan="'+ths.length+'" class="c" style="color:#707478">Ningún registro disponible</td>';(tb.tBodies[tb.tBodies.length-1]||tb).append(v)}if(v)v.style.display=pasa.length?'none':''}tb.dispatchEvent(new Event('iw:dt'))}
  tb._aplicar=aplicar;
  if(dt){const bar=document.createElement('div');bar.className='dt-bar';
   bar.innerHTML='<span class="grupo"><select class="f dt-por"><option>15</option><option>25</option><option>50</option><option>100</option><option value="100000">Todos</option></select><button type="button" class="btn dt-col" title="Columnas visibles"><i class="fa-solid fa-list-ul"></i></button><button type="button" class="btn dt-exp" title="Exportar (Excel/CSV)"><i class="fa-regular fa-floppy-disk"></i></button></span><span class="dt-extra"></span><input class="f dt-q" placeholder="Buscar..."><div class="dt-cols"></div>';
   const envu=tb.closest('div[style*="overflow"]')||tb;envu.before(bar);
   const nb=document.querySelector('#cont .panel-cab .der a.btn');if(nb&&nb.textContent.includes('Nuevo')){nb.classList.add('prim');nb.style.height='';bar.querySelector('.dt-extra').append(nb)};const ex=document.querySelector('#cont .dt-barra-extra');if(ex&&!tb.closest('.dt-sin-extra')){[...ex.children].forEach(c=>bar.querySelector('.dt-extra').append(c));ex.remove()}
   bar.querySelector('.dt-por').onchange=e=>{por=+e.target.value;pag=1;aplicar()};
   bar.querySelector('.dt-q').oninput=e=>{gq=sinT(e.target.value);pag=1;aplicar()};
   const cc=bar.querySelector('.dt-cols');ths.forEach((th,i)=>{if(!th.textContent.trim())return;const l=document.createElement('label');l.innerHTML='<input type="checkbox" checked> ';l.append(th.textContent.trim());
    const ver=on=>[...tb.rows].forEach(r=>{if(r.cells[i])r.cells[i].style.display=on?'':'none'});l.querySelector('input').onchange=e=>ver(e.target.checked);
    if(th.dataset.oculta){l.querySelector('input').checked=false;ver(false)}cc.append(l)});
   bar.querySelector('.dt-col').onclick=()=>cc.classList.toggle('ver');
   bar.querySelector('.dt-exp').onclick=e=>iwExportMenu(e.currentTarget,()=>{const vis=k=>ths[k]&&ths[k].textContent.trim()&&ths[k].style.display!=='none';
    return {columnas:ths.map((t,k)=>vis(k)?t.textContent.trim():null).filter(x=>x!==null),filas:(tb._pasa||datos()).map(r=>[...r.cells].map((c,k)=>vis(k)?c.innerText.replace(/\s+/g,' ').trim():null).filter(x=>x!==null))}});
   const pg=document.createElement('div');pg.className='pag';const viejo=envu.nextElementSibling;if(viejo&&viejo.classList.contains('pag'))viejo.remove();envu.after(pg);
   function pieF(n){const tot=Math.max(1,Math.ceil(n/por));if(pag>tot)pag=tot;const a=n?(pag-1)*por+1:0,b=Math.min(pag*por,n);
    pg.innerHTML='<span>'+(n?'Mostrando de '+a+' al '+b+' de un total de '+n:'Mostrando 0 registros')+'</span><div class="nums"></div>';const nums=pg.querySelector('.nums');
    const btn=(t,p,act)=>{const e=document.createElement(act?'span':'a');e.innerHTML=t;if(act)e.className='act';else{e.href='javascript:;';e.onclick=()=>{pag=p;aplicar()}}nums.append(e)};
    if(pag>1)btn('<i class="fa-solid fa-arrow-left"></i>',pag-1);for(let k=Math.max(1,pag-2);k<=Math.min(tot,pag+2);k++)btn(k,k,k==pag);if(pag<tot)btn('<i class="fa-solid fa-arrow-right"></i>',pag+1)}
   var pie=pieF;aplicar()}
 });
};
iniciarTablas(document.getElementById('cont')||document);
;
/* Buscador de clientes del encabezado con sugerencias */
(function(){const i=document.getElementById('bq'),dd=document.getElementById('bq-dd');if(!i)return;let t,sel=-1,res=[];
 const COL=['#2d4a6b','#4a90d9','#a8453a','#3d8b6e','#8a5cb8','#c27c2c','#357a9e','#6b7c3a'];
 const ini=n=>n.split(/\s+/).filter(Boolean).slice(0,2).map(w=>w[0]).join('').toUpperCase();
 const pintar=()=>{dd.innerHTML=res.map((r,k)=>`<a href="/clientes/${r.id}" class="${k==sel?'sel':''}"><span class="bq-av" style="background:${COL[r.id%COL.length]}">${esc(ini(r.nombre))}</span><span><b>${esc(r.nombre)}</b><small>${esc(r.router||'Sin router')}${r.estado&&r.estado!='ACTIVO'?' · '+esc(r.estado):''}</small></span></a>`).join('')||'<div class="bq-no">Sin resultados</div>';dd.classList.add('on')};
 i.addEventListener('input',()=>{clearTimeout(t);const q=i.value.trim();if(q.length<2){dd.classList.remove('on');return}
  t=setTimeout(async()=>{try{res=await (await fetch('/clientes/buscar.json?q='+encodeURIComponent(q))).json();sel=-1;pintar()}catch(e){}},250)});
 i.addEventListener('keydown',e=>{if(!dd.classList.contains('on'))return;if(e.key=='ArrowDown'){sel=Math.min(sel+1,res.length-1);pintar();e.preventDefault()}
  else if(e.key=='ArrowUp'){sel=Math.max(sel-1,0);pintar();e.preventDefault()}else if(e.key=='Enter'&&sel>=0&&res[sel]){e.preventDefault();location='/clientes/'+res[sel].id}else if(e.key=='Escape')dd.classList.remove('on')});
 document.addEventListener('click',e=>{if(!e.target.closest('.buscar'))dd.classList.remove('on')});})();
;
(function(){const p=document.getElementById('tm-pan'),b=document.body;if(!p)return;const cl={barra_fija:['tm-barra-libre',0],barra_oscura:['tm-barra-oscura',1],menu_fijo:['tm-menu-libre',0],menu_grid:['tm-menu-grid',1],menu_degradado:['tm-menu-degradado',1]};
const leer=()=>{const t={color:getComputedStyle(b).getPropertyValue('--azul').trim(),estilo:b.classList.contains('tm-corp')?'corporativo':b.classList.contains('tm-tabler')?'tabler':b.classList.contains('tm-inventa')?'inventa':(b.classList.contains('tm-moderno')?'moderno':'clasico')};p.querySelectorAll('input[data-k]').forEach(i=>t[i.dataset.k]=i.checked?1:0);return t};
let tg;const guardar=()=>{clearTimeout(tg);tg=setTimeout(()=>fetch('/tema',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(leer())}),350)};
p.querySelectorAll('.tm-cols a').forEach(a=>a.onclick=()=>{b.style.setProperty('--azul',a.dataset.c);p.querySelectorAll('.tm-cols a').forEach(x=>x.classList.toggle('on',x===a));guardar()});
p.querySelectorAll('input[data-k]').forEach(i=>i.onchange=()=>{const [c,on]=cl[i.dataset.k];b.classList.toggle(c,i.checked==!!on);guardar()});
document.addEventListener('click',e=>{if(p.classList.contains('on')&&!p.contains(e.target)&&!e.target.closest('#tm-btn'))p.classList.remove('on')});
/* tema Clásico / Moderno: se guarda en el usuario y se recarga la página */
window.iwEstilo=async e=>{const t=leer();t.estilo=e;try{await fetch('/tema',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(t)})}finally{location.reload()}};
/* en tablet el tema moderno usa el menú de íconos, salvo que el usuario lo haya abierto con «« */
if(b.classList.contains('tm-moderno')&&matchMedia('(min-width:901px) and (max-width:1199px)').matches&&localStorage.getItem('iw_menu_min')===null)b.classList.add('menu-min')})();
;
/* Esc cierra la ventana abierta (como MikroWISP): modal en iframe, ventanas .mod y diálogos .dlg-osc */
document.addEventListener('keydown',e=>{if(e.key!=='Escape')return;
 if(window.top!==window&&window.parent.iwModalCerrar&&document.body.classList.contains('en-modal')){window.parent.iwModalCerrar();return}
 const d=[...document.querySelectorAll('.dlg-osc:not([hidden])')].pop();if(d){d.hidden=true;return}
 if(window.iwModalCerrar&&document.querySelector('#iw-modal.on')){window.iwModalCerrar();return}
 const m=[...document.querySelectorAll('.mod.on')].pop();if(m){const x=m.querySelector('.mod-h a');x?x.click():m.classList.remove('on')}});
;
/* Ojito para ver/ocultar contraseñas (como MikroWISP), en todos los campos de clave */
document.querySelectorAll('input[type=password]:not([data-sin-ojo])').forEach(i=>{if(i.closest('.campo'))return;
 const b=document.createElement('button');b.type='button';b.className='ig-ad';b.title='Mostrar/ocultar contraseña';b.innerHTML='<i class="fa-regular fa-eye"></i>';
 /* con data-secreto y el campo vacío, el ojo trae del servidor la clave guardada (secretos.py). Al ocultarla o guardar sin tocarla, el campo vuelve a vacío = sin cambios */
 let vista=null;const soltar=()=>{if(vista!==null&&i.value===vista)i.value='';vista=null};
 b.onclick=async()=>{const v=i.type==='password';
  if(v&&!i.value&&i.dataset.secreto){b.disabled=true;let d;
   try{d=await (await fetch('/secreto',{method:'POST',body:new URLSearchParams({codigo:i.dataset.secreto})})).json()}catch(e){d={error:'No se pudo leer la contraseña guardada'}}
   b.disabled=false;if(!d.clave){alert(d.error||'No se pudo leer la contraseña guardada');return}
   if(!i.value)i.value=vista=d.clave}
  if(!v)soltar();i.type=v?'text':'password';b.firstChild.className=v?'fa-regular fa-eye-slash':'fa-regular fa-eye'};
 if(i.form&&i.dataset.secreto)i.form.addEventListener('submit',()=>{if(vista!==null&&i.value===vista){soltar();i.type='password';b.firstChild.className='fa-regular fa-eye'}},true);
 if(i.parentElement.classList.contains('ig')){i.after(b)}else{const w=document.createElement('div');w.className='ig';w.style.width=i.style.width||'100%';i.before(w);w.append(i,b)}
 i.classList.add('f')});
;
/* Ventanas emergentes como MikroWISP: los enlaces con data-modal abren la página en una ventana sobre la lista */
(function(){
 const enModal=document.body.classList.contains('en-modal');
 if(window.top!==window&&window.parent.iwModalFin){
  if(!enModal){window.parent.iwModalFin(location.href)}
  else{document.querySelectorAll('a').forEach(a=>{if(/^(Volver|Cancelar|Cerrar)$/i.test(a.textContent.trim()))a.onclick=e=>{e.preventDefault();window.parent.iwModalCerrar()}});
   const hs=document.querySelectorAll('#cont h3.subt'),h=hs[0],nv=/\/nuev[oa]$/.test(location.pathname),ht=h?h.textContent.trim():'';
   window.parent.iwModalTitulo(h&&!/^\d/.test(ht)?(/^(Nuev|Editar|Registrar|Agregar)/i.test(ht)?ht:(nv?(/(a|ión|ad)$/i.test(ht.split(' ')[0])?'Nueva ':'Nuevo '):'Editar ')+(/^[A-Z][a-z]/.test(ht)?ht[0].toLowerCase()+ht.slice(1):ht)):(document.title||'').replace(/ · Inventa ISP$/,''));
   if(hs.length===1&&h.closest('form'))h.style.display='none'; /* como MikroWISP: un solo grupo no lleva subtítulo */
   const cont=document.getElementById('cont')||document.body;
   const bordes=()=>document.querySelectorAll('.modal-pie').forEach(p=>{const r=p.parentElement.getBoundingClientRect(),W=document.documentElement.clientWidth;p.style.setProperty('margin-left',(-r.left)+'px','important');p.style.setProperty('margin-right',(-(W-r.right))+'px','important')});bordes();addEventListener('resize',bordes);
   const aj=()=>{const pies=[...document.querySelectorAll('.modal-pie')];pies.forEach(p=>p.style.position='static');/* alto natural, sin el pie fijo */
   const fin=Math.max(cont.getBoundingClientRect().bottom,...pies.map(e=>e.getBoundingClientRect().bottom))+window.scrollY;pies.forEach(p=>p.style.position='');
   /* no cabe en la pantalla: se ensancha la ventana y el formulario pasa a dos columnas (sin scroll) */
   const libre=window.parent.iwModalLibre?window.parent.iwModalLibre():1e9;
   if(fin>libre&&!document.body.classList.contains('dos-col')&&document.querySelector('#cont .form-h,#cont .form-v2')&&window.parent.innerWidth>=900){document.body.classList.add('dos-col');window.parent.iwModalAncho(Math.max(document.documentElement.clientWidth,1000));return}
   if(fin>libre&&document.body.classList.contains('dos-col')&&!document.body.classList.contains('mini')){document.body.classList.add('mini');return}
   window.parent.iwModalAlto(Math.ceil(fin))};aj();setTimeout(aj,400);new ResizeObserver(aj).observe(document.body);window.iwAjustar=aj}
  return}
 let m=null,orig='';
 function abrir(url,tam){orig=new URL(url,location.href).pathname;if(!m){m=document.createElement('div');m.id='iw-modal';m.className='mod';
   m.innerHTML='<div class="mod-c"><div class="mod-h"><span></span><a href="javascript:;" onclick="iwModalCerrar()"><i class="fa-solid fa-xmark"></i></a></div><iframe></iframe></div>';document.body.append(m)}
  const u=new URL(url,location.href);u.searchParams.set('modal','1');m.querySelector('.mod-c').className='mod-c mod-'+(tam||'md');m.querySelector('.mod-c').style.width='';m.querySelector('.mod-h span').textContent='Cargando…';
  const fr=m.querySelector('iframe');fr.onload=()=>{try{const s=m.querySelector('.mod-h span');if(s.textContent==='Cargando…')s.textContent=(fr.contentDocument.title||'').replace(/ · Inventa ISP$/,'')}catch(e){}};
  fr.src=u.toString();m.classList.add('on')}
 window.iwModalCerrar=()=>{if(m){m.classList.remove('on');m.querySelector('iframe').src='about:blank'}};
 window.iwModalTitulo=t=>{if(m)m.querySelector('.mod-h span').textContent=t};
 window.iwModalLibre=()=>window.innerHeight-24-(m?m.querySelector('.mod-h').offsetHeight:46);
 window.iwModalAlto=h=>{if(m)m.querySelector('iframe').style.height=Math.min(Math.max(h,120),iwModalLibre())+'px'};
 window.iwModalAncho=w=>{if(m)m.querySelector('.mod-c').style.width=Math.min(w,window.innerWidth*0.96)+'px'};
 window.iwModalFin=url=>{const u=new URL(url);if(u.pathname===orig){u.searchParams.set('modal','1');m.querySelector('iframe').src=u.toString();return}iwModalCerrar();const c=new URL(location.href);['ok','error'].forEach(k=>{c.searchParams.delete(k);if(u.searchParams.get(k))c.searchParams.set(k,u.searchParams.get(k))});location=c.toString()};
 document.addEventListener('click',e=>{const a=e.target.closest('a[data-modal]');if(!a||e.ctrlKey||e.metaKey)return;e.preventDefault();abrir(a.href,a.dataset.modal)});
})();
;
/* Coordenadas con GPS como InventaOLT: ubicación actual del equipo y mapa con marcador arrastrable (Leaflet/OpenStreetMap) */
(function(){
 const ins=[...document.querySelectorAll('#cont input[name="coordenadas"],#cont input[name="gps"],#cont input[name="lglt"],#cont input[data-gps]')].filter(i=>i.type!=='hidden'&&!i.closest('tr'));
 if(!ins.length)return;
 const CENTRO=[-6.7714,-79.8409];let cargando=null;
 const leaflet=()=>window.L?Promise.resolve():cargando||(cargando=new Promise(ok=>{const c=document.createElement('link');c.rel='stylesheet';c.href='https://unpkg.com/leaflet@1.9.4/dist/leaflet.css';document.head.appendChild(c);
  const s=document.createElement('script');s.src='https://unpkg.com/leaflet@1.9.4/dist/leaflet.js';s.onload=ok;document.head.appendChild(s)}));
 ins.forEach(inp=>{if(!inp.placeholder)inp.placeholder='-6.7714000,-79.8409000';
  const w=document.createElement('div');w.className='gps-w';w.innerHTML='<span class="gps-msg"></span><div class="gps-mapa" hidden></div>';
  const solo=inp.readOnly||inp.disabled;
  const bt=document.createElement('span');bt.className='gps-bt';bt.innerHTML=(solo?'':'<button type="button" class="btn verde gps-ub" title="Ubicación actual (GPS)"><i class="fa-solid fa-location-crosshairs"></i></button>')+'<button type="button" class="btn gps-mp" title="Ver en el mapa"><i class="fa-solid fa-map-location-dot"></i></button>';
  const env=document.createElement('div');inp.replaceWith(env);const fila_=document.createElement('div');fila_.className='gps-fila';fila_.append(inp,bt);env.append(fila_,w);const msg=w.querySelector('.gps-msg'),cont=w.querySelector('.gps-mapa');let mapa=null,marca=null;
  const leer=()=>{const p=(inp.value||'').split(',').map(x=>parseFloat(x));return p.length==2&&!isNaN(p[0])&&!isNaN(p[1])?p:null};
  const poner=(la,lo)=>{inp.value=la.toFixed(7)+','+lo.toFixed(7);inp.dispatchEvent(new Event('change',{bubbles:true}))};
  const abrir=async()=>{cont.hidden=false;await leaflet();if(mapa){mapa.invalidateSize();return}const p=leer()||CENTRO;
   mapa=L.map(cont).setView(p,leer()?17:13);iwCapa(mapa);
   marca=L.marker(p,{draggable:!solo}).addTo(mapa);if(solo)return;marca.on('dragend',()=>{const q=marca.getLatLng();poner(q.lat,q.lng)});mapa.on('click',e=>{marca.setLatLng(e.latlng);poner(e.latlng.lat,e.latlng.lng)})};
  const mover=()=>{const p=leer();if(marca&&p){marca.setLatLng(p);mapa.panTo(p)}};
  inp.addEventListener('input',mover);
  bt.querySelector('.gps-mp').onclick=()=>{if(!cont.hidden&&mapa){cont.hidden=true;return}abrir()};
  if(!solo)bt.querySelector('.gps-ub').onclick=()=>{if(!window.isSecureContext){msg.innerHTML='Para usar el GPS abre el sistema por <a href="https://'+location.hostname+location.pathname+location.search+'">https</a>';return}
   if(!navigator.geolocation){msg.textContent='Este navegador no da la ubicación.';return}msg.textContent='Buscando…';
   navigator.geolocation.getCurrentPosition(async p=>{poner(p.coords.latitude,p.coords.longitude);msg.textContent='Listo (±'+Math.round(p.coords.accuracy)+' m)';await abrir();mover()},
    e=>{msg.textContent='No se pudo obtener la ubicación: '+e.message},{enableHighAccuracy:true,timeout:15000})};
  if(leer())abrir()});
})();
;
/* Avisos y confirmaciones como MikroWISP: notificación arriba a la derecha (gritter) y confirmación a pantalla completa (jquery-confirm «supervan») */
(function(){
 const T=window.top!==window&&window.top.iwAviso?window.top:null;
 window.iwAviso=T?(t,x)=>T.iwAviso(t,x):function(tipo,texto){let c=document.getElementById('iw-avisos');if(!c){c=document.createElement('div');c.id='iw-avisos';document.body.append(c)}
  const cf={exito:['Operación Exitosa!','fa-solid fa-thumbs-up',4000],error:['ERROR!','fa-solid fa-triangle-exclamation',5000],warning:['ATENCIÓN!','fa-solid fa-triangle-exclamation',8000]}[tipo]||['Operación Exitosa!','fa-solid fa-thumbs-up',4000];
  const d=document.createElement('div');d.className='iw-aviso a-'+tipo;d.innerHTML='<a href="javascript:;" class="x">✕</a><i class="ic '+cf[1]+'"></i><div><b></b><p></p></div>';d.querySelector('b').textContent=cf[0];d.querySelector('p').textContent=texto;
  const q=()=>{d.classList.add('fuera');setTimeout(()=>d.remove(),300)};d.querySelector('.x').onclick=q;c.append(d);setTimeout(q,cf[2])};
 window.alert=m=>iwAviso(/error|no se pudo|falta|selecciona|inválid|invalid|no hay|debe/i.test(String(m))?'error':'exito',String(m));
 window.iwConfirmar=T?(o=>T.iwConfirmar(o)):function(o){return new Promise(res=>{const d=document.createElement('div');d.className='jc';
  d.innerHTML='<div class="jc-fondo"></div><div class="jc-box"><a href="javascript:;" class="jc-x">✕</a><div class="jc-t"><i class="fa-regular fa-circle-question"></i> '+o.titulo+'</div><div class="jc-c">'+o.html+'</div><div class="jc-b"><button type="button" class="jc-btn">'+(o.boton||'<i class="fa-solid fa-check"></i> Si, continuar')+'</button></div></div>';
  document.body.append(d);requestAnimationFrame(()=>d.classList.add('on'));let hecho=false;
  const fin=v=>{if(hecho)return;hecho=true;document.removeEventListener('keydown',k,true);d.classList.remove('on');setTimeout(()=>d.remove(),250);res(v)};
  const k=e=>{if(e.key=='Escape'){e.stopPropagation();fin(false)}};document.addEventListener('keydown',k,true);
  d.querySelector('.jc-x').onclick=()=>fin(false);d.querySelector('.jc-fondo').onclick=()=>fin(false);
  d.querySelector('.jc-btn').onclick=function(){const datos={};d.querySelectorAll('.jc-c input').forEach(i=>datos[i.name]=i.type=='checkbox'?i.checked:i.value);
   this.disabled=true;this.innerHTML='<i class="fa-solid fa-spinner fa-spin"></i> Procesando...';o.datos=datos;setTimeout(()=>fin(datos||true),150)};
  setTimeout(()=>d.querySelector('.jc-btn').focus(),50)})};
 const esc=x=>String(x).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
 window.iwSiNo=function(msg){const m=String(msg).trim();const t=/^¿?\s*anular/i.test(m)?'ANULAR':/^¿?\s*eliminar|^¿?\s*borrar/i.test(m)?'ELIMINAR':/^¿?\s*(volver a enviar|reenviar|enviar|emitir)/i.test(m)?(/emitir/i.test(m)?'EMITIR':'ENVIAR'):'ATENCIÓN!';
  const b={ANULAR:'<i class="fa-solid fa-ban"></i> Si, anular',ELIMINAR:'<i class="fa-regular fa-trash-can"></i> Si, eliminar',ENVIAR:'<i class="fa-regular fa-paper-plane"></i> Si, enviar',EMITIR:'<i class="fa-regular fa-paper-plane"></i> Si, emitir','ATENCIÓN!':'<i class="fa-solid fa-check"></i> Si, continuar'}[t];
  let q=m.replace(/^¿\s*/,'');q=q.charAt(0).toLowerCase()+q.slice(1);if(!/\?/.test(q))q+='?';
  return iwConfirmar({titulo:t,html:'Esta seguro que desea '+esc(q).replace(/\?\s*/,'?<br>'),boton:b}).then(v=>!!v)};
 /* formularios y botones que piden confirm(): la misma pregunta, con la ventana de MikroWISP */
 let pasa=false;const pregunta=(fn,ctx,ev)=>{let m=null;const c=window.confirm;window.confirm=x=>{m=x;return false};try{fn&&fn.call(ctx,ev)}catch(e){}window.confirm=c;return m};
 const seguir=f=>{pasa=true;const c=window.confirm;window.confirm=()=>true;try{f()}finally{window.confirm=c;pasa=false}};
 document.addEventListener('submit',e=>{const f=e.target;if(pasa||!/confirm\(/.test(f.getAttribute('onsubmit')||''))return;const m=pregunta(f.onsubmit,f,e);if(m==null)return;
  e.preventDefault();e.stopImmediatePropagation();const sb=e.submitter;iwSiNo(m).then(ok=>{if(ok)seguir(()=>f.requestSubmit?f.requestSubmit(sb&&sb.form===f?sb:undefined):f.submit())})},true);
 document.addEventListener('click',e=>{const b=e.target.closest('[onclick*="confirm("]');if(pasa||!b)return;const m=pregunta(b.onclick,b,e);if(m==null)return;
  e.preventDefault();e.stopImmediatePropagation();iwSiNo(m).then(ok=>{if(ok)seguir(()=>b.click())})},true);
 /* ?ok= / ?error= de la página: notificación como MikroWISP */
 document.addEventListener('DOMContentLoaded',()=>{const u=new URL(location.href);let cambio=false;
  [['ok','exito','.aviso.ok'],['error','error','.aviso.err']].forEach(([k,t,sel])=>{const v=u.searchParams.get(k);if(!v)return;iwAviso(t,v);
   document.querySelectorAll(sel).forEach(a=>{if(a.textContent.trim()===v.trim())a.remove()});u.searchParams.delete(k);cambio=true});
  if(cambio)history.replaceState(null,'',u.pathname+(u.search||'')+u.hash)});
})();

/* Visor de fotos en la misma pantalla (Julio 19/12): enlaces a[data-visor] dentro de un [data-galeria]; mismo estilo que el del instalador */
document.addEventListener('click',e=>{const a=e.target.closest('a[data-visor]');if(!a||e.ctrlKey||e.metaKey)return;e.preventDefault();
 if(!document.getElementById('iw-visor-css')){const s=document.createElement('style');s.id='iw-visor-css';s.textContent='.iw-vis{position:fixed;inset:0;z-index:3500;background:rgba(10,15,25,.88);display:flex;flex-direction:column}.iw-vis .vb{display:flex;gap:8px;align-items:center;padding:10px 12px;color:#fff}.iw-vis .vt{flex:1;font-size:13px}.iw-vis .vb .btn{height:38px}.iw-vis .vi{flex:1;display:flex;align-items:center;justify-content:center;min-height:0;position:relative;padding:0 8px 12px}.iw-vis .vi img{max-width:100%;max-height:100%;object-fit:contain;border-radius:6px;background:#fff}.iw-vis .va{position:absolute;top:50%;transform:translateY(-50%);width:44px;height:64px;border:0;border-radius:8px;background:rgba(255,255,255,.18);color:#fff;font-size:34px;cursor:pointer}.iw-vis .va[data-d="-1"]{left:10px}.iw-vis .va[data-d="1"]{right:10px}';document.head.append(s)}
 const g=a.closest('[data-galeria]')||document,todas=[...g.querySelectorAll('a[data-visor]')];let i=todas.indexOf(a);
 const v=document.createElement('div');v.className='iw-vis';v.innerHTML='<div class="vb"><span class="vt"></span><a class="btn verde vd" download><i class="fa-solid fa-download"></i> Descargar</a><button class="btn vc" title="Cerrar"><i class="fa-solid fa-xmark"></i></button></div><div class="vi"><button class="va" data-d="-1">‹</button><img alt=""><button class="va" data-d="1">›</button></div>';
 const ir=d=>{i=(i+d+todas.length)%todas.length;const x=todas[i];v.querySelector('img').src=x.href;v.querySelector('.vd').href=x.href;v.querySelector('.vt').textContent=(i+1)+'/'+todas.length+(x.dataset.visor&&x.dataset.visor!=='1'?' · '+x.dataset.visor:'');v.querySelectorAll('.va').forEach(b=>b.hidden=todas.length<2)};
 const cerrar=()=>{v.remove();document.removeEventListener('keydown',k)},k=e=>{if(e.key==='Escape')cerrar();if(e.key==='ArrowLeft')ir(-1);if(e.key==='ArrowRight')ir(1)};
 v.addEventListener('click',e=>{const b=e.target.closest('.va');if(b)ir(+b.dataset.d);else if(e.target.closest('.vc')||e.target===v||e.target.classList.contains('vi'))cerrar()});
 document.addEventListener('keydown',k);document.body.append(v);ir(0)});

/* Lupa dentro de los campos DNI / RUC (Julio 22/12): <input data-doc="campo_nombre[,campo_direccion]">; data-doc-dni = solo personas.
   Consulta RENIEC / SUNAT con el proveedor de Ajustes › General. El nombre se reemplaza al pulsar la lupa; la dirección solo si está vacía. */
(()=>{const deco=d=>{if(d.dataset.docOk||d.readOnly||d.disabled)return;if(window.iwPuede&&!iwPuede('POST','/doc/consultar'))return;d.dataset.docOk=1;
 const solo=d.hasAttribute('data-doc-dni'),w=document.createElement('span');w.className='doc-w';d.before(w);w.append(d);
 const b=document.createElement('button');b.type='button';b.className='doc-b';b.title=solo?'Buscar en RENIEC':'Buscar en RENIEC / SUNAT';b.setAttribute('aria-label',b.title);b.innerHTML='<i class="fa-solid fa-magnifying-glass"></i>';w.append(b);
 const m=document.createElement('small');m.className='doc-m';m.setAttribute('role','status');w.after(m);
 const di=(t,ok)=>{m.textContent=t;m.classList.toggle('mal',!ok)};let ocupado=false;
 const buscar=async()=>{if(ocupado)return;const v=d.value.replace(/\D/g,'');
  if(v.length!==8&&(solo||v.length!==11)){di(solo?'La búsqueda es con DNI de 8 dígitos. Con carné de extranjería escribe el nombre a mano.':'Escribe un DNI (8 dígitos) o un RUC (11 dígitos)',false);return}
  ocupado=true;di('',true);b.innerHTML='<i class="fa-solid fa-spinner fa-spin"></i>';
  try{const fd=new FormData();fd.append('codigo',v);const r=await fetch('/doc/consultar',{method:'POST',body:fd});
   if(!r.ok){di(r.status===403?'Tu usuario no tiene permiso para consultar documentos':'No se pudo consultar',false);return}const x=await r.json();
   if(d.value.replace(/\D/g,'')!==v)return;
   if(x.estado!=='ok'){di(x.salida||'No se encontró',false);return}
   const [n,dir]=d.dataset.doc.split(','),f=d.form||document,q=k=>k&&f.querySelector('[name="'+k+'"]'),nom=(x.data.nombre||'').toUpperCase(),en=q(n),ed=q(dir);
   const pon=(e,t)=>{e.value=t;e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}))};
   if(en&&nom)pon(en,nom);if(ed&&!ed.value.trim()&&x.data.direccion)pon(ed,x.data.direccion);di('✓ '+(v.length===8?'RENIEC':'SUNAT')+': '+nom,true)
  }catch(e){di('No se pudo consultar (sin conexión)',false)}finally{ocupado=false;b.innerHTML='<i class="fa-solid fa-magnifying-glass"></i>'}};
 b.addEventListener('click',e=>{e.preventDefault();buscar()});d.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();buscar()}});d.addEventListener('input',()=>di('',true))};
 const todo=()=>{document.querySelectorAll('form[method=post] input[name=cedula]').forEach(d=>{if(!d.dataset.doc&&d.form.querySelector('[name=cliente]')&&d.form.querySelector('[name=direccion]')&&!d.closest('.ig'))d.dataset.doc='cliente,direccion'});document.querySelectorAll('input[data-doc]').forEach(deco)};
 document.readyState==='loading'?document.addEventListener('DOMContentLoaded',todo):todo()})();

/* Vista previa de un PDF en ventana, con Descargar (Julio 22/12, como en Proformas): <a href="…/pdf" data-vista="Título"> */
document.addEventListener('click',async e=>{const a=e.target.closest&&e.target.closest('a[data-vista]');if(!a||e.ctrlKey||e.metaKey||e.shiftKey)return;e.preventDefault();
 const u=new URL(a.href,location.href),dl=new URL(u);dl.searchParams.set('descargar','1');
 const d=document.createElement('dialog');d.className='iw-vp';d.innerHTML='<div class="vp-h"><b></b><a class="btn vp-d" download><i class="fa-solid fa-download"></i> Descargar</a><a class="btn vp-a" target="_blank" rel="noopener"><i class="fa-solid fa-print"></i> Abrir para imprimir</a><button type="button" class="btn vp-x" aria-label="Cerrar" title="Cerrar"><i class="fa-solid fa-xmark"></i></button></div><div class="vp-c"><p><i class="fa-solid fa-spinner fa-spin"></i> Preparando el documento…</p></div>';
 d.querySelector('b').textContent=a.dataset.vista||'Vista previa';d.querySelector('.vp-d').href=dl;d.querySelector('.vp-a').href=u;let url='';
 d.addEventListener('close',()=>{if(url)URL.revokeObjectURL(url);d.remove()});d.addEventListener('click',x=>{if(x.target===d||x.target.closest('.vp-x'))d.close()});
 document.body.append(d);d.showModal();const c=d.querySelector('.vp-c');
 try{const r=await fetch(u);if(!r.ok||r.redirected)throw 0;const b=await r.blob();if(!d.isConnected)return;url=URL.createObjectURL(b);const f=document.createElement('iframe');f.title=a.dataset.vista||'Vista previa';f.src=url;c.replaceChildren(f)}
 catch(_){c.innerHTML='<p>No se pudo armar la vista previa. Prueba con Descargar.</p>'}});
