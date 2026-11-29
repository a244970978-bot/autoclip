"""Configure a locked edit locally. A relationship shot is NOT a speaker attribution."""
import json
import math
from statistics import median
import tempfile
from pathlib import Path
from subprocess import SubprocessError

from backend.core.project_cancellation import ProjectDeleted, JobStopped
from backend.services.candidate_receipts import receipt_file
from backend.services.local_captions import CaptionError, atomic

V = 'postcut_av_2'
LEGACY = 'postcut_av_1'
SPEAKER_TARGET = 1 / 3
SPEAKER_CAP = 2.4
TOOLS = Path(__file__).resolve().parents[2] / '.local/prepared'
WIDE = dict(punch=1., focus_x=.5, focus_y=.5)


def clamp(x, a=0., b=1.):
    return max(a, min(b, x))


def camera(side, cx, cy, max_zoom=1.65):
    side = clamp(side, 1/max_zoom, 1)
    if side > .948:
        return WIDE.copy()
    return dict(punch=round(1/side, 5), focus_x=round(clamp((cx-side/2)/(1-side)), 5),
                focus_y=round(clamp((cy-side/2)/(1-side)), 5))


def group_camera(faces, layout):
    """Keep EVERY observed face/shoulder in context, including sporadic edge candidates."""
    if not layout or not all(o.get('ok') for o in layout) or not faces:
        return {}
    if sum(len(f)>=2 for f in faces)<.50*len(faces):
        return {}
    boxes = [(x-w/2, y-h/2, x+w/2, y+h/2) for frame in faces for x,y,w,h,*_ in frame]
    for obs in layout:
        boxes.extend((x-w/2,y-h/2,x+w/2,y+h/2) for x,y,w,h in obs['faces'])
        boxes.extend((x-w/2,y-.105,x+w/2,y+.15) for x,y,w in obs['shoulders'])
    l,t = (clamp(min(b[i] for b in boxes)-.06) for i in (0,1))
    r,b = (clamp(max(b[i] for b in boxes)+.06) for i in (2,3))
    return camera(max(r-l,b-t,.635), (l+r)/2,(b+t)/2)


def _upper_body(face, poses):
    """Match a single, complete SAME-person head/shoulder/hip skeleton to the ASD face."""
    x,y,w,h = (face[k] for k in ('x','y','w','h'))
    matches=[]
    for points in poses:
        if (len(points)!=5 or any(len(pt)!=2 or not all(math.isfinite(v) and 0<v<1 for v in pt)
                                  for pt in points)):
            continue
        (nx,ny),ls,rs,lh,rh = points
        if abs(nx-x)>.50*w or abs(ny-y)>.57*h:
            continue
        sx,sy=(ls[0]+rs[0])/2,(ls[1]+rs[1])/2
        hip_y=(lh[1]+rh[1])/2
        sw=abs(ls[0]-rs[0])
        if not (w*.75<=sw<=w*4.8 and .10*h<=sy-ny<=2*h and .42*h<=hip_y-sy<=4.6*h
                and abs(sx-nx)<=sw*.75 and abs(lh[1]-rh[1])<=1.5*h):
            continue
        # A shoulder-to-shoulder skeleton is inside clothing: permit sleeve/torso
        # width. This is a framing envelope, not a foreground pixel mask.
        left=min(x-w*.57, min(ls[0],rs[0],lh[0],rh[0])-.10*sw)
        right=max(x+w*.57,max(ls[0],rs[0],lh[0],rh[0])+.10*sw)
        top=min(y-.60*h,ny-.58*h)
        bottom=max(lh[1],rh[1])+.08*h
        if not (0<=left<right<=1 and 0<=top<bottom<=1):
            continue  # The source already clips this envelope; don't invent the missing body.
        matches.append((left,top,right,bottom))
    # A camera target must not depend on the enumeration order of overlapping poses.
    return matches[0] if len(matches)==1 else False if matches else None


