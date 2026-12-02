const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = readFileSync(path.join(__dirname, '../../backend/assets/local_captions/app.js'), 'utf8').replace('start().catch(fail);', '');
function ui(pathname = '/') {
  const elements = new Map();
  class Element {
    constructor(tag) { this.tag = tag; this.children = []; this.textContent = ''; this.hidden = false; }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
  }
  const context = vm.createContext({URLSearchParams, localStorage:{getItem:()=>null}, window:{location:{pathname,search:''}}, document:{createElement:t=>new Element(t), getElementById(id){if (!elements.has(id)) elements.set(id,new Element(id));return elements.get(id);}}});
  vm.runInContext(source, context);
  return {run:s=>vm.runInContext(s,context),elements};
}
const record = {
  primary_pick: {chapter_id:'B',basis:'whole_transcript_hook_v1',camera:'source_frame',compared:2,eligible_hooks:1},
  comparison:'rubric_only', analysis_version:'editorial_v2', recommended:'B', director_ready:['B'],
  reading:{coverage:{complete:true}}, previewable:['B','A'], chapters:[
    {id:'A',title:'Other synthetic topic',start:5,end:11,mode:'source_order',scenes:[],selection:{reason:'Only one example.'}},
    {id:'B',title:'Synthetic first choice',start:16,end:25,mode:'hook_first',scenes:[],selection:{reason:'Claim backed by two examples.'},second_pass:{passed:true}}
  ]
};
function put(view,report) {
  view.run('current={id:"project", jobs:[]}; const report='+JSON.stringify(report)+'; oneClickResult={choices:reportChoices(report),jobId:"job",report};drawCandidateChoices()');
}
test('one card link per clip; primary is explicit; links open the full preview',()=>{
  const v=ui(); put(v,record); const list=v.elements.get('candidateList').children;
  assert.equal(list[0].className,'primary-choice');
  assert.equal(list[0].children.length,1);
  assert.equal(list[0].children[0].href,'/projects/project/clips/job/B?play=1');
  assert.notEqual(list[1].className,'primary-choice');
});
test('no guessing a winner from position, empty or older reports',()=>{
  for(const primary_pick of [null,undefined,{...record.primary_pick,chapter_id:'MISSING'}]){
    const v=ui(); put(v,{...record,primary_pick});
    assert.ok(v.elements.get('candidateList').children.every(el=>el.className!=='primary-choice'));
  }
});
test('autoplay only follows the initiating job or its exact ASR handoff, once',()=>{
  const v=ui(); v.run('current={id:"project",jobs:[{id:"asr",one_click_next:"job"}]};');
  const pick=JSON.stringify(record.primary_pick);
  v.run('requestedPick={project:"project",job:"asr"};');
  assert.equal(v.run('nextPickHref("foreign",'+pick+')'),null);
  assert.equal(v.run('nextPickHref("job",null)'),null);
  assert.equal(v.run('nextPickHref("job",'+pick+')'),'/projects/project/clips/job/B?play=1');
  assert.equal(v.run('nextPickHref("job",'+pick+')'),null);
});
test('primary details give the concrete rationale; compare another candidate without inventing a difference',()=>{
  const v=ui(); put(v,record);
  v.run(`const cs=reportChoices(report);
    current={id:'project',name:'synthetic',jobs:[],cues:[]};
    detailChoice={choice:cs[0],rank:0,legacy:false,primary:true,other:cs[1]};
    cs[0].selection.evidence={claim:{start:4,end:5,quote:'An actual synthetic quote.'}};
    activePreview={draft:{scenes:[]},track:{source:[],duration:9},relisten:[]};
    drawDetail();`);
  const summary=v.elements.get('primaryBrief');
  assert.equal(summary.hidden,false);
  assert.equal(summary.children[1].textContent,'Claim backed by two examples.');
  assert.ok(summary.children.some(n=>n.textContent==='final_comparison_topic_order'));
  assert.ok(summary.children.some(n=>n.children.some(child=>child.textContent==='An actual synthetic quote.')));
  assert.ok(summary.children.at(-1).children.at(-1).textContent.includes('Other synthetic topic'));
  v.run("detailChoice.pick={final_comparison:'model'}; drawDetail()");
  assert.ok(summary.children.some(n=>n.textContent==='final_comparison_edits'));
  assert.ok(!summary.children.some(n=>n.textContent==='final_comparison_topic_order'));
  v.run('detailChoice.primary=false; drawDetail()');
  assert.equal(summary.hidden,true);
  assert.equal(summary.children.length,0);
});

test('hidden preview pauses and visibility restoration never resumes it',()=>{
  const v=ui();
  v.run("activePreview={};let paused=0; $('video').pause=()=>paused++; document.hidden=true; pauseHiddenPreview();");
  assert.equal(v.run('paused'),1);
  v.run('document.hidden=false; pauseHiddenPreview();'); assert.equal(v.run('paused'),1);
  v.run('pauseHiddenPreview(true)'); assert.equal(v.run('paused'),2);
});

test('a seek never paints the target caption over the still-displayed preceding frame',()=>{
  const v=ui('/projects/test');
  v.run(`current={};sceneIndex=1; const s={start:8,end:10,tempo:2};
    activePreview={draft:{scenes:[{start:16,end:18},s],subtitles:true},timing:[0,2,3],
      track:{source:[{scene:1,start:8,end:10,text:'OLD SOURCE TEXT'}],output:[
      {scene:0,start:0,end:2,text:'previous'},
      {scene:1,start:2,end:2.5,text:'aligned beginning'},
      {scene:1,start:2.5,end:3,text:'aligned ending'}]}};
    const v=$('video');v.readyState=4;v.currentTime=8.1;v.seeking=true;
    v.requestVideoFrameCallback=cb=>{v.cb=cb;return 1;};v.cancelVideoFrameCallback=()=>{};
    $('caption').textContent='previous'; updateCaption();`);
  assert.equal(v.elements.get('caption').textContent,'');
  v.run("seekSourceFrame(8.1);v.seeking=false;updateCaption()");
  assert.equal(v.elements.get('caption').textContent,'');
  v.run("v.cb(0,{mediaTime:8.1});");
  assert.equal(v.elements.get('caption').textContent,'aligned beginning');
  // The audio/seek clock has already moved but the display is still on the same frame.
  v.run("v.currentTime=9.1;updateCaption();");
  assert.equal(v.elements.get('caption').textContent,'aligned beginning');
  v.run("v.cb(0,{mediaTime:9.1});");
  assert.equal(v.elements.get('caption').textContent,'aligned ending');
  v.run("let stale=v.cb;seekSourceFrame(8.1);stale(0,{mediaTime:9.1});");
  assert.equal(v.elements.get('caption').textContent,'');
});

test('only a reviewed timing token accompanies the exact approved draft, never the manual plan',()=>{
  const v=ui();
  v.run("api=(path,body)=>body; const draft={aspect:'original',subtitle_style:'clean',subtitles:true,scenes:[]}");
  assert.equal(v.run("persistDraft('p',1,draft,'synthetic-token').timing_review"),'synthetic-token');
  assert.equal(v.run("Object.hasOwn(persistDraft('p',1,draft), 'timing_review')"),false);
});

