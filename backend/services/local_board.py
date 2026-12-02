"""Private, persistent FIFO and evidence-bound candidate cards for the local workbench.

Queue state travels with each existing CaptionWorkspace project; there is no second
worker, external agent, media store or polling side effect. One active pipeline at
a time even when multiple browser tabs upload files.
"""
from collections import OrderedDict
import hashlib
import json
from pathlib import Path
import re
import threading
import time

from backend.services.editorial_request import make_request
from backend.services.editorial_selection import CRITERIA
from backend.services.local_captions import CaptionError, atomic

ID=re.compile(r'[a-f0-9]{32}\Z')
CLIP=re.compile(r'[TR][0-9]{2}\Z')
LIMIT=12
LIMIT_BYTES=8*1024**3
VIS_LIMIT=4096


def _latest(data):
    return next((j for j in reversed(data.get('jobs',[])) if j.get('one_click') is True),None)


def _data(ws,pid):
    data=ws.load(pid)
    if (not isinstance(data,dict) or data.get('id')!=pid or not isinstance(data.get('jobs'),list)
            or not isinstance(data.get('info'),dict) or not isinstance(data.get('name'),str)):
        raise CaptionError('invalid_project')
    return data


def _status(data):
    board=data.get('board') or {}
    job=_latest(data)
    if not job:
        if board.get('state') in ('waiting','cancelled','failed'):return board['state'],None
        job=next((j for j in reversed(data.get('jobs',[])) if j.get('status') in ('queued','running')),None)
    if not job:return 'idle',None
    if job.get('status') in ('queued','running'):
        return {'transcribe':'transcribing','analyze':'analyzing'}.get(job['kind'],'working'),job
    if job.get('status') in ('cancelled','failed'):return job['status'],job
    if job.get('one_click_error'):return 'failed',job
    if job.get('status')=='completed' and job['kind']=='analyze':
        return ('ready' if data.get('subtitle_sha256')==job.get('subtitle_sha256') else 'idle'),job
    return 'idle',job


def _visibility(ws,pid):
    f=ws.path(pid)/'metadata'/'board-visibility.json'
    if f.parent.is_symlink() or f.is_symlink():raise CaptionError('revision_conflict')
    if not f.exists():return {}
    if not f.is_file() or not 0<f.stat().st_size<=1024**2:raise CaptionError('revision_conflict')
    try:v=json.loads(f.read_bytes())
    except (OSError,ValueError) as e:raise CaptionError('revision_conflict') from e
    if not isinstance(v,dict) or len(v)>VIS_LIMIT:raise CaptionError('revision_conflict')
    return v


def is_removed(ws,pid,jid,cid):
    if not (ID.fullmatch(jid) and CLIP.fullmatch(cid)):raise CaptionError('not_found')
    return jid+':'+cid in _visibility(ws,pid)


def rubric(scores):
    if (not isinstance(scores,dict) or set(scores)!=set(CRITERIA)
            or any(type(n) is not int or n not in (0,1,2) for n in scores.values())):return None,[]
    return (sum(scores.values())+1)//2,[k for k in CRITERIA if scores[k]==2]


def review_summary(report):
    """Counts, never private ASR text, from a completed but unplayable analysis."""
    if report.get('reading',{}).get('coverage',{}).get('complete') is not True:
        return dict(reason='reading_incomplete')
    h=report.get('hearing_summary',{})
    if not all(type(h.get(k)) is int and h[k]>=0 for k in ('attempted','audio_passed','qualified')):
        return None
    if not 0<=h['qualified']<=h['audio_passed']<=h['attempted'] or not h['attempted'] or h['qualified']:
        return None
    return {**{k:h[k] for k in ('attempted','audio_passed','qualified')},
            'reason':'speech_unconfirmed' if not h['audio_passed'] else 'context_unconfirmed'}


def _word(v,limit):
    return v[:limit] if isinstance(v,str) else ''


def _render(data,report,pick,verified,preview):
    """The editorial rubric describes a source-backed selection, not probability of reach."""
    if report.get('reading',{}).get('coverage',{}).get('complete') is not True:return []
    jid=report['job_id'];pid=data['id'];req=report.get('editing_request');cards=[]
    for c in report.get('chapters',[]):
        cid=c.get('id')
        if not isinstance(cid,str) or not CLIP.fullmatch(cid):continue
        checked=verified(c,data,req)
        if not checked and c.get('preselection_review',{}).get('status') not in ('speech_unconfirmed','keywords_unconfirmed'):
            continue
        draft=preview(data,report,c)
        if not draft:continue
        sc=c['selection'];links=sc['evidence']
        if any(not isinstance(links.get(k),dict) or not links[k].get('quote') for k in ('claim','support','closing')):continue
        stars,keys=rubric(sc.get('criteria')) if checked else (None,[])
        from backend.services.final_caption_alignment import cut_spec,offsets
        duration=offsets(cut_spec(draft['scenes']))[-1]
        primary=checked and bool(pick) and pick.get('basis')=='whole_transcript_heard_v3' and cid==pick['chapter_id'];review=c['preselection_review']
        # These are different labels: topic/benefit, source claim, and editorial rationale.
        # Never imply a generated interpretation is a verbatim sentence.
        cards.append(dict(id=cid,title=_word(c.get('title'),110),summary=_word(sc.get('payoff'),160),
            highlight=_word(links['claim']['quote'],440),reason=_word(sc.get('reason') or review.get('reason'),240),
            stars=stars,criteria=keys,scores=sc['criteria'] if stars is not None else {},primary=primary,
            preview_status='verified' if checked else 'unverified',
            start=c['start'],end=c['end'],duration=duration,
            evidence=[dict(role=k,quote=_word(links[k]['quote'],440),start=links[k]['start'],end=links[k]['end'])
                      for k in ('claim','support','closing')],
            preview_url=f'/projects/{pid}/clips/{jid}/{cid}?play=1'))
    return sorted(cards,key=lambda c:not c['primary'])


