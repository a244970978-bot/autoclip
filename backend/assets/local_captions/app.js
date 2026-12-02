'use strict';
// No dependencies, remote assets, analytics or provider calls. All URLs are same-origin.
const $ = id => document.getElementById(id);
let requestedPick = null;
// Only opaque job/project IDs survive a refresh of this tab. No briefs, words, paths or reports.
const pendingPickKey='autoclip-v3-pending/v1';
function rememberPick(p){
  requestedPick=p;
  try{if(!p)sessionStorage.removeItem(pendingPickKey);else if([p.job,p.project].every(v=>/^[a-f0-9]{32}$/.test(v)))sessionStorage.setItem(pendingPickKey,JSON.stringify(p));}catch{}
}
function tabPick(project){
  try{
    const p=JSON.parse(sessionStorage.getItem(pendingPickKey));
    if(!p || p.project!==project.id || !/^[a-f0-9]{32}$/.test(p.job))return null;
    const j=project.jobs.find(x=>x.id===p.job&&x.one_click===true), latest=project.jobs.findLast(x=>x.one_click===true);
    return j&&latest&&(latest.id===j.id||latest.id===j.one_click_next)&&(!latest.error&&!['cancelled','failed'].includes(latest.status))?p:null;
  }catch{return null;}
}
let videoFrameTicket = 0, videoFrameHandle = null, presentedTime = null;
let frameDirty = false, lexChanged = false, auditionEnd = null;
let messages = {}, language = localStorage.getItem('autoclip-caption-language') || 'zh';
let current = null, localDraft = null, dirty = false, sourceMode = false, rendered = false;
let sceneIndex = 0, pollTimer = null, captionEdits = new Map(), editorDirty = false;
let chapterState = null, chapterKey = null, detailChoice = null, cuePage = 0;
let projectLoad = 0, startingOneClick = false, oneClickResult = null, oneClickRequest = null;
let lineHold = null, lineEndGuard=null;
let activePreview = null, previewRequest = null, previewEnded = false, approvalTarget = null;
const detailRenderIds = new Set();
let candidateEdit=null;
const audioKey=d=>JSON.stringify(d?.scenes?.map(s=>[s.id,s.start,s.end,s.tempo||1]));
const seedTrack=()=>candidateEdit?.seed && audioKey(candidateEdit.seed.draft)===audioKey(localDraft) ? candidateEdit.seed.track : null;
const pipelineName=j=>j?.pipeline==='integrated_v3_1' && j.hearing_model==='large-v3' ? 'Whisper large-v3' : '';
// Scoped to this open page: never put private requests in URLs or browser storage.
const briefDrafts = new Map();
const t = key => messages[language]?.[key] || messages.zh?.[key] || key;
const time = value => Number(value).toFixed(3);
const isActive = job => ['queued', 'running'].includes(job?.status);
const detailPath = /^\/projects\/([a-f0-9]{32})\/clips\/([a-f0-9]{32})\/([A-Za-z0-9_-]{1,40})\/?$/;
const manualPath = /^\/projects\/([a-f0-9]{32})\/editor\/?$/;
const path = window.location.pathname;
const detailRoute = detailPath.exec(path);
const manualRoute = manualPath.exec(path);
const overviewRoute = path === '/';
const params = new URLSearchParams(window.location.search);
const overviewHref = pid => pid ? `/?project=${pid}` : '/';
const candidateHref = (pid, jid, cid) => `/projects/${pid}/clips/${jid}/${encodeURIComponent(cid)}`;
const editorHref = pid => `/projects/${pid}/editor`;
// A read-only external start link names the exact V3 operation, not the latest unrelated preview.
function requestedRun(query){
  if(!query.has('run'))return null;
  const p=query.getAll('project'),j=query.getAll('run');
  return p.length===1 && j.length===1 && [p[0],j[0]].every(x=>/^[a-f0-9]{32}$/.test(x))
    ? {project:p[0],job:j[0]} : {invalid:true};
}
let runPin=overviewRoute?requestedRun(params):null;
function matchingRun(project,pin=runPin){
  if(!pin||pin.invalid||project?.id!==pin.project)return null;
  const j=project.jobs.find(x=>x.id===pin.job),last=project.jobs.findLast(x=>x.one_click===true);
  if(!j || j.one_click!==true || !pipelineName(j) || !['analyze','transcribe'].includes(j.kind) || j.rehear_from || !last)return null;
  if(last.id===j.id)return j;
  return j.kind==='transcribe' && j.status==='completed' && j.one_click_next===last.id && last.kind==='analyze' && pipelineName(last) && !last.rehear_from ? last : null;
}
function releaseRunPin(){
  if(!runPin)return;runPin=null;params.delete('run');
  if(current)window.history.replaceState(null,'',overviewHref(current.id));
}
function text(tag, value) { const node = document.createElement(tag); node.textContent = value; return node; }
function friendly(code) {
  const labels = {analysis_range:'analysis_range',analysis_model_unavailable:'analysis_model_missing',analysis_model_changed:'analysis_model_missing',disk_full:'磁盘空间不足，请清理空间后重试。',no_audio:'视频没有音轨，无法按语音制作。',invalid_media:'文件已损坏，请重新下载或换一个文件。',model_unavailable:'暂时无法读取本地模型状态。',model_changed:'暂时无法读取本地模型状态。',cancelled:'任务已取消',analysis_no_cues:'one_click_no_cues',approval_required:'one_click_stale',revision_conflict:'one_click_stale'};
  return labels[code] || ['save_manual_before_caption','unified_save_cut'].includes(code) ? t(labels[code] || code) : `${t('失败')} · ${code} · ${t('重试')}`;
}
function fail(error) { $('error').textContent = friendly(error.message || String(error)); }
async function api(path, body, method = 'POST') {
  const headers = body instanceof FormData ? {} : { 'Content-Type': 'application/json' };
  if (method !== 'GET') headers['X-Autoclip-Local'] = '1';
  const response = await fetch(path, { method, headers, body: method === 'GET' ? undefined : body instanceof FormData ? body : JSON.stringify(body || {}) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'invalid_request');
  return data;
}
function translate() {
  document.documentElement.lang = language;
  document.querySelectorAll('[data-t]').forEach(node => { node.textContent = t(node.dataset.t); });
  document.querySelectorAll('[data-placeholder]').forEach(node => { node.placeholder = t(node.dataset.placeholder); });
  document.querySelectorAll('[data-label]').forEach(node => { node.setAttribute('aria-label', t(node.dataset.label)); });
}
function changed() { clearPreview(); dirty = true; $('status').textContent = t('有修改未保存 · 本机暂存'); current.plan_hash = null; }
async function listProjects(selected) {
  const data = await api('/api/projects', null, 'GET');
  $('projects').replaceChildren(text('option', 'AutoClip · MP4'));
  $('projects').firstChild.value = '';
  for (const p of data.projects) { const option = text('option', p.name); option.value = p.id; $('projects').append(option); }
  if (selected) $('projects').value = selected;
  return data.projects;
}
function hasChanges() { return dirty || editorDirty || frameDirty || lexChanged || proofSelectionDirty || !!proofWrite; }
function unsentFeedback() {return !!(detailRoute && !$('feedbackBox').hidden && $('feedbackWords').value?.trim());}
function mayLeave() { return (!hasChanges() && !unsentFeedback()) || window.confirm(t('discard_notice')); }
async function loadProject(pid, activePickId=null) {
  if (!pid) return;
  const request = ++projectLoad;
  clearTimeout(pollTimer);
  const project = await api(`/api/projects/${pid}`, null, 'GET');
  if (request !== projectLoad) return;
  if (overviewRoute && current?.id !== pid) {
    if (current) briefDrafts.set(current.id, $('oneClickBrief').value);
    $('oneClickBrief').value = briefDrafts.get(pid) || '';
  }
  if(current && current.id!==project.id)ctxReset();
  current = project; candidateEdit=null;
  const freshPick=activePickId && project.jobs.some(j=>j.id===activePickId&&j.one_click===true) ? {project:pid,job:activePickId} : null;
  requestedPick=overviewRoute ? (runPin ? (matchingRun(project)?{project:pid,job:runPin.job}:null) : freshPick||tabPick(project)) : null;
  if(freshPick)rememberPick(freshPick);
  $('feedbackBox').hidden=true;$('feedbackWords').value='';$('feedbackStatus').textContent='';$('feedbackVersions').replaceChildren();feedbackKey='';++feedbackTicket;
  $('detailAdjust').hidden=true;$('manualResearch').hidden=false;$('adjustHelp').hidden=true;if(detailRoute)$('manual').hidden=true;
  frameDirty = false; lexChanged = false;
  clearProof();closeProofModels();lineEndGuard=null;lineHold=null; auditionEnd=null; $('video').pause();
  startingOneClick = false; oneClickRequest = null; oneClickResult = null; activePreview = null; previewRequest = null;
  approvalTarget = null; detailChoice = null; drawCandidateChoices();
  chapterState = null; chapterKey = null; $('smartStart').value = ''; $('smartEnd').value = '';
  $('chapters').replaceChildren(); $('smartStatus').textContent = '';
  resetDraftFields(); captionEdits.clear(); editorDirty = false;
  $('mediaInfo').textContent = `${clockLabel(current.info.duration)} · ${current.info.width}×${current.info.height}`;
  $('overviewSource').textContent = current.name;
  rendered = false; sourceMode = false; sceneIndex = 0;
  $('detailBack').href = $('overviewTab').href = $('manualBack').href = overviewHref(pid);
  $('manualLink').href = editorHref(pid);
  $('transcriptDownload').href = `/api/projects/${pid}/transcript`;
  $('welcome').hidden = true; $('workspace').hidden = false;
  if (overviewRoute) {
    if(!runPin)window.history.replaceState(null, '', overviewHref(pid));
    $('overview').hidden = false;
  } else if (manualRoute) {
    $('manualHead').hidden = $('manual').hidden = $('clipStudio').hidden = false;
    $('manual').open = true;
    showPlan(localDraft);
    const originalTime = Number(params.get('t'));
    if (params.has('t') && originalTime >= 0 && originalTime < current.info.duration) showOriginal(originalTime);
  } else if (detailRoute) {
    $('detail').hidden = false;
    $('clipStudio').hidden = $('detailContent').hidden = true;
    $('detailStatus').textContent = t('加载中');
    loadDetail(detailRoute[2], detailRoute[3]).catch(error => {
      if (projectLoad === request) $('detailStatus').textContent = friendly(error.message);
    });
  }
  updateTrack(); updateJobs();
}
function resetDraftFields() {
  localDraft = structuredClone(current.draft); dirty = false;
  $('aspect').value = localDraft.aspect; $('style').value = localDraft.subtitle_style;
  $('subtitles').checked = localDraft.subtitles; drawScenes();
}
// Reuse the checked candidate itself, never the unrelated default project draft.
function beginCandidateAdjust(){
  const p=activePreview;
  if(!detailRoute || !p || p.composition || p.director || p.job_id!==detailRoute[2] || p.chapter_id!==detailRoute[3]
    || current.id!==detailRoute[1] || p.revision!==current.revision || current.jobs.some(isActive) || $('approval').open)return;
  $('video').pause();
  candidateEdit={seed:p,previousHash:current.plan_hash,revision:current.revision};
  localDraft=structuredClone(p.draft);dirty=false;frameDirty=false;activePreview=null;detailChoice=null;
  $('aspect').value=localDraft.aspect;$('style').value=localDraft.subtitle_style;$('subtitles').checked=localDraft.subtitles;
  for (const id of ['detailAdjust','manualResearch','primaryBrief','clipAudit','lineReview','previewDisclaimer','autoCamera'])$(id).hidden=true;
  $('detailIndex').textContent=t('unified_adjust');$('detailMeta').textContent=t('unified_adjust_help');
  $('manual').hidden=false;$('manual').open=true;$('adjustHelp').hidden=false;
  drawScenes();showPlan(localDraft);$('manual').scrollIntoView?.({block:'start'});
}
function removeSceneCamera(scene){
  Object.assign(scene,{punch:1,focus_x:.5,focus_y:.5,framing_windows:null,emphasis:null,portrait_hold:null});
}
function drawScenes() {
  $('scenes').replaceChildren();
  localDraft.scenes.forEach((scene, index) => {
    const row = document.createElement('div'); row.className = 'scene'; row.append(text('span', `${index + 1}`));
    if (scene.label?.startsWith('smart-')) row.append(text('small', t('role_' + scene.label.slice(6))));
    for (const key of ['start', 'end']) {
      if (key === 'end') row.append(text('span', '→'));
      const input = document.createElement('input'); input.type = 'number'; input.min = '0'; input.step = '.001'; input.value = time(scene[key]);
      input.setAttribute('aria-label', `${index + 1} ${key} (s)`);
      input.oninput = () => { if(candidateEdit&&Number(input.value)!==scene[key])removeSceneCamera(scene);scene[key] = Number(input.value); changed(); updateCaption(); }; row.append(input);
    }
    for (const [label, action] of [['上移', () => { if (index > 0) [localDraft.scenes[index - 1], localDraft.scenes[index]] = [scene, localDraft.scenes[index - 1]]; }], ['删除', () => { if (localDraft.scenes.length > 1) localDraft.scenes.splice(index, 1); }]]) {
      const b = text('button', label === '上移' ? '↑' : '×'); b.setAttribute('aria-label', `${t(label)} ${index + 1}`);
      b.disabled = label === '上移' ? index === 0 : localDraft.scenes.length === 1;
      b.onclick = () => { action(); changed(); drawScenes(); }; row.append(b);
    }
    if(candidateEdit){
      const wide=text('button',t('cam_keep_wide'));wide.type='button';
      wide.onclick=()=>{removeSceneCamera(scene);changed();updateCaption();};row.append(wide);
    }
    $('scenes').append(row);
  });
}
function showingPreview() { return !!activePreview && !sourceMode && !rendered; }
function viewedDraft() { return showingPreview() ? activePreview.draft : localDraft; }
// Optional audition aid only: the detail page still starts at the first edit.
function speakerMoment(preview) {
  if (!preview?.draft?.scenes || !preview.timing) return null;
  if (preview.composition) {
    const p=preview.composition, i=preview.draft.scenes.findIndex(s=>s.id===p.scene_id);
    return i>=0 && Number.isFinite(preview.timing[i]) ? preview.timing[i]+p.start/(preview.draft.scenes[i].tempo||1) : null;
  }
  for (const [i,s] of preview.draft.scenes.entries()) {
    const window=s.framing_windows?.find(w => w.kind === 'speaker' && w.punch > 1 && w.end > w.start);
    if (window && Number.isFinite(preview.timing[i])) return preview.timing[i] + window.start / (s.tempo || 1);
  }
  return null;
}
function updatePreviewControls() {
  const v = $('video'), isPreview = showingPreview();
  v.controls = !isPreview;
  $('previewSeek').hidden = !isPreview;
  const moment=speakerMoment(activePreview), jump=$('speakerJump');
  if (jump) {
    jump.hidden = !isPreview || moment === null;
    if (!jump.hidden) jump.textContent = t(activePreview?.composition?.whole_sentence === true ? 'see_speaker_sentence' : 'see_speaker_moment') + ' · ' + clockLabel(moment);
  }
  $('exportCandidate').hidden = !activePreview || !!activePreview.composition;
  const p=activePreview?.composition, notice=$('compositionNotice');
  notice.hidden=!p || !isPreview;
  if(!notice.hidden) {
    const measured=p.whole_sentence===true && Number.isFinite(p.foreground_share);
    notice.textContent=t('small_crop_preview')+' · '+p.crop_width+'×'+p.crop_height+' px · '+t(measured?'speaker_pixels':'upper_body_box')+' ≈ '+Math.round((measured?p.foreground_share:p.body_share)*100)+'%';
  }
  $('exportCandidate').disabled = !!previewRequest || current?.jobs.some(isActive) || startingOneClick;
  $('play').textContent = activePreview ? t(isPreview && !v.paused ? 'one_click_pause' : 'one_click_play') : t('预览');
}
function resetFrameClock() {
  videoFrameTicket++;
  const v = $('video');
  if (videoFrameHandle !== null) v.cancelVideoFrameCallback?.(videoFrameHandle);
  videoFrameHandle = null;
  presentedTime = null;
  $('caption').textContent = '';
}
function seekSourceFrame(to) {
  const v = $('video');
  resetFrameClock();
  v.currentTime = to;
  if (!showingPreview() || typeof v.requestVideoFrameCallback !== 'function') return;
  const ticket = videoFrameTicket, edit = activePreview, index = sceneIndex, s = edit.draft.scenes[index];
  const next = (_now, frame) => {
    if (ticket !== videoFrameTicket || !showingPreview() || edit !== activePreview || index !== sceneIndex) return;
    // On a seek the element's currentTime changes BEFORE the corresponding image.
    // Ignore a callback for the old frame; allow a sought source frame to straddle the cut.
    if (frame.mediaTime >= s.start - .10 && frame.mediaTime < s.end &&
        (presentedTime !== null || (frame.mediaTime >= to-.10 && frame.mediaTime <= v.currentTime+.10))) {
      presentedTime = Math.max(s.start, frame.mediaTime);
    } else { presentedTime = null; }
    updateCaption();
    videoFrameHandle = v.requestVideoFrameCallback(next);
  };
  videoFrameHandle = v.requestVideoFrameCallback(next);
}
function showPlan(draft) {
  lineHold=null;lineEndGuard=null;auditionEnd=null;
  const v = $('video');
  v.pause(); rendered = false; sourceMode = false; sceneIndex = 0; previewEnded = false;
  const path = `/api/projects/${current.id}/source`;
  if (v.getAttribute('src') !== path) v.src = path;
  seekSourceFrame(draft.scenes[0].start);
  updateTrack();
}
function clearPreview() {
  lineHold=null;lineEndGuard=null;auditionEnd=null;
  previewRequest = null;
  if (!activePreview) { updatePreviewControls(); return; }
  const wasPlaying = showingPreview();
  resetFrameClock();
  activePreview = null;
  if (detailRoute) {
    const video = $('video');
    video.pause(); video.removeAttribute('src'); video.load();
    $('clipStudio').hidden = true;
    $('detailContent').hidden = true;
    $('detailStatus').textContent = t('one_click_stale');
    updateTrack();
  } else if (wasPlaying) showPlan(localDraft);
  else updateTrack();
}
function updateTrack() {
  if (!current) return;
  const draft = viewedDraft();
  $('stage').classList.toggle('portrait', draft.aspect === 'portrait');
  $('caption').className = `caption ${draft.subtitle_style}`;
  updatePreviewControls();
  updateCaption();
}
function proofAt(p, scene, at, shot) {
  return p && scene?.id===p.scene_id && (p.whole_sentence===true || shot?.kind==='speaker') && at>=p.start && at<p.end ? p : null;
}
function updateFraming(v, scene, apply, editable) {
  const stage = $('stage'), picture = $('picture'), controls = $('frameControls');
  controls.hidden = !editable || !!activePreview?.director || !!detailChoice?.primary || !!activePreview?.camera_review || !!activePreview?.composition;
  if (!v.videoWidth || !v.videoHeight || !stage.clientWidth) return;
  const fit = Math.min(stage.clientWidth/v.videoWidth, stage.clientHeight/v.videoHeight);
  const at = (showingPreview() && presentedTime!==null ? presentedTime : v.currentTime) - (scene?.start || 0);
  const originalShot = apply && scene?.framing_windows?.find(w => w.start <= at && at < w.end);
  const sentence = activePreview?.composition?.whole_sentence === true;
  // On seek, never crop to the sentence before its decoded frame is presented.
  const stableFrame = !sentence || (!v.seeking && (typeof v.requestVideoFrameCallback !== 'function' || presentedTime!==null));
  const proof = apply && stableFrame && proofAt(activePreview?.composition, scene, at, originalShot);
  // Do not resurrect the old isolated one-second speaker shot on either side.
  const shot = proof ? {...proof,kind:'speaker'} : sentence && originalShot?.kind==='speaker' ? null : originalShot;
  let z = apply ? (shot?.punch ?? scene?.punch ?? 1) : 1;
  const x = shot?.focus_x ?? scene?.focus_x ?? .5, y = shot?.focus_y ?? scene?.focus_y ?? .5;
  if(apply && !sentence && scene?.portrait_hold && v.currentTime-scene.start >= scene.portrait_hold) z=1;
  const tempo=apply ? scene?.tempo || 1 : 1;
  if(v.playbackRate!==tempo){v.preservesPitch=true;v.playbackRate=tempo;}
  if (apply && !sentence && scene?.emphasis) {
    const [a,b]=scene.emphasis, at=v.currentTime;
    z=1+(z-1)*Math.max(0,Math.min(1,(at-a)/.32,(b+.32-at)/.32));
  }
  const badge=$('autoCamera');
  if (badge) {
    badge.hidden = !apply || (!detailChoice?.primary && !activePreview?.camera_review && !activePreview?.composition);
    const label = t(shot?.kind === 'speaker' ? 'cam_speaker_context' : z>1 ? 'cam_group_context' : 'cam_keep_wide')+' · '+z.toFixed(2)+'×';
    if (!badge.hidden && badge.textContent !== label) badge.textContent=label;
  }
  const key = [z.toFixed(4),x,y,scene?.id, stage.clientWidth, stage.clientHeight, v.videoWidth, v.videoHeight, apply, scene?.punch, scene?.focus_x, scene?.focus_y].join(':');
  if (picture.dataset.key === key) return;
  picture.dataset.key = key;
  picture.style.width = v.videoWidth*fit+'px'; picture.style.height = v.videoHeight*fit+'px';
  v.style.transformOrigin = x*100+'% '+y*100+'%'; v.style.transform = 'scale('+z+')';
  $('punch').value = scene?.punch || 1; $('punchValue').textContent = z.toFixed(2);
  $('focusX').value=x; $('focusY').value=y;
}
function captionGeometry(profile,height) {
  const font=Number.isFinite(profile?.font_fraction)&&profile.font_fraction>=.005&&profile.font_fraction<=.12?profile.font_fraction:10.4/288;
  const bottom=Number.isFinite(profile?.bottom_fraction)&&profile.bottom_fraction>=.02&&profile.bottom_fraction<=.2?profile.bottom_fraction:.10;
  return {font:Math.max(10,height*font),bottom:height*bottom};
}
function updateCaption() {
  if (!current || overviewRoute || $('clipStudio').hidden) return;
  const v = $('video'), isPreview = showingPreview(), draft = viewedDraft(), scene = draft.scenes[sceneIndex];
  updateFraming(v, scene, !sourceMode && !rendered, isPreview);
  const track = isPreview ? activePreview.track : candidateEdit?.seed ? seedTrack() : current.track;
  const height=$('stage').clientHeight;
  if(Number.isFinite(height)&&height>0){
    const geometry=captionGeometry(track?.typography,height);
    $('caption').style.fontSize=geometry.font.toFixed(2)+'px';
    $('caption').style.bottom=geometry.bottom.toFixed(2)+'px';
  }
  // Use exactly the final, paginated output track. Source cues are for the raw
  // video viewer, not a subtitle fallback for an edited/retimed preview.
  const frameTime = v.seeking || v.readyState < 2 ? null
    : isPreview && typeof v.requestVideoFrameCallback === 'function' ? presentedTime : v.currentTime;
  const bounds = isPreview ? activePreview.timing : null;
  const outputTime = isPreview && frameTime !== null
    ? Math.min(bounds[sceneIndex+1], bounds[sceneIndex]+Math.max(0,frameTime-scene.start)/(scene.tempo||1)) : null;
  const cue = frameTime === null ? null : isPreview
    ? activePreview.track.output.find(c => c.scene === sceneIndex && c.start <= outputTime && outputTime < c.end)
    : (sourceMode ? current.cues : track?.source || []).find(c =>
        (sourceMode || c.scene === sceneIndex) && c.start <= frameTime && frameTime < c.end);
  $('caption').textContent = !rendered && draft.subtitles && cue && (!isPreview || !previewEnded) ? cue.text : '';
  if (isPreview) {
    const timing = bounds, seek = $('previewSeek');
    const elapsed = previewEnded ? timing.at(-1) : outputTime ?? timing[sceneIndex];
    if (Number(seek.max) !== timing.at(-1)) seek.max = timing.at(-1);
    if (document.activeElement !== seek || !v.seeking) seek.value = elapsed;
    $('clock').textContent = `${clockLabel(elapsed)} / ${clockLabel(timing.at(-1))}`;
  } else {
    $('clock').textContent = `${time(v.currentTime)} s${!sourceMode && !rendered && scene ? ` · ${sceneIndex + 1}/${draft.scenes.length}` : ''}`;
  }
}
// Animation frames are throttled when hidden. Never let source audio continue
// across an edit while the preview clock is suspended. Resuming is explicit.
function pauseHiddenPreview(force = false) {
  if ((showingPreview() || candidateEdit || lineHold || auditionEnd!==null) && (force || document.hidden)) $('video').pause();
}
function tick() {
  const v = $('video');
  stopLineIfDue(v);
  if(sourceMode && auditionEnd!==null && !v.seeking && !v.paused && v.currentTime>=auditionEnd){v.pause();auditionEnd=null;}
  if (current && !sourceMode && !rendered && !v.paused && !v.seeking) {
    const scenes = viewedDraft().scenes, scene = scenes[sceneIndex];
    if (scene && v.currentTime < scene.start - .1) seekSourceFrame(scene.start);
    if (scene && v.currentTime >= scene.end) {
      if (sceneIndex + 1 < scenes.length) { sceneIndex++; seekSourceFrame(scenes[sceneIndex].start); }
      else { v.pause(); previewEnded = showingPreview(); seekSourceFrame(scene.end); }
    }
  }
  updateCaption(); requestAnimationFrame(tick);
}
function persistDraft(pid, revision, draft, timingReview = null, termReview = null) {
  const payload = { revision, local_simplified:draft.local_simplified ?? true, scenes: draft.scenes.map(s => ({ id: s.id, start: s.start, end: s.end, label: s.label || '片段', tempo:s.tempo || 1, portrait_hold:s.portrait_hold || null, emphasis:s.emphasis || null, framing_windows:s.framing_windows || null, punch:s.punch ?? 1, focus_x:s.focus_x ?? .5, focus_y:s.focus_y ?? .5 })), aspect: draft.aspect, subtitle_style: draft.subtitle_style, subtitles: draft.subtitles };
  if (typeof timingReview === 'string' && timingReview) payload.timing_review = timingReview;
  if (typeof termReview === 'string' && termReview) payload.term_review = termReview;
  return api(`/api/projects/${pid}/plan`, payload);
}
async function savePlan() {
  if (editorDirty) throw new Error(`${t('保存')} · ${t('字幕')}`);
  clearPreview();
  const id = current.id, load = projectLoad;
  const seed=candidateEdit?.seed;
  if(seed && candidateEdit.revision!==current.revision)throw new Error('revision_conflict');
  if(seed && candidateEdit.previousHash && !window.confirm(t('unified_replace')))throw new Error('cancelled');
  const previous=seed?.draft || current.draft, sameAudio=audioKey(previous)===audioKey(localDraft);
  const terms=seed?seed.term_review:current.caption_terms?.token,timing=seed?seed.timing_review:current.caption_timing?.token;
  if (!sameAudio && (terms || timing) && !window.confirm(t('term_cut_changed'))) throw new Error('revision_conflict');
  await persistDraft(id, current.revision, localDraft, sameAudio ? timing : null, sameAudio ? terms : null);
  const fresh = await api(`/api/projects/${id}`, null, 'GET');
  if (projectLoad !== load) return;
  current = fresh;if(candidateEdit){candidateEdit.seed=null;candidateEdit.revision=current.revision;}
  resetDraftFields(); $('status').textContent = t('完成'); updateTrack();
}
function clockLabel(seconds) {
  const rounded = Math.floor(seconds);
  return `${Math.floor(rounded / 60)}:${String(rounded % 60).padStart(2, '0')}`;
}
function optionalSeconds(value) {
  const pieces = value.trim().split(':');
  if (!value.trim()) return null;
  if (pieces.length > 3 || !pieces.every(v => /^\d+(\.\d+)?$/.test(v))) throw new Error('analysis_range');
  return pieces.reduce((n, part) => 60 * n + Number(part), 0);
}
function latestOneClick() { return current.jobs.findLast(job => job.one_click === true); }
function rangeLabel({start, end}) { return `${clockLabel(start)}–${clockLabel(end)}`; }
function editRange({start, end}) {
  const precise = seconds => `${clockLabel(seconds)}.${String(Math.floor(seconds * 1000 + .0001) % 1000).padStart(3, '0')}`;
  return `${precise(start)}–${precise(end)}`;
}
function reportChoices(report) {
  const byId = new Map(report.chapters.map(choice => [choice.id, choice]));
  return report.previewable.map(id => byId.get(id)).filter(Boolean);
}
const hearingPolicy = 'opening_claim_v1';
function hearingRequired(report) {
  if (!report) return false;
  const job = current?.jobs?.find(j => j.id === report.job_id);
  return Object.hasOwn(report, 'hearing_policy') || (job && Object.hasOwn(job, 'hearing_policy'));
}
function heardInContext(report, choice) {
  const r = choice?.preselection_review, opening = choice?.opening_review;
  const job = current?.jobs?.find(j => j.id === report?.job_id);
  if (report?.hearing_policy !== hearingPolicy || job?.hearing_policy !== hearingPolicy
      || job.subtitle_sha256 !== current.subtitle_sha256 || r?.version !== 1
      || r.passed !== true || r.context_passed !== true || r.audio?.passed !== true
      || typeof r.reason !== 'string' || !r.reason.trim()) return false;
  const binds = [[r.source,current.source_sha256],[r.subtitle,current.subtitle_sha256],
    [r.edit_hash,choice.second_pass?.edit_hash],[r.request_hash,opening?.request_hash]];
  if (!binds.every(([value,expected]) => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value) && value === expected)) return false;
  return ['opening','claim'].every(key => {
    const span = r.audio.anchors?.[key];
    return span?.passed === true && Number.isFinite(span.start) && Number.isFinite(span.end)
      && span.start >= 0 && span.end > span.start;
  });
}
// Never infer a first choice from list order, an old report, or an optional camera variant.
function primaryPick(report) {
  const pick = report?.primary_pick;
  if (!pick || !['source_frame','postcut_context'].includes(pick.camera)
      || report.reading?.coverage?.complete !== true || !report.previewable?.includes(pick.chapter_id)) return null;
  const choice = report.chapters.find(c => c.id === pick.chapter_id);
  if (choice?.second_pass?.passed !== true) return null;
  const hearing = hearingRequired(report);
  if (!Object.hasOwn(report, 'editing_request'))
    return !hearing && pick.basis === 'whole_transcript_hook_v1' && choice.mode === 'hook_first' ? pick : null;
  if (hearing && (!heardInContext(report,choice) || !Number.isInteger(pick.eligible_edits)
      || pick.eligible_edits < 1 || pick.eligible_edits !== report.hearing_summary?.qualified
      || pick.final_comparison !== (pick.eligible_edits === 1 ? 'only_eligible' : 'model'))) return null;
  if (report.editing_request?.version !== 1 || pick.basis !== (hearing ? 'whole_transcript_heard_v3' : 'whole_transcript_editor_v2')
      || !['hook_first','source_order'].includes(choice.mode)) return null;
  const review = choice.opening_review;
  if (review?.selected !== choice.mode || !['compared','no_safe_move','comparison_unavailable'].includes(review.method)
      || (review.method !== 'compared' && choice.mode !== 'source_order')) return null;
  return pick;
}
function nextPickHref(jobId, pick) {
  if (!pick || !requestedPick || requestedPick.project !== current.id) return null;
  const job = current.jobs.find(j => j.id === requestedPick.job);
  if (jobId !== requestedPick.job && job?.one_click_next !== jobId) return null;
  rememberPick(null);releaseRunPin();
  return candidateHref(current.id, jobId, pick.chapter_id) + '?play=1';
}
function choiceDuration(choice) {
  if (!choice.scenes?.length) return '';
  return clockLabel(choice.scenes.reduce((n, s) => n + Math.max(1,Math.round((s.end-s.start)/(s.tempo||1)*30))/30, 0));
}
function selectionUnverified(report) {
  const selection = report?.selection;
  if (report?.analysis_version !== 'editorial_v2' || report.reading?.coverage?.complete !== true
      || !Number.isInteger(selection?.discovered) || selection.discovered <= 0 || selection.qualified !== 0) return false;
  // Early v2 results did not distinguish below-threshold proposals from
  // unusable citations; don't infer that the material has no viable clips.
  if (!Number.isInteger(selection.invalid) || !Number.isInteger(selection.below_threshold)) return true;
  return selection.invalid === selection.discovered;
}
function drawCoverage() {
  const box = $('analysisCoverage'), report = oneClickResult?.report;
  const coverage = report?.reading?.coverage;
  box.replaceChildren(); box.hidden = !coverage;
  if (!coverage) return;
  box.append(text('strong', t(coverage.complete ? 'reading_complete' : 'reading_incomplete')));
  box.append(text('p', `${t('reading_cues')} ${coverage.read_cues}/${coverage.selected_cues} · ${t('screening_cues')} ${coverage.screened_cues}/${coverage.selected_cues}`));
  if (report.reading.summary) box.append(text('p', report.reading.summary));
  const methods = {rubric_only:'ranking_rubric_only', comparative_model:'ranking_comparative_model',
    comparative_balanced:'ranking_comparative_balanced', rubric_fallback:'ranking_rubric_fallback'};
  if (coverage.complete === true && Object.hasOwn(methods, report.comparison)) {
    box.append(text('p', `${t(methods[report.comparison])} ${t('rubric_notice')}`));
  }
  if (report.selection?.limited) box.append(text('p', t('selection_limited')));
  const sectionSummaries = (report.reading.sections || []).filter(s => s.summary);
  if (sectionSummaries.length) {
    const detail = document.createElement('details'), list = document.createElement('ol');
    detail.append(text('summary', t('section_summaries')));
    for (const section of sectionSummaries) list.append(text('li', `${rangeLabel(section)} · ${section.summary}`));
    detail.append(list); box.append(detail);
  }
}
function drawCandidateChoices() {
  $('candidateList').replaceChildren();
  const result = oneClickResult, choices = result?.choices || [];
  const report = result?.report, pick = primaryPick(report);
  const legacy = report?.analysis_version === 'editorial_v1';
  $('candidateHeading').textContent = t(legacy ? 'legacy_candidates' : 'one_click_candidates');
  const countKnown = !!report && !legacy && report.reading?.coverage?.complete === true && !selectionUnverified(report);
  $('candidateCount').hidden = !countKnown;
  $('candidateCount').textContent = countKnown ? String(choices.length) : '';
  $('candidatePicker').hidden = !choices.length;
  const winner=$('winnerLink'), selected=pick && choices.find(c=>c.id===pick.chapter_id);
  winner.hidden=!selected; winner.textContent=selected?t('primary_badge')+' · '+selected.title+'  →':'';
  winner.href=selected?candidateHref(current.id,result.jobId,selected.id)+'?play=1':'#';
  $('moreResults').hidden=!report;
  for (const [i, choice] of choices.entries()) {
    const item = document.createElement('li');
    const primary = pick?.chapter_id === choice.id;
    if (primary) item.className = 'primary-choice';
    const link = document.createElement('a');
    link.href = candidateHref(current.id, result.jobId, choice.id) + '?play=1';
    const top = document.createElement('div'); top.className = 'clip-card-top';
    const number = text('span', `${t('clip_label')} ${String(i + 1).padStart(2, '0')}`); number.className = 'clip-number';
    if (primary) top.append(text('strong', t('primary_badge')));
    const duration = choiceDuration(choice);
    top.append(number, text('span', `${t('source_range')} ${rangeLabel(choice)} · ${t(choice.mode === 'hook_first' ? 'hook_first' : 'source_order')}`));
    if (duration) top.append(text('span', t('preview_length') + ' · ' + duration));
    if (hearingRequired(report)) top.append(text('span', t(heardInContext(report,choice) ? 'hearing_checked' : 'hearing_unverified')));
    else if (choice.second_pass?.passed) top.append(text('strong', t('second_pass')));
    link.append(top, text('h3', choice.title));
    if (choice.selection?.reason) link.append(text('p', choice.selection.reason));
    if(hearingRequired(report))appendFailures(link,choice);
    const open = text('span', `${t('open_clip')} →`); open.className = 'clip-open';
    link.append(open); item.append(link);
    $('candidateList').append(item);
  }
  drawCoverage();
}
function drawEvidence(choice, legacy) {
  const wrap = $('selectionEvidence'), content = $('detailEvidence'), evidence = choice.selection;
  content.replaceChildren(); wrap.hidden = !evidence && !legacy;
  if (!evidence) {
    if (legacy) content.append(text('p', t('legacy_notice')));
    return;
  }
  if (evidence.reason) content.append(text('p', evidence.reason));
  for (const key of ['audience', 'payoff']) {
    if (!evidence[key]) continue;
    const line = document.createElement('p');
    line.append(text('strong', `${t('selection_' + key)} · `), text('span', evidence[key])); content.append(line);
  }
  if (evidence.criteria) {
    const dl = document.createElement('dl'); dl.className = 'rubric';
    for (const key of ['relevance', 'novelty', 'evidence', 'payoff', 'independence']) {
      const score = evidence.criteria[key];
      if (Number.isInteger(score) && score >= 0 && score <= 2) dl.append(text('dt', t('criterion_' + key)), text('dd', `${score}/2`));
    }
    content.append(dl, text('small', t('rubric_notice')));
  }
  for (const key of ['claim', 'support', 'closing']) {
    const quote = evidence.evidence?.[key];
    if (!quote?.quote) continue;
    const section = document.createElement('blockquote');
    section.append(text('strong', `${t('evidence_' + key)} · ${rangeLabel(quote)}`), text('p', quote.quote));
    content.append(section);
  }
}
// Audition final subtitle pages, not raw ASR guesses. Both clocks are supplied by the same
// caption_track call; discard the whole map when they disagree instead of seeking a lookalike phrase.
function cutLines(preview) {
  const {output,source}=preview?.track || {}, scenes=preview?.draft?.scenes, offsets=preview?.timing;
  if(!Array.isArray(output)||!Array.isArray(source)||source.length!==output.length
     ||!Array.isArray(scenes)||!Array.isArray(offsets)||offsets.length!==scenes.length+1) return [];
  const lines=[];
  for(let n=0;n<output.length;n++){
    const a=output[n],b=source[n],scene=scenes[a?.scene], o=offsets[a?.scene], rate=scene?.tempo??1;
    if(!a || !b || !scene || !Number.isInteger(a.scene)||b.scene!==a.scene || typeof a.text!=='string'
       || !a.text.trim() || a.text!==b.text || ![a.start,a.end,b.start,b.end,o,rate,scene.start,scene.end,offsets[a.scene+1]].every(Number.isFinite)
       || rate<=0 || b.start<scene.start-.00001 || b.end>scene.end+.00001 || b.start>=b.end
       || a.start<o-.00001 || a.end>offsets[a.scene+1]+.00001 || a.start>=a.end
       || a.start<(lines.at(-1)?.end??0)-.00001
       || Math.abs(a.start-o-(b.start-scene.start)/rate)>.00002
       || Math.abs(a.end-o-(b.end-scene.start)/rate)>.00002) return [];
    const prev=lines.at(-1);
    if(prev && prev.scene===a.scene && !/[。！？!?…．.]["'”’）】」』]*$/u.test(prev.text.trimEnd())
       && !prev.text.includes('\n') && !a.text.includes('\n') && a.start-prev.end<.55 && a.end-prev.start<=12){
      prev.text+=(/[\p{Script=Latin}\p{N}]$/u.test(prev.text)&&/^[\p{Script=Latin}\p{N}]/u.test(a.text)?' ':'')+a.text;
      prev.end=a.end;prev.srcEnd=b.end;
    }else lines.push({scene:a.scene,start:a.start,end:a.end,srcStart:b.start,srcEnd:b.end,text:a.text});
  }
  return lines;
}
function lineContext(line,project){
  const duration=project?.info?.duration;
  if(!Number.isFinite(duration)||line.srcStart<0 || line.srcEnd>duration+.00001)return null;
  const start=Math.max(0,line.srcStart-1.5),end=Math.min(duration,line.srcEnd+1.5);
  return {start,end,cues:(project.cues||[]).filter(c=>c.start<end && c.end>start)};
}
function stopLineIfDue(v,ended=false) {
  const h=lineHold;
  if(!h)return false;
  if(h.preview!==activePreview || current?.revision!==h.preview.revision || rendered
     || (h.mode==='source')!==sourceMode || (h.mode==='cut'&&sceneIndex!==h.scene)){
    lineHold=null; v.pause(); return true;
  }
  if(!ended && (v.seeking || v.paused || v.currentTime<h.end))return false;
  lineEndGuard=h;lineHold=null; v.pause(); return true;
}
async function auditionLine(preview,line,context=null){
  if(preview!==activePreview || preview.revision!==current.revision || document.hidden) return;
  const v=$('video');v.pause();
  if(context)showOriginal(context.start);
  else {if(!showingPreview())showPlan(preview.draft);seekPreview({target:{value:line.start}});}
  const h={preview,scene:line.scene,mode:context?'source':'cut',end:context?context.end:line.srcEnd,
    start:context?context.start:line.srcStart};
  lineEndGuard=null;lineHold=h;
  try{await v.play();}catch(e){if(lineHold===h){lineHold=null;throw e;}}
}
async function editSourceCue(id){
  if(!current || $('editTab').disabled || !current.cues.some(c=>c.id===id))return;
  const pid=current.id,revision=current.revision;
  $('video').pause();lineHold=null;
  await $('editTab').onclick();
  if(pid!==current?.id || revision!==current.revision || !$('editor').open)return;
  const index=current.cues.findIndex(c=>c.id===id);
  if(index<0)return;
  $('search').value='';cuePage=Math.floor(index/50);drawCues();
  const field=Array.from($('cueList').querySelectorAll('textarea')).find(el=>el.getAttribute('aria-label')?.endsWith(' '+id));
  if(field){field.focus();field.select();}
}
function drawLineAudit(preview){
  const rows=cutLines(preview), box=$('lineReview'), list=$('lineList');
  list.replaceChildren(); box.hidden=!rows.length;
  rows.forEach((r,n)=>{
    const item=text('li',''),context=lineContext(r,current);
    item.append(text('strong',String(n+1).padStart(2,'0')+' · '+r.text));
    const clocks=text('small',t('line_cut_time')+' '+editRange(r)+' · '+t('原片')+' '+editRange({start:r.srcStart,end:r.srcEnd}));
    const actions=text('div','');actions.className='line-actions';
    const play=text('button',t('line_cut_play'));play.onclick=guarded(()=>auditionLine(preview,r));actions.append(play);
    if(context){
      const raw=text('button',t('line_raw_play'));raw.onclick=guarded(()=>auditionLine(preview,r,context));actions.append(raw);
    }
    item.append(clocks,actions);
    if(context?.cues.length){
      const fold=text('details','');fold.append(text('summary',t('line_source_words')));
      for(const c of context.cues){
        const p=text('p',rangeLabel(c)+' · '+c.text+' '), edit=text('button',t('line_edit_source'));
        edit.onclick=guarded(()=>{if(preview===activePreview && preview.revision===current.revision)return editSourceCue(c.id);});
        p.append(edit);fold.append(p);
      }
      item.append(fold);
    }
    list.append(item);
  });
}
function failedHearingReasons(choice){
  const r=choice?.preselection_review, result=[];
  if(!r||r.passed===true)return result;
  const keys=['keyword_outside_cut','keyword_cue_timing','keyword_mismatch','keyword_uncertain','context_mismatch','audio_unavailable'];
  for(const role of ['opening','claim']){
    const a=r.audio?.anchors?.[role];
    if(a?.passed===false && keys.includes(a.reason))result.push({role,key:'why_'+a.reason});
  }
  return result;
}
function appendNamedContext(box,entry){
  if(entry?.named_context?.version!==1 || !Array.isArray(entry.named_context.items))return;
  for(const hint of entry.named_context.items.slice(0,12)){
    if(typeof hint.term!=='string'||typeof hint.status!=='string')continue;
    box.append(text('small',t('ctx_title')+' · '+hint.term+' · '+t('ctx_'+hint.status)));
  }
}
function appendFailures(box,choice){
  const r=choice.preselection_review;
  if(!r||r.passed===true)return;
  const reasons=failedHearingReasons(choice);
  for(const v of reasons)box.append(text('p',t(v.role==='opening'?'hearing_opening':'evidence_claim')+' · '+t(v.key)));
  for(const a of Object.values(r.audio?.anchors||{}))appendNamedContext(box,a);
  if(!reasons.length && typeof r.reason==='string' && r.reason.trim())box.append(text('p',r.reason));
}
function canRehear(report,job){
  return !!(report?.can_rehear===true && job?.kind==='analyze' && job.status==='completed'
    && job.one_click===true && job.id===latestOneClick()?.id && job.id===report.job_id
    && job.subtitle_sha256===current.subtitle_sha256 && report.hearing_policy===hearingPolicy
    && report.reading?.coverage?.complete===true && report.primary_pick===null
    && report.hearing_summary?.qualified===0);
}
async function startRehear(){
  const report=oneClickResult?.report,last=latestOneClick();
  if(startingOneClick||current.jobs.some(isActive)||!canRehear(report,last))return;
  await beginSelection('/api/projects/'+current.id+'/analysis/'+last.id+'/rehear',{});
}

function drawDetail() {
  if (!detailChoice || !activePreview) return;
  const {choice, rank, legacy, primary, pick, other} = detailChoice;
  $('detailIndex').textContent = `${t('clip_label')} ${String(rank + 1).padStart(2, '0')} · ${t(activePreview.director ? 'director_open' : choice.mode === 'hook_first' ? 'hook_first' : 'source_order')}`;
  const brief = $('primaryBrief');
  brief.replaceChildren(); brief.hidden = !primary;
  if (primary) {
    $('detailIndex').textContent = t('primary_badge') + ' · ' + $('detailIndex').textContent;
    brief.append(text('strong', t('selection_heading')), text('p', choice.selection.reason));
    const heard = pick?.basis === 'whole_transcript_heard_v3';
    const newPick = heard || pick?.basis === 'whole_transcript_editor_v2';
    if (heard) {
      const review = choice.preselection_review;
      brief.append(text('strong',t('hearing_checked')), text('p',review.reason), text('small',t('hearing_scope')));
      for (const [key,label] of [['opening','hearing_opening'],['claim','evidence_claim']]) {
        const entry=review.audio.anchors[key];appendNamedContext(brief,entry);
        const link=text('a',t(label)+' · '+editRange(entry)+' ↗');
        link.href=editorHref(current.id)+'?t='+entry.start;
        brief.append(link);
      }
    }
    if (newPick && detailChoice.editingRequest?.text)
      brief.append(text('p', t('editing_brief') + ' · ' + detailChoice.editingRequest.text));
    const comparison = {model:'final_comparison_edits', only_eligible:newPick ? 'editor_only_choice' : 'final_comparison_only'};
    brief.append(text('p', t(comparison[pick?.final_comparison] || (newPick ? 'editor_topic_order' : 'final_comparison_topic_order'))));
    if (newPick && pick.final_comparison === 'model' && detailChoice.finalReason)
      brief.append(text('p', detailChoice.finalReason));
    if (newPick && choice.opening_review?.selected === choice.mode) {
      const {method, reason} = choice.opening_review;
      const labels = {compared:'opening_compared', no_safe_move:'opening_no_safe_move', comparison_unavailable:'opening_comparison_unavailable'};
      if (method==='no_safe_move' && choice.mode==='source_order' && typeof reason==='string' && reason.trim()
          && (choice.stable_passage?.version===1 || choice.opening_review.recovery==='moved_opening_unconfirmed'))
        brief.append(text('p',reason));
      else if (Object.hasOwn(labels, method))
        brief.append(text('p', t(labels[method]) + (method === 'compared' && reason ? ' · ' + reason : '')));
    }
    if (choice.selection.payoff) brief.append(text('p', t('selection_payoff') + ' · ' + choice.selection.payoff));
    for (const key of ['claim','support','closing']) {
      const unit = choice.selection.evidence?.[key];
      if (!unit?.quote) continue;
      const line = text('p','');
      line.append(text('strong', t('evidence_' + key) + ' · ' + rangeLabel(unit) + '　'), text('span', unit.quote));
      brief.append(line);
    }
    if (other?.selection?.reason) {
      const compare = document.createElement('details');
      compare.append(text('summary', t('comparison_other')),
        text('p', other.title + ' · ' + t(other.mode === 'hook_first' ? 'hook_first' : 'source_order') + ' · ' + other.selection.reason));
      // Only show concrete rubric differences. A peer may be equally strong on every axis.
      for (const key of ['evidence', 'payoff', 'independence', 'relevance', 'novelty']) {
        const a = choice.selection.criteria?.[key], b = other.selection.criteria?.[key];
        if (!Number.isInteger(a) || !Number.isInteger(b) || a <= b) continue;
        compare.append(text('p', t('criterion_' + key) + ' · ' + choice.title + ' ' + a + '/2 · ' + other.title + ' ' + b + '/2'));
        break;
      }
      brief.append(compare);
    }
  }
  if(activePreview.feedback)$('detailIndex').textContent=t('fb_current')+' · '+$('detailIndex').textContent;
  if(detailChoice.reheard)$('detailIndex').textContent+=' · '+t('line_rehear_scope');
  $('detailTitle').textContent = choice.title;
  $('detailMeta').textContent = `${current.name} · ${t('source_range')} ${rangeLabel(choice)} · ${t('preview_length')} ${clockLabel(activePreview.track.duration)}`;
  // Browser history/sync must not receive the local candidate or source name.
  document.title = t('预览') + ' · AutoClip';
  drawLineAudit(activePreview);
  drawEvidence(choice, legacy);
  const order = $('clipTimeline'); order.replaceChildren();
  for (const [i, scene] of activePreview.draft.scenes.entries()) {
    const role = choice.scenes?.[i]?.role;
    const line = text('li', `${t('role_' + (role === 'hook' || role === 'close' && i === activePreview.draft.scenes.length - 1 ? role : 'body'))} · ${editRange(scene)}`);
    if(activePreview.feedback)line.textContent=String(i+1)+' · '+editRange(scene)+' · '+String(scene.tempo||1)+'×';
    if(activePreview.director) line.textContent = t('director_'+scene.label)+' · '+editRange(scene)+' · '+String(scene.tempo || 1)+'×';
    const words = activePreview.track.source.filter(c => c.scene === i).map(c => c.text).join(' ');
    if (words) line.append(text('p', words));
    order.append(line);
  }
  const notes = $('cutAudit'); notes.replaceChildren();if(!activePreview.feedback)appendFailures(notes,choice);
  if (activePreview.term_audit) {
    const audit=activePreview.term_audit, section=text('section','');
    section.append(text('strong',t('term_audit')));
    section.append(text('p',audit.status==='checked' ? (audit.changed ? t('term_applied')+' '+audit.changed : t('term_none')) : t('term_unavailable')));
    for (const row of (audit.sample||[]).slice(0,8)) {
      const change=text('p',clockLabel(row.start)+' · '+row.before+' → '+row.after+' ');
      const listen=text('button','▶');
      listen.setAttribute('aria-label',t('原片'));
      listen.onclick=()=>{ showOriginal(Math.max(0,row.start-.18));auditionEnd=row.end+.25;$('video').play().catch(fail); };
      change.append(listen);section.append(change);
    }
    notes.append(section);
  }
  if (activePreview.director || activePreview.relisten?.length) {
    const info=text('section',''); info.append(text('h3',t('director_listen')));
    for(const n of activePreview.relisten || []) {
      const row=text('p',clockLabel(n.start)+' · '+n.before+(n.after?' → '+n.after:''));
      const listen=text('button','▶'); listen.setAttribute('aria-label',t('原片'));listen.onclick=()=>{showOriginal(Math.max(0,n.start-.18));auditionEnd=n.end+.25;$('video').play().catch(fail);};
      row.append(listen);
      const edit=text('button',t('字幕'));edit.onclick=async()=>{
        $('video').pause();await $('editTab').onclick();
        const cue=current.cues.find(c=>c.id===n.cue);
        if(!cue || !$('editor').open)return;
        $('search').value=cue.text;cuePage=0;drawCues();
        const field=Array.from($('cueList').querySelectorAll('textarea')).find(el=>el.getAttribute('aria-label')?.endsWith(' '+cue.id));
        if(field){field.focus();field.select();}
      };row.append(edit);info.append(row);
    }
    info.append(text('small',t('director_listen_help')));notes.append(info);
    if (activePreview.director) return;
  }
  if (activePreview.feedback) return; // Source-selection audits are not measurements of this alternative.
  if (choice.second_pass?.passed) notes.append(text('strong', t('second_pass')+' · '+t('pauses')+' '+choice.second_pass.pause+' · '+t('omit_filler')+' '+choice.second_pass.filler));
  const pauses = choice.removed_silence || [], omissions = choice.dropped || [];
  notes.append(text('p', `${t('pauses')} ${pauses.length} · ${t('omissions')} ${omissions.length}`));
  for (const cut of pauses) notes.append(text('p', `${t('pauses')} · ${editRange(cut)}`));
  const indexes = new Map(current.cues.map((cue, i) => [cue.id, i]));
  for (const cut of omissions) {
    const a = indexes.get(cut.first), b = indexes.get(cut.last);
    const words = a !== undefined && b !== undefined ? current.cues.slice(a, b + 1).map(c => c.text).join(' ') : '';
    const reason = ['filler', 'repetition', 'digression'].includes(cut.reason) ? t('omit_' + cut.reason) : t('omissions');
    const el = document.createElement('div'); el.append(text('strong', `${reason} · ${editRange(cut)}`));
    if (words) el.append(text('p', words));
    notes.append(el);
  }
  if (choice.editorial_review === 'passed') notes.append(text('p', t('editorial_review_passed')));
  if (choice.warnings?.length) notes.append(text('p', t('review_context')));
}
async function loadDetail(jobId, chapterId) {
  const request = {}, load = projectLoad;
  previewRequest = request;
  const {id: pid, subtitle_sha256: subtitleHash, revision} = current;
  const keep = () => previewRequest === request && projectLoad === load;
  try {
    const {analysis} = await api(`/api/projects/${pid}/analysis?job_id=${jobId}`, null, 'GET');
    if (!keep()) return;
    if (analysis?.job_id !== jobId || !Array.isArray(analysis.previewable)) throw new Error('revision_conflict');
    const choices = reportChoices(analysis);
    const rank = choices.findIndex(c => c.id === chapterId);
    if (rank < 0) throw new Error('revision_conflict');
    const sentence = params.get('sentence') === '1';
    const comparison = params.get('composition') === '1';
    if (sentence && (comparison || params.get('director')==='1')) throw new Error('revision_conflict');
    const query = sentence ? '?sentence=true' : comparison ? '?composition=true' : params.get('director')==='1' ? '?director=true' : '';
    const fb=params.getAll('feedback');
    if(fb.length && (fb.length!==1||!/^[a-f0-9]{32}$/.test(fb[0])||query))throw new Error('revision_conflict');
    const url='/api/projects/'+pid+'/analysis/'+jobId+'/candidates/'+encodeURIComponent(chapterId);
    const preview = await api(fb.length ? url+'/feedback/'+fb[0]+'/preview' : url+'/preview'+query, null, 'GET');
    if(fb.length && preview.feedback?.id!==fb[0])throw new Error('revision_conflict');
    if ((sentence && preview.composition?.whole_sentence !== true) || (comparison && !preview.composition)) throw new Error('revision_conflict');
    if (!keep()) return;
    if (current.revision !== revision || current.subtitle_sha256 !== subtitleHash || preview.revision !== revision
        || preview.job_id !== jobId || preview.chapter_id !== chapterId) throw new Error('revision_conflict');
    const timing = preview.track.scene_offsets;
    if (!Array.isArray(timing) || timing.length !== preview.draft.scenes.length + 1 || timing[0] !== 0 ||
        !timing.every((t, i) => Number.isFinite(t) && (!i || t > timing[i-1])) ||
        !Array.isArray(preview.track.output)) throw new Error('revision_conflict');
    activePreview = {...preview, timing};
    $('auditionWarning').hidden=preview.preview_status!=='unverified';
    const pick = primaryPick(analysis), choice = choices[rank];
    const primary = !preview.director && !preview.feedback && pick?.chapter_id === chapterId;
    detailChoice = {choice, rank, legacy: analysis.analysis_version === 'editorial_v1', primary, pick,
      reheard:!!analysis.reheard_from,editingRequest: analysis.editing_request, finalReason: pick?.final_comparison === 'model' ? analysis.final_review?.reason : null,
      other: primary ? choices.find(c => c.id !== chapterId && c.selection?.reason
        && (!hearingRequired(analysis) || heardInContext(analysis,c))) : null};
    $('detailStatus').textContent = '';
    $('detailContent').hidden = $('clipStudio').hidden = $('clipAudit').hidden = $('previewDisclaimer').hidden = false;
    $('detailAdjust').hidden=!!preview.composition || !!preview.director;
    $('feedbackBox').hidden=!!preview.composition || !!preview.director || !heardInContext(analysis,choice);
    if(!$('feedbackBox').hidden)syncFeedback(true).catch(fail);
    drawDetail(); showPlan(activePreview.draft);
    if (params.get('play') === '1' && !document.hidden) {
      $('stage').scrollIntoView({block:'center'});
      $('video').play().catch(() => $('play').focus({preventScroll:true}));
    }
  } catch (error) {
    if (keep()) throw error.message === 'not_found' ? new Error('revision_conflict') : error;
  } finally {
    if (keep()) { previewRequest = null; updatePreviewControls(); }
  }
}
async function loadOneClickResult(job) {
  const request = {};
  oneClickRequest = request;
  const pid = current.id, subtitleHash = current.subtitle_sha256;
  const stillCurrent = () => oneClickRequest === request && current?.id === pid
    && current.subtitle_sha256 === subtitleHash && latestOneClick()?.id === job.id && (!runPin || matchingRun(current)?.id===job.id);
  try {
    const {analysis} = await api(`/api/projects/${pid}/analysis?job_id=${job.id}`, null, 'GET');
    if (!stillCurrent()) return;
    if (analysis?.job_id !== job.id || !Array.isArray(analysis.previewable)) throw new Error('not_found');
    oneClickResult = {jobId: job.id, choices: reportChoices(analysis), report: analysis};
    const pick=primaryPick(analysis),next = (!hasChanges()&&!$('editor').open)?nextPickHref(job.id,pick):null;
    if(!pick && requestedPick?.project===pid)rememberPick(null);
    if (next) window.location.assign(next);
  } catch (error) {
    if (stillCurrent()) oneClickResult = {jobId: job.id, error: error.message};
  } finally {
    if (oneClickRequest === request) {
      oneClickRequest = null; drawCandidateChoices(); updateOneClick(current.jobs.find(isActive));
    }
  }
}
function updateOneClick(active) {
  if (activePreview && activePreview.revision !== current.revision) clearPreview();
  if (!overviewRoute) { updatePreviewControls(); return; }
  const last = latestOneClick();
  if(runPin&&!matchingRun(current)){
    requestedPick=null;oneClickRequest=null;oneClickResult=null;drawCandidateChoices();
    $('oneClickStatus').textContent=t('unified_stale_run');$('rehear').hidden=true;
    $('oneClick').disabled=startingOneClick||!!active;$('oneClickBrief').readOnly=$('oneClick').disabled;return;
  }
  $('oneClick').disabled = startingOneClick || !!active && (active.one_click === true || active.kind !== 'transcribe');
  $('oneClickBrief').readOnly = $('oneClick').disabled;
  if (oneClickResult && (oneClickResult.jobId !== last?.id || last.subtitle_sha256 !== current.subtitle_sha256)) {
    oneClickResult = null; drawCandidateChoices();
  }
  let status = '';
  if (startingOneClick) status = t('加载中');
  else if (last?.one_click_error || last?.error) status = friendly(last.one_click_error || last.error);
  else if (isActive(last)) status = last.kind === 'transcribe' ? transcriptionProgress(last.progress) : analysisProgress(last.progress);
  else if (last?.kind === 'analyze' && last.status === 'completed') {
    if (last.subtitle_sha256 !== current.subtitle_sha256) status = t('one_click_stale');
    else if (oneClickResult?.jobId === last.id) {
      const {error, report, choices} = oneClickResult;
      if (error) status = friendly(error);
      else if (report.analysis_version === 'editorial_v1') status = t('legacy_notice');
      else if (report.reading?.coverage?.complete !== true) status = t('reading_incomplete_notice');
      else if (selectionUnverified(report)) status = t('selection_unverified');
      else if (hearingRequired(report) && !primaryPick(report)) status = t(report.hearing_summary?.qualified === 0 ? 'hearing_no_pick' : 'hearing_unresolved_rank');
      else if (Object.hasOwn(report, 'primary_pick') && !primaryPick(report) && choices.length) status = t(report.editing_request?.version === 1 ? 'editor_no_pick' : 'no_primary_pick');
      else status = t(choices.length ? 'one_click_ready' : 'no_usable_clips');
    } else {
      status = t('加载中');
      if (!oneClickRequest) loadOneClickResult(last);
    }
  }
  const rehear=$('rehear'); rehear.hidden=!canRehear(oneClickResult?.report,last);
  rehear.disabled=startingOneClick || !!active;
  const reused=last?.rehear_from && (isActive(last) || oneClickResult?.report?.reheard_from===last.rehear_from);
  if(reused) status=t('line_rehear_scope')+' '+status;
  const runningModel=pipelineName(last);
  if(runningModel && status)status=runningModel+' · '+status;
  if ($('oneClickStatus').textContent !== status) $('oneClickStatus').textContent = status;
  updatePreviewControls();
}
async function startOneClick() {
  if (startingOneClick || $('oneClick').disabled) return;
  releaseRunPin();await beginSelection('/api/projects/'+current.id+'/one-click?fresh_v3=true',{brief:$('oneClickBrief').value.trim()});
}
async function beginSelection(url,payload){
  const pid = current.id, load = projectLoad;
  $('error').textContent = '';
  startingOneClick = true; updateOneClick(current.jobs.find(isActive));
  try {
    const {job,project_id:working} = await api(url,payload);
    if (projectLoad !== load) return;
    if(working!==undefined && working!==pid){
      if(!/^[a-f0-9]{32}$/.test(working) || !/^[a-f0-9]{32}$/.test(job?.id||''))throw new Error('revision_conflict');
      briefDrafts.set(working,$('oneClickBrief').value);
      const projects=await listProjects();if(projectLoad!==load)return;
      if(!projects.some(p=>p.id===working))throw new Error('revision_conflict');
      $('projects').value=working;await loadProject(working,job.id);return;
    }
    rememberPick(job?.id ? {project:pid, job:job.id} : null);
    oneClickRequest = null; oneClickResult = null; clearPreview(); drawCandidateChoices();
    const fresh = await api(`/api/projects/${pid}`, null, 'GET');
    if (projectLoad === load) current = fresh;
  } finally {
    if (projectLoad === load) { startingOneClick = false; updateJobs(); }
  }
}
function seekPreview(e) {
  lineEndGuard=null;lineHold=null;
  if (!showingPreview()) return;
  const { timing, draft } = activePreview, at = Number(e.target.value), v = $('video');
  sceneIndex = Math.min(draft.scenes.length - 1, timing.findLastIndex(offset => offset <= at));
  previewEnded = at >= timing.at(-1);
  if (previewEnded) v.pause();
  const scene = draft.scenes[sceneIndex];
  seekSourceFrame(Math.min(scene.end, scene.start + (at-timing[sceneIndex])*(scene.tempo||1)));
  updateCaption();
}
function drawChapters() {
  $('chapters').replaceChildren();
  if (!chapterState) return;
  const {chapters, failed_windows: failed, window_count: windows, recommended} = chapterState;
  $('smartStatus').textContent = `${chapters.length ? t('review_topics') + ' · ' + chapters.length : t('empty_topics')}${failed ? ` · ${t('partial_windows')} ${failed}/${windows}` : ''}`;
  const rows = new Map(current.cues.map((c, i) => [c.id, i]));
  for (const chapter of chapters) {
    const card = document.createElement('details'); card.className = 'chapter';
    const label = chapter.mode === 'hook_first' ? t('hook_first') : t('source_order');
    const picks = chapter.id === recommended ? ` · ${t('recommended_topic')}` : '';
    card.append(text('summary', `${chapter.id} · ${chapter.title} · ${clockLabel(chapter.start)}–${clockLabel(chapter.end)} · ${label}${picks}`));
    card.append(text('p', `${chapter.seconds.toFixed(1)} s · ${chapter.scenes.length} ${t('cuts')} · ${t('pauses')} ${chapter.removed_silence.length} · ${t('omissions')} ${chapter.dropped.length}`));
    if (chapter.editorial_review === 'passed') card.append(text('p', t('editorial_review_passed')));
    else if (chapter.editorial_review === 'needs_review') card.append(text('p', t('editorial_review_needed')));
    if (chapter.warnings.length) card.append(text('p', t('review_context')));
    const list = document.createElement('ol');
    for (const [i, scene] of chapter.scenes.entries()) {
      const role = scene.role === 'close' && i !== chapter.scenes.length - 1 ? 'body' : scene.role;
      const item = text('li', `${t('role_' + role)} · ${time(scene.start)} → ${time(scene.end)} s`);
      item.append(text('p', current.cues.slice(rows.get(scene.first), rows.get(scene.last)+1).map(c => c.text).join(' ')));
      list.append(item);
    }
    card.append(list);
    const removed = [...chapter.dropped, ...chapter.removed_silence];
    if (removed.length) {
      const detail = document.createElement('details');
      detail.append(text('summary', t('omissions')));
      for (const range of removed) {
        const reason = ['filler','repetition','digression'].includes(range.reason) ? `${t('omit_' + range.reason)} · ` : '';
        detail.append(text('p', `${time(range.start)} → ${time(range.end)} s · ` + (range.first ?
          reason + current.cues.slice(rows.get(range.first), rows.get(range.last)+1).map(c => c.text).join(' ') : t('pauses'))));
      }
      card.append(detail);
    }
    const use = text('button', t('use_topic'));
    use.disabled = current.jobs.some(j => ['queued','running'].includes(j.status));
    use.onclick = guarded(async () => {
      if (!mayLeave()) return;
      clearPreview();
      localDraft.scenes = chapter.scenes.map(({id, start, end, role}, i) => ({
        id, start, end, label: `smart-${role === 'close' && i !== chapter.scenes.length - 1 ? 'body' : role}`
      }));
      $('video').pause(); changed(); drawScenes(); await savePlan();
      $('video').scrollIntoView({block: 'center'}); await playDraft();
    });
    card.append(use); $('chapters').append(card);
  }
}
async function refreshChapters() {
  const project = current.id;
  const job = [...current.jobs].reverse().find(j => j.kind === 'analyze' && j.status === 'completed'
    && j.subtitle_sha256 === current.subtitle_sha256);
  if (!job) {
    if (chapterKey) { chapterKey = null; chapterState = null; $('chapters').replaceChildren(); $('smartStatus').textContent = ''; }
    return;
  }
  if (chapterKey === job.id) return;
  const result = await api(`/api/projects/${project}/analysis?job_id=${job.id}`, null, 'GET');
  if (current?.id !== project || current?.subtitle_sha256 !== job.subtitle_sha256) return;
  chapterKey = job.id; chapterState = result.analysis; drawChapters();
}
async function playDraft() {
  lineHold=null;lineEndGuard=null;auditionEnd=null;
  const video = $('video');
  if (activePreview) {
    if (activePreview.revision !== current.revision) { clearPreview(); throw new Error('revision_conflict'); }
    if (showingPreview() && !video.paused) { video.pause(); return; }
    if (!showingPreview() || previewEnded || video.ended) showPlan(activePreview.draft);
  } else {
    if(candidateEdit?.seed && !seedTrack())throw new Error('unified_save_cut');
    if (!candidateEdit?.seed && (dirty || !current.track)) await savePlan();
    showPlan(localDraft);
  }
  await video.play();
}
function transcriptionProgress(progress){
  const d=progress?.done,n=progress?.total;
  return t('one_click_asr')+(Number.isSafeInteger(n)&&n>0&&Number.isSafeInteger(d)&&d>=0&&d<=n?' · '+d+'/'+n:'');
}
function analysisProgress(progress) {
  const phases = {proofread:'proof_running',hearing:'hearing_progress',hearing_context:'hearing_context_progress',polish:'second_progress',read:'analysis_read', synthesis:'analysis_synthesis', screen:'analysis_screen', compare:'analysis_compare', body_review:'analysis_body_review',
    audio:'analysis_audio', scan:'analysis_topics', topics:'analysis_topics', body:'analysis_body', hook:'analysis_hook', review:'analysis_review'};
  const phase = Object.hasOwn(phases, progress?.phase) ? phases[progress.phase] : 'analysis_running';
  const hasCount = Number.isInteger(progress?.done) && Number.isInteger(progress?.total) && progress.total > 0;
  return `${t(phase)}${hasCount ? ` · ${progress.done}/${progress.total}` : ''}`;
}
// Actual locally executed revisions of an immutable, reviewed cut. No automatic save/export.
let feedbackTicket=0, feedbackKey='', feedbackSending=false;
function feedbackPath(){
  return '/api/projects/'+current.id+'/analysis/'+detailRoute[2]+'/candidates/'+encodeURIComponent(detailRoute[3])+'/feedback';
}
function feedbackError(code){
  if(code==='feedback_no_change')return t('fb_nochange');
  if(code==='feedback_unsupported'||code==='feedback_too_many_cuts'||code==='feedback_limit')return t('fb_unsupported')+' · '+code;
  return friendly(code);
}
async function syncFeedback(force=false){
  if(!detailRoute||!current||!activePreview||$('feedbackBox').hidden)return;
  const job=detailRoute[2],cid=detailRoute[3],pid=current.id,rev=current.revision,preview=activePreview;
  const hasActive=current.jobs.some(isActive);
  $('feedbackSend').disabled=hasActive||feedbackSending||!$('feedbackWords').value.trim()||hasChanges();
  const key=[pid,job,cid,rev,...current.jobs.filter(j=>j.kind==='feedback').map(j=>j.id+':'+j.status)].join('|');
  if(!force&&feedbackKey===key)return;
  const ticket=++feedbackTicket;feedbackKey=key;
  try{
    const result=await api(feedbackPath(),null,'GET');
    if(ticket!==feedbackTicket || current?.id!==pid || preview!==activePreview || result.revision!==current.revision)return;
    const links=$('feedbackVersions');links.replaceChildren();const base=candidateHref(pid,job,cid);
    function link(label,path){const a=text('a',label);a.setAttribute('href',path);a.onclick=e=>{if(!mayLeave())e.preventDefault();};links.append(a);}
    const board=params.get('board')==='1';
    if(preview.feedback)link(t('fb_original'),base+(board?'?board=1':''));
    let status=preview.feedback?t('fb_current')+' · '+preview.feedback.skills.map(k=>t('fb_'+k)).join(' / '):'';
    const all=result.versions.filter(v=>/^[0-9a-f]{32}$/.test(v.id));let count=all.filter(v=>v.status==='completed').length;
    for(const v of all){
      if(v.status==='completed'){
        const label=t('fb_version')+' '+count--+' · '+v.skills.map(k=>t('fb_'+k)).join(' / ')+' · '+Number(v.seconds_before).toFixed(1)+' s → '+Number(v.seconds_after).toFixed(1)+' s';
        if(v.id!==preview.feedback?.id)link(label,base+'?feedback='+v.id+(board?'&board=1':''));
        else links.append(text('strong',label));
      }else if(v===all[0])status=(status?status+' · ':'')+(isActive(v)?t('fb_processing'):feedbackError(v.error||v.status));
    }
    $('feedbackStatus').textContent=status;
  }catch(e){if(ticket===feedbackTicket){feedbackKey='';$('feedbackStatus').textContent=feedbackError(e.message);}}
}
async function submitFeedback(){
  if(feedbackSending || !detailRoute || !activePreview || $('feedbackBox').hidden || $('feedbackSend').disabled)return;
  const pid=current.id,revision=current.revision,instruction=$('feedbackWords').value.trim(),parent=activePreview.feedback?.id;
  if(!instruction || hasChanges())return;
  feedbackSending=true;$('feedbackSend').disabled=true;
  try{
    const load=projectLoad,preview=activePreview;
    const {job}=await api(feedbackPath(),{revision,instruction,...(parent?{parent}:{})});
    if(current?.id!==pid || current.revision!==revision)return;
    if(!job?.id)throw new Error('revision_conflict');
    $('feedbackWords').value='';$('feedbackStatus').textContent=t('fb_processing');
    feedbackKey='';
    // An idle detail page does not poll. Adopt the actual job snapshot to start its bounded watch.
    const fresh=await api('/api/projects/'+pid,null,'GET');
    if(projectLoad!==load || current?.id!==pid || activePreview!==preview || fresh.revision!==revision)return;
    current=fresh;updateJobs();await syncFeedback(true);
  }catch(e){$('feedbackStatus').textContent=feedbackError(e.message);}
  finally{feedbackSending=false;if(current?.id===pid)syncFeedback().catch(fail);}
}
function updateJobs() {
  if(detailRoute)syncFeedback().catch(fail);
  const active = current.jobs.find(isActive);
  $('settings').disabled = !!active || !current.cues.length;
  $('cancel').hidden = !active; $('retry').hidden = !!active || current.cues.length > 0;
  $('status').textContent = dirty ? t('有修改未保存 · 本机暂存') : active ? `${t(active.kind === 'render' ? '正在渲染' : active.kind === 'analyze' ? 'analysis_running' : active.kind==='feedback' ? 'fb_processing' : '字幕')}…` : (current.jobs.at(-1)?.error ? friendly(current.jobs.at(-1).error) : t('完成'));
  updateOneClick(active);
  if($('editor').open){syncProof().catch(fail);syncCtx().catch(fail);}
  $('editTab').hidden = false;
  $('editTab').disabled = !current.cues.length || !!active && !['proofread','term_context'].includes(active.kind);
  $('analyze').disabled = !current.cues.length || !!active;
  if (active?.kind === 'analyze') {
    $('smartStatus').textContent = analysisProgress(active.progress);
  } else if (manualRoute) {
    refreshChapters().catch(fail);
    const last = current.jobs.at(-1);
    if (last?.kind === 'analyze' && last.error) $('smartStatus').textContent = friendly(last.error);
  }
  for (const button of $('chapters').querySelectorAll('button')) button.disabled = !!active;
  const viewing = (manualRoute ? current.jobs : current.jobs.filter(j => detailRenderIds.has(j.id))).at(-1);
  const viewerActive = isActive(viewing), viewerError = viewing?.error;
  $('viewerJob').hidden = !viewerActive && !viewerError;
  $('cancelViewerJob').hidden = !viewerActive;
  $('viewerJobStatus').textContent = viewerActive
    ? `${t(viewing.kind === 'render' ? '正在渲染' : 'analysis_running')}…`
    : viewerError ? friendly(viewerError) : '';
  $('exports').replaceChildren();
  for (const job of current.jobs.filter(j => j.kind === 'render' && j.status === 'completed' && (manualRoute || detailRenderIds.has(j.id)))) {
    const group = document.createElement('div');
    const b = text('button', t('播放成片')); b.onclick = () => { lineHold=null;lineEndGuard=null;auditionEnd=null;rendered = true; sourceMode = false; $('video').src = `/api/projects/${current.id}/jobs/${job.id}/video`; updateTrack(); $('video').play().catch(fail); }; group.append(b);
    for (const [kind, label] of [['video', 'MP4'], ['subtitles', 'SRT'], ['plan', 'JSON']]) {
      const link = text('a', `${t('下载')} ${label}`); link.href = `/api/projects/${current.id}/jobs/${job.id}/${kind}`; link.download = kind === 'video' ? 'autoclip-captioned.mp4' : kind === 'subtitles' ? 'captions.srt' : 'plan.json'; group.append(link);
    }
    $('exports').prepend(group);
  }
  clearTimeout(pollTimer);
  if (active) pollTimer = setTimeout(async () => {
    const load = projectLoad, observed = current;
    try {
      const id = current.id;
      const fresh = await api(`/api/projects/${id}`, null, 'GET');
      if (projectLoad !== load || current !== observed) return;
      const draftChanged = current.revision !== fresh.revision;
      current = fresh;
      if (draftChanged && !hasChanges()) resetDraftFields();
      updateJobs(); updateTrack();
    }
    catch (e) { if (projectLoad === load) fail(e); }
  }, 1000);
}
async function importFile(file) {
  if (!file || !overviewRoute || !mayLeave()) return;
  releaseRunPin();
  $('error').textContent = ''; $('status').textContent = t('加载中');
  const body = new FormData(); body.append('video', file);
  try { const data = await api('/api/import', body); await listProjects(data.id); await loadProject(data.id); }
  catch (e) { fail(e); $('status').textContent = t('失败'); }
}
// Suggestions are session-local. Edits only ever target a new project via the selected IDs.
let proofPin=null, proofState=null, proofLoading=null, proofWrite=null, proofSelectionDirty=false, proofListen=0;
let proofModelTicket=0,proofLargeState='';
function closeProofModels(){
  ++proofModelTicket;proofLargeState='';$('proofLarge').checked=false;$('proofLarge').disabled=true;
  $('proofModelDetails').open=false;$('proofModelStatus').textContent='';
}
async function proofModelDisclosure(){
  const ticket=++proofModelTicket,pid=current?.id;
  proofLargeState='';$('proofLarge').checked=false;$('proofLarge').disabled=true;$('proofModelStatus').textContent='';
  if(!pid || !$('editor').open || !$('proofModelDetails').open)return;
  const valid=()=>ticket===proofModelTicket && current?.id===pid && $('editor').open && $('proofModelDetails').open;
  $('proofModelStatus').textContent=t('加载中');
  try{
    const result=await api('/api/proofread/models',null,'GET');
    if(!valid())return;
    const matches=Array.isArray(result?.models)?result.models.filter(m=>m?.name==='large-v3'):[];
    const value=matches.length===1?matches[0].state:'';
    proofLargeState=value==='present_unverified'||value==='not_prepared'?value:'unconfirmed';
  }catch{if(!valid())return;proofLargeState='unconfirmed';}
  updateProofControls();
}
function proofUsedName(record,job){
  // An older local proof without either field predates model selection and used small.
  const actual=record.model_name===undefined && job.proof_model===undefined?'small':record.model_name;
  const target=job.proof_model===undefined?'small':job.proof_model;
  return (actual==='small'||actual==='large-v3') && target===actual?'Whisper '+actual:'';
}
const proofKey=(project,job)=>JSON.stringify([project.id,project.revision,project.subtitle_sha256,job.id]);
function proofCarrier(j){return j.kind==='proofread' || (j.kind==='analyze' && j.one_click===true && !j.rehear_from &&
  j.status==='completed' && j.hearing_policy==='opening_claim_v1' && /^[a-f0-9]{64}$/.test(j.source_proof_checksum??''));}
function latestProof(project){return project?.jobs.findLast(j=>proofCarrier(j) && (isActive(j) || j.status!=='completed' && !j.subtitle_sha256 || j.subtitle_sha256===project.subtitle_sha256));}
// A review link names one completed job, not "whichever report happens to exist now".
// No cloud, writes, job creation or fallback to a neighbouring project from this path.
function exactProofJob(pid,jid){
  if(current?.id!==pid || !/^[a-f0-9]{32}$/.test(jid))return null;
  const latest=current.jobs.findLast(proofCarrier);
  return latest?.id===jid && latest.status==='completed' && !!latest.subtitle_sha256 &&
    latest.subtitle_sha256===current.subtitle_sha256 ? latest : null;
}
function currentProofPin(){
  if(!proofPin)return true;
  const j=exactProofJob(proofPin.pid,proofPin.jid);
  return !!j && proofKey(current,j)===proofPin.key;
}
function releaseProofLink(){
  proofPin=null;
  if(manualRoute && params.has('proofread')){
    params.delete('proofread');
    const query=params.toString();
    window.history.replaceState(null,'',editorHref(manualRoute[1])+(query?'?'+query:''));
  }
}
async function openProofLink(ids){
  if(!ids?.length)return;
  const pid=manualRoute?.[1],jid=ids.length===1?ids[0]:'', j=pid && exactProofJob(pid,jid);
  if(!j){$('error').textContent=t('proof_link_unavailable');return;}
  const pin={pid,jid,key:proofKey(current,j)}, load=projectLoad;proofPin=pin;
  try{
    const data=await api('/api/projects/'+pid+'/proofread/'+jid,null,'GET');
    if(proofPin!==pin || projectLoad!==load)return;
    const state=currentProofPin() && checkProof(data,current);
    if(!state || $('editTab').disabled)throw new Error('revision_conflict');
    proofState={...state,key:pin.key,jobId:jid};$('proofPanel').open=true;
    await $('editTab').onclick();
    if(proofPin===pin && currentProofPin() && $('editor').open){
      drawProofRows();$('proofPanel').scrollIntoView?.({block:'start'});
      $('proofPanel').querySelector?.('summary')?.focus({preventScroll:true});
    }
  }catch{
    if(proofPin===pin && projectLoad===load){proofPin=null;clearProof();$('error').textContent=t('proof_link_unavailable');}
  }
}

function checkProof(data,project){
  if(!data || data.revision!==project.revision || !Array.isArray(data.rows) || data.rows.length>25000
    || !Number.isSafeInteger(data.total)||data.total<data.rows.length||!Array.isArray(project.cues))return null;
  const cues=new Map(project.cues.map(c=>[c.id,c])),seen=new Set(),selected=new Set();let review=0;
  for(const r of data.rows){
    const c=cues.get(r?.id);
    if(!c||seen.has(r.id)||!['safe','review'].includes(r.kind)||r.before!==c.text||typeof r.after!=='string'
       || !r.after.trim()||r.after===r.before||r.start!==c.start||r.end!==c.end
       || !Number.isFinite(r.start)||!Number.isFinite(r.end)||r.start<0||r.start>=r.end||r.end>project.info.duration+.00001)return null;
    seen.add(r.id);if(r.kind==='safe')selected.add(r.id);else review++;
  }
  return selected.size===data.suggested_count && review===data.review_count ? {data,selected,page:0}:null;
}
function clearProof(){proofState=null;proofLoading=null;proofSelectionDirty=false;stopProofAudio();}
function stopProofAudio(){
  proofListen++;const a=$('proofAudio'); a?.pause?.();
  if(a){a.onloadedmetadata=null;a.ontimeupdate=null;a.onended=null;}
}
function auditionProofRow(row,state){
  if(!current || state!==proofState || !$('editor').open || document.hidden)return;
  stopProofAudio();ctxStopAudio();$('video').pause();
  const a=$('proofAudio'), ticket=proofListen,path='/api/projects/'+current.id+'/source';
  const start=Math.max(0,row.start-.2),end=Math.min(current.info.duration,row.end+.3);
  const valid=()=>ticket===proofListen && state===proofState && $('editor').open && !document.hidden;
  const play=()=>{if(!valid())return; a.currentTime=start;a.play().catch(e=>{if(valid())$('editorError').textContent=friendly(e.message);});};
  a.ontimeupdate=()=>{if(!valid() || (!a.seeking && a.currentTime>=end))stopProofAudio();};
  a.onended=()=>stopProofAudio();
  if(a.getAttribute('src')!==path){a.onloadedmetadata=play;a.preload='metadata';a.src=path;a.load();}
  else if(a.readyState>=1)play();else a.onloadedmetadata=play;
}
function drawProofRows(){
  const list=$('proofRows'),state=proofState;list.replaceChildren();
  if(!state?.data)return;
  const n=state.page*24;
  for(const row of state.data.rows.slice(n,n+24)){
    const li=text('li',''),label=text('label',''),chk=document.createElement('input');chk.type='checkbox';
    chk.checked=state.selected.has(row.id);chk.disabled=!!proofWrite;
    chk.onchange=()=>{if(state!==proofState || proofWrite)return;
      if(chk.checked)state.selected.add(row.id);else state.selected.delete(row.id);
      proofSelectionDirty=true;updateProofControls();};
    label.append(chk,text('span',t(row.kind==='safe'?'proof_safe':'proof_review')+' · '+rangeLabel(row)));
    const words=text('p',row.before+' → '+row.after), play=text('button',t('原片')+' ▶');
    play.onclick=()=>auditionProofRow(row,state);li.append(label,words,play);list.append(li);
  }
  updateProofControls();
}
function proofCoverageLine(d){
  const counts=[d.total,d.no_replacement_count,d.matched_current_count,d.protected_manual_count,d.suggested_count,d.review_count];
  if(!counts.every(n=>Number.isSafeInteger(n)&&n>=0)||counts.slice(1).reduce((a,b)=>a+b,0)!==d.total)return '';
  return t('proof_coverage').replace('{total}',d.total).replace('{none}',d.no_replacement_count)
    .replace('{same}',d.matched_current_count).replace('{manual}',d.protected_manual_count);
}
function updateProofControls(){
  if(!current)return;
  const j=latestProof(current),active=current.jobs.find(isActive),s=proofState;
  const pinnedOK=currentProofPin();
  const ready=!!(pinnedOK && s?.data && j?.status==='completed' && s.key===proofKey(current,j));
  const editing=dirty || editorDirty || frameDirty || lexChanged;
  $('proofStart').disabled=!!active || !!proofWrite || editing || proofSelectionDirty;
  const opted=$('proofModelDetails').open && proofLargeState==='present_unverified';
  $('proofLarge').disabled=!opted || !!active || !!proofWrite || editing || proofSelectionDirty;
  if(proofLargeState && $('proofModelDetails').open){
    $('proofModelStatus').textContent=t(opted?'proof_model_check_on_start':proofLargeState==='not_prepared'?'proof_model_missing':'proof_model_unconfirmed');
  }
  $('proofStart').textContent=t('proof_run')+(opted && $('proofLarge').checked?' · large-v3':'');
  const used=ready?proofUsedName(s.data,j):'';
  $('proofUsedModel').hidden=!used;$('proofUsedModel').textContent=used?t('proof_model_used')+' · '+used:'';
  $('proofStop').hidden=!j || !isActive(j);$('proofStop').disabled=!!proofWrite;
  $('proofApply').hidden=!ready||!s.data.rows.length;
  $('proofApply').disabled=!ready||!s.selected?.size||!!active||!!proofWrite||editing;
  $('proofApply').textContent=t('proof_copy')+(ready?' ('+s.selected.size+')':'');
  const pageCount=ready?Math.ceil(s.data.rows.length/24):0;
  $('proofPager').hidden=pageCount<=1;
  $('proofPrev').disabled=!ready||s.page===0; $('proofNext').disabled=!ready||s.page+1>=pageCount;
  $('proofPage').textContent=ready?(s.page+1)+'/'+pageCount:'';
  const coverage=ready?proofCoverageLine(s.data):'';
  $('proofCoverage').textContent=coverage;$('proofCoverage').hidden=!coverage;
  const progress=j?.progress,hasCount=Number.isInteger(progress?.done)&&Number.isInteger(progress?.total);
  $('proofStatus').textContent=!pinnedOK?t('proof_link_unavailable'):proofWrite?t('加载中'):j && isActive(j)?t('proof_running')+(hasCount?' · '+progress.done+'/'+progress.total:'')
    :j?.error?friendly(j.error):j?.status==='cancelled'?friendly('cancelled'):s?.error?friendly(s.error):ready?(s.data.rows.length?t('proof_safe')+' '+s.data.suggested_count+' · '+t('proof_review')+' '+s.data.review_count:t('proof_none'))
    :proofLoading?t('加载中'):'';
}
async function syncProof(){
  if(!current || !$('editor').open)return;
  if(!currentProofPin()){
    clearProof();$('proofRows').replaceChildren();updateProofControls();return;
  }
  const j=latestProof(current),key=j&&proofKey(current,j);
  if(proofState?.key!==key && proofState){clearProof();$('proofRows').replaceChildren();}
  updateProofControls();
  if(!j || j.status!=='completed'||proofState?.key===key || proofLoading?.key===key)return;
  const token={key},pid=current.id;proofLoading=token;updateProofControls();
  const keep=()=>proofLoading===token && $('editor').open && current.id===pid && latestProof(current)?.id===j.id && proofKey(current,j)===key;
  try{
    const data=await api('/api/projects/'+pid+'/proofread/'+j.id,null,'GET');if(!keep())return;
    const state=checkProof(data,current);if(!state)throw new Error('revision_conflict');
    proofState={...state,key,jobId:j.id};drawProofRows();
  }catch(e){if(keep())proofState={key,error:e.message};}
  finally{if(proofLoading===token)proofLoading=null;updateProofControls();}
}
async function proofJob(cancel=false){
  if(!current||proofWrite||!$('editor').open)return;
  const pid=current.id,load=projectLoad,active=current.jobs.find(isActive);
  if(cancel?active?.kind!=='proofread':!!active||hasChanges())return;
  const large=!cancel && $('proofLarge').checked;
  if(large && (!$('proofModelDetails').open || proofLargeState!=='present_unverified' || $('proofLarge').disabled))return;
  releaseProofLink();proofWrite={};updateProofControls();
  try{
    if(cancel)await api('/api/projects/'+pid+'/jobs/'+active.id+'/cancel',{});
    else {await api('/api/projects/'+pid+'/proofread'+(large?'?model_name=large-v3':''),{});
      if(load===projectLoad)closeProofModels();}
    const fresh=await api('/api/projects/'+pid,null,'GET');
    if(load===projectLoad){current=fresh;updateJobs();}
  }catch(e){if(load===projectLoad){
    if(large && ['model_changed','model_unavailable'].includes(e.message)){
      ++proofModelTicket;proofLargeState=e.message==='model_unavailable'?'not_prepared':'unconfirmed';
      $('proofLarge').checked=false;$('editorError').textContent=t(proofLargeState==='not_prepared'?'proof_model_missing':'proof_model_unconfirmed');
    }else $('editorError').textContent=friendly(e.message);
  }}
  finally{proofWrite=null;updateProofControls();}
}
async function createProofCopy(){
  if(!current || !currentProofPin() || proofWrite || dirty || editorDirty || frameDirty || lexChanged || current.jobs.some(isActive))return;
  const state=proofState, j=latestProof(current),pid=current.id,load=projectLoad;
  if(!j || j.status!=='completed' || state?.key!==proofKey(current,j) || !state.data || !state.selected.size)return;
  const ids=state.data.rows.filter(r=>state.selected.has(r.id)).map(r=>r.id);
  if(ids.length!==state.selected.size)return;
  proofWrite={};updateProofControls();drawProofRows();
  try{
    const copy=await api('/api/projects/'+pid+'/proofread/'+j.id+'/copy',{revision:state.data.revision,ids});
    if(load!==projectLoad || state!==proofState)return;
    if(!/^[a-f0-9]{32}$/.test(copy?.id) || copy.id===pid)throw new Error('revision_conflict');
    proofSelectionDirty=false;proofWrite=null;window.location.assign(overviewHref(copy.id));
  }catch(e){if(load===projectLoad)$('editorError').textContent=friendly(e.message);}
  finally{proofWrite=null;if(load===projectLoad && state===proofState){drawProofRows();updateProofControls();}}
}

// A source-row investigation only. No new edit, recommendation or export.
let ctxTarget=null, ctxReadKey='', ctxBusy=false, ctxTicket=0, ctxDisplay=null, ctxListenTicket=0;
function ctxStopAudio(){
  ++ctxListenTicket;const a=$('ctxAudio');a.onloadedmetadata=null;a.ontimeupdate=null;a.pause?.();
}
function ctxReset(){
  ++ctxTicket;ctxReadKey='';ctxTarget=null;ctxDisplay=null;
  $('ctxPanel').open=false;$('ctxRows').replaceChildren();$('ctxTerm').value='';
  $('ctxCue').textContent='';$('ctxState').textContent='';ctxStopAudio();
  $('ctxAudio').removeAttribute('src');$('ctxAudio').load();
}
function ctxListen(a,b){
  if(!current || !$('editor').open || !Number.isFinite(a)||!Number.isFinite(b)||a<0||a>=b||b>current.info.duration+.001)return;
  ctxStopAudio();const audio=$('ctxAudio'),pid=current.id,url='/api/projects/'+pid+'/source',ticket=ctxListenTicket;stopProofAudio();$('video').pause();
  const valid=()=>current?.id===pid && $('editor').open && $('ctxPanel').open && ticket===ctxListenTicket && !document.hidden;
  const when=()=>{if(!valid())return;audio.currentTime=a;audio.play().catch(fail);};
  audio.ontimeupdate=()=>{if(!valid()||(!audio.seeking&&audio.currentTime>=b))ctxStopAudio();};
  if(audio.getAttribute('src')!==url){audio.onloadedmetadata=when;audio.src=url;audio.load();}
  else if(audio.readyState>=1)when();else audio.onloadedmetadata=when;
}
function selectCtxCue(cue, area){
  ctxStopAudio();const selection=area.value.slice(area.selectionStart,area.selectionEnd).trim();
  ctxTarget={id:cue.id,pid:current.id,rev:current.revision};
  $('ctxCue').textContent=clockLabel(cue.start)+'–'+clockLabel(cue.end)+' · '+cue.text;
  if(selection.length>=2 && selection.length<=32)$('ctxTerm').value=selection;else $('ctxTerm').value='';
  $('ctxPanel').open=true;$('ctxTerm').focus();syncCtx().catch(fail);
}
function drawCtx(data){
  const box=$('ctxRows');box.replaceChildren();
  if(!data || data.revision!==current.revision||data.project!==current.id)return;
  for(const item of data.items){
    const c=current.cues.find(x=>x.id===item.cue_id),r=item.verdict;
    if(!c||!r || !Array.isArray(item.source) || item.source[0]!==c.start || item.source[1]!==c.end)continue;
    const row=document.createElement('li');row.append(text('strong',item.term+' · '+t('ctx_'+r.status)),text('p',clockLabel(c.start)+'–'+clockLabel(c.end)+' · '+c.text));
    if(Array.isArray(r.times)&&r.times.length)row.append(text('small',r.times.map(x=>clockLabel(x[0])+'–'+clockLabel(x[1])).join(' / ')));
    const timing=r.context_clock;
    if(timing&&Number.isInteger(timing.before)&&Number.isInteger(timing.after)){
      let msg=t('ctx_flanks')+' : '+timing.before+' / '+timing.after+' - '+t('ctx_clock_'+timing.kind);
      if(timing.kind!=='insufficient'&&Number.isFinite(timing.median_offset))msg+=' ('+(timing.median_offset>0?'+':'')+timing.median_offset.toFixed(2)+' s)';
      row.append(text('small',msg));
    }
    if(Array.isArray(item.parts)&&item.parts.length){
      row.append(text('small',t('ctx_parts')+' · '+item.parts.map(p=>p.part+': '+t('ctx_'+p.status)).join(' / ')));
      for(const p of item.parts){
        const interval=p.times?.[0];
        if(p.status!=='confirmed_here'||!Array.isArray(interval)||interval.length!==2||!interval.every(Number.isFinite))continue;
        const [a,b]=interval;
        const listen=text('button',p.part+' · '+clockLabel(a)+'–'+clockLabel(b));
        listen.onclick=()=>ctxListen(Math.max(0,a-1),Math.min(current.info.duration,b+1));row.append(listen);
      }
    }
    row.append(text('p',data.model+': '+item.heard.map(x=>x||'—').join(' / ')));
    const play=text('button',t('ctx_play'));play.onclick=()=>ctxListen(Math.max(0,c.start-8),Math.min(current.info.duration,c.end+8));row.append(play);
    if(Array.isArray(r.times)&&r.times.length){
      const hear=text('button',t('ctx_at'));hear.onclick=()=>ctxListen(Math.max(0,r.times[0][0]-2),Math.min(current.info.duration,r.times[0][1]+2));row.append(hear);
    }
    const hint=item.sound_hint;
    if(r.status!=='confirmed_here' && hint?.kind==='same_sound_near_cue' && hint.review_only===true && hint.spelling_confirmed===false && Array.isArray(hint.times) && hint.times.length===2
      && hint.times.every(p=>Array.isArray(p)&&p.length===2&&p.every(Number.isFinite)&&p[0]>=0&&p[1]>p[0]&&p[1]<=current.info.duration)){
      const lo=Math.min(...hint.times.map(p=>p[0])),hi=Math.max(...hint.times.map(p=>p[1]));
      const seek=text('button',t('ctx_phonetic_review')+' · '+clockLabel(lo)+'–'+clockLabel(hi));
      seek.onclick=()=>ctxListen(Math.max(0,lo-1),Math.min(current.info.duration,hi+1));row.append(seek);
    }
    const s=r.suggestion;
    if(r.status==='confirmed_here' && s && s.before===c.text && s.after!==s.before && s.cue_id===c.id && s.revision===current.revision){
      const add=text('button',t('ctx_draft')+' · '+s.after);add.disabled=captionEdits.has(c.id);
      add.onclick=async()=>{
        const valid=()=>ctxDisplay===data&&$('editor').open&&current?.revision===data.revision&&current.id===data.project&&!lexChanged&&!captionEdits.has(c.id)&&c.original_text===c.text;
        if(!valid())return;add.disabled=true;
        try{
          const fresh=await api('/api/projects/'+data.project+'/term-context/'+data.job,null,'GET');
          if(!valid()||fresh.checksum!==data.checksum)return;
          captionEdits.set(c.id,s.after);editorDirty=true;$('editCount').textContent=String(captionEdits.size);drawCues();
        }catch(e){if(valid())$('editorError').textContent=friendly(e.message);}
      };row.append(add);
    }
    box.append(row);
  }
}
async function syncCtx(){
  if(!$('editor').open || !$('ctxPanel').open || !current)return;
  const pid=current.id,rev=current.revision,active=current.jobs.find(isActive);
  const selected=current.jobs.findLast(j=>j.kind==='term_context'&&j.term_request?.revision===rev);
  $('ctxRun').disabled=ctxBusy||!!active||hasChanges()||ctxTarget?.pid!==pid||ctxTarget?.rev!==rev||$('ctxTerm').value.trim().length<2;
  $('ctxCancel').hidden=active?.kind!=='term_context';
  if(!selected)return;
  if(isActive(selected)||selected.status!=='completed'){
    ctxReadKey='';ctxDisplay=null;$('ctxRows').replaceChildren();$('ctxState').textContent=isActive(selected)?t('加载中'):friendly(selected.error||'cancelled');return;
  }
  const key=pid+':'+rev+':'+selected.id;if(ctxReadKey===key)return;
  const ticket=++ctxTicket;ctxReadKey=key;ctxDisplay=null;$('ctxRows').replaceChildren();$('ctxState').textContent=t('加载中');
  try{
    const data=await api('/api/projects/'+pid+'/term-context/'+selected.id,null,'GET');
    if(ticket!==ctxTicket||current?.id!==pid||current.revision!==rev||!$('editor').open)return;
    ctxDisplay=data;$('ctxState').textContent='';drawCtx(data);
  }catch(e){if(ticket===ctxTicket)$('ctxState').textContent=friendly(e.message);}
}
async function postCtx(stop=false){
  if(!current || ctxBusy||!$('editor').open)return;
  const pid=current.id,rev=current.revision,active=current.jobs.find(isActive),term=$('ctxTerm').value.trim();
  if(stop?active?.kind!=='term_context':!!active||hasChanges()||ctxTarget?.pid!==pid||ctxTarget.rev!==rev||term.length<2)return;
  ctxBusy=true;$('ctxRun').disabled=true;
  try{
    if(stop)await api('/api/projects/'+pid+'/jobs/'+active.id+'/cancel',{});
    else await api('/api/projects/'+pid+'/term-context',{revision:rev,items:[{cue_id:ctxTarget.id,term}],model:$('ctxModel').value});
    const data=await api('/api/projects/'+pid,null,'GET');
    if(current?.id===pid){current=data;updateJobs();}
  }catch(e){$('editorError').textContent=friendly(e.message);}
  finally{ctxBusy=false;syncCtx().catch(fail);}
}

function drawCues() {
  $('cueList').replaceChildren();
  const query = $('search').value.trim().toLocaleLowerCase();
  const cues = current.cues.filter(c => !query || (captionEdits.get(c.id) ?? c.text).toLocaleLowerCase().includes(query));
  const pageSize = 50, pages = Math.max(1, Math.ceil(cues.length / pageSize));
  cuePage = Math.max(0, Math.min(cuePage, pages - 1));
  $('cuePage').textContent = `${cuePage + 1}/${pages} · ${cues.length} ${t('cue_units')}`;
  $('cuePrev').disabled = cuePage === 0; $('cueNext').disabled = cuePage >= pages - 1;
  if (!cues.length) $('cueList').append(text('p', t('empty_transcript')));
  for (const cue of cues.slice(cuePage * pageSize, (cuePage + 1) * pageSize)) {
    const row = document.createElement('div'); row.className = 'cue-row';
    const seek = text($('clipStudio').hidden ? 'span' : 'button', `${clockLabel(cue.start)}–${clockLabel(cue.end)}`);
    if (seek.tagName === 'BUTTON') seek.onclick = () => {
      if (closeEditor()) { showOriginal(cue.start); $('video').play().catch(fail); }
    };
    const area = document.createElement('textarea'); area.spellcheck = false; area.value = captionEdits.get(cue.id) ?? cue.text;
    area.setAttribute('aria-label', `${t('字幕')} ${cue.id}`);
    area.oninput = () => { captionEdits.set(cue.id, area.value); editorDirty = true; $('editCount').textContent = `${captionEdits.size}`; };
    const ctxBtn=text('button',t('ctx_title'));ctxBtn.type='button';ctxBtn.onclick=()=>selectCtxCue(cue,area);
    const controls=document.createElement('div');controls.className='cue-tools';controls.append(seek,ctxBtn);
    row.append(controls, area); $('cueList').append(row);
  }
}
function closeEditor() {
  if ($('saveCaptions').disabled) return false;
  if(proofWrite)return false;
  if ((editorDirty || lexChanged || proofSelectionDirty) && !window.confirm(t('discard_notice'))) return false;
  releaseProofLink();clearProof();$('proofRows').replaceChildren();lexChanged = false; editorDirty = false; captionEdits.clear(); $('editor').close(); return true;
}
function guarded(fn) { return () => Promise.resolve().then(fn).catch(fail); }
function showOriginal(start = 0) {
  lineHold=null;lineEndGuard=null;auditionEnd=null;
  rendered = false; sourceMode = true;
  const v = $('video'), path = `/api/projects/${current.id}/source`;
  v.pause();
  if (v.getAttribute('src') !== path) v.src = path;
  seekSourceFrame(start); updateTrack();
}
function describeExport(draft, track, revision, hash) {
  return draft.scenes.map((s, i) => `${i + 1}. ${time(s.start)} → ${time(s.end)} s\n`
    + (s.tempo && s.tempo!==1 ? s.tempo+'× · ' : '') + (s.punch > 1 ? '×'+s.punch.toFixed(2)+' · X '+s.focus_x.toFixed(2)+' / Y '+s.focus_y.toFixed(2)+'\n' : '') + track.source.filter(c => c.scene === i).map(c => c.text).join('\n')).join('\n\n')
    + `\n\n${t('字幕压进画面')}: ${draft.subtitles}\n${draft.aspect}\nV${revision}${hash ? '\n' + hash : ''}`;
}
async function prepareExport(candidate) {
  if (activePreview?.composition || params.get('sentence')==='1' || params.get('composition')==='1') return; // This audition cannot silently export the regular crop.
  if (candidate && (!activePreview || previewRequest || activePreview.revision !== current.revision)) throw new Error('revision_conflict');
  if (!candidate) await savePlan();
  const draft = candidate ? activePreview.draft : localDraft;
  const track = candidate ? activePreview.track : current.track;
  const hash = candidate ? null : current.plan_hash;
  approvalTarget = {pid: current.id, revision: current.revision, hash,
    preview: candidate ? activePreview : null};
  $('review').textContent = describeExport(draft, track, current.revision, hash);
  $('approvalError').textContent = '';
  $('approval').showModal();
}
async function approveExport() {
  const target = approvalTarget;
  if (activePreview?.composition || params.get('sentence')==='1' || params.get('composition')==='1' || !target || target.pid !== current.id || $('approve').disabled) return;
  $('approve').disabled = true; $('approvalError').textContent = '';
  try {
    if (target.preview && !target.hash) {
      if (target.revision !== current.revision || target.preview !== activePreview) throw new Error('revision_conflict');
      if (editorDirty || (dirty && !window.confirm(t('one_click_replace')))) return;
      // Selection and the review dialog are read-only. Save this exact draft only now.
      const saved = await persistDraft(target.pid, target.revision, target.preview.draft,
        target.preview.timing_review, target.preview.term_review);
      target.hash = saved.plan_hash;
      frameDirty = false; current = { ...saved, track: target.preview.track };
      target.preview.revision = saved.revision;
      resetDraftFields(); updateTrack();
    }
    const job = await api(`/api/projects/${target.pid}/export`, { approved: true, plan_hash: target.hash });
    if ((target.preview || candidateEdit) && job?.id) detailRenderIds.add(job.id);
    $('approval').close();
    current = await api(`/api/projects/${target.pid}`, null, 'GET'); updateJobs();
  } catch (error) {
    if ($('approval').open) $('approvalError').textContent = friendly(error.message);
    else fail(error);
  } finally {
    $('approve').disabled = false;
  }
}
async function start() {
  if(typeof ResizeObserver!=='undefined'){
    const observer=new ResizeObserver(()=>updateCaption());
    observer.observe($('stage'));
  }
  messages = await (await fetch('/assets/locales.json')).json();
  for (const code of Object.keys(messages)) { const option = text('option', code); option.value = code; $('language').append(option); }
  if (!messages[language]) language = 'zh'; $('language').value = language; translate();
  $('language').onchange = () => {
    language = $('language').value; localStorage.setItem('autoclip-caption-language', language); translate();
    if (current) { drawScenes(); drawChapters(); drawCandidateChoices(); drawDetail(); updateJobs(); }
  };
  $('cancel').hidden = true; $('retry').hidden = true;
  $('projects').onchange = guarded(async () => {
    if ($('projects').value && mayLeave()) {releaseRunPin();await loadProject($('projects').value);}
    else $('projects').value = current?.id || '';
  });
  $('file').onchange = () => importFile($('file').files[0]);
  document.addEventListener('dragover', e => { e.preventDefault(); if (overviewRoute) $('importer').classList.add('dragging'); });
  document.addEventListener('dragleave', () => $('importer').classList.remove('dragging'));
  document.addEventListener('drop', e => { e.preventDefault(); $('importer').classList.remove('dragging'); importFile(e.dataTransfer.files[0]); });
  $('aspect').onchange = () => { localDraft.aspect = $('aspect').value; changed(); updateTrack(); };
  $('style').onchange = () => { localDraft.subtitle_style = $('style').value; changed(); updateTrack(); };
  $('subtitles').onchange = () => { localDraft.subtitles = $('subtitles').checked; changed(); updateCaption(); };
  $('addScene').onclick = () => { if (localDraft.scenes.length >= 30) return; localDraft.scenes.push({ id: `s${crypto.randomUUID().replaceAll('-', '')}`, start: 0, end: Math.min(10, current.info.duration) }); changed(); drawScenes(); };
  $('save').onclick = guarded(savePlan);
  $('play').onclick = guarded(playDraft);
  $('feedbackSend').onclick=guarded(submitFeedback);
  $('feedbackWords').oninput=()=>syncFeedback().catch(fail);
  $('oneClick').onclick = guarded(startOneClick);$('detailAdjust').onclick=guarded(beginCandidateAdjust);
  $('rehear').onclick = guarded(startRehear);
  $('oneClickBrief').onkeydown = e => {
    // Enter can also confirm a Chinese input-method candidate. Never submit that keystroke.
    if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) {
      e.preventDefault(); $('oneClick').click();
    }
  };
  $('previewSeek').oninput = seekPreview;
  $('speakerJump').onclick = guarded(async () => {
    const at = speakerMoment(activePreview);
    if (at === null || !showingPreview()) return;
    seekPreview({target:{value:at}});
    if (!document.hidden) await $('video').play();
  });
  $('analyze').onclick = guarded(async () => {
    $('error').textContent = '';
    const scope = {start: optionalSeconds($('smartStart').value), end: optionalSeconds($('smartEnd').value)};
    await api(`/api/projects/${current.id}/analysis`, scope);
    current = await api(`/api/projects/${current.id}`, null, 'GET'); updateJobs();
  });
  $('original').onclick = () => showOriginal(detailChoice?.choice.start ?? 0);
  $('exportCandidate').onclick = guarded(() => prepareExport(true));
  $('export').onclick = guarded(() => prepareExport(false));
  $('approve').onclick = guarded(approveExport);
  $('closeApproval').onclick = () => { if (!$('approve').disabled) $('approval').close(); };
  $('approval').addEventListener('cancel', e => { if ($('approve').disabled) e.preventDefault(); });
  $('approval').addEventListener('close', () => { approvalTarget = null; });
  for (const [element, field] of [['punch','punch'],['focusX','focus_x'],['focusY','focus_y']]) {
    $(element).onpointerdown = () => $('video').pause();
    $(element).oninput = () => { if (!showingPreview()) return;
      $('video').pause(); activePreview.draft.scenes[sceneIndex][field] = Number($(element).value);
      frameDirty=true; updateCaption(); // Position and punch do not change the locked audio.
    };
  }
  let lexVersion=0;
  $('terms').oninput = () => { lexVersion++; lexChanged=true; $('termMatches').replaceChildren(); $('termCount').textContent=''; };
  $('imeTerms').onclick=async ()=>{
    const id=current.id;try {
      const {terms}=await api('/api/projects/'+id+'/term-inbox',null,'GET');
      if(id!==current?.id || !$('editor').open)return;
      if(!terms.length){$('termCount').textContent=' · 0';return;}
      const merged=[...new Set([...$('terms').value.split(/\r?\n/).filter(Boolean),...terms])];
      if(merged.length>300) throw new Error('invalid_subtitles');
      $('terms').value=merged.join('\n'); $('terms').oninput(); $('termCount').textContent=' +'+terms.length;
    } catch(e){$('editorError').textContent=friendly(e.message);}
  };
  $('termFile').onchange=async e=>{
    const file=e.target.files[0], id=current?.id; if(!file)return;
    try {
      if(file.size>65536) throw new Error('invalid_subtitles');
      const bytes=new Uint8Array(await file.arrayBuffer());
      const fmt=bytes[0]===255&&bytes[1]===254?'utf-16le':bytes[0]===254&&bytes[1]===255?'utf-16be':'utf-8';
      const body=new TextDecoder(fmt,{fatal:true}).decode(bytes).trim();
      if (!body || /[\x00-\x08\x0b\x0c\x0e-\x1f]/.test(body)) throw new Error('invalid_subtitles');
      if(current?.id!==id || !$('editor').open)return;
      const terms=[...new Set(($('terms').value+'\n'+body).split(/\r?\n/).map(v=>v.trim()).filter(Boolean))];
      if(terms.length>300 || terms.join('\n').length>20000) throw new Error('invalid_subtitles');
      $('terms').value=terms.join('\n'); $('terms').oninput();
    } catch(err){$('editorError').textContent=friendly(err.message);}
    finally{e.target.value='';}
  };
  $('scanTerms').onclick = async () => {
    const id=current.id, seq=++lexVersion; $('scanTerms').disabled=true; $('editorError').textContent='';
    try {
      const {changes}=await api('/api/projects/'+id+'/glossary',{revision:current.revision,terms:$('terms').value});
      if (current.id!==id || seq!==lexVersion || !$('editor').open) return;
      lexChanged=false;ctxReadKey='';ctxDisplay=null;syncCtx().catch(fail); const box=$('termMatches'); box.replaceChildren(); $('termCount').textContent=' · '+changes.length;
      for (const c of changes) {
        const row=document.createElement('label'), check=document.createElement('input'); check.type='checkbox';
        if (captionEdits.has(c.id)) check.disabled=true;
        row.append(check,document.createTextNode(c.before+' → '+c.after)); box.append(row);
        check.onchange=()=>{ if(check.checked) captionEdits.set(c.id,c.after); else if(captionEdits.get(c.id)===c.after) captionEdits.delete(c.id);
          editorDirty=captionEdits.size>0; $('editCount').textContent=String(captionEdits.size); drawCues(); };
      }
    } catch(e) { $('editorError').textContent=friendly(e.message); } finally { $('scanTerms').disabled=false; }
  };
  $('editTab').onclick = async () => {
    if (!current?.cues.length) return;
    if(!proofPin && params.has('proofread'))releaseProofLink();
    $('search').value = ''; $('editorError').textContent = ''; $('editCount').textContent = '';
    $('video').pause();cuePage = 0; drawCues(); $('editor').showModal();syncProof().catch(fail);
    const named=params.getAll('termcheck'),latest=current?.jobs.findLast(j=>j.kind==='term_context'&&j.term_request?.revision===current.revision);
    if(named.length===1 && /^[0-9a-f]{32}$/.test(named[0]) && latest?.id===named[0]){$('ctxPanel').open=true;syncCtx().catch(fail);}
    $('termMatches').replaceChildren(); $('termCount').textContent=''; $('terms').value=''; lexChanged=false;
    const seq=++lexVersion, pid=current.id;
    try { const result=await api('/api/projects/'+pid+'/glossary',null,'GET');
      if(seq===lexVersion && current.id===pid && $('editor').open) $('terms').value=result.terms;
    } catch(e) { $('editorError').textContent=friendly(e.message); }
  };
  $('closeEditor').onclick = closeEditor;
  $('editor').addEventListener('close',()=>{stopProofAudio();proofLoading=null;closeProofModels();});
  $('proofModelDetails').ontoggle=proofModelDisclosure;
  $('proofPanel').ontoggle=()=>{if(!$('proofPanel').open)closeProofModels();};
  $('ctxPanel').ontoggle=()=>{if($('ctxPanel').open)syncCtx().catch(fail);else ctxStopAudio();};
  $('editor').addEventListener('close',ctxReset);
  $('ctxRun').onclick=()=>postCtx();$('ctxCancel').onclick=()=>postCtx(true);
  $('editor').addEventListener('input',()=>syncCtx().catch(fail));
  $('proofStart').onclick=()=>proofJob();
  $('proofStop').onclick=()=>proofJob(true);
  $('proofApply').onclick=createProofCopy;
  $('proofPrev').onclick=()=>{if(proofState?.data && proofState.page>0){proofState.page--;drawProofRows();}};
  $('proofNext').onclick=()=>{if(proofState?.data && (proofState.page+1)*24<proofState.data.rows.length){proofState.page++;drawProofRows();}};
  $('editor').addEventListener('input',updateProofControls);
  $('editor').addEventListener('cancel', e => { e.preventDefault(); closeEditor(); });
  $('search').oninput = () => { cuePage = 0; drawCues(); };
  $('cuePrev').onclick = () => { cuePage--; drawCues(); };
  $('cueNext').onclick = () => { cuePage++; drawCues(); };
  $('saveCaptions').onclick = async () => {
    if(proofWrite)return;
    if (!captionEdits.size) { closeEditor(); return; }
    if(proofSelectionDirty && !window.confirm(t('discard_notice')))return;
    // A subtitle revision invalidates the old clip preview. Preserve or explicitly
    // save a manual draft first rather than silently throwing it away.
    const button = $('saveCaptions');
    button.disabled = true; $('editorError').textContent = '';
    try {
      if (lexChanged || frameDirty) throw new Error('save_manual_before_caption');
      if (dirty) throw new Error('save_manual_before_caption');
      const id = current.id;
      await api(`/api/projects/${id}/captions`, { revision: current.revision, edits: [...captionEdits].map(([id, text]) => ({ id, text })) });
      releaseProofLink();clearProof();editorDirty = false; captionEdits.clear(); $('editor').close(); await loadProject(id);
    } catch (error) {
      if ($('editor').open) $('editorError').textContent = friendly(error.message);
      else fail(error);
    } finally { button.disabled = false; }
  };
  $('cancelViewerJob').onclick = $('cancel').onclick = guarded(async () => {
    const job = current.jobs.find(isActive);
    if (job) await api(`/api/projects/${current.id}/jobs/${job.id}/cancel`);
  });
  $('retry').onclick = guarded(async () => { await api(`/api/projects/${current.id}/transcribe`); await loadProject(current.id); });
  window.addEventListener('beforeunload', e => { if (hasChanges() || unsentFeedback()) { e.preventDefault(); e.returnValue = ''; } });
  window.addEventListener('pageshow', e => { if (e.persisted) window.location.reload(); });
  $('video').addEventListener('seeked', updateCaption);
  $('video').addEventListener('play', updatePreviewControls);
  $('video').addEventListener('pause', updatePreviewControls);
  $('video').addEventListener('timeupdate',()=>stopLineIfDue($('video')));
  $('video').addEventListener('ended', () => {
    if(stopLineIfDue($('video'),true) || lineEndGuard?.preview===activePreview && lineEndGuard?.scene===sceneIndex)return;
    if (!showingPreview() || previewEnded) return;
    // A non-final cut can itself end at source EOF (e.g. the moved opening).
    if (sceneIndex + 1 < activePreview.draft.scenes.length && !document.hidden) {
      sceneIndex++; seekSourceFrame(activePreview.draft.scenes[sceneIndex].start);
      $('video').play().catch(() => $('play').focus({preventScroll:true}));
    } else { previewEnded = true; updateCaption(); updatePreviewControls(); }
  });
  document.addEventListener('visibilitychange', () => {pauseHiddenPreview();if(document.hidden){stopProofAudio();ctxStopAudio();}});
  window.addEventListener('pagehide', () => {pauseHiddenPreview(true);stopProofAudio();ctxStopAudio();});
  $('video').addEventListener('play', () => pauseHiddenPreview());
  $('video').addEventListener('loadedmetadata', () => {
    const scene = current && viewedDraft().scenes[sceneIndex];
    if(lineHold && lineHold.preview===activePreview)seekSourceFrame(lineHold.start);
    else if (scene && !sourceMode && !rendered) seekSourceFrame(scene.start);
  });
  const projects = await listProjects();
  const chosen = detailRoute?.[1] || manualRoute?.[1] || params.get('project');
  if(runPin && (runPin.invalid || !projects.some(p=>p.id===runPin.project))){
    $('importer').hidden=false;$('error').textContent=t('unified_stale_run');return;
  }
  const project = projects.find(p => p.id === chosen) || (overviewRoute&&!runPin ? projects[0] : null);
  if (overviewRoute) {
    $('importer').hidden = false; $('overviewTab').setAttribute('aria-current', 'page');
    $('welcome').hidden = !!project;
  }
  if (project) {
    $('projects').value = project.id; await loadProject(project.id);
    if(manualRoute && params.has('proofread'))await openProofLink(params.getAll('proofread'));
    else if(manualRoute && params.has('termcheck'))await $('editTab').onclick();
  }
  else if (!overviewRoute) throw new Error('not_found');
  if (!overviewRoute) requestAnimationFrame(tick);
}
start().catch(fail);