test('optional speaker shortcut uses the finished cut clock and never points to a group crop', () => {
  const v = ui('/projects/test');
  v.run(`activePreview={timing:[0,5.0,10.0],draft:{scenes:[
    {start:80,end:85,framing_windows:[{kind:'group',start:.5,end:3,punch:1.3}]},
    {start:50,end:56,tempo:1.2,framing_windows:[{kind:'speaker',start:2.4,end:4.8,punch:1.8}]}]}}`);
  assert.equal(v.run('speakerMoment(activePreview)'),7);
  v.run("activePreview.draft.scenes[1].framing_windows[0].kind='group'");
  assert.equal(v.run('speakerMoment(activePreview)'),null);
  assert.equal(v.run('speakerMoment(null)'),null);
});

test('low-resolution composition is scoped to the same speaker window and cannot trigger export', async()=>{
  const v=ui('/projects/test');
  v.run(`const demo={scene_id:'x',start:2.5,end:3.5,punch:3.2,focus_x:.25,focus_y:.5,crop_width:300,crop_height:168,body_share:.29};
    activePreview={composition:demo,timing:[0,6,12],draft:{scenes:[{id:'a'},{id:'x',tempo:1.1}]}};
    current={id:'test',jobs:[]};
    $('approval').showModal=()=>{throw Error('must not open');};`);
  assert.equal(v.run("proofAt(demo,{id:'x'},2.5,{kind:'speaker'}).punch"),3.2);
  for (const [id,at,kind] of [['x',3.5,'speaker'],['x',2.5,'group'],['y',2.5,'speaker']])
    assert.equal(v.run(`proofAt(demo,{id:'${id}'},${at},{kind:'${kind}'})`),null);
  assert.equal(v.run('speakerMoment(activePreview)'),6+2.5/1.1);
  v.run('updatePreviewControls()');
  assert.equal(v.elements.get('exportCandidate').hidden,true);
  assert.match(v.elements.get('compositionNotice').textContent,/300×168 px/);
  await v.run('prepareExport(true)'); await v.run('prepareExport(false)');
  assert.equal(v.run('approvalTarget'),null);
});

test('actual picture scales only on the evidenced frames; the subtitle and viewport do not scale',()=>{
  const v=ui('/projects/test');
  v.run(`current={}; sceneIndex=0; sourceMode=false; rendered=false; const proof={scene_id:'cut',start:2,end:3,punch:3.2,focus_x:.17,focus_y:.39,crop_width:300,crop_height:168,body_share:.28};
    const scene={id:'cut',start:10,end:20,punch:1.2,focus_x:.5,focus_y:.5,framing_windows:[{kind:'speaker',start:2,end:3,punch:1.65,focus_x:.16,focus_y:.42}]};
    activePreview={composition:proof,camera_review:true,draft:{scenes:[scene]},timing:[0,10]};
    const pic=$('picture'), vid=$('video'), stage=$('stage'), sub=$('caption');
    pic.style={}; pic.dataset={}; sub.style={}; stage.style={}; stage.clientWidth=960;stage.clientHeight=540;
    vid.style={};vid.videoWidth=960;vid.videoHeight=540;vid.currentTime=12.5;
    presentedTime=11.99; updateFraming(vid,scene,true,true);`);
  assert.equal(v.run('vid.style.transform'),'scale(1.2)');
  v.run('presentedTime=12.04; updateFraming(vid,scene,true,true)');
  assert.equal(v.run('vid.style.transform'),'scale(3.2)'); assert.equal(v.run('vid.style.transformOrigin'),'17% 39%');
  assert.equal(v.run('sub.style.transform || stage.style.transform'),undefined);
  v.run('presentedTime=13.01; updateFraming(vid,scene,true,true)');
  assert.equal(v.run('vid.style.transform'),'scale(1.2)');
});

test('a full verified sentence holds the same crop until the last frame, not the end of a one-second block',()=>{
  const v=ui('/projects/test');
  v.run(`const sc={id:'synthetic',start:30,end:45,tempo:1.1}, p={scene_id:'synthetic',start:2.12,end:7.08,punch:2.3,focus_x:.23,focus_y:.36,whole_sentence:true};
    const av={draft:{scenes:[sc]},timing:[0,15/1.1],composition:p};`);
  for (let i=0;i<124;i++) assert.equal(v.run(`proofAt(p,sc,2.12+${i}/25,{kind:'group'})===p`),true);
  for (const at of [2.08,7.08,8]) assert.equal(v.run(`proofAt(p,sc,${at},{kind:'speaker'})`),null);
  assert.equal(v.run("proofAt({...p,whole_sentence:false},sc,4,{kind:'group'})"),null);
  assert.equal(v.run("proofAt(p,{id:'another'},4,{kind:'group'})"),null);
  assert.equal(v.run('speakerMoment(av)'),2.12/1.1);
});

test('a current one-click recommendation accepts either reviewed opening, never a mismatched record',()=>{
  for (const mode of ['source_order','hook_first']) {
    const r = structuredClone(record);
    r.editing_request = {version:1,text:'For a new listener.'};
    r.primary_pick.basis = 'whole_transcript_editor_v2';
    r.chapters[1].mode=mode;
    r.chapters[1].opening_review={method:'compared',selected:mode,reason:'The question leads into the example.'};
    const v=ui();put(v,r);
    assert.equal(v.run('primaryPick(report)?.chapter_id'),'B');
    assert.equal(v.run('report.chapters[1].opening_review.selected="unknown"; primaryPick(report)'),null);
    assert.equal(v.run('report.chapters[1].opening_review.selected=report.chapters[1].mode;report.editing_request.version=2;primaryPick(report)'),null);
  }
});

test('an explicitly invalid editing request can never downgrade to the old hook-only contract',()=>{
  const v=ui();
  put(v,{...record,editing_request:null});
  assert.equal(v.run('primaryPick(report)'),null);
});

test('one-click sends exactly the entered brief and does not change the draft during status refresh',async()=>{
  const v=ui();
  v.run(`current={id:'synthetic',jobs:[]}; $('oneClickBrief').value='   For a new listener.   ';
    let calls=[]; api=async(path,body)=>{calls.push({path,body}); return path.endsWith('/one-click?fresh_v3=true') ? {job:{id:'this-job'}} : current;};
    updateJobs=()=>{}; clearPreview=()=>{};drawCandidateChoices=()=>{};`);
  await v.run('startOneClick()');
  assert.equal(v.run('JSON.stringify(calls[0])'),JSON.stringify({path:'/api/projects/synthetic/one-click?fresh_v3=true',body:{brief:'For a new listener.'}}));
  assert.equal(v.run('requestedPick.job'),'this-job');
  assert.equal(v.run("$('oneClickBrief').value"),'   For a new listener.   ');
});

