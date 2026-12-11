((start)=>[...document.querySelectorAll('[data-automation-id^=formField]')].find(f=>((f.querySelector('label,legend')||{}).innerText||'').trim().startsWith(start)))
