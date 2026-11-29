"""Opt-in, isolated review of ONE locked shot. No downloads, face IDs or writes.

Reference geometry: Junhua-Liao/LR-ASD Columbia_test.py (e9b0ea34), followed
by the 1–6 second ensemble from DeepTalk-ASD LR_ASD_ONNX/demo_onnx.py
(f33d15e0). Graphs, MFCC, eligibility and decision thresholds are shared with
the normal pass. Scores are logits, never identity or reach probabilities.
"""
from collections import defaultdict
from itertools import groupby
import re

import numpy as np

from backend.services import postcut_asd as base

DURATIONS = ((1,3), (2,3), (3,2), (4,1), (5,1), (6,1))
MAX_SECONDS = 65


def _crop(images, track, lo, hi):
    from PIL import Image, ImageOps
    standard = base._face_sequence(images, track, lo, hi)
    if standard is None:
        return None  # Same visibility, mouth landmarks, coverage and quality checks.
    _, face, moving = standard
    w,h = images[0].size
    keys = sorted(track)
    raw = np.array([track[k][:4] for k in keys])
    # Interpolate isolated missed detections; eligibility itself is never interpolated.
    t = np.arange(keys[0],keys[-1]+1)
    box = np.stack((np.interp(t,keys,raw[:,0])*w, np.interp(t,keys,raw[:,1])*h,
                    np.interp(t,keys,np.maximum(raw[:,2]*w,raw[:,3]*h)/2)),axis=1)
    smooth = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(box,((6,6),(0,0))),13,axis=0),axis=2)
    sequence = []
    for i,img in enumerate(images):
        x,y,r = smooth[lo+i-keys[0]]
        pad = int(1.8*r)
        frame = ImageOps.expand(img,border=pad,fill=110)
        x,y = x+pad,y+pad
        rect = frame.crop((int(x-1.4*r),int(y-r),int(x+1.4*r),int(y+1.8*r)))
        norm = rect.resize((224,224),Image.Resampling.BILINEAR)
        sequence.append(np.asarray(norm.crop((56,56,168,168))))
    pixels=np.stack(sequence)
    if np.median(np.std(pixels,axis=(1,2))) < 6:
        return None
    return pixels, face, moving


def _ensemble(vis, pcm, sessions):
    """One uninterrupted track; use the same controls throughout every duration."""
    audio, visual, fused = sessions
    features = base._mfcc(pcm,len(vis))
    sounds = (features,base._mfcc(np.zeros_like(pcm),len(vis)),np.roll(features,50,axis=1))
    sm = np.zeros((3,len(vis)),np.float32)
    for seconds,weight in DURATIONS:
        for i in range(0,len(vis),seconds*25):
            end=min(i+seconds*25,len(vis))
            ve=visual.run(None,{'visual_feature':vis[None,i:end].astype(np.float32)})[0]
            for k,sound in enumerate(sounds):
                ae=audio.run(None,{'audio_feature':sound[:,i*4:end*4]})[0]
                out=fused.run(None,{'audio_embed':ae,'visual_embed':ve})[0].reshape(-1)
                if len(out)!=end-i or not np.isfinite(out).all():
                    raise ValueError('asd_invalid_model_output')
                sm[k,i:end] += weight*out
    return np.round(sm/sum(w for _,w in DURATIONS),1)


def confirmed(scores, motion):
    winners=set()
    for lo,stats in scores.items():
        k=base._winner(stats)
        if k is not None and motion[lo][k]:
            winners.add((lo,k))
    return sorted((lo,k) for lo,k in winners if (lo-25,k) in winners or (lo+25,k) in winners)