class Board:
    def __init__(self,ws):
        self.ws=ws
        self._admit=threading.Lock()
        self._stop=threading.Event();self._wake=threading.Event()
        self._thread=None;self._pending=True;self._cache=OrderedDict();self._summaries=OrderedDict()

    def start(self):
        if self._thread is not None:return
        self._thread=threading.Thread(target=self._run,name='local-project-queue',daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set();self._wake.set()
        if self._thread:self._thread.join()

    def _run(self):
        while not self._stop.is_set():
            if self._pending:
                try:self.tick()
                except (OSError,ValueError,KeyError,TypeError):
                    # Persisted damaged items are never re-labelled completed or exported.
                    pass
            self._wake.wait(.8 if self._pending else 30)
            self._wake.clear()

    def _all(self):
        for manifest in self.ws.projects.glob('*/caption-project.json'):
            if ID.fullmatch(manifest.parent.name) and not manifest.is_symlink() and not manifest.parent.is_symlink():
                pid=manifest.parent.name
                st=manifest.stat();key=(st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
                old=self._summaries.get(pid)
                if old is None or old[0]!=key:
                    try:
                        data=_data(self.ws,pid);_,j=_status(data)
                        # Browsing a queue of long projects must not retain raw subtitles,
                        # cut plans or private reports or rescan unchanged media every poll.
                        summary={k:data[k] for k in ('id','name','status','info')}
                        if 'board' in data:summary['board']=data['board']
                        if 'subtitle_sha256' in data:summary['subtitle_sha256']=data['subtitle_sha256']
                        summary['jobs']=[j] if j else []
                        summary['last_activity']=max((v.get('created',0) for v in data['jobs']),default=0)
                    except (OSError,ValueError,KeyError,AttributeError,TypeError):
                        # Do not silently run a different project or let one corrupt item
                        # jam the FIFO. Do not rename, overwrite or delete its manifest.
                        summary=dict(id=pid,name=pid,status='failed',info={'duration':0},jobs=[],
                                     last_activity=0,board={'state':'failed','error':'invalid_project'})
                    old=(key,summary);self._summaries[pid]=old
                    if len(self._summaries)>256:self._summaries.popitem(last=False)
                yield old[1]

    def tick(self):
        with self.ws.lock:
            if self.ws.active is not None or self.ws.closing or self._stop.is_set():return False
            queue=sorted((d for d in self._all() if d.get('board',{}).get('state')=='waiting'),
                         key=lambda d:(d['board']['added'],d['id']))
            if not queue:
                self._pending=False
                return False
            data=queue[0]
            try:
                self.ws.one_click(data['id'],brief=data['board']['brief'])
            except (OSError,ValueError,RuntimeError) as ex:
                current=self.ws.load(data['id'])
                if current['board']['state']=='waiting':
                    current['board'].update(state='failed',error=ex.code if isinstance(ex,CaptionError) else 'worker_failed')
                    self.ws.put(current)
            return True

    def ingest(self,stream,name,token,brief=''):
        if not isinstance(token,str) or not ID.fullmatch(token):raise CaptionError('invalid_request')
        text=make_request(brief)['text']
        pid=hashlib.sha256(('local/board/import/v1:'+token).encode('ascii')).hexdigest()[:32]
        with self._admit:
            with self.ws.lock:
                if self.ws.closing:raise CaptionError('busy')
                existing=_data(self.ws,pid) if (self.ws.projects/pid).exists() else None
                if not existing and sum(_status(d)[0] in ('waiting','transcribing','analyzing','working')
                                        for d in self._all())>=LIMIT:raise CaptionError('queue_full')
            if existing:
                if (existing.get('board',{}).get('token')!=token or existing['board'].get('brief')!=text
                        or existing['name']!=Path(name).name[:160]):raise CaptionError('revision_conflict')
                h=hashlib.sha256();size=0
                while b:=stream.read(2*1024**2):
                    size+=len(b)
                    if size>LIMIT_BYTES:raise CaptionError('file_too_large')
                    h.update(b)
                if h.hexdigest()!=existing['source_sha256']:raise CaptionError('revision_conflict')
                data=_data(self.ws,pid)
            else:
                data=self.ws.import_stream(stream,name,pending=dict(pid=pid,version=1,token=token,
                    brief=text,added=time.time_ns(),state='waiting'))
                with self.ws.lock:self._pending=True;self._wake.set()
        return dict(project_id=data['id'],name=data['name'],state=_status(data)[0])

    def cancel(self,pid,expected=None):
        with self.ws.lock:
            d=_data(self.ws,pid);s,j=_status(d)
            if s=='waiting' and expected is None:
                d['board']['state']='cancelled';self.ws.put(d)
                return dict(id=pid,state='cancelled')
            if not j or j['id']!=expected or s not in ('transcribing','analyzing','working'):raise CaptionError('revision_conflict')
            self.ws.cancel(pid,expected)
            return dict(id=pid,state=s)

    def snapshot(self,d):
        state,j=_status(d);pid=d['id'];p=self.ws.path(pid);progress={}
        review=None
        if state=='ready':
            outcome=self.cards(pid)
            state=outcome['state'];review=outcome.get('review')
            playable=sum(not c['hidden'] for c in outcome['cards'])
            unverified=sum(not c['hidden'] and c.get('preview_status')=='unverified' for c in outcome['cards'])
        else:
            playable=None
        if j and state in ('transcribing','analyzing','working') and ID.fullmatch(j['id']):
            f=p/'metadata'/('job-'+j['id'])/'progress.json'
            if f.is_file() and not f.is_symlink() and not f.parent.is_symlink() and f.stat().st_size<8192:
                try:progress=json.loads(f.read_bytes())
                except (OSError,ValueError):pass
        if not isinstance(progress,dict):progress={}
        phase=progress.get('phase') or ''
        done,total=progress.get('done'),progress.get('total')
        if type(done)!=int or type(total)!=int or not 0<=done<=total or total<=0:done=total=None
        return dict(id=pid,name=d['name'],state=state,duration=d['info']['duration'],job_id=j['id'] if j else None,
                    **({'review':review} if review else {}),
                    **({'playable_count':playable} if playable is not None else {}),
                    **({'unverified_count':unverified} if playable is not None else {}),
                    phase=phase if isinstance(phase,str) and re.fullmatch('[a-z_]{1,48}',phase) else '',
                    done=done,total=total,error=(j or {}).get('one_click_error') or (j or {}).get('error') or (d.get('board') or {}).get('error'))

    def projects(self):
        with self.ws.lock:
            records=[(d.get('board',{}).get('added',0) or d['last_activity']*1e9,
                      self.snapshot(d)) for d in self._all()]
        return dict(projects=[x for _,x in sorted(records,key=lambda p:(p[0],p[1]['id']),reverse=True)],capacity=LIMIT)

    def cards(self,pid):
        from backend.services.editorial_preselection import verified
        with self.ws.lock:
            d=_data(self.ws,pid);state,j=_status(d)
            jid=j['id'] if j else None
            rows=[];review=None
            if state=='ready':
                folder=self.ws.path(pid);file=folder/'metadata'/('job-'+jid)/'chapters.json'
                mark=file.stat() if file.is_file() and not file.is_symlink() and not file.parent.is_symlink() else None
                key=(pid,jid,d['revision'],d['subtitle_sha256'],mark.st_mtime_ns,mark.st_ctime_ns,mark.st_size) if mark else None
                if key and key in self._cache:rows,review=self._cache[key]
                else:
                    match,r=self.ws._analysis_result(d,jid)
                    if not match or not r:
                        state='failed'
                    elif j.get('pipeline')!='integrated_v3_1' or j.get('hearing_model')!='large-v3':
                        # May still be opened from the legacy editor. Never label it V3.
                        state='idle'
                    else:
                        pick=self.ws.primary_pick(d,r)
                        rows=_render(d,r,pick,verified,self.ws._preview_draft)
                        if not rows:review=review_summary(r)
                        if key:
                            self._cache[key]=(rows,review)
                            if len(self._cache)>16:self._cache.popitem(last=False)
            flags=_visibility(self.ws,pid) if rows else {}
            rows=[dict(r,hidden=jid+':'+r['id'] in flags) for r in rows]
            return dict(project_id=pid,job_id=jid,state='empty' if not rows and state=='ready' else state,cards=rows,
                        **({'review':review} if review else {}),
                        hidden_count=sum(r['hidden'] for r in rows))

    def visibility(self,pid,jid,cid,hidden):
        with self.ws.lock:
            if type(hidden)!=bool or not ID.fullmatch(jid) or not CLIP.fullmatch(cid):raise CaptionError('not_found')
            v=self.cards(pid)
            if v['job_id']!=jid or not any(r['id']==cid for r in v['cards']):raise CaptionError('revision_conflict')
            flags=_visibility(self.ws,pid);k=jid+':'+cid
            if hidden:
                if k not in flags and len(flags)>=VIS_LIMIT:raise CaptionError('visibility_full')
                flags[k]=True
            else:flags.pop(k,None)
            atomic(self.ws.path(pid)/'metadata'/'board-visibility.json',flags)
            return dict(id=cid,hidden=hidden)