test('detail distinguishes a real comparison from a natural-opening fallback',()=>{
  const v=ui(); put(v,record);
  v.run(`const cs=reportChoices(report);
    current={id:'project',name:'synthetic',jobs:[],cues:[]};
    cs[0].mode='source_order';
    cs[0].opening_review={method:'compared',selected:'source_order',reason:'Opening asks the question answered by the example.'};
    detailChoice={choice:cs[0],rank:0,legacy:false,primary:true,pick:{basis:'whole_transcript_editor_v2',final_comparison:'model'},
      editingRequest:{version:1,text:'For a new listener.'},finalReason:'Independent advice and an actionable test.'};
    activePreview={draft:{scenes:[]},track:{source:[],duration:9},relisten:[]};
    drawDetail();`);
  const lines=()=>v.elements.get('primaryBrief').children.map(n=>n.textContent);
  assert.ok(lines().some(x=>x.includes('Opening asks the question')));
  assert.ok(lines().some(x=>x.includes('Independent advice')));
  assert.ok(lines().some(x=>x.includes('For a new listener.')));
  v.run("detailChoice.choice.opening_review={method:'no_safe_move',selected:'source_order'};detailChoice.pick.final_comparison='only_eligible';drawDetail()");
  assert.ok(lines().some(x=>x.includes('opening_no_safe_move')));
  assert.ok(!lines().some(x=>x.includes('Independent advice') || x.includes('Opening asks the question')));
});

test('preserve reviewed word and timing receipts for the exact candidate including a crop-only update',async()=>{
  const v=ui('/projects/test');
  v.run(`current={id:'test',revision:4}; const synthetic={timing_review:'timed',term_review:'words',
    draft:{scenes:[{id:'S',start:0,end:2,punch:1.6}],aspect:'original'},track:{source:[]}};
    activePreview=synthetic; approvalTarget={pid:'test',revision:4,preview:synthetic};
    frameDirty=true; const calls=[]; api=async(p,b)=>{calls.push([p,b]);return p.endsWith('/plan')?{plan_hash:'yes',revision:5}:{}};
    resetDraftFields=()=>{};updateTrack=()=>{};$('approval').close=()=>{};`);
  await v.run('approveExport()');
  assert.equal(v.run('calls[0][1].term_review'),'words');
  assert.equal(v.run('calls[0][1].timing_review'),'timed');
  assert.equal(v.run('calls[1][1].plan_hash'),'yes');
});

function auditedReport() {
  const report = structuredClone(record), src = 'a'.repeat(64), sub = 'b'.repeat(64);
  const edit = 'c'.repeat(64), req = 'd'.repeat(64);
  report.editing_request = {version:1,text:'Give a new viewer a self-contained explanation.'};
  report.job_id = 'job'; report.hearing_policy = 'opening_claim_v1';
  report.primary_pick.basis='whole_transcript_heard_v3';
  Object.assign(report.primary_pick,{final_comparison:'only_eligible',eligible_edits:1});
  report.hearing_summary={attempted:2,audio_passed:1,qualified:1};
  const c=report.chapters[1];
  c.opening_review={method:'compared',selected:c.mode,reason:'Question connects to example.',request_hash:req};
  c.second_pass.edit_hash=edit;
  c.preselection_review={version:1,source:src,subtitle:sub,edit_hash:edit,request_hash:req,
    passed:true,context_passed:true,reason:'The opening and answer use the same definition.',
    audio:{passed:true,anchors:{opening:{passed:true,start:16,end:18},claim:{passed:true,start:19,end:21}}}};
  return report;
}
function audited(view,report) {
  put(view,report);
  view.run(`current.source_sha256='a'.repeat(64);current.subtitle_sha256='b'.repeat(64);
    current.jobs=[{id:'job',kind:'analyze',one_click:true,status:'completed',
      hearing_policy:'opening_claim_v1',subtitle_sha256:current.subtitle_sha256}];drawCandidateChoices();`);
}
test('heard recommendation is current and has separate opening, claim and context proof',()=>{
  const r=auditedReport(),v=ui();audited(v,r);
  assert.equal(v.run('primaryPick(report)?.chapter_id'),'B');
  const c='report.chapters[1]';
  for(const change of [`${c}.preselection_review.audio.anchors.opening.passed=false`,
    `${c}.preselection_review.audio.anchors.claim.passed=false`,`${c}.preselection_review.context_passed=false`,
    `${c}.second_pass.edit_hash='e'.repeat(64)`,`current.subtitle_sha256='f'.repeat(64)`,
    `${c}.opening_review.request_hash='e'.repeat(64)`,`report.hearing_policy='future'`,
    `report.primary_pick.final_comparison='source_rank'`,`report.primary_pick.eligible_edits=2`,
    `delete report.hearing_policy;report.primary_pick.basis='whole_transcript_editor_v2'`]){
    const t=ui();audited(t,r);assert.equal(t.run(change+';primaryPick(report)'),null,change);
  }
});
test('heard primary displays its actual context reason and lets the viewer replay both source checks',()=>{
  const r=auditedReport(),v=ui();audited(v,r);
  v.run(`const choice=report.chapters[1];current.cues=[];current.name='synthetic';
    detailChoice={choice,rank:0,primary:true,pick:primaryPick(report),editingRequest:report.editing_request};
    activePreview={draft:{scenes:[]},track:{source:[],duration:9},relisten:[]};drawDetail()`);
  const lines=v.elements.get('primaryBrief').children;
  assert.ok(lines.some(n=>n.textContent.includes('same definition')));
  assert.ok(lines.some(n=>n.href?.endsWith('/editor?t=16')));
  assert.ok(lines.some(n=>n.href?.endsWith('/editor?t=19')));
});
test('no audited winner is explained, not presented as ready, even when no candidate can be previewed',()=>{
  for(const [qualified,key] of [[0,'hearing_no_pick'],[1,'hearing_unresolved_rank']]){
    const r=auditedReport();r.primary_pick=null;r.previewable=[];
    r.hearing_summary.qualified=qualified;
    const v=ui();audited(v,r);
    v.run('oneClickResult.jobId="job";updateOneClick(null)');
    assert.equal(v.elements.get('oneClickStatus').textContent,key);
  }
});

const lineFixture = {revision:3,timing:[0,2,6],draft:{scenes:[{start:20,end:24,tempo:2},{start:4,end:8}]}, track:{
  output:[{scene:0,start:0,end:.9,text:'先看'},{scene:0,start:.9,end:2,text:'依据。'},
    {scene:1,start:2,end:3.5,text:'再问？'},{scene:1,start:3.5,end:5.5,text:'是的。'}],
  source:[{scene:0,start:20,end:21.8,text:'先看'},{scene:0,start:21.8,end:24,text:'依据。'},
    {scene:1,start:4,end:5.5,text:'再问？'},{scene:1,start:5.5,end:7.5,text:'是的。'}]}};
