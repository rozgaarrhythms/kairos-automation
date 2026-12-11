(()=>{
 const roots=[];const walk=(r,d)=>{roots.push(r);for(const el of r.querySelectorAll('*'))if(el.shadowRoot&&d<6)walk(el.shadowRoot,d+1)};walk(document,0);
 let dlg=null;for(const r of roots){for(const h of r.querySelectorAll('h1,h2,h3,div,span')){if(h.children.length===0&&/^Apply to /.test((h.innerText||'').trim())&&h.getBoundingClientRect().width>0){let p=h;while(p&&!(([...p.querySelectorAll('button')].some(b=>/^(Next|Review|Submit application|Continue)/.test((b.innerText||'').trim())))))p=p.parentElement;if(p){dlg=p;break}}}if(dlg)break}
 if(!dlg)return {dialog:false};
 const lab=el=>{const id=el.id;let t='';const rn=el.getRootNode();if(id){const l=rn.querySelector(`label[for="${CSS.escape(id)}"]`);if(l)t=l.innerText}if(!t){const fs=el.closest('fieldset');if(fs){const lg=fs.querySelector('legend');if(lg)t=lg.innerText}}if(!t)t=el.getAttribute('aria-label')||'';return t.replace(/\s+/g,' ').trim()};
 const fields=[...dlg.querySelectorAll('input,select,textarea')].filter(e=>e.type!=='hidden').map(e=>{const r=e.getBoundingClientRect();const o={tag:e.tagName.toLowerCase(),type:e.type,label:lab(e).slice(0,150),value:e.type==='radio'||e.type==='checkbox'?e.checked:(e.value||'').slice(0,80),req:e.required||e.getAttribute('aria-required')==='true',id:e.id,x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)};if(e.tagName==='SELECT')o.options=[...e.options].map(x=>x.text.trim()).slice(0,12);if(e.type==='radio'||e.type==='checkbox'){const l=e.id&&e.getRootNode().querySelector(`label[for="${CSS.escape(e.id)}"]`);o.opt=l?l.innerText.trim():''}return o});
 const btns=[...dlg.querySelectorAll('button')].map(b=>{const r=b.getBoundingClientRect();return {t:(b.innerText||b.getAttribute('aria-label')||'').trim().replace(/\s+/g,' ').slice(0,40),x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)}}).filter(b=>b.t&&b.y>0);
 const errs=[...dlg.querySelectorAll('[class*=error],[role=alert]')].map(e=>e.innerText.trim()).filter(Boolean);
 const h=[...dlg.querySelectorAll('h3,h2')].map(x=>x.innerText.trim()).filter(Boolean);
 return {page:(dlg.innerText.match(/\d+\/\d+ pages|\d+%/)||[''])[0],heads:h,fields,buttons:btns,errors:errs}
})()
