document.getElementById('globalLogoutButton')?.addEventListener('click',async()=>{
  const csrf=document.querySelector('meta[name="csrf-token"]')?.content||'';
  const response=await fetch('/api/logout',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:'{}'});
  if(response.ok)location.href='/login';
});
document.querySelectorAll('.nav-dropdown').forEach(menu=>menu.addEventListener('toggle',()=>{
  if(menu.open)document.querySelectorAll('.nav-dropdown').forEach(other=>{if(other!==menu)other.open=false});
}));
document.addEventListener('click',event=>{
  if(!event.target.closest('.nav-dropdown'))document.querySelectorAll('.nav-dropdown[open]').forEach(menu=>menu.open=false);
});