test('sentence listening follows final caption pairs and output tempo, never raw source order or cross-cut text',()=>{
  const v=ui();v.run('let cut='+JSON.stringify(lineFixture));
  assert.deepEqual(JSON.parse(v.run('JSON.stringify(cutLines(cut).map(x=>[x.text,x.start,x.end,x.srcStart,x.srcEnd]))')),
    [['先看依据。',0,2,20,24],['再问？',2,3.5,4,5.5],['是的。',3.5,5.5,5.5,7.5]]);
  for (const change of ['cut.track.output[1].scene=1','cut.track.source[1].end-=.2','cut.track.output[0].text="stale"']){
    v.run('cut='+JSON.stringify(lineFixture)+';'+change); assert.equal(v.run('cutLines(cut).length'),0,change);
  }
});
test('whole preview and original listening stop before next shot and stale audition is discarded',()=>{
  const v=ui();v.run(`current={revision:3}; activePreview=${JSON.stringify(lineFixture)}; let vid=$('video');
  vid.pause=()=>{vid.paused=true;}; vid.paused=false;vid.currentTime=24;sceneIndex=0;
  lineHold={preview:activePreview,scene:0,mode:'cut',end:24};`);
  assert.equal(v.run('stopLineIfDue(vid)'),true);
  assert.equal(v.run('vid.paused && sceneIndex===0 && lineHold===null'),true);
  v.run("sourceMode=true;lineHold={preview:activePreview,mode:'source',end:9};vid.currentTime=8.8;vid.paused=false");
  assert.equal(v.run('stopLineIfDue(vid)'),false);assert.equal(v.run('vid.currentTime=9;stopLineIfDue(vid)'),true);
  v.run("lineHold={preview:activePreview,mode:'source',end:9};document.hidden=true;vid.paused=false;pauseHiddenPreview()");
  assert.equal(v.run('vid.paused'),true);
});
test('rehear control is scoped to latest failed server-approved report and safely POSTs only its job ID',async()=>{
  const v=ui();const r=auditedReport();r.primary_pick=null;r.can_rehear=true;r.hearing_summary.qualified=0;audited(v,r);
  assert.equal(v.run('canRehear(report,latestOneClick())'),true);
  v.run('report.can_rehear=false');assert.equal(v.run('canRehear(report,latestOneClick())'),false);
  v.run("report.can_rehear=true;report.job_id='stale'");assert.equal(v.run('canRehear(report,latestOneClick())'),false);
  v.run(`report.job_id='job';$('oneClickBrief').value='unrelated unsaved text';const posts=[];
    const stub=()=>({id:'project',revision:3,subtitle_sha256:current.subtitle_sha256,jobs:[{id:'new',one_click:true,status:'queued'}]});
    api=async(p,b,m)=>{posts.push({p,b,m});return m==='GET'?stub():{job:{id:'new'}}};
    updateOneClick=()=>{};clearPreview=()=>{};drawCandidateChoices=()=>{};updateJobs=()=>{};`);
  await v.run('startRehear()');
  assert.equal(v.run("posts[0].p"),'/api/projects/project/analysis/job/rehear');
  assert.ok(v.run('!JSON.stringify(posts).includes("unrelated unsaved text") && requestedPick.job==="new"'));
});
test('per-anchor hearing failures are distinguished without manufacturing a keyword or quoting private text',()=>{
  const v=ui();for(const reason of ['keyword_outside_cut','keyword_cue_timing','keyword_mismatch','keyword_uncertain','context_mismatch','audio_unavailable']){
    assert.equal(v.run('failedHearingReasons('+JSON.stringify({preselection_review:{audio:{anchors:{opening:{passed:false,reason},claim:{passed:true}}}}})+')[0].key'),'why_'+reason);
  }
});
const proofRows={revision:3,total:3,suggested_count:1,review_count:1,rows:[
  {id:'c1',before:'二十',after:'20',kind:'safe',start:1,end:2},
  {id:'c2',before:'A synthetic noun',after:'Alternative noun',kind:'review',start:3,end:5}]};
