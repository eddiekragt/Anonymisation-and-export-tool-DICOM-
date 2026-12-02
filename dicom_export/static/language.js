document.querySelectorAll('[data-language-switch]').forEach(select=>select.addEventListener('change',async()=>{
  const csrf=document.querySelector('meta[name="csrf-token"]')?.content||'';
  try{const response=await fetch('/api/language',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify({language:select.value})});if(response.ok)location.reload()}catch(error){}
}));
