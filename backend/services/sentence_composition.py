"""One complete utterance, one fixed crop. Local preview evidence, never a Draft.

The trusted offline measuring process must verify sentence meaning in context, align
it against two real audio decodes, run the normal strict AV competition, and measure
the *same person's* foreground pixels on each physical crop. No HTTP measurement
writer, frame/voice retention, names, inference downloads, or approval path.
"""
import hashlib
import json
import math
import re
from statistics import median

from backend.services.composition_proof import ERRORS, number, proof_path, require
from backend.services.final_caption_alignment import cut_spec, load_review, signature
from backend.services.local_caption_relisten import norm
from backend.services.local_captions import atomic
from backend.services.postcut_framing import binding, camera

VERSION = 'sentence_composition_1'
FPS = 25
INVALID = ERRORS + (StopIteration, AttributeError)


def _int(value):
    require(type(value) is int)
    return value


def _box(box):
    require(len(box) == 4)
    l,t,r,b = map(number,box)
    require(0 <= l < r <= 1 and 0 <= t < b <= 1)
    return l,t,r,b


def sentence_camera(size,bodies):
    """Calculate one held crop before independently measuring it on real pixels."""
    require(type(bodies) is list and 2 <= len(bodies) <= 600)
    boxes = [_box(v[1:]) for v in bodies]
    areas = [(r-l)*(b-t) for l,t,r,b in boxes]
    l,t = min(k[0] for k in boxes),min(k[1] for k in boxes)
    r,b = max(k[2] for k in boxes),max(k[3] for k in boxes)
    side=max(math.sqrt(median(areas)*3),(r-l)/.90,(b-t)/.90)
    crop=camera(side,(l+r)/2,(t+b)/2,6.)
    z=crop['punch']; x0=(1-1/z)*crop['focus_x']; y0=(1-1/z)*crop['focus_y']
    pad=.045/z
    require(z>1 and min(size)/z>=108 and max(size)/z>=192 and x0+pad<=l<r<=x0+1/z-pad
            and y0+pad<=t<b<=y0+1/z-pad)
    require(.25 <= median(areas)*z*z <= .42)
    return crop


def sentence_context_hash(data,first,last):
    """Bind the verbatim cue range and up to three neighbours either side. Hash only leaves this process."""
    rows=data['cues']; positions={v['id']:i for i,v in enumerate(rows)}
    require(len(positions)==len(rows) and first in positions and last in positions)
    i,j=positions[first],positions[last]
    require(0<=j-i<=32)
    return signature([[v['id'],v['start'],v['end'],v['text']] for v in rows[max(0,i-3):j+4]])


def _meaning(data,scene,m,left,right):
    keys={'first','begin','last','stop','reads','reviews','context_hash'}
    require(set(m)==keys and m['reviews']==['context','complete'])
    rows=data['cues']; pos={v['id']:i for i,v in enumerate(rows)}
    require(sentence_context_hash(data,m['first'],m['last'])==m['context_hash'])
    i,j=pos[m['first']],pos[m['last']]
    require(pos[scene['first']]<=i<=j<=pos[scene['last']])
    a,b=_int(m['begin']),_int(m['stop'])
    first,last=rows[i],rows[j]
    require(0 <= a < len(first['text']) and 0 < b <= len(last['text']) and (j>i or b>a))
    phrase=(first['text'][a:b] if i==j else first['text'][a:]+''.join(v['text'] for v in rows[i+1:j])+last['text'][:b])
    words=norm(phrase); require(2<=len(words)<=240)
    digest=hashlib.sha256(words.encode()).hexdigest()
    require(type(m['reads']) is list and len(m['reads'])==2)
    ends=[]
    for read in m['reads']:
        require(len(read)==3 and read[2]==digest)
        s,e=number(read[0]),number(read[1])
        # The crop must cover both first sounds and both last sounds, not the
        # nearest subtitle page. Refuse long padding to make a short answer look held.
        require(left-1e-6<=s<e<=right+1e-6 and s-left<=.30 and right-e<=.30)
        require(first['start']-.45<=s<=first['end']+.45 and last['start']-.45<=e<=last['end']+.45)
        ends.append((s,e))
    require(max(abs(x-y) for x,y in zip(*ends))<=.22 and min(e-s for s,e in ends)>=1.8)


