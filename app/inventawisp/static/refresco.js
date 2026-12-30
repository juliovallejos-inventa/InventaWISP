/* Refresco solo de las pantallas de los técnicos (Julio 30/12): si pasa 1 minuto sin tocar la pantalla, se vuelve a cargar.
   No se refresca si hay algo escrito o elegido sin enviar, la cámara o el GPS trabajando, un envío en curso, una ventana abierta o sin señal. */
(function(){
 const seg=+document.body.dataset.refresco||0;if(!seg||window.top!==window)return;
 const ESPERA=seg*1000,ABIERTO=300000; // con una sección desplegada se espera 5 minutos: puede estar leyéndola
 let ult=Date.now(),envios=0,probando=false,antes=null;
 const campos=()=>[...document.querySelectorAll('input,select,textarea')].filter(x=>!/^(button|submit|reset|image)$/.test(x.type));
 const val=x=>x.type==='file'?String(x.files.length):x.type==='checkbox'||x.type==='radio'?String(x.checked):x.multiple?[...x.selectedOptions].map(o=>o.value).join('\n'):x.value;
 const desplegados=()=>[...document.querySelectorAll('details[open],.tk-op:not([hidden]),.tk-op2:not([hidden])')];
 let deInicio=new Set(desplegados());
 // foto de los campos justo antes del primer toque: lo que cambie después es trabajo del técnico
 const toque=e=>{ult=Date.now();if(!antes&&e.isTrusted&&/^(pointerdown|keydown|touchstart)$/.test(e.type)){antes=new Map(campos().map(x=>[x,val(x)]));deInicio=new Set(desplegados())}};
 ['pointerdown','pointermove','touchstart','touchmove','keydown','wheel','input','change'].forEach(t=>addEventListener(t,toque,{capture:true,passive:true}));
 addEventListener('scroll',()=>{ult=Date.now()},{capture:true,passive:true});
 // al volver de Maps, WhatsApp o la cámara se cuenta de nuevo el minuto
 document.addEventListener('visibilitychange',()=>{ult=Date.now()});addEventListener('pageshow',()=>{ult=Date.now()});
 const f0=window.fetch;
 window.fetch=function(u,o){const m=String((o&&o.method)||(u&&u.method)||'GET').toUpperCase(),p=f0.apply(this,arguments);if(m==='GET')return p;
  envios++;const fin=()=>{envios--;ult=Date.now()};p.then(fin,fin);return p};
 let saliendo=false;document.addEventListener('submit',e=>{setTimeout(()=>{if(!e.defaultPrevented)saliendo=Date.now()},0)},true);
 const visible=x=>x.getClientRects().length>0;
 const sinEnviar=()=>antes&&campos().some(x=>antes.has(x)?antes.get(x)!==val(x):x.type!=='hidden'&&x.tagName!=='SELECT'&&x.type!=='checkbox'&&x.type!=='radio'&&val(x).trim()&&val(x)!=='0');
 const ocupado=()=>envios>0||(saliendo&&Date.now()-saliendo<120000)||window.tkOcupado||!!document.querySelector('.ft-n:not(:empty)')||
  [...document.querySelectorAll('video')].some(v=>v.srcObject)||[...document.querySelectorAll('#cont .fa-spin')].some(visible)||
  !!document.querySelector('#al-modal,.tk-hoja,.ft-visor,.iw-vis,.esc-ov,.mod.on,dialog[open],.dd-w.on,.sbusca.abierto,body.dr-on,body.menu-on,body.bq-movil')||sinEnviar();
 const toca=()=>!document.hidden&&Date.now()-ult>=(desplegados().some(x=>!deInicio.has(x))?ABIERTO:ESPERA)&&!ocupado();
 setInterval(async()=>{if(probando||!toca())return;probando=true;
  // primero se comprueba que hay señal y que el sistema responde: así no se pierde la pantalla en una zona sin cobertura
  const c=new AbortController(),t=setTimeout(()=>c.abort(),8000);let ok=false;
  try{ok=(await f0('/salud',{cache:'no-store',signal:c.signal})).ok}catch(e){}
  clearTimeout(t);
  if(ok&&toca()){const u=new URL(location.href);['ok','error'].forEach(k=>u.searchParams.delete(k)); // el aviso de «guardado» no se repite
   if(u.href!==location.href)history.replaceState(history.state,'',u.href);location.reload();return}
  if(!ok)ult=Date.now()-ESPERA+30000; // sin señal: se vuelve a intentar en 30 s
  probando=false},2000);
})();
