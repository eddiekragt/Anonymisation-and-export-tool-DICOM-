let healthTimer=null,healthLoading=false;

function healthValue(value,suffix){return value==null?T('Onbekend'):`${Number(value).toFixed(1)}${suffix}`}

async function loadHealth(){
  const healthCards=document.getElementById('healthCards');
  if(!healthCards)return;
  if(healthLoading)return;
  healthLoading=true;clearTimeout(healthTimer);
  try{
    const response=await fetch('/api/admin/health',{cache:'no-store'}),data=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(data.error||T('Serverfout {status}',{status:response.status}));
    const health=data.health||{},cards=[['CPU',health.cpu_percent,'%'],[T('Vrij geheugen'),health.available_memory_gb,' GB'],[T('Vrije schijf'),health.free_disk_gb,' GB']];
    healthCards.innerHTML=cards.map(([label,value,suffix])=>`<div class="metric${value==null?' unknown':''}"><span>${esc(label)}</span><strong>${esc(healthValue(value,suffix))}</strong></div>`).join('');
  }catch(error){
    healthCards.innerHTML=`<div class="metric unknown"><span>${esc(T('Systeemstatus'))}</span><strong>${esc(T('Onbekend'))}</strong></div>`;
  }finally{
    healthLoading=false;healthTimer=setTimeout(loadHealth,5000);
  }
}

loadHealth();
