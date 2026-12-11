((name)=>[...document.querySelectorAll('[role=group][aria-labelledby]')].find(g=>(document.getElementById(g.getAttribute('aria-labelledby'))||{}).innerText?.trim()===name))
