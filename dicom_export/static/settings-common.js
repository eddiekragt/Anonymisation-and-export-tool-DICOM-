const csrf=document.querySelector('meta[name="csrf-token"]').content,el=id=>document.getElementById(id);
function esc(value){return String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function message(text,error=false){const node=el('message');node.textContent=text;node.className=`message${error?' error':''}`;node.hidden=!text}
async function api(url,options={}){const response=await fetch(url,{headers:{'Content-Type':'application/json','X-CSRF-Token':csrf,...(options.headers||{})},...options}),data=await response.json().catch(()=>({}));if(!response.ok)throw new Error(data.error||T('Serverfout {status}',{status:response.status}));return data}
function readFields(){const payload={};document.querySelectorAll('[data-setting]').forEach(input=>payload[input.dataset.setting]=input.type==='number'?Number(input.value):input.type==='checkbox'?input.checked:input.value.trim());return payload}
function fillFields(settings){document.querySelectorAll('[data-setting]').forEach(input=>{if(input.type==='checkbox')input.checked=Boolean(settings[input.dataset.setting]);else input.value=settings[input.dataset.setting]??''})}
async function loadSettings(){const data=await api('/api/settings');fillFields(data.settings);return data}
async function restart(){await api('/api/system/restart',{method:'POST',body:'{}'});setTimeout(waitForRestart,1800)}
async function waitForRestart(){for(let attempt=0;attempt<30;attempt++){try{const response=await fetch('/api/settings',{cache:'no-store'});if(response.ok){location.href='/settings';return}}catch(error){}await new Promise(resolve=>setTimeout(resolve,1000))}message(T('De applicatie herstart nog. Open Beheer over enkele seconden.'),true)}
