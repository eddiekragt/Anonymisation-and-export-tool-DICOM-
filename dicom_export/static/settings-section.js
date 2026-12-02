el('saveSection').onclick=async()=>{try{await api('/api/settings',{method:'PUT',body:JSON.stringify(readFields())});if(el('saveSection').dataset.restart==='true'){message(T('Instellingen opgeslagen. De service wordt opnieuw gestart…'));await restart()}else message(T('Instellingen opgeslagen.'))}catch(error){message(error.message,true)}};
loadSettings().catch(error=>message(error.message,true));