def speaker_camera(face, observations, source_size, previous=None):
    """Target ≈ one third by upper-body bounding area; keep the full measured upper body."""
    if not observations or not source_size or min(source_size)<=0:
        return None
    boxes=[_upper_body(face,g.get('upper_bodies',[])) for g in observations]
    if any(box is False for box in boxes):
        return None
    present=[box for box in boxes if box is not None]
    if len(present)<max(3,math.ceil(.75*len(boxes))):
        return None
    areas=[(r-l)*(b-t) for l,t,r,b in present]
    if min(areas)<=0 or max(areas)>1.75*min(areas):
        return None
    l,t=min(k[0] for k in present),min(k[1] for k in present)
    r,b=max(k[2] for k in present),max(k[3] for k in present)
    # A zoom z increases normalized bounding area by z². In a close source
    # shot it is correct not to magnify. Leave room for head/shoulders across the interval.
    side=max(math.sqrt(median(areas)/SPEAKER_TARGET),(r-l)/.90,(b-t)/.90)
    # Keep at least a 560x315 source crop (orientation independent) when possible;
    # a lower resolution original is not an invitation to enlarge its pixels.
    long_edge,short_edge=max(source_size),min(source_size)
    cap=clamp(min(long_edge/560,short_edge/315),1,SPEAKER_CAP)
    result=camera(side,(l+r)/2,(t+b)/2,cap)
    if previous and abs(previous['punch']/result['punch']-1)<.065:
        # A held shot is easier to watch than numerical jumps in a noisy hip/shoulder fit.
        old_side=1/previous['punch']; x0=(1-old_side)*previous['focus_x']; y0=(1-old_side)*previous['focus_y']
        if (x0+.025*old_side <= l and r <= x0+.975*old_side and
                y0+.025*old_side <= t and b <= y0+.975*old_side and
                abs(x0+old_side/2-(l+r)/2)<.045*old_side and abs(y0+old_side/2-(t+b)/2)<.045*old_side):
            return {k:previous[k] for k in WIDE}
    return result


def binding(data,jid,chapter):
    return dict(version=V,source=data['source_sha256'],captions=data['subtitle_sha256'],
                job=jid,clip=chapter['id'],edit=chapter['second_pass']['edit_hash'])