test('optional full-track model checks presence only on opening; missing, duplicate, unexpected, or stale responses cannot select it',async()=>{
  const v=ui();v.run(`current={id:'p',jobs:[]};$('editor').open=true;
    const opts=$('proofModelDetails'),box=$('proofLarge'),calls=[];let reply={models:[]};
    api=async(...args)=>{calls.push(args);return reply};`);
  await v.run('proofModelDisclosure()');assert.equal(v.run('calls.length'),0);
  for(const expr of [
    "[{name:'large-v3',state:'not_prepared'}]","[{name:'large-v3',state:'invalid'}]",
    "[{name:'remote',state:'present_unverified'}]","[{name:'large-v3',state:'downloadable'}]",
    "[{name:'large-v3',state:'not_prepared'},{name:'large-v3',state:'present_unverified'}]"]){
    await v.run(`opts.open=true;reply={models:${expr}}; proofModelDisclosure()`);
    assert.ok(v.run("box.disabled && !box.checked")); assert.ok(v.run("calls.at(-1)[0]==='/api/proofread/models' && calls.at(-1)[2]==='GET'"));
  }
  await v.run("reply={models:[{name:'large-v3',state:'present_unverified'}]};proofModelDisclosure()");
  assert.ok(v.run("!box.disabled && !box.checked && $('proofModelStatus').textContent==='proof_model_check_on_start'"));
  v.run("box.checked=true;let resolve;api=()=>new Promise(r=>{resolve=r});proofModelDisclosure();opts.open=false;proofModelDisclosure();resolve(reply);");
  await Promise.resolve();assert.ok(v.run("box.disabled && !box.checked"));
});
test('explicit proofreading selection invokes only its local job and never upgrades, falls back, copies, or exports',async()=>{
  const v=ui();v.run(`current={id:'p',jobs:[]};$('editor').open=true;const box=$('proofLarge'),opt=$('proofModelDetails'),calls=[];let failLarge=false;
    api=async(path,body,method)=>{calls.push([path,method||'POST',body]);if(path==='/api/proofread/models')return {models:[{name:'large-v3',state:'present_unverified'}]};
      if(!method && failLarge)throw new Error('model_changed');return current};
    updateJobs=()=>{};`);
  await v.run("proofJob()");assert.deepEqual(JSON.parse(v.run("JSON.stringify(calls)")),[['/api/projects/p/proofread','POST',{}],['/api/projects/p','GET',null]]);
  await v.run("calls.length=0;opt.open=true;proofModelDisclosure()");await v.run("calls.length=0;box.checked=true;failLarge=true;proofJob()");
  assert.deepEqual(JSON.parse(v.run("JSON.stringify(calls)")),[['/api/projects/p/proofread?model_name=large-v3','POST',{}]]);
  assert.ok(v.run("box.disabled && !box.checked && $('editorError').textContent==='proof_model_unconfirmed'"));
  await v.run('calls.length=0;box.checked=true;proofJob()');assert.equal(v.run('calls.length'),0);
});
test('completed reports name only their bound proofreading model; default legacy remains supported',()=>{
  const v=ui();assert.equal(v.run("proofUsedName({}, {kind:'proofread'})"),'Whisper small');
  assert.equal(v.run("proofUsedName({model_name:'large-v3'}, {kind:'proofread',proof_model:'large-v3'})"),'Whisper large-v3');
  for(const [report,job] of [[{model_name:'remote'},{}],[{model_name:'small'},{proof_model:'large-v3'}],[{},{proof_model:'large-v3'}],[{model_name:'large-v3'},{}]]){
    assert.equal(v.run('proofUsedName('+JSON.stringify(report)+','+JSON.stringify(job)+')'),'');
  }
});
test('audit coverage is displayed only for a completed current report with balanced optional counts',()=>{
  const v=ui(),dict=JSON.parse(readFileSync(path.join(__dirname,'../../backend/assets/local_captions/locales.json'),'utf8'));
  v.run(`messages=${JSON.stringify(dict)};language='zh'; current={id:'p',revision:3,subtitle_sha256:'sub',jobs:[{kind:'proofread',id:'j',subtitle_sha256:'sub',status:'completed'}],info:{duration:9},cues:${JSON.stringify(proofRows.rows)}.map(c=>({...c,text:c.before}))};
    const data={...${JSON.stringify(proofRows)},total:8,matched_current_count:2,no_replacement_count:1,protected_manual_count:3};
    const apply=(d)=>{proofState={...checkProof(d,current),key:proofKey(current,current.jobs[0])};updateProofControls();};apply(data);`);
  const line=v.elements.get('proofCoverage');assert.ok(!line.hidden);
  assert.match(line.textContent,/8.*1.*2.*3/);assert.match(line.textContent,/不是错词率/);
  for(const locale of Object.keys(dict)){
    assert.ok(dict[locale].why_keyword_cue_timing && dict[locale].why_keyword_cue_timing!==dict[locale].why_keyword_outside_cut);
    for(const slot of ['total','none','same','manual'])assert.ok(dict[locale].proof_coverage.includes('{'+slot+'}'));
  }
  for(const expr of ['{...data,matched_current_count:undefined}','{...data,no_replacement_count:-1}','{...data,protected_manual_count:7}']){
    v.run('apply('+expr+')');assert.ok(line.hidden);assert.equal(line.textContent,'');assert.ok(!v.elements.get('proofApply').hidden);
  }
  v.run("apply(data);current.jobs[0].status='running';updateProofControls()");assert.ok(line.hidden);
});
test('proofreading selects only safe rows and rejects stale, forged, repeated and unaligned suggestions',()=>{
  const v=ui(); v.run(`current={id:'p',revision:3,info:{duration:9},cues:${JSON.stringify(proofRows.rows)}.map(r=>({...r,text:r.before}))};
   const report=${JSON.stringify(proofRows)}`);
  assert.equal(v.run("Array.from(checkProof(report,current).selected).join()"),'c1');
  for(const edit of ["x.revision=4","x.rows[0].id='c2'","x.rows[0].start=.5","x.rows[1].before='other'","x.review_count=0"]){
    assert.ok(v.run(`(()=>{const x=JSON.parse(JSON.stringify(report)); ${edit}; return checkProof(x,current)===null})()`),edit);
  }
});
test('creating a corrected copy transmits only checked source IDs and revision, then opens the new project',async()=>{
  const v=ui();v.run(`current={id:'p',revision:3,subtitle_sha256:'sub',jobs:[{kind:'proofread',id:'j',subtitle_sha256:'sub',status:'completed'}],
    info:{duration:9},cues:${JSON.stringify(proofRows.rows)}.map(r=>({...r,text:r.before}))}; const report=${JSON.stringify(proofRows)};
    proofState={...checkProof(report,current),key:proofKey(current,current.jobs[0]),jobId:'j'}; proofState.selected.add('c2');proofState.selected.delete('c1');
    const calls=[]; api=async(url,payload)=>{calls.push([url,payload]);return{id:'1'.repeat(32)}};
    updateProofControls=()=>{};window.location.assign=href=>calls.push(href)`);
  await v.run('createProofCopy()');
  assert.equal(v.run('calls[0][0]'),'/api/projects/p/proofread/j/copy');
  assert.equal(v.run('JSON.stringify(calls[0][1])'),JSON.stringify({revision:3,ids:['c2']}));
  assert.equal(v.run('calls[1]'),'/?project='+'1'.repeat(32));
});
test('queued proofreading remains visible before the completion-time subtitle hash is stamped',()=>{
 const v=ui(); assert.equal(v.run("latestProof({jobs:[{id:'q',kind:'proofread',status:'queued'}],subtitle_sha256:'abc'}).id"),'q');
});
test('explicit proof listen loads metadata on an initially non-preloaded audio element and stops at the source interval',()=>{
 const v=ui();v.run(`current={id:'project',info:{duration:10}};const state=proofState={},row={start:2,end:3};
  $('editor').open=true;$('video').pause=()=>{};
  const audio=$('proofAudio'); audio.preload='none';audio.getAttribute=k=>audio[k];audio.pause=()=>{audio.paused=true;};
  audio.play=()=>{audio.paused=false;return Promise.resolve();};audio.load=()=>{audio.didLoad=true;};
  auditionProofRow(row,state)`);
 assert.ok(v.run("audio.didLoad && audio.preload==='metadata' && audio.src==='/api/projects/project/source'"));
 v.run('audio.onloadedmetadata()');assert.equal(v.run('audio.currentTime'),1.8);
 v.run('audio.currentTime=3.31;audio.ontimeupdate()');assert.equal(v.run('audio.paused'),true);
});
const linkPid='e'.repeat(32), linkJob='6'.repeat(32);
function proofLinkFixture(v) {
  v.run(`current={id:'${linkPid}',revision:3,info:{duration:9},subtitle_sha256:'sub',jobs:[
    {kind:'proofread',id:'${linkJob}',status:'completed',subtitle_sha256:'sub'}],
    cues:${JSON.stringify(proofRows.rows)}.map(c=>({...c,text:c.before}))};const calls=[];
    api=async(url,body,method)=>{calls.push([url,method]);return ${JSON.stringify(proofRows)}};
    $('editTab').onclick=()=>{$('editor').open=true;};`);
}
test('source-proof deep link opens exactly the latest report of the same source revision, using GET only',async()=>{
  const v=ui('/projects/'+linkPid+'/editor');proofLinkFixture(v);
  await v.run("openProofLink(['"+linkJob+"'])");
  assert.equal(v.run("JSON.stringify(calls)"),JSON.stringify([['/api/projects/'+linkPid+'/proofread/'+linkJob,'GET']]));
  assert.ok(v.run("$('editor').open && $('proofPanel').open && proofState.jobId==='"+linkJob+"'"));
  await v.run("current.jobs.push({...current.jobs[0],id:'7'.repeat(32)});syncProof()");
  assert.equal(v.run("calls.length"),1);
  assert.ok(v.run("!proofState && $('proofStatus').textContent==='proof_link_unavailable'"));
});
test('invalid, expired, foreign, duplicate or in-progress proof links never show another report',async()=>{
  for(const [prep,ids] of [['',['moved']],['',[linkJob,linkJob]],["current.id='a'.repeat(32)",[linkJob]],
    ["current.jobs[0].status='running'",[linkJob]],["current.subtitle_sha256='changed'",[linkJob]],
    ["current.jobs.push({...current.jobs[0],id:'0'.repeat(32)})",[linkJob]]]) {
    const v=ui('/projects/'+linkPid+'/editor');proofLinkFixture(v);
    await v.run(prep+';openProofLink('+JSON.stringify(ids)+')');
    assert.ok(v.run("!$('editor').open && calls.length===0 && $('error').textContent==='proof_link_unavailable'"));
  }
});
test('R01 full-preview route and preserved contiguous source opening display the actual reason, not old hook adjudication',()=>{
  const v=ui('/projects/'+linkPid+'/clips/'+linkJob+'/R01');const r=auditedReport();
  r.previewable[0]='R01';r.primary_pick.chapter_id='R01';
  Object.assign(r.chapters[1],{id:'R01',mode:'source_order',stable_passage:{version:1}});
  Object.assign(r.chapters[1].opening_review,{method:'no_safe_move',selected:'source_order',reason:'Continuous source statement; no moved hook compared.'});
  audited(v,r);
  v.run(`const c=report.chapters[1];current.cues=[];detailChoice={choice:c,rank:0,primary:true,pick:primaryPick(report)};activePreview={track:{duration:2,source:[]},draft:{scenes:[]}};drawDetail();`);
  assert.equal(v.run('detailRoute[3]'),'R01');
  assert.ok(v.run("candidateHref(current.id, report.job_id, primaryPick(report).chapter_id).endsWith('/R01')"));
  const lines=v.elements.get('primaryBrief').children.map(n=>n.textContent);
  assert.ok(lines.includes('Continuous source statement; no moved hook compared.'));assert.ok(!lines.includes('opening_no_safe_move'));
});

