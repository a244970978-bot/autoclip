'use strict';
/* Opaque bindings for source -> job -> cut. Never navigate to a server-supplied URL. */
globalThis.BoardFlow=(()=>{
  const id=s=>typeof s==='string' && /^[a-f0-9]{32}$/.test(s);
  const clipPath=(p,j,c)=>id(p)&&id(j)&&/^([TR][0-9]{2})$/.test(c)?'/projects/'+p+'/clips/'+j+'/'+c+'?board=1':null;
  function route(h){
    if(!h||h==='#queue')return {view:'queue'};
    if(h==='#import')return {view:'import'};
    if(h==='#library')return {view:'library'};
    if(h==='#queue')return {view:'queue'};
    const m=/^#clips\/([a-f0-9]{32})$/.exec(h);return m?{view:'clips',pid:m[1]}:{view:'invalid'};
  }
  function clock(s){
    if(!Number.isFinite(s)||s<0)return '—';
    const n=Math.floor(s),sec=String(n%60).padStart(2,'0'),min=Math.floor(n/60);
    return min>59?Math.floor(min/60)+':'+String(min%60).padStart(2,'0')+':'+sec:min+':'+sec;
  }
  function stars(c){
    const a=['evidence','payoff','independence','relevance','novelty'].map(k=>c.scores?.[k]);
    if(!a.every(v=>Number.isInteger(v)&&v>=0&&v<=2))return null;
    const n=Math.round(a.reduce((s,x)=>s+x,0)/2);return n===c.stars?n:null;
  }
  const fileIssue=(f,size)=>size>=8?'cap':!f||!f.name||!(/\.mp4$/i.test(f.name))||!Number.isSafeInteger(f.size)||f.size<1||f.size>8*1024**3?'badFile':null;
  return {id,clipPath,route,clock,stars,fileIssue};
})();
if(typeof document!=='undefined')(()=>{
  const W=globalThis.BoardFlow,L=globalThis.BoardText,$=id=>document.getElementById(id);
  const names=globalThis.BoardLanguages;
  let lang='zh';try{const l=localStorage.getItem('autoclip-caption-language');if(Object.hasOwn(L,l))lang=l;}catch{}
  const t=k=>L[lang][k]||L.zh[k]||'—';
  const n=(tag,str,cls)=>{const e=document.createElement(tag);if(str!=null)e.textContent=str;if(cls)e.className=cls;return e;};
  const btn=(label,fn,cls)=>{const e=n('button',label,cls);e.type='button';e.onclick=fn;return e;};
  const link=(label,href,cls)=>{const a=n('a',label,cls);a.href=href;return a;};
  let projects=[],queueOK=false,legacy=false,demo=document.body.dataset.demo==='1',pending=[],sending=false,write=false,epoch=0,seq=0;
  let snapshot='',queueSnapshot='',cards=null,stopCover=()=>{},reading=false,lastError='',frames=true;
  try{frames=localStorage.getItem('autoclip-show-source-frames')!=='off';}catch{}
  let approve=null,returnFocus=null,existingLocale={};
  const phaseNames={proofread:'proof_running',read:'analysis_read',synthesis:'analysis_synthesis',screen:'analysis_screen',compare:'analysis_compare',body_review:'analysis_body_review',hearing:'hearing_progress',hearing_context:'hearing_context_progress'};
  const here=()=>W.route(location.hash),isDemo=()=>demo||legacy;
  const setMsg=(k,more='')=>{lastError=k;const e=$('error');e.hidden=!k;e.textContent=k?t(k)+(more?' · '+more:''):'';};
  const cmd=(fn)=>async()=>{if(write)return;write=true;try{setMsg(null);await fn();}catch(e){setMsg('error',errorCode(e));}finally{write=false;}};
  function errorCode(e){return /^[a-z_0-9]{1,48}$/.test(e?.code)?e.code:'';}
  async function api(path,body){
    const opt={method:body===undefined?'GET':'POST',cache:'no-store',credentials:'same-origin',redirect:'error',headers:{}};
    if(body!==undefined){
      if(isDemo())throw new Error('read only');
      opt.headers['X-Autoclip-Local']='1';
      if(body instanceof FormData)opt.body=body;else{opt.headers['Content-Type']='application/json';opt.body=JSON.stringify(body);}
    }
    const res=await fetch(path,opt);if(!res.ok){const e=new Error('local request');e.status=res.status;try{e.code=(await res.json()).error;}catch{}throw e;}
    return res.json();
  }
  function showNotice(){
    const notice=$('notice'),offer=demo&&here().view==='import',key=[lang,demo,legacy,offer].join(':');
    if(notice.dataset.key===key)return;notice.dataset.key=key;notice.hidden=!(demo||legacy);notice.textContent=demo?t('demo'):legacy?t('legacy'):'';
    if(offer)notice.append(document.createTextNode('　'),link(t('demoProjects')+' →','#queue'));
  }
  function translate(){
    document.documentElement.lang=lang;
    for(const el of document.querySelectorAll('[data-w]'))el.textContent=t(el.dataset.w);
    for(const el of document.querySelectorAll('[data-label]'))el.setAttribute('aria-label',t(el.dataset.label));
    $('brief').placeholder=t('hint');$('how').replaceChildren(...['how1','how2','how3'].map(k=>n('li',t(k))));
    showNotice();if(lastError)setMsg(lastError);
  }
  function yes(title,body,fn){
    if(approve)return;
    returnFocus=document.activeElement;approve=fn;$('confirmTitle').textContent=title;$('confirmBody').textContent=body;$('confirm').showModal();$('confirmNo').focus();
  }
  function closeDialog(){$('confirm').close();}
  function picked(list){
    if(isDemo()||sending)return;const errs=[];
    for(const f of list){
      if(pending.some(o=>o.file.name===f.name&&o.file.size===f.size&&o.file.lastModified===f.lastModified))continue;
      const k=W.fileIssue(f,pending.length);if(k){errs.push(k);continue;}
      pending.push({file:f,token:crypto.randomUUID().replaceAll('-',''),state:'new',brief:null});
    }
    setMsg(errs[0]||null);drawPending();
  }
  function drawPending(){
    $('pending').replaceChildren(...pending.map(o=>{
      const row=n('li');row.append(n('strong',o.file.name),n('small',o.state==='failed'?t('failed')+' · '+(o.error||''):o.state==='sending'?t('sending'):(o.file.size/1024**2).toFixed(1)+' MiB'));
      const del=btn('×',()=>{pending=pending.filter(x=>x!==o);drawPending();},'w-x');del.disabled=sending;del.setAttribute('aria-label',t('remove')+' · '+o.file.name);row.append(del);return row;
    }));
    $('start').textContent=(pending.length&&pending.every(o=>o.state==='failed')?t('retry'):t('launch'))+(pending.length?' ('+pending.length+')':'');
    $('start').disabled=!pending.length||sending||isDemo()||!queueOK;$('add').disabled=sending||isDemo()||!queueOK;$('brief').disabled=sending||isDemo();
  }
  async function upload(){
    if(sending||isDemo()||!queueOK||!pending.length)return;
    sending=true;const batch=[...pending],brief=$('brief').value.trim();let done=0,fail=0;
    setMsg(null);drawPending();
    try{
      for(const o of batch){
        if(o.brief===null)o.brief=brief; // same token/request when retrying an uncertain response
        o.state='sending';drawPending();$('uploadState').textContent=t('sending')+' '+(done+fail+1)+'/'+batch.length;
        const fd=new FormData();fd.append('video',o.file,o.file.name);fd.append('token',o.token);fd.append('brief',o.brief);
        try{
          const r=await api('/api/board/import',fd);if(!W.id(r.project_id))throw new Error('invalid project');
          pending=pending.filter(x=>x!==o);done++;
        }catch(e){o.state='failed';o.error=errorCode(e);fail++;}
      }
      if(fail)setMsg('error');
      if(done&&!fail){$('brief').value='';location.hash='queue';}
      $('uploadState').textContent=t('uploaded')+' '+done+'/'+batch.length;
    }finally{sending=false;drawPending();await refresh();}
  }
  function drawQueue(force=false){
    const library=here().view==='library',shown=library?projects.filter(p=>!['waiting','transcribing','analyzing','working'].includes(p.state)):projects;
    const host=$('queueRows'),key=JSON.stringify([shown,lang,legacy,demo,library]);$('queueCount').textContent=String(shown.length);
    $('projectListTitle').textContent=t(library?'library':'queue');
    if(!force&&key===queueSnapshot)return;queueSnapshot=key;
    const prev=document.activeElement?.dataset?.key;
    const rows=shown.map(p=>{
      const row=n('article',null,'w-job'),block=n('div',null,'w-job-info'),state=Object.hasOwn(L.zh,p.state)?p.state:'working';
      row.dataset.state=state;
      const phase=p.phase==='speaker_frame'?t('frameCheck'):p.phase==='postcut_captions'?t('captionCheck'):existingLocale[lang]?.[phaseNames[p.phase]]||t(state);
      const status=n('div',null,'w-job-meta');
      status.append(n('span',phase,'w-pill'),n('small',W.clock(p.duration)+(p.error&&/^[a-z_]{1,44}$/.test(p.error)?' · '+p.error:'')));
      block.append(n('strong',p.name),status);
      if(Number.isInteger(p.playable_count)&&p.playable_count>=0){
        const counts=n('div',null,'w-result-counts');
        counts.append(n('span',t('playableCount')+' '+p.playable_count));
        if(p.unverified_count>0)counts.append(n('span',t('draftCount')+' '+p.unverified_count));
        if(p.review&&Number.isInteger(p.review.attempted))counts.append(n('span',t('unverifiedCount')+' '+p.review.attempted));
        block.append(counts);
      }
      if(p.state==='empty'&&p.review)block.append(n('p',reviewNote(p.review),'w-result-note'));
      if(Number.isInteger(p.total)&&p.total>0&&Number.isInteger(p.done)&&p.done>=0&&p.done<=p.total&&['transcribing','analyzing','working'].includes(p.state)){
        const progress=n('progress');progress.max=p.total;progress.value=p.done;progress.setAttribute('aria-label',t(state));block.append(progress,n('small',p.done+' / '+p.total));
      }
      const media=n('span',null,'w-job-icon');media.setAttribute('aria-hidden','true');
      row.append(media,block);const actions=n('div',null,'w-actions');
      if(!legacy&&['ready','empty'].includes(p.state))actions.append(link(t(p.state==='empty'?'reviewResult':'openResults')+' →','#clips/'+p.id,'w-result-link'));
      if(legacy||p.state==='idle')actions.append(link(t('sourceReview')+' ↗','/?project='+p.id));
      if(['transcribing','analyzing','waiting','working'].includes(p.state)&&!isDemo()){
        const c=btn(t('cancel'),()=>yes(t('cancel'),t('cancelBody'),async()=>{
          if(p.state!=='waiting'&&!W.id(p.job_id))throw new Error('invalid job');
          await api('/api/board/projects/'+p.id+'/cancel',p.state==='waiting'?{}:{job_id:p.job_id});await refresh();
        }));c.dataset.key='cancel-'+p.id;actions.append(c);
      }
      row.append(actions);return row;
    });
    const empty=n('div',null,'w-empty');empty.append(n('p',t(library?'emptyLibrary':'emptyQueue')),link(t(library?'queue':'import')+' →',library?'#queue':'#import'));
    host.replaceChildren(...(rows.length?rows:[empty]));
    if(prev)Array.from(host.querySelectorAll('[data-key]')).find(e=>e.dataset.key===prev)?.focus();
  }
  function reviewNote(r){
    const key={speech_unconfirmed:'hearingFailed',context_unconfirmed:'contextFailed',reading_incomplete:'readingFailed'}[r?.reason];
    return key?t(key)+(Number.isInteger(r.attempted)&&r.attempted>0?' ('+r.attempted+')':''):t('emptyClips');
  }
  function discard(pid,jid,card){
    const hidden=!card.hidden;
    yes(t(hidden?'remove':'restore'),hidden?t('removeBody'):card.title,async()=>{
      if(!W.clipPath(pid,jid,card.id)||here().pid!==pid||cards?.job_id!==jid)throw new Error('stale');
      await api('/api/board/projects/'+pid+'/jobs/'+jid+'/cards/'+card.id+'/visibility',{hidden});snapshot='';await refresh();
    });
  }
  function coverFlow(pid,tiles){
    let stopped=false,video=null,draining=false,stopWait=()=>{},observer=null;
    const waiting=new Set(),done=new Set(),seconds=new Map(tiles.map(t=>[t.cover,t.sec]));
    const release=()=>{if(video){video.pause();video.removeAttribute('src');video.load();video=null;}};
    const stop=()=>{stopped=true;observer?.disconnect();waiting.clear();stopWait();release();};
    const on=(v,evt,start)=>new Promise((resolve,reject)=>{
      let timer;
      const clean=()=>{clearTimeout(timer);v.removeEventListener(evt,good);v.removeEventListener('error',bad);stopWait=()=>{};};
      const good=()=>{clean();resolve();},bad=()=>{clean();reject(new Error('unavailable'));};
      stopWait=bad;v.addEventListener(evt,good,{once:true});v.addEventListener('error',bad,{once:true});timer=setTimeout(bad,6000);
      try{start();}catch{bad();}
    });
    async function drain(){
      if(stopped||draining||!waiting.size)return;draining=true;
      try{
        video=document.createElement('video');video.muted=true;video.preload='metadata';video.playsInline=true;
        await on(video,'loadedmetadata',()=>{video.src='/api/projects/'+pid+'/source';video.load();});
        // One decoder/seek at a time, only for a retained card near the actual viewport.
        while(waiting.size&&!stopped){
          const cover=waiting.values().next().value;waiting.delete(cover);done.add(cover);
          if(!cover.isConnected)continue;
          const sec=seconds.get(cover);if(!Number.isFinite(sec)||sec<0||!Number.isFinite(video.duration)||sec>=video.duration)continue;
          const target=Math.min(Math.max(.001,sec+.04),Math.max(.001,video.duration-.001));
          if(Math.abs(video.currentTime-target)>.002||video.readyState<2)await on(video,'seeked',()=>{video.currentTime=target;});
          if(stopped||!video.videoWidth)break;
          const cv=document.createElement('canvas');cv.width=320;cv.height=Math.max(1,Math.round(320*video.videoHeight/video.videoWidth));cv.getContext('2d').drawImage(video,0,0,cv.width,cv.height);cv.setAttribute('aria-hidden','true');cover.append(cv);
        }
      }catch{ // If the source/decoder fails, keep the real numbered cover. Do not retry in a loop.
        for(const c of waiting)done.add(c);waiting.clear();
      }finally{release();draining=false;if(!stopped&&waiting.size)void drain();}
    }
    if(tiles.length){
      if(typeof IntersectionObserver==='function'){
        observer=new IntersectionObserver(entries=>{
          for(const e of entries){if(e.isIntersecting&&!done.has(e.target))waiting.add(e.target);else waiting.delete(e.target);}
          void drain();
        },{rootMargin:'0px'});for(const tile of tiles)observer.observe(tile.cover);
      }else{waiting.add(tiles[0].cover);void drain();}
    }
    return stop;
  }
  function drawCards(data){
    const host=$('cards'),tiles=[];
    const render=(c,i)=>{
      const href=W.clipPath(data.project_id,data.job_id,c.id),article=n('article',null,'w-card'),cover=link('',href,'w-cover');cover.setAttribute('aria-label',t('open')+' · '+(c.title||c.id));
      if(c.primary)article.classList.add('w-featured');
      const play=n('span',null,'w-cover-play');play.setAttribute('aria-hidden','true');
      cover.append(n('span',c.id,'w-number'),n('span',c.primary?t('primary'):String(i+1).padStart(2,'0'),'w-cover-tag'),play,n('span',W.clock(c.duration),'w-cover-duration'));
      const copy=n('div',null,'w-copy'),h=n('h3');h.append(link(c.title||c.id,href));copy.append(h);
      if(c.preview_status==='unverified')copy.append(n('p',t('draftWarning'),'w-draft-warning'));
      for(const [k,v] of [['summary',c.summary],['highlight',c.highlight],['reason',c.reason]]){
        const p=n('p',null,'w-'+k);p.append(n('b',t(k)),document.createTextNode(v||t('unavailable')));copy.append(p);
      }
      const star=W.stars(c),badge=n('small',star===null?t('noStars'):t('stars')+' · '+'★'.repeat(star)+'☆'.repeat(5-star)+' '+star+'/5','w-stars');copy.append(badge);
      if(star!==null && existingLocale[lang]){
        const detail=n('details',null,'w-rubric'),list=n('ul');detail.append(n('summary',t('stars')));
        for(const k of ['evidence','payoff','independence','relevance','novelty']){
          list.append(n('li',existingLocale[lang]['criterion_'+k]+' · '+c.scores[k]+'/2'));
        }
        detail.append(list);copy.append(detail);
      }
      const actions=n('div',null,'w-actions');
      if(!c.hidden)actions.append(link(t('open')+' →',href));
      const d=btn(t(c.hidden?'restore':'remove'),()=>discard(data.project_id,data.job_id,c));d.disabled=isDemo();actions.append(d);copy.append(actions);
      if(c.hidden){const plate=n('div',null,'w-cover');plate.append(n('span',c.id,'w-number'));article.append(plate);h.replaceChildren(document.createTextNode(c.title||c.id));}
      else{article.append(cover);tiles.push({cover,sec:c.start});}
      article.append(copy);return article;
    };
    const valid=(data.cards||[]).filter(c=>W.clipPath(data.project_id,data.job_id,c.id)),active=valid.filter(c=>!c.hidden),removed=valid.filter(c=>c.hidden);
    $('clipsCount').textContent=String(active.length);$('clipsCount').hidden=!valid.length;
    const grid=n('div',null,'w-cards');grid.append(...active.map(render));host.replaceChildren();
    if(active.length)host.append(grid);else{
      const empty=n('section',null,'w-empty');empty.append(n('h2',t(removed.length?'hiddenAll':'empty')));
      empty.append(n('p',data.review?reviewNote(data.review):t('emptyClips')));
      if(!removed.length)empty.append(link(t('sourceReview')+' →','/?project='+data.project_id+'&run='+data.job_id));
      host.append(empty);
    }
    if(removed.length){const details=n('details'),g=n('div',null,'w-cards');g.append(...removed.map(render));details.append(n('summary',t('hidden')+' ('+removed.length+')'),g);host.append(details);}
    stopCover();stopCover=$('showFrames').checked?coverFlow(data.project_id,tiles):()=>{};
  }
  function showRoute(){
    showNotice();const v=here(),step={import:0,queue:1,library:2,clips:2}[v.view];++epoch;snapshot='';queueSnapshot='';cards=null;stopCover();$('showFrames').checked=frames;
    document.body.dataset.step=v.view;$('sourceName').hidden=true;$('sourceName').textContent='';$('clipsCount').hidden=true;
    for(const [k,id] of [['import','importPage'],['queue','queuePage'],['clips','clipsPage'],['invalid','badPage']])$(id).hidden=!(v.view===k||k==='queue'&&v.view==='library');
    $('heading').textContent=t(v.view==='invalid'?'missing':v.view);$('lead').textContent=v.view==='invalid'?'':t(v.view+'Lead');
    for(const k of ['navImport','navQueue','navLibrary'])$(k).removeAttribute('aria-current');if(step!==undefined)$(step===0?'navImport':step===1?'navQueue':'navLibrary').setAttribute('aria-current','page');
    $('steps').replaceChildren(...['import','queue','clips','watch'].map((label,i)=>{
      const li=n('li'),control=i<3?link('',i===0?'#import':i===1?'#queue':v.view==='clips'?'#clips/'+v.pid:'#library'):n('span');
      control.append(n('b','0'+(i+1)),document.createTextNode(t(label)));
      if(i===3){control.setAttribute('aria-disabled','true');control.title=t('chooseFirst');}
      li.append(control);if(i===step)li.setAttribute('aria-current','step');return li;
    }));
    shortcut();
    $('cards').replaceChildren();drawPending();drawQueue(true);if(v.view==='invalid')return;void refresh();
  }
  function shortcut(){
    const visible=here().view==='import'&&projects.length>0;
    $('projectShortcut').hidden=!visible;
    if(visible)$('existingCount').textContent=t('existingHelp')+' ('+projects.length+')';
  }
  async function refresh(){
    const v=here(),e=epoch,ticket=++seq;
    try{
      let list;
      try{list=await api('/api/board/projects');}catch(err){
        if(err.status!==404)throw err;legacy=true;
        const old=await api('/api/projects');list={projects:(old.projects||[]).map(p=>({...p,state:'idle'}))};
      }
      if(e!==epoch||ticket!==seq)return;
      projects=list.projects.filter(p=>W.id(p.id));queueOK=!legacy;showNotice();drawPending();shortcut();
      if(v.view==='queue'||v.view==='library')drawQueue();
      if(v.view==='clips'){
        const source=projects.find(p=>p.id===v.pid);if(!source||legacy){$('cards').replaceChildren(n('p',t('missing'),'w-empty'));return;}
        $('sourceName').textContent=source.name;$('sourceName').hidden=false;
        const data=await api('/api/board/projects/'+v.pid+'/cards');if(e!==epoch||ticket!==seq||data.project_id!==v.pid)return;
        const key=JSON.stringify([data,lang,legacy,demo]);if(key!==snapshot){snapshot=key;cards=data;drawCards(data);}
      }
      if(lastError==='connection'){setMsg(null);}
    }catch(err){if(e===epoch&&ticket===seq){
      queueOK=false;drawPending();if(v.view==='clips'){cards=null;snapshot='';stopCover();$('cards').replaceChildren(n('p',t('missing'),'w-empty'));}
      setMsg('error',errorCode(err));if(!errorCode(err))lastError='connection';
    }}
  }
  async function init(){
    for(const [code,label] of Object.entries(names))if(L[code]){const op=n('option',label);op.value=code;$('lang').append(op);}
    $('lang').value=lang;$('lang').onchange=()=>{lang=$('lang').value;try{localStorage.setItem('autoclip-caption-language',lang);}catch{}translate();showRoute();};
    const logo=$('brandLogo'),fallback=()=>{logo.hidden=true;$('brandText').hidden=false;};logo.onerror=fallback;if(logo.complete&&!logo.naturalWidth)fallback();
    $('add').onclick=()=>$('files').click();$('files').onchange=()=>{picked($('files').files);$('files').value='';};
    $('drop').ondragover=e=>{e.preventDefault();if(!isDemo())$('drop').classList.add('drag');};$('drop').ondragleave=()=>$('drop').classList.remove('drag');
    $('drop').ondrop=e=>{e.preventDefault();$('drop').classList.remove('drag');picked(e.dataTransfer.files);};
    window.addEventListener('dragover',e=>{if(Array.from(e.dataTransfer?.types||[]).includes('Files'))e.preventDefault();});
    window.addEventListener('drop',e=>{if(e.target.closest?.('#drop'))return;if(e.dataTransfer?.files?.length){e.preventDefault();if(here().view==='import')picked(e.dataTransfer.files);}});
    window.addEventListener('paste',e=>{if(here().view==='import'&&e.clipboardData?.files.length){e.preventDefault();picked(e.clipboardData.files);}});
    window.addEventListener('beforeunload',e=>{if(pending.length||sending){e.preventDefault();e.returnValue='';}});
    $('start').onclick=upload;$('close').onclick=closeDialog;$('confirmNo').onclick=closeDialog;$('confirmYes').onclick=()=>{const fn=approve;closeDialog();if(fn)cmd(fn)();};
    $('confirm').addEventListener('close',()=>{approve=null;if(returnFocus?.isConnected)returnFocus.focus();});
    $('showFrames').onchange=()=>{frames=$('showFrames').checked;try{localStorage.setItem('autoclip-show-source-frames',frames?'on':'off');}catch{}if(cards)drawCards(cards);};
    window.addEventListener('hashchange',()=>{if($('confirm').open)closeDialog();showRoute();window.scrollTo(0,0);});
    try{existingLocale=await api('/assets/locales.json');}catch{}
    translate();showRoute();
    setInterval(()=>{if(!document.hidden&&!reading&&!write&&!sending&&here().view!=='invalid'){reading=true;refresh().finally(()=>{reading=false;});}},3500);
    try{const profile=await api('/api/workbench-profile');if(profile.demo||profile.read_only){demo=true;showNotice();drawPending();drawQueue(true);if(cards)drawCards(cards);}}catch{}
  }
  init().catch(()=>setMsg('error'));
})();