def context_windows(faces, layouts, duration, base):
    # A person at the edge of one moment should protect that moment, not force
    # the entire twenty-second answer wide. Each held crop protects the union
    # of all detections, including a guard either side of the shot change.
    if duration < 3: return []
    count=max(1,math.floor(duration/3.0))
    result=[]
    for k in range(count):
        lo,hi = round(25*duration*k/count),round(25*duration*(k+1)/count)
        a,b=max(0,lo-8),min(len(faces),hi+8)
        cam=group_camera(faces[a:b],layouts[a//5:(b+4)//5]) or WIDE
        if cam['punch']-base['punch']>=.10:
            result.append(dict(kind='group',start=lo/25,end=min(hi/25,duration),**cam))
    return result


def compose_windows(base,groups,speakers,span):
    # Resolve overlaps on the locked shot clock, never split or move an editorial cut.
    points=sorted({0.,span}|{float(w[k]) for w in groups+speakers for k in ('start','end')})
    result=[]
    for a,b in zip(points,points[1:]):
        if b-a<.001: continue
        live=next((w for w in [*speakers,*groups] if w['start']<=a and w['end']>=b),None)
        if not live: continue
        props={k:live[k] for k in ('kind','focus_x','focus_y','punch')}
        if result and result[-1]['end']==a and result[-1]['kind']==props['kind'] and all(
                result[-1][k]==props[k] for k in ('focus_x','focus_y','punch')):
            result[-1]['end']=b
        else:
            result.append(dict(start=a,end=b,**props))
    return result if len(result)<=24 else []


def steady_speaker_windows(speakers, rows, scene):
    """Keep a single continuous, evidence-backed crop for a complete timed utterance.

    Subtitle rows may end mid-sentence. Do not assemble fragments of two different
    face tracks, bridge evidence gaps, or use punctuation as *speaker* evidence.
    Rows remain in original source time; the picture windows are shot-relative.
    """
    ends = ('.', '!', '?', '。', '！', '？')
    def terminal(row):
        return row['text'].rstrip().rstrip('”’」』）)').rstrip().endswith(ends)
    groups = []
    first = None
    orphan = False
    prior = None
    a, b = scene['start'], scene['end']
    for row in rows:
        if row['start'] >= b:
            break
        opener = prior is None or terminal(prior)
        prior = row
        if row['end'] <= a:
            continue
        if first is None:
            first = row['start']
            orphan = not opener or first < a
        if terminal(row):
            if not orphan and row['end'] <= b and (row['end']-first)/scene.get('tempo',1) >= 1.8:
                groups.append((first-a, row['end']-a))
            first = None
    result = []
    for left, right in groups:
        hits = [w for w in speakers if w['kind']=='speaker' and w['start'] <= left and right <= w['end']]
        if len(hits)==1:
            result.append(dict(hits[0], start=left, end=right))
    return result


def analyze_shot(video,scene,run,source_size=None,*,region_analyzer=None,sentence_rows=None):
    from backend.utils.ffmpeg_utils import get_ffmpeg_path
    import numpy as np
    a,b=scene['start'],scene['end']; span=b-a
    settings=dict(id=scene['id'],start=a,end=b,**WIDE,framing_windows=[],check='unavailable')
    helpers=[TOOLS/'local-mouth-observations',TOOLS/'local-scene-observations']
    if not .40 <= span <= 158 or not all(f.is_file() and not f.is_symlink() for f in helpers):
        return settings
    before=[get_ffmpeg_path(),'-nostdin','-v','error','-protocol_whitelist','file,pipe',
            '-ss',str(a),'-i',str(video),'-t',str(span)]
    def execute(argv,timeout):
        return run(list(map(str,argv)),capture_output=True,check=True,timeout=timeout).stdout
    try:
        with tempfile.TemporaryDirectory(prefix='postcut-spatial-') as td:
            execute(before+['-map','0:v:0','-an','-vf',"fps=25,scale='min(iw,960)':-2",'-q:v','3',Path(td)/'f%05d.jpg'],100)
            frames=sorted(Path(td).glob('f*.jpg'))
            if len(frames)<8 or abs(len(frames)/25-span)>.12:
                return settings
            faces=[]; geometry=[]
            for i in range(0,len(frames),120):
                chunk=frames[i:i+120]
                lines=execute([helpers[0],*chunk],120).decode().splitlines()
                if len(lines)!=len(chunk) or any(s.split()[1]!='1' for s in lines):
                    return settings
                faces.extend([[list(map(float,box.split(','))) for box in s.split()[3:]] for s in lines])
            for i in range(0,len(frames),300):
                geometry.extend(json.loads(s) for s in execute([helpers[1],*frames[i:i+300:5]],150).splitlines())
            if len(geometry)!=(len(frames)+4)//5 or not all(z['ok'] for z in geometry):
                return settings
            settings.update(group_camera(faces, geometry) or WIDE)
            groups=context_windows(faces,geometry,span,settings)
            settings['framing_windows']=groups if len(groups)<=24 else []
            settings['check']='short_shot' if span<1.6 else 'model_unavailable'
            if span<1.6 or not (TOOLS/'lr-asd-postcut').is_dir():
                return settings
            # Float AAC decodes can exceed full scale; the model expects normalized
            # signed-16 PCM. Quantize its private input, never the edited soundtrack.
            raw=execute(before+['-map','0:a:0','-ac','1','-ar','16000','-f','s16le','pipe:1'],40)
            pcm=np.frombuffer(raw,'<i2').astype(np.float32)/32768.
            from backend.services.postcut_asd import active_regions
            audit={}
            regions=(region_analyzer or active_regions)(frames,faces,pcm,audit=audit)
            settings['audit']=audit
            speakers=[]
            settings['check']='compared'
            for region in regions:
                start,end=region['start'],min(region['end'],span)
                if not 0<=start<end<=span or end-start<.75:
                    continue
                lo,hi=max(0,math.ceil(start*5-1e-7)),min(len(geometry),math.ceil(end*5-1e-7))
                previous=speakers[-1] if speakers and abs(speakers[-1]['end']-start)<.00001 else None
                view=speaker_camera(region,geometry[lo:hi],source_size,previous)
                if view is not None:
                    speakers.append(dict(kind='speaker',start=round(start,5),end=round(end,5),**view))
            if sentence_rows is not None:
                speakers=steady_speaker_windows(speakers,sentence_rows,scene)
            settings['framing_windows']=compose_windows(settings,groups,speakers,span)
    except (ProjectDeleted, JobStopped, CaptionError):
        raise
    except (OSError,ValueError,ImportError,RuntimeError,SubprocessError):
        # A failed local model never selects a person. Validated group fit may survive.
        settings['check']='unavailable'
    return settings


def write_framing(jobdir,data,jid,chapter,video,run,*,steady_sentence=False):
    if chapter.get('second_pass',{}).get('passed') is not True:
        return
    info=data.get('info',{})
    size=(info.get('width') or 0,info.get('height') or 0)
    opts={'sentence_rows':data['cues']} if steady_sentence else {}
    configs=[analyze_shot(video,s,run,size,**opts) for s in chapter['scenes']]
    atomic(receipt_file(jobdir,chapter['id'],'postcut-framing'),dict(**binding(data,jid,chapter),settings=configs))


def apply_framing(jobdir,data,jid,chapter,draft):
    from backend.services.studio.models import Scene
    try:
        path = receipt_file(jobdir,chapter['id'],'postcut-framing',read=True)
        if path.is_symlink() or not path.is_file() or path.stat().st_size>100_000:
            return draft
        receipt=json.loads(path.read_text())
        bound=binding(data,jid,chapter)
        if receipt.get('version')==LEGACY:
            bound['version']=LEGACY  # Preserve existing, narrower cuts; never relabel them as one-third.
        if any(receipt.get(k)!=v for k,v in bound.items()):
            return draft
        out=[]
        for wanted,config in zip(draft['scenes'],receipt['settings'],strict=True):
            if any(config[k]!=wanted[k] for k in ('id','start','end')):
                return draft
            values={k:config[k] for k in ('punch','focus_x','focus_y','framing_windows')}
            if (values['punch']>1.65 or any(v['punch']>(SPEAKER_CAP if v.get('kind')=='speaker' and
                    bound['version']==V else 1.65) for v in values['framing_windows'])):
                return draft
            out.append(Scene.model_validate(dict(wanted,**values)).model_dump())
        return dict(draft,scenes=out)
    except (OSError,AttributeError,KeyError,ValueError,TypeError):
        return draft


# Bounds the additional work after the separately reviewed primary pick. Missing or
# skipped receipts remain absent: an original subtitle is not a verified cut-clock.
BOARD_ALTERNATIVE_LIMIT = 12


def frame_board_alternatives(folder, data, job, report, pick, video, run, progress, *,
                             check=None, preview=None, writer=None, clock=None, terms=None, checkpoint=None):
    """Finalize only eligible board alternatives, inside the primary's lazy V3 scope."""
    from backend.services.editorial_preselection import POLICY, verified
    from backend.services.integrated_v3 import MODEL, PIPELINE
    if (not data.get('board') or not pick or job.get('one_click') is not True or
            job.get('pipeline') != PIPELINE or job.get('hearing_model') != MODEL or
            job.get('hearing_policy') != POLICY or report.get('hearing_policy') != POLICY):
        return
    scope = report.get('scope')
    if (not isinstance(scope,(list,tuple)) or len(scope)!=2 or scope[0]!=0 or
            not isinstance(scope[1],(int,float)) or not math.isfinite(scope[1]) or
            abs(scope[1]-data['info']['duration'])>.05):
        return
    from backend.core import project_cancellation
    from backend.services.caption_term_review import build_review as term_review
    from backend.services.final_caption_alignment import build_review as clock_review
    from backend.services.local_captions import CaptionWorkspace
    check = check or verified
    preview = preview or CaptionWorkspace._preview_draft
    writer = writer or write_framing
    clock = clock or clock_review
    terms = terms or term_review
    checkpoint = checkpoint or project_cancellation.checkpoint

    chosen=[]; seen={pick['chapter_id']}
    for chapter in report['chapters']:
        cid=chapter['id']
        if cid in seen or not check(chapter,data,report['editing_request']):
            continue
        draft=preview(data,report,chapter)
        if not draft:
            continue
        scenes=draft['scenes']
        if not 1<=len(scenes)<=30 or not 0<sum(s['end']-s['start'] for s in scenes)<=160:
            continue
        chosen.append((chapter,draft));seen.add(cid)
        if len(chosen)==BOARD_ALTERNATIVE_LIMIT:break
    for i,(chapter,draft) in enumerate(chosen):
        checkpoint()
        progress(i,len(chosen),'speaker_frame')
        writer(folder,data,job['id'],chapter,video,run,steady_sentence=True)
        checkpoint()
        progress(i,len(chosen),'postcut_captions')
        final = apply_framing(folder,data,job['id'],chapter,draft)
        # The clock keeps original cue IDs but measures the *finished* cut's tempo, order and edges.
        # No synthetic timing label on a failed decoder; the player validates the receipt on read.
        keyed={s['id']:s for s in chapter['scenes']}
        exact=dict(chapter,scenes=[dict(keyed[s['id']],**s) for s in final['scenes']])
        clock(folder,data,job['id'],exact,video,run,model_name=MODEL)
        checkpoint()
        terms(folder,data,job['id'],chapter['id'],final,video,run,model_name=MODEL)
    if chosen:
        progress(len(chosen),len(chosen),'postcut_captions')