test('candidate contents stay in the local page, never in its browser tab title',()=>{
  const v=ui();put(v,record);v.run(`const choice=report.chapters[1];choice.title='PRIVATE_SYNTHETIC_TOPIC';
    current.name='PRIVATE_SYNTHETIC_FILE.mp4';current.cues=[];
    detailChoice={choice,rank:0};activePreview={draft:{scenes:[]},track:{source:[],duration:2}};drawDetail();`);
  assert.equal(v.elements.get('detailTitle').textContent,'PRIVATE_SYNTHETIC_TOPIC');
  assert.equal(v.run('document.title'), '预览 · AutoClip');
  v.run("choice.title='ANOTHER_SYNTHETIC_TOPIC';drawDetail()");assert.equal(v.run('document.title'),'预览 · AutoClip');
});
test('private text inputs and newly rendered source-cue editors opt out of browser spellchecking',()=>{
  const html=readFileSync(path.join(__dirname,'../../backend/assets/local_captions/index.html'),'utf8');
  for(const id of ['oneClickBrief','terms','search','smartStart','smartEnd']){
    const tag=html.match(new RegExp('<(?:textarea|input)\\b[^>]*\\bid="'+id+'"[^>]*>'))?.[0];
    assert.match(tag||'',/\bspellcheck="false"/,id);
  }
  const v=ui();v.run(`$('search').value='';$('clipStudio').hidden=true;
    const make=document.createElement; document.createElement=tag=>{const e=make(tag);e.setAttribute=(k,v)=>{e[k]=v};return e;};
    current={cues:[{id:'c0',start:0,end:2,text:'Synthetic company'}]};drawCues();`);
  assert.equal(v.elements.get('cueList').children[0].children[1].spellcheck,false);
});

test('one-click generated audio proof is readable like an independent proof but a plain analysis never is',()=>{
 const v=ui(),pid='e'.repeat(32),jid='a'.repeat(32),token='f'.repeat(64);
 v.run(`current={id:'${pid}',revision:3,subtitle_sha256:'sub',jobs:[{id:'${jid}',kind:'analyze',one_click:true,
  hearing_policy:'opening_claim_v1',status:'completed',source_proof_checksum:'${token}',subtitle_sha256:'sub'}]};`);
 assert.equal(v.run('latestProof(current).id'),jid);
 assert.equal(v.run(`exactProofJob('${pid}','${jid}').id`),jid);
 for(const patch of ["{source_proof_checksum:'bad'}","{status:'running'}","{rehear_from:'another'}","{hearing_policy:'old'}"]){
   assert.equal(v.run("proofCarrier({...current.jobs[0],..."+patch+"})"),false);
 }
});

