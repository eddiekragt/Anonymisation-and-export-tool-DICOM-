// Shared paste helper for the Batch planner: Excel rows -> column roles -> row objects.
const PlannerPaste=(()=>{
  const ROLES=[['unselected',T('Selecteer kolomtype…')],['patient_id',T('Huidig patiëntnummer')],['desired_patient_id',T('Gewenst patiëntnummer')],['desired_patient_name',T('Gewenste patiëntnaam')],['ignore',T('Niet gebruiken')]];
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  function create(host,{defaultRoles=['patient_id','desired_patient_id','desired_patient_name'],placeholder=T('Plak hier een Excel-kolom met patiëntnummers, of een tabel met ook gewenste nummers')}={}){
    host.innerHTML=`<label><span>${esc(T('Gegevens uit Excel'))}</span><textarea class="planner-paste" rows="7" placeholder="${esc(placeholder)}"></textarea></label><div class="planner-paste-preview" hidden></div>`;
    const area=host.querySelector('textarea'),preview=host.querySelector('.planner-paste-preview');let columns=[],roles=[];
    function parse(){const lines=area.value.replace(/\r/g,'').split('\n').filter(line=>line.trim());const width=Math.max(0,...lines.map(line=>line.split('\t').length));columns=Array.from({length:width},(_,c)=>lines.map(line=>(line.split('\t')[c]??'').trim()));
      if(roles.length!==width)roles=columns.map((_,i)=>defaultRoles[i]||'ignore');render()}
    function render(){if(!columns.length){preview.hidden=true;preview.innerHTML='';return}
      const count=columns[0].length,shown=Math.min(count,5);
      preview.hidden=false;preview.innerHTML=`<div class="table-scroll"><table><thead><tr>${columns.map((_,i)=>`<th><select data-role="${i}">${ROLES.map(([id,label])=>`<option value="${id}" ${roles[i]===id?'selected':''} ${id==='unselected'?'disabled':''}>${esc(label)}</option>`).join('')}</select></th>`).join('')}</tr></thead><tbody>${Array.from({length:shown},(_,r)=>`<tr>${columns.map(col=>`<td>${esc(col[r])}</td>`).join('')}</tr>`).join('')}</tbody></table></div><p class="help">${esc(count===1?T('1 regel'):T('{count} regels',{count}))}${count>shown?' · '+esc(T('eerste {shown} getoond',{shown})):''}. ${esc(T('Kies boven iedere kolom wat deze betekent.'))}</p>`;
      preview.querySelectorAll('[data-role]').forEach(select=>select.onchange=()=>{const i=Number(select.dataset.role),chosen=select.value;if(chosen!=='ignore'){const prev=roles.indexOf(chosen);if(prev>=0&&prev!==i)roles[prev]='ignore'}roles[i]=chosen;render()})}
    area.addEventListener('input',parse);
    return{
      rows(){if(!columns.length)throw Error(T('Plak eerst gegevens uit Excel.'));const idIndex=roles.indexOf('patient_id');if(idIndex<0)throw Error(T('Kies welke kolom het huidige patiëntnummer bevat.'));
        return columns[0].map((_,r)=>{const row={};for(const role of ['patient_id','desired_patient_id','desired_patient_name']){const i=roles.indexOf(role);if(i>=0)row[role]=columns[i][r]}return row})},
      hasRole(role){return roles.includes(role)},
      clear(){area.value='';columns=[];roles=[];render()},
      get empty(){return !columns.length}
    };
  }
  return{create};
})();
