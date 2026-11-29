'use strict';
// Additional navigation only on a card explicitly opened from the four-step workbench.
globalThis.BoardAgentCommand=(pid,jid,cid,revision,intent)=>{
  if(![pid,jid].every(x=>typeof x==='string'&&/^[a-f0-9]{32}$/.test(x))||typeof cid!=='string'||!/^[TR][0-9]{2}$/.test(cid)||
     !Number.isInteger(revision)||revision<1||revision>=1e8||!['pauses','shorter','slower','speaker','wide'].includes(intent))return null;
  return ['python3','scripts/qilun_local_agent.py','adjust',pid,jid,cid,revision,intent].join(' ');
};
if(typeof document!=='undefined')(()=>{
  const match=/^\/projects\/([a-f0-9]{32})\/clips\/([a-f0-9]{32})\/([TR][0-9]{2})\/?$/.exec(location.pathname);
  if(!match||new URLSearchParams(location.search).getAll('board').join(',')!=='1')return;
  const [,pid,jid,cid]=match,back='/workbench#clips/'+pid,$=id=>document.getElementById(id);
  let lang=()=>document.documentElement.lang;const tr=k=>globalThis.BoardText[lang()]?.[k]||globalThis.BoardText.zh[k];
  const text=(tag,str)=>{const el=document.createElement(tag);el.textContent=str;return el;};
  const demo=document.body.dataset.demo==='1';
  document.body.classList.add('w-detail');
  const languages=$('language'),localizeLanguages=()=>{
    for(const o of languages.options)if(globalThis.BoardLanguages[o.value])o.textContent=globalThis.BoardLanguages[o.value];
  };
  localizeLanguages();new MutationObserver(localizeLanguages).observe(languages,{childList:true});
  // Put the same feedback form beside the player; keep its IDs, handlers and versions.
  const side=document.createElement('div');side.className='w-review-side';
  const studio=$('clipStudio');
  side.append($('feedbackBox'),$('clipAudit'));studio.append(side);
  const logo=document.createElement('img');logo.src='/assets/workbench-brand.png';logo.alt='齐论 AI';logo.width=126;logo.height=38;
  logo.onerror=()=>{logo.replaceWith(document.createTextNode('齐论 AI'));};
  $('home').replaceChildren(logo,text('span','AutoClip'));$('home').href='/workbench';
  const nav=document.createElement('div');nav.className='w-clipnav';
  const b=text('a','');b.href=back;const remove=text('button','');remove.type='button';remove.hidden=true;
  const stageLabel=text('span',''),step=text('b','04'),tools=document.createElement('div');stageLabel.className='w-detail-step';
  const stepName=text('span','');stageLabel.append(step,stepName);tools.className='w-clip-tools';
  tools.append($('detailAdjust'),remove);nav.append(b,stageLabel,tools);$('detail').prepend(nav);
  const banner=text('p','');banner.className='w-demolabel';if(demo)$('detail').prepend(banner);
  const modal=document.createElement('dialog');modal.className='w-reject';
  const head=document.createElement('div');head.className='dialog-head';const title=text('h2','');title.id='wRejectTitle';modal.setAttribute('aria-labelledby',title.id);
  const close=text('button','×');close.className='round-close';head.append(title,close);
  const why=text('p',''),yes=text('button','');yes.className='primary';close.onclick=()=>modal.close();modal.append(head,why,yes);document.body.append(modal);
  let busy=false,ready=false;
  // Optional, typed and explicit: copies opaque identifiers only, never starts a shell or reads clipboard data.
  const toolsBox=document.createElement('details'),summary=text('summary',''),note=text('p',''),prefs=document.createElement('select');
  const copy=text('button',''),line=document.createElement('input'),copyResult=text('p','');
  toolsBox.className='w-agent';prefs.id='clipSkill';copy.type='button';line.readOnly=true;line.hidden=true;copyResult.setAttribute('role','status');
  for(const key of ['pauses','shorter','slower','speaker','wide'])prefs.add(new Option(key,key));
  toolsBox.append(summary,note,prefs,copy,line,copyResult);$('feedbackBox').append(toolsBox);
  if(new URLSearchParams(location.search).has('feedback'))toolsBox.hidden=true; // The CLI currently supports base candidates only.
  function currentCommand(){
    if(demo||!ready||typeof activePreview==='undefined'||typeof current==='undefined'||!current||!activePreview||
      current.id!==pid||current.revision!==activePreview.revision||activePreview.job_id!==jid||activePreview.chapter_id!==cid||
      activePreview.feedback||activePreview.director||activePreview.composition||$('feedbackBox').hidden||
      (typeof hasChanges==='function'&&hasChanges()))return null;
    return globalThis.BoardAgentCommand(pid,jid,cid,current.revision,prefs.value);
  }
  function clearCommand(){copyResult.textContent='';line.value='';line.hidden=true;}
  prefs.onchange=clearCommand;toolsBox.ontoggle=clearCommand;
  copy.onclick=async()=>{
    clearCommand();const val=currentCommand();if(!val){copyResult.textContent=tr('missing');return;}
    try{await navigator.clipboard.writeText(val);copyResult.textContent=tr('agentCopied');}
    catch{if(!currentCommand())return;line.value=val;line.hidden=false;line.focus();line.select();}
  };copy.disabled=demo;
  function agentLabels(){
    summary.textContent=tr('agentTitle');note.textContent=tr('agentNote');copy.textContent=tr('agentCopy');
    for(const o of prefs.options)o.textContent=typeof t==='function'?t('fb_'+o.value):o.value;
    prefs.setAttribute('aria-label',tr('agentTitle'));line.setAttribute('aria-label',tr('agentCopy'));
  }
  toolsBox.addEventListener('toggle',agentLabels);
  function labels(){agentLabels();b.textContent='← '+tr('clips');stepName.textContent=tr('watch');remove.textContent=title.textContent=tr('remove');why.textContent=tr('removeBody');yes.textContent=tr('confirm');close.setAttribute('aria-label',tr('close'));if(demo)banner.textContent=tr('demo');}
  labels();const observe=new MutationObserver(labels);observe.observe(document.documentElement,{attributes:true,attributeFilter:['lang']});
  remove.onclick=()=>{if(ready&&!busy&&!demo){modal.showModal();close.focus();}};
  modal.addEventListener('close',()=>{if(!busy)remove.focus();});
  yes.onclick=async()=>{
    if(!ready||busy||demo)return;
    // Do not discard in-memory edits from the original player without allowing its leave guard.
    if(typeof hasChanges==='function'&&hasChanges()){modal.close();$('error').textContent=tr('removeBody')+' · '+(typeof t==='function'?t('discard_notice'):'');return;}
    busy=true;yes.disabled=true;
    try{
      const r=await fetch('/api/board/projects/'+pid+'/jobs/'+jid+'/cards/'+cid+'/visibility',{method:'POST',headers:{'Content-Type':'application/json','X-Autoclip-Local':'1'},body:JSON.stringify({hidden:true}),redirect:'error'});
      if(!r.ok)throw new Error();const d=await r.json();if(d.hidden!==true||d.id!==cid)throw new Error();
      location.assign(back);
    }catch{busy=false;yes.disabled=false;modal.close();$('error').textContent=tr('error');}
  };
  if(demo){for(const id of ['exportCandidate','export','approve']){const el=$(id);if(el){el.setAttribute('data-readonly','');el.setAttribute('aria-disabled','true');}}
    document.addEventListener('click',e=>{if(e.target.closest('[data-readonly]')){e.preventDefault();e.stopImmediatePropagation();$('error').textContent=tr('demo');}},true);}
  fetch('/api/board/projects/'+pid+'/cards',{cache:'no-store',redirect:'error'}).then(r=>r.ok?r.json():null).then(data=>{
    ready=!!data&&data.project_id===pid&&data.job_id===jid&&data.cards.some(c=>c.id===cid&&!c.hidden);remove.hidden=!ready||demo;
  }).catch(()=>{});
})();
