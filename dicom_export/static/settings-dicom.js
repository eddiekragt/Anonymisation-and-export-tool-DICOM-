el('echoButton').onclick=async()=>{try{message(T('C-ECHO uitvoeren…'));const data=await api('/api/settings/echo',{method:'POST',body:JSON.stringify(readFields())});message(data.ok?T('C-ECHO geslaagd.'):T('C-ECHO niet bevestigd.'),!data.ok)}catch(error){message(error.message,true)}};
el('saveSection').onclick=async()=>{try{await api('/api/settings',{method:'PUT',body:JSON.stringify(readFields())});message(T('DICOM-instellingen opgeslagen. De applicatie herstart…'));await restart()}catch(error){message(error.message,true)}};
loadSettings().catch(error=>message(error.message,true));
