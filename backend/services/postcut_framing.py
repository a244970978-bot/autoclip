"""Configure a locked edit locally. A relationship shot is NOT a speaker attribution."""
import json
import math
import tempfile
from pathlib import Path
from subprocess import SubprocessError

from backend.core.project_cancellation import ProjectDeleted, JobStopped
from backend.services.local_captions import CaptionError, atomic

V = 'postcut_av_1'
TOOLS = Path(__file__).resolve().parents[2] / '.local/prepared'
WIDE = dict(punch=1., focus_x=.5, focus_y=.5)


def clamp(x, a=0., b=1.):
    return max(a, min(b, x))


def camera(side, cx, cy):
    side = clamp(side, 1/1.65, 1)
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


def speaker_camera(face, observation):
    # A medium shot (face, shoulders, hands/nearby interlocutor), not an enlarged face box.
    x,y,w,h = (face[k] for k in ('x','y','w','h'))
    neighbours=[s for s in observation.get('shoulders',[]) if abs(s[0]-x)<.20 and abs(s[1]-y)<.30]
    l,r=x-max(w*.9,.09),x+max(w*.9,.09)
    top,bot=y-h*.85,y+max(.29,2.25*h)
    for cx,cy,sw in neighbours:
        l,r=min(l,cx-sw*.6),max(r,cx+sw*.6)
        top,bot=min(top,cy-.1),max(bot,cy+.19)
    return camera(max(r-l+.08,bot-top+.075,.608), (l+r)/2, (top+bot)/2)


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


def analyze_shot(video,scene,run):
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
            pcm=np.frombuffer(execute(before+['-map','0:a:0','-ac','1','-ar','16000','-f','f32le','pipe:1'],40),'<f4')
            from backend.services.postcut_asd import active_regions
            audit={}
            regions=active_regions(frames,faces,pcm,audit=audit)
            settings['audit']=audit
            speakers=[]
            settings['check']='compared'
            for region in regions:
                start,end=region['start'],min(region['end'],span)
                if not 0<=start<end<=span or end-start<.75:
                    continue
                lo,hi=int(start*5),min(len(geometry),math.ceil(end*5)+1)
                view=speaker_camera(region,{'shoulders':[s for g in geometry[lo:hi] for s in g['shoulders']]})
                if view['punch']>1:
                    speakers.append(dict(kind='speaker',start=round(start,5),end=round(end,5),**view))
            settings['framing_windows']=compose_windows(settings,groups,speakers,span)
    except (ProjectDeleted, JobStopped, CaptionError):
        raise
    except (OSError,ValueError,ImportError,RuntimeError,SubprocessError):
        # A failed local model never selects a person. Validated group fit may survive.
        settings['check']='unavailable'
    return settings


def write_framing(jobdir,data,jid,chapter,video,run):
    if chapter.get('second_pass',{}).get('passed') is not True:
        return
    configs=[analyze_shot(video,s,run) for s in chapter['scenes']]
    atomic(jobdir/'postcut-framing.json',dict(**binding(data,jid,chapter),settings=configs))


def apply_framing(jobdir,data,jid,chapter,draft):
    from backend.services.studio.models import Scene
    path=jobdir/'postcut-framing.json'
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size>100_000:
            return draft
        receipt=json.loads(path.read_text())
        if any(receipt.get(k)!=v for k,v in binding(data,jid,chapter).items()):
            return draft
        out=[]
        for wanted,config in zip(draft['scenes'],receipt['settings'],strict=True):
            if any(config[k]!=wanted[k] for k in ('id','start','end')):
                return draft
            values={k:config[k] for k in ('punch','focus_x','focus_y','framing_windows')}
            if any(v['punch']>1.65 for v in [values,*values['framing_windows']]):
                return draft
            out.append(Scene.model_validate(dict(wanted,**values)).model_dump())
        return dict(draft,scenes=out)
    except (OSError,AttributeError,KeyError,ValueError,TypeError):
        return draft