def active_regions(frames,faces,pcm,*,audit=None):
    from PIL import Image
    pcm=np.asarray(pcm,dtype=np.float32)
    if (len(faces)!=len(frames) or len(frames)>MAX_SECONDS*25 or pcm.ndim!=1
            or not np.isfinite(pcm).all() or np.max(np.abs(pcm),initial=0)>1.001
            or abs(len(pcm)-640*len(frames))>1280):
        raise ValueError('asd_frame_audio_alignment')
    sessions=base._sessions(base._weights(base.ROOT))
    n=min(len(frames),len(pcm)//640)
    tracks=base._tracks(faces)
    good=defaultdict(dict);needed={};motion={};count=0
    for lo in range(0,n,25):
        hi=min(lo+25,n)
        if hi-lo<20 or np.mean(pcm[lo*640:hi*640]**2)<1e-5:
            continue
        shown=[k for k,t in enumerate(tracks) if any(i in t for i in range(lo,hi))]
        if not shown or len(shown)>8:
            continue
        images=[]
        for path in frames[lo:hi]:
            with Image.open(path) as img:
                images.append(img.convert('L'))
        if any(im.size!=images[0].size for im in images):
            raise ValueError('asd_mixed_frame_dimensions')
        eligible={}
        for k in shown:
            seq=_crop(images,tracks[k],lo,hi)
            if seq is not None:
                count+=len(seq[0])
                if count>4000:
                    raise ValueError('asd_review_memory_limit')
                good[k][lo]=seq
                eligible[k]=seq[2]
        if len(eligible)==len(shown):
            needed[lo]=set(eligible);motion[lo]=eligible
    scores=defaultdict(dict)
    for k,groups in good.items():
        for _,run in groupby(enumerate(sorted(groups)),key=lambda p:p[1]-25*p[0]):
            keys=[lo for _,lo in run]
            if not any(lo in needed for lo in keys):
                continue
            start=keys[0]
            vis=np.concatenate([groups[lo][0] for lo in keys])
            sm=_ensemble(vis,pcm[start*640:(start+len(vis))*640],sessions)
            for lo in keys:
                if lo in needed:
                    scores[lo][k]=sm[:,lo-start:lo-start+len(groups[lo][0])]
    if any(set(scores[lo])!=keys for lo,keys in needed.items()):
        raise ValueError('asd_missing_competitor')
    wins=confirmed(scores,motion)
    if audit is not None:
        audit.update(method='offline_multiduration_1',engines=3,scored_windows=len(needed),accepted_windows=len(wins))
    return [dict(start=lo/25,end=min(lo+25,n)/25,**dict(zip(('x','y','w','h'),map(float,good[k][lo][1])))) for lo,k in wins]


def review_candidate_scene(workspace,pid,jid,cid,index,run):
    """For the local deny-network worker/operator, not an HTTP endpoint or automatic job.

    Returns a numeric, revision-bound configuration for this scene in memory. Does not
    replace a sidecar or approve an export. Caller checks the binding before using it.
    """
    from backend.services import postcut_framing as framing
    from backend.services.local_captions import CaptionError, digest
    from backend.services.final_caption_alignment import cut_spec

    if (not isinstance(jid,str) or not re.fullmatch(r'[a-f0-9]{32}',jid)
            or not isinstance(cid,str) or not re.fullmatch(r'[TR][0-9]{2}',cid) or type(index) is not int):
        raise CaptionError('not_found')
    def validated():
        p=workspace.path(pid); raw=p/'raw'; vid=raw/'input.mp4'; srt=raw/'input.srt'
        if any(path.is_symlink() for path in (p/'caption-project.json',raw,vid,srt)):
            raise CaptionError('not_found')
        data=workspace.load(pid)
        _,report=workspace._analysis_result(data,jid)
        if (data.get('id')!=pid or not report or not workspace.primary_pick(data,report)
                or digest(vid)!=data.get('source_sha256') or digest(srt)!=data.get('subtitle_sha256')):
            raise CaptionError('not_found')
        chapter=next((c for c in report['chapters'] if c.get('id')==cid),None)
        if (not chapter or chapter.get('mode')!='hook_first' or not workspace._preview_draft(data,report,chapter)
                or not 0<=index<len(chapter['scenes'])):
            raise CaptionError('not_found')
        scene=chapter['scenes'][index]
        if not 1.8<=scene['end']-scene['start']<=MAX_SECONDS:
            raise CaptionError('not_found')
        key=dict(**framing.binding(data,jid,chapter),cuts=cut_spec(chapter['scenes']),scene_index=index)
        return key,vid,scene,(data['info']['width'],data['info']['height'])
    key,vid,scene,size=validated()
    result=framing.analyze_shot(vid,scene,run,size,region_analyzer=active_regions)
    if validated()[0]!=key:
        raise CaptionError('not_found')
    return dict(binding=key,config=result)
