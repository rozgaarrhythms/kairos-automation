(()=>{
 const q=(s,r=document)=>[...r.querySelectorAll(s)];
 const step=(q('[data-automation-id="progressBarActiveStep"]')[0]||{}).innerText||'';
 const errs=q('[data-automation-id="errorMessage"],[data-automation-id="errorBanner"],[role=alert]').map(e=>e.innerText.trim().replace(/\s+/g,' ')).filter(Boolean);
 const sections=q('[role=group][aria-labelledby]').map(g=>{const t=document.getElementById(g.getAttribute('aria-labelledby'));return t?t.innerText.trim():''}).filter(Boolean);
 const fields=q('input,textarea,button[aria-haspopup=listbox]').filter(e=>e.getClientRects().length&&e.type!=='hidden'&&e.type!=='file').map(e=>{
   const fid=e.closest('[data-automation-id^="formField"]');const lab=fid?(fid.querySelector('label')||{}).innerText||'':'';
   const grp=e.closest('[role=group][aria-labelledby]');const gt=grp?(document.getElementById(grp.getAttribute('aria-labelledby'))||{}).innerText||'':'';
   return {sec:gt.trim().slice(0,30),label:(lab||e.getAttribute('aria-label')||'').trim().replace(/\s+/g,' ').slice(0,60),aid:e.getAttribute('data-automation-id')||'',id:e.id,val:(e.tagName==='BUTTON'?e.innerText:(e.type==='checkbox'?String(e.checked):e.value)).trim().slice(0,70),err:e.getAttribute('aria-invalid')==='true'}});
 return {step,errs,fields};
})()
