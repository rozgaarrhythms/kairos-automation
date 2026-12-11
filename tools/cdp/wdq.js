(()=>{
 const step=((document.querySelector('[data-automation-id="progressBarActiveStep"]')||{}).innerText||'').replace(/\n/g,' ');
 const errs=[...document.querySelectorAll('[data-automation-id="errorMessage"]')].map(e=>e.innerText.trim()).filter(Boolean);
 const ff=[...document.querySelectorAll('[data-automation-id^=formField]')].filter(f=>f.getClientRects().length).map(f=>{
  const lab=((f.querySelector('label,legend')||{}).innerText||'').replace(/\s+/g,' ').trim();
  const btn=f.querySelector('button[aria-haspopup=listbox]');const inp=f.querySelector('textarea,input:not([type=hidden])');
  const radios=[...f.querySelectorAll('input[type=radio],input[type=checkbox]')].map(r=>{const l=r.id&&document.querySelector('label[for="'+r.id+'"]');return (l?l.innerText.trim():'?')+(r.checked?'[x]':'[ ]')});
  return {lab:lab.slice(0,160),val:btn?btn.innerText.trim():(radios.length?radios.join(' '):(inp?inp.value:'')),kind:btn?'dropdown':radios.length?'choice':inp?(inp.tagName.toLowerCase()):'?',id:f.getAttribute('data-automation-id')}});
 return {step,errs,ff};
})()
