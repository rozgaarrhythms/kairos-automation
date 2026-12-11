window.__nk = {
  head(title){ return [...document.querySelectorAll('span,div,h1,h2,h3')].find(e=>[...e.childNodes].some(n=>n.nodeType===3&&n.textContent.trim()===title)&&e.getBoundingClientRect().width>0&&e.getBoundingClientRect().x>300); },
  edit(title){ const h=this.head(title); if(!h) return null; h.scrollIntoView({block:'center'}); const hr=h.getBoundingClientRect();
    const eds=[...document.querySelectorAll('.edit')].map(e=>[e,e.getBoundingClientRect()]).filter(([e,r])=>r.width>0&&Math.abs((r.y+r.height/2)-(hr.y+hr.height/2))<20&&r.x>hr.x);
    eds.sort((a,b)=>a[1].x-b[1].x); return eds.length?eds[0][0]:null; },
  visible(){ return [...document.querySelectorAll('textarea,input:not([type=hidden]),select')].filter(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0&&e.id!=='attachCV'&&e.value!=='Update resume'}).map(e=>({id:e.id,name:e.name,type:e.type,tag:e.tagName,ph:(e.placeholder||'').slice(0,40),val:(e.value||'').slice(0,60),checked:e.checked})); }
};
'1'