def mask_witness(observation,target):
    """Compact evidence from instance masks on the *physically cropped* output frame."""
    require(observation['ok'] and observation['maskok'])
    x,y,w,h=target
    faces=observation['faces'];require(1<=len(faces)<=8)
    hits=[]
    for i,b in enumerate(faces):
        l,t,r,bot=_box(b)
        if abs((l+r)/2-x)<=.54*w and abs((t+bot)/2-y)<=.60*h and .50<(r-l)/w<1.80:
            hits.append(i)
    require(len(hits)==1);i=hits[0]
    candidates=[]
    for mask in observation['masks']:
        f=mask['other_faces'];require(type(f) is list and len(f)==len(faces))
        candidates.append([mask['face'],f[i],max((v for k,v in enumerate(f) if k!=i),default=0),mask['area']])
    witness=[len(hits),candidates]
    _share(witness)
    return witness


def _share(witness):
    # Candidate-mask pixel areas, not upper-body bounding-box areas. Two matching
    # masks or another plausible face in the same mask do not identify one person.
    require(type(witness) is list and len(witness)==2 and _int(witness[0])==1)
    items=witness[1]; require(type(items) is list and 1<=len(items)<=8)
    eligible=[]
    for row in items:
        require(len(row)==4 and all(0<=number(v)<=1 for v in row))
        tracked,detected,rival,area=row
        if tracked>=.75 and detected>=.75 and rival<.20:
            eligible.append(area)
    require(len(eligible)==1)
    return eligible[0]


def _measure(data,chapter,scenes,seal,m):
    require(set(m)=={'bindings','scene_id','size','epoch','first_frame','stop_frame','bounds','windows','frames','bodies','measured_crop'}
            and m['bindings']==seal['parent'] and m['size']==seal['size'] and all(type(v) is int for v in m['size']))
    scene=next((s for s in scenes if s['id']==m['scene_id']),None)
    require(scene is not None)
    raw=next(s for s in chapter['scenes'] if s['id']==scene['id'])
    lo,hi=_int(m['first_frame']),_int(m['stop_frame'])
    require(0<=lo<hi<=65*FPS and 45<=hi-lo<=24*FPS)
    epoch=number(m['epoch']);left=epoch+lo/FPS;right=epoch+hi/FPS
    require(epoch>=scene['start']-1e-7 and left>=scene['start']-1e-7 and right<=scene['end']+1e-7)
    _meaning(data,raw,m['bounds'],left,right)
    # All competitor and negative controls come from strict accepted windows,
    # in ONE run/clock. An unknown sliver or an anonymous track ID change is fatal.
    wins=m['windows'];require(type(wins) is list and 2<=len(wins)<=48)
    # Either the normal shot grid, or a prespecified full sentence sweep. The
    # overlapping sweep tests *every* 25-frame segment 15 frames apart and a
    # final full segment at the tail. It cannot cherry-pick passing offsets.
    starts=list(range(lo,hi-FPS+1,15))
    if starts[-1]!=hi-FPS:starts.append(hi-FPS)
    canonical=[[i,i+FPS] for i in starts]
    overlap=(all(type(w) in (list,tuple) and len(w)==7 for w in wins)
             and [list(w[:2]) for w in wins]==canonical)
    track=None; last=None
    for w in wins:
        require(len(w)==7)
        a,b,k=map(_int,w[:3])
        require(a>=0 and (overlap or (a%FPS==0 and (last is None or a==last))) and 20<=b-a<=FPS and k>=0
                and (track is None or k==track) and max(a,lo)<min(b,hi))
        require(number(w[3])>=.8 and number(w[4])>=.5 and number(w[5])>=.25 and type(w[6]) is list
                and len(w[6])<=7 and all(number(diff)>=.7 for diff in w[6]))
        track,last=k,b
    require(wins[0][0]<=lo<hi<=last and len(wins)>=2)
    frames=m['frames'];require(type(frames) is list and len(frames)==hi-lo)
    faces={}; shares=[]; prev=None
    for i,frame in enumerate(frames,lo):
        require(len(frame)==7 and _int(frame[0])==i and _int(frame[1])==track)
        x,y,w,h=map(number,frame[2:6]); share=_share(frame[6])
        require(w>0 and h>0 and 0<=x-w/2<x+w/2<=1 and 0<=y-h/2<y+h/2<=1)
        if prev:
            px,py,pw,ph=prev
            require(.68<w/pw<1.47 and .68<h/ph<1.47 and math.hypot((px-x)/pw,(py-y)/ph)<.65)
        require(.20<=share<=.47)
        prev=faces[i]=(x,y,w,h); shares.append(share)
    actual=median(shares)
    require(.26<=actual<=.40 and sum(.23<=s<=.43 for s in shares)>=.90*len(shares))
    bodies=m['bodies'];crop=sentence_camera(seal['size'],bodies)
    require(set(m['measured_crop'])==set(crop) and all(abs(number(m['measured_crop'][k])-v)<=.000001 for k,v in crop.items()))
    prior=None;areas=[]
    for index,*box in bodies:
        f=_int(index);require(f in faces and (prior is None or 0<f-prior<=5))
        l,t,r,b=_box(box); x,y,w,h=faces[f]
        require(l<=x-w/2<x+w/2<=r and t<=y-h/2<y+h/2<=b)
        areas.append((r-l)*(b-t));prior=f
    require(bodies[0][0]-lo<=4 and hi-1-bodies[-1][0]<=4)
    z=crop['punch'];x0=(1-1/z)*crop['focus_x'];y0=(1-1/z)*crop['focus_y']
    # Do not use a good shoulder observation at 5 Hz to excuse a cut-off
    # forehead or a drifting track between samples. Check every displayed face.
    pad=.015/z
    for x,y,w,h in faces.values():
        require(x0+pad<=x-w/2<x+w/2<=x0+1/z-pad and y0+pad<=y-h/2<y+h/2<=y0+1/z-pad)
    return dict(scene_id=scene['id'],start=round(left-scene['start'],8),end=round(right-scene['start'],8),
                **crop,crop_width=round(seal['size'][0]/z),crop_height=round(seal['size'][1]/z),
                body_share=round(median(areas)*z*z,6),foreground_share=round(actual,6),whole_sentence=True)