test('term context audio ignores a pending metadata event after collapse or a project switch',()=>{
 const v=ui();v.run(`
 current={id:'synth',info:{duration:80}};$('editor').open=true;$('ctxPanel').open=true;
 const a=$('ctxAudio');a.getAttribute=()=>null;a.paused=true;a.pause=()=>{a.paused=true;};a.play=()=>{a.paused=false;return Promise.resolve()};a.load=()=>{};
 $('video').pause=()=>{};$('proofAudio').pause=()=>{};ctxListen(12,20);const late=a.onloadedmetadata;
 $('ctxPanel').open=false;ctxStopAudio();late();`);
 assert.equal(v.run('a.paused'),true);
 v.run(`$('ctxPanel').open=true;ctxListen(12,20);const old=a.onloadedmetadata;current.id='other';old();`);
 assert.equal(v.run('a.paused'),true);
});
test('the name diagnostic is auxiliary: no legacy claim, no substitution for a neighboring word',()=>{
 const v=ui();
 v.run(`const el=$('box');appendNamedContext(el,{passed:true});`);
 assert.equal(v.elements.get('box').children.length,0);
 v.run(`appendNamedContext(el,{passed:false,named_context:{version:1,items:[{term:'Example','status':'nearby_time'}]}});`);
 assert.equal(v.elements.get('box').children.length,1);
 assert.match(v.elements.get('box').children[0].textContent,/nearby_time/);
});
test('all supported languages include nonempty localized term review and reference-clock labels',()=>{
 const locales=JSON.parse(readFileSync(path.join(__dirname,'../../backend/assets/local_captions/locales.json'),'utf8'));
 const expected=Object.keys(locales.zh).filter(k=>k.startsWith('ctx_')).sort();
 assert.ok(expected.includes('ctx_parts')&&expected.includes('ctx_clock_insufficient')&&expected.includes('ctx_phonetic_review'));
 for(const entries of Object.values(locales)){
  assert.deepEqual(Object.keys(entries).filter(k=>k.startsWith('ctx_')).sort(),expected);
  for(const k of expected)assert.ok(entries[k].trim());
 }
});
test('a pronunciation-only hint plays the original, never stages or confirms the spelling',()=>{
 const v=ui();
 v.run(`const cue={id:'c',start:11,end:12,text:'example',original_text:'example'};
 current={revision:1,id:'p',cues:[cue],info:{duration:32}};
 const hint={kind:'same_sound_near_cue',review_only:true,spelling_confirmed:false,times:[[10.5,12.1],[10.6,12]]};
 const row={cue_id:'c',source:[11,12],term:'sample',verdict:{status:'no_evidence'},heard:[],sound_hint:hint};
 const rec={revision:1,project:'p',model:'small',items:[row]};drawCtx(rec);
 const kids=()=>$('ctxRows').children[0].children;
 const seek=kids().find(e=>e.tag==='button'&&e.textContent.startsWith('ctx_phonetic_review'));let at;
 ctxListen=(lo,hi)=>{at=[lo,hi]};seek.onclick();`);
 assert.equal(v.run('JSON.stringify(at)'),'[9.5,13.1]');
 assert.equal(v.run('captionEdits.size'),0);
 v.run("hint.spelling_confirmed=true;drawCtx(rec)");
 assert.ok(v.run("!kids().some(e=>e.textContent.startsWith('ctx_phonetic_review'))"));
});
test('a recognized component can be auditioned without filling the missing prefix',()=>{
 const v=ui();v.run(`const cue={id:'f',start:13,end:14,text:'XR仪表',original_text:'XR仪表'};
 current={revision:1,id:'p',cues:[cue],info:{duration:32}};
 drawCtx({revision:1,project:'p',model:'small',items:[{cue_id:'f',source:[13,14],term:cue.text,heard:[],
 verdict:{status:'unstable'},parts:[{part:'XR',status:'no_evidence',times:[]},{part:'仪表',status:'confirmed_here',times:[[13.5,13.9],[13.6,13.9]]}]}]});
 const buttons=$('ctxRows').children[0].children.filter(e=>e.tag==='button');
 let seek;ctxListen=(a,b)=>{seek=[a,b]};buttons.find(e=>e.textContent.startsWith('仪表')).onclick();`);
 assert.equal(v.run('JSON.stringify(seek)'),'[12.5,14.9]');
 assert.ok(v.run("!buttons.some(e=>e.textContent.startsWith('XR')) && !captionEdits.size"));
});
test('integrated one-click highlights only a checked winner and distinguishes historical processing',()=>{
 const v=ui();put(v,record);
 assert.equal(v.run("pipelineName({pipeline:'integrated_v3_1',hearing_model:'large-v3'})"),'Whisper large-v3');
 assert.equal(v.run("pipelineName({hearing_model:'large-v3'})"),'');
 assert.equal(v.run("pipelineName({pipeline:'integrated_v3_1',hearing_model:'small'})"),'');
 assert.equal(v.run("$('winnerLink').href"),'/projects/project/clips/job/B?play=1');
 v.run('report.primary_pick=null;drawCandidateChoices()');assert.equal(v.run("$('winnerLink').hidden"),true);
});
test('staging an exact candidate for adjustment does not save, rerun, export or flatten the camera',()=>{
 const v=ui('/projects/'+linkPid+'/clips/'+linkJob+'/R01');
 v.run(`current={id:'${linkPid}',jobs:[],revision:2,plan_hash:'saved',draft:{scenes:[{id:'other'}]}};
 const original={scenes:[{id:'s',start:4,end:8,tempo:1.1,punch:1.3,framing_windows:[{start:1,end:2}]}],aspect:'original',subtitle_style:'clean',subtitles:true};
 activePreview={job_id:'${linkJob}',chapter_id:'R01',revision:2,draft:original,track:{source:[],output:[]},timing_review:'A',term_review:'B'};
 detailChoice={choice:{id:'R01'},primary:true};const calls=[];api=async(...q)=>calls.push(q);showPlan=()=>{};drawScenes=()=>{};updateTrack=()=>{};
 $('video').pause=()=>{};$('manual').scrollIntoView=()=>{};globalThis.structuredClone=v=>JSON.parse(JSON.stringify(v));
 beginCandidateAdjust();`);
 assert.equal(v.run('localDraft.scenes[0].id'),'s');assert.equal(v.run('localDraft.scenes[0].framing_windows.length'),1);
 assert.equal(v.run('current.draft.scenes[0].id'),'other');assert.equal(v.run('calls.length'),0);
 v.run("localDraft.scenes[0].start=5");assert.equal(v.run('original.scenes[0].start'),4);
 assert.equal(v.run('seedTrack()'),null);
});
test('one explicit action transfers to the named V3 workspace, not an older job or its recommendation',async()=>{
 const v=ui();v.run(`current={id:'${linkPid}',jobs:[]};let calls=[];
 $('oneClickBrief').value='For a newcomer';updateJobs=()=>{};updateOneClick=()=>{};clearPreview=()=>{};
 api=async(path,body)=>{calls.push([path,body]);return {project_id:'f'.repeat(32),job:{id:'b'.repeat(32)}};};
 listProjects=async()=>[{id:'f'.repeat(32)}];loadProject=async(p,j)=>{calls.push([p,j]);};`);
 await v.run('startOneClick()');
 assert.equal(v.run('calls.length'),2);
 assert.equal(v.run('JSON.stringify(calls[1])'),JSON.stringify(['f'.repeat(32),'b'.repeat(32)]));
 assert.equal(v.run("briefDrafts.get('f'.repeat(32))"),'For a newcomer');
});
test('an existing manual draft requires separate approval before saving a candidate adjustment',async()=>{
 const v=ui();v.run(`current={id:'p',revision:4,plan_hash:'old',draft:{scenes:[{id:'old'}]}};localDraft={scenes:[{id:'new'}]};
 candidateEdit={seed:{draft:localDraft,track:{}},revision:4,previousHash:'old'};const writes=[];window.confirm=()=>false;
 clearPreview=()=>{};api=async(...args)=>writes.push(args);`);
 await assert.rejects(v.run('savePlan()'),/cancelled/);
 assert.equal(v.run('writes.length'),0);assert.equal(v.run('current.plan_hash'),'old');
});
test('changing the cut never previews subtitles from an unrelated saved draft',async()=>{
 const v=ui();v.run(`localDraft={scenes:[{id:'k',start:0,end:4}]};current={track:{}};dirty=true;
 candidateEdit={seed:{draft:{scenes:[{id:'k',start:0,end:3}]},track:{source:[]}}};let saves=0;
 savePlan=async()=>saves++;$('video').play=async()=>{};`);
 await assert.rejects(v.run('playDraft()'),/unified_save_cut/);assert.equal(v.run('saves'),0);
});
test('all locales have the same integrated controls and no comparison on the main path',()=>{
 const locales=JSON.parse(readFileSync(path.join(__dirname,'../../backend/assets/local_captions/locales.json'),'utf8'));
 const keys=Object.keys(locales.zh).filter(k=>k.startsWith('unified_')).sort();assert.ok(keys.length>=7);
 for(const es of Object.values(locales)){assert.deepEqual(Object.keys(es).filter(k=>k.startsWith('unified_')).sort(),keys);for(const k of keys)assert.ok(es[k]?.trim());}
 const html=readFileSync(path.join(__dirname,'../../backend/assets/local_captions/index.html'),'utf8');
 const overview=html.split('<section id="overview"')[1].split('</section>')[0];
 assert.match(overview,/<button[^>]*id="oneClick"/);assert.doesNotMatch(overview,/<select|id="ctxTerm"|id="proofLarge"/);
});
test('an overview run link accepts exactly its V3 execution or its V3 analysis handoff, with no fallback',()=>{
 const v=ui();v.run(`const p='a'.repeat(32),j='b'.repeat(32),a='c'.repeat(32), q=s=>requestedRun(new URLSearchParams(s));
 const pin=q({project:p,run:j}), tjob={id:j,kind:'transcribe',one_click:true,pipeline:'integrated_v3_1',hearing_model:'large-v3',status:'completed',one_click_next:a},
 ajob={...tjob,id:a,kind:'analyze'}, project={id:p,jobs:[tjob,ajob]};`);
 assert.equal(v.run("matchingRun(project,pin).id"),'c'.repeat(32));assert.equal(v.run("matchingRun(project,q({project:p,run:a})).id"),'c'.repeat(32));
 for(const change of ["project.id='f'.repeat(32)","project.jobs.push({...ajob,id:'f'.repeat(32)})","delete tjob.pipeline","ajob.kind='term_context'","ajob.rehear_from='old'","tjob.one_click_next='wrong'"]){
   assert.equal(v.run(`(()=>{const project=structuredClonePlaceholder();${change.replaceAll('tjob.','project.jobs[0].').replaceAll('ajob.','project.jobs[1].')};return matchingRun(project,pin)})()`.replace('structuredClonePlaceholder()','JSON.parse(JSON.stringify({id:p,jobs:[tjob,ajob]}))')),null);
 }
 assert.ok(v.run("q('project='+p+'&run='+j+'&run='+a).invalid && q('project=x&run='+j).invalid"));
 assert.equal(v.run("transcriptionProgress({done:4,total:33})"),'one_click_asr · 4/33');assert.equal(v.run("transcriptionProgress({done:0,total:0})"),'one_click_asr');
});