def _context(jobdir,data,jid,chapter,draft):
    path=proof_path(jobdir,jid,chapter['id'],sentence=True)
    mark=binding(data,jid,chapter);spec=cut_spec(draft['scenes'])
    require(chapter['second_pass']['passed'] is True and all(re.fullmatch('[a-f0-9]{64}',mark[k]) for k in ('source','captions','edit'))
            and spec==cut_spec(chapter['scenes']) and len({s[0] for s in spec})==len(spec)
            and all(0<=number(a)<number(b)<=number(data['info']['duration']) and .9<=number(t)<=1.18 for _,a,b,t in spec))
    size=[data['info'][k] for k in ('width','height')]
    require(all(type(v) is int and 1<=v<=32768 for v in size))
    clock=load_review(jobdir,data,jid,chapter['id'],draft['scenes'])
    require(clock and clock['checked']>0)
    return path,dict(version=VERSION,parent=mark,spec=signature(spec),size=size,clock=clock['token'])


def save_sentence_proof(jobdir,data,jid,chapter,draft,evidence):
    """Local trusted writer only. All measurements are private and may be removed independently."""
    path,seal=_context(jobdir,data,jid,chapter,draft)
    projection=_measure(data,chapter,draft['scenes'],seal,evidence)
    atomic(path,dict(seal=seal,measurement=evidence))
    return projection


def load_sentence_proof(jobdir,data,jid,chapter,draft):
    try:
        path,seal=_context(jobdir,data,jid,chapter,draft)
        if not path.is_file():return None
        record=json.loads(path.read_text())
        require(set(record)=={'seal','measurement'} and record['seal']==seal)
        return _measure(data,chapter,draft['scenes'],seal,record['measurement'])
    except INVALID:
        return None