test('candidate feedback links select this exact version; invalid or mixed mode never falls back to original',async()=>{
  const p='a'.repeat(32),j='b'.repeat(32),f='c'.repeat(32);
  function fixture(query,reply){
    const v=ui('/projects/'+p+'/clips/'+j+'/T02');
    v.run(`const p='${p}',j='${j}',f='${f}', calls=[];
      current={id:p,revision:3,subtitle_sha256:'sub',jobs:[]};for(const [k,v] of new URLSearchParams('${query}'))params.append(k,v);
      updatePreviewControls=()=>{};drawDetail=()=>{};showPlan=()=>{};
      reportChoices=()=>[{id:'T02',mode:'source_order'}];primaryPick=()=>null;
      api=async(path,body,method)=>{calls.push(path);if(method!=='GET')throw Error('unexpected write');
        if(path.includes('analysis?'))return {analysis:{job_id:j,previewable:['T02']}};
        return {revision:3,job_id:j,chapter_id:'T02',feedback:{id:'${reply}'},draft:{scenes:[{}]},track:{scene_offsets:[0,2],output:[]}};};
    `);return v;
  }
  const v=fixture('board=1&feedback='+f,f);
  await v.run("loadDetail(j,'T02')");
  assert.equal(v.run('activePreview.feedback.id'),f);
  assert.equal(v.run('calls[1]'),'/api/projects/'+p+'/analysis/'+j+'/candidates/T02/feedback/'+f+'/preview');
  for(const [q,reply] of [['feedback=bad',f],['feedback='+f+'&sentence=1',f],['feedback='+f+'&feedback='+f,f],['feedback='+f,'other']]){
    const bad=fixture(q,reply);await assert.rejects(bad.run("loadDetail(j,'T02')"),/revision_conflict/);
    assert.equal(bad.run("calls.some(p=>p.endsWith('/T02/preview'))||!!activePreview"),false);
  }
});

test('candidate feedback export is gated, adopts the viewed alternative not its parent, and binds both caption receipts',async()=>{
  const v=ui('/projects/test');
  v.run(`const child={revision:4,feedback:{id:'child'},timing_review:'child:clock',term_review:'child:terms',
      draft:{scenes:[{id:'new',start:0,end:4,tempo:1.08}],aspect:'original'},track:{source:[],output:[],duration:3.7}};
    current={id:'p',revision:4,plan_hash:'parent-hash'};activePreview=child;
    localDraft={scenes:[{id:'parent',start:0,end:4}]};const calls=[];
    api=async(p,b)=>{calls.push([p,b]);return p.endsWith('/plan')?{plan_hash:'new-hash',revision:5}:{}};
    $('approval').showModal=()=>{};$('approval').close=()=>{};describeExport=()=>'review';resetDraftFields=()=>{};updateTrack=()=>{};updateJobs=()=>{};`);
  await v.run('prepareExport(true)');
  assert.equal(v.run('calls.length'),0);assert.equal(v.run('approvalTarget.preview===child'),true);
  await v.run('approveExport()');
  assert.equal(v.run('calls[0][1].scenes[0].id'),'new');assert.equal(v.run('calls[0][1].timing_review'),'child:clock');
  assert.equal(v.run('calls[0][1].term_review'),'child:terms');assert.equal(v.run('calls[1][1].plan_hash'),'new-hash');
});

test('feedback on an idle detail starts a live job watch; local text neither enters URLs nor submits twice', async()=>{
  const p='e'.repeat(32),j='f'.repeat(32),f='a'.repeat(32);
  const v=ui('/projects/'+p+'/clips/'+j+'/T01');
  v.run(`const pid='${p}',fid='${f}',calls=[];let watched=false;
    current={id:pid,revision:7,jobs:[]};activePreview={};$('feedbackWords').value='少一点停顿';$('feedbackSend').disabled=false;
    syncFeedback=async()=>{};updateJobs=()=>{watched=isActive(current.jobs[0])};
    api=async(url,body,method)=>{calls.push([url,body,method]);return method==='GET'?{id:pid,revision:7,jobs:[{id:fid,kind:'feedback',status:'running'}]}:{job:{id:fid,status:'queued'}};};
    `);
  await v.run('Promise.all([submitFeedback(),submitFeedback()])');
  assert.equal(v.run('watched'),true);assert.equal(v.run('calls.length'),2);
  assert.equal(v.run('calls[0][1].instruction'),'少一点停顿');assert.ok(!v.run('calls[0][0]').includes('停顿'));
  assert.equal(v.run("$('feedbackWords').value"),'');
});

test('subtitle size follows player height while paused and is not tied to a wide browser',()=>{
 const v=ui();
 const a=v.run('captionGeometry({font_fraction:10.4/288,bottom_fraction:.1},500)');
 const b=v.run('captionGeometry({font_fraction:10.4/288,bottom_fraction:.1},250)');
 assert(a.font<19 && a.font>17);
 assert.equal(b.font,12);assert.equal(a.bottom,50);assert.equal(b.bottom,25);
 assert(v.run("captionGeometry({font_fraction:Infinity},400).font")<16);
});
