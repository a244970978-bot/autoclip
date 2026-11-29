"""Private, revision-bound caption overlay. Never rewrite the transcript used to select the cut."""
from backend.services import postcut_model

import json
import os
import re
import stat
from subprocess import SubprocessError

from backend.core.project_cancellation import JobStopped, ProjectDeleted, ServiceRestarted
from backend.services.candidate_receipts import receipt_file
from backend.services.final_caption_alignment import cut_spec, signature
from backend.services.local_captions import CaptionError, atomic

VERSION = 'local_term_review_1'
NAME = re.compile(r'[A-Za-z0-9\u3400-\u9fff]{2,25}\Z')


def _json_file(path, limit):
    # Do not follow symlinks, open pipes, or read unbounded IME/project files.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as file:
        st = os.fstat(file.fileno())
        if not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= limit:
            raise ValueError('invalid private file')
        raw = file.read(limit + 1)
        if len(raw) > limit:
            raise ValueError('oversized private file')
        return json.loads(raw)


def vocabulary(meta):
    names, aliases, collisions = ['AI'], {}, set()
    if meta.is_symlink(): raise ValueError('invalid metadata directory')
    for name in ('glossary.json', 'ime-term-inbox.json'):
        try:
            value = _json_file(meta/name, 65536)['terms']
        except FileNotFoundError:
            continue
        if name == 'glossary.json' and isinstance(value, str):
            items=value.splitlines()
        elif name == 'ime-term-inbox.json' and isinstance(value, list):
            items=value
        else:
            raise ValueError('invalid project glossary')
        for item in items[:300]:
            if not isinstance(item, str): continue
            pieces = [part.strip() for part in item.split('=>')]
            if (len(pieces)>2 or not NAME.fullmatch(pieces[-1]) or pieces[-1].isdecimal()
                    or (name=='ime-term-inbox.json' and len(pieces)!=1)): continue
            word=pieces[-1]
            names.append(word)
            if len(pieces)==2 and 2<=len(pieces[0])<=25:
                if pieces[0] in aliases and aliases[pieces[0]]!=word: collisions.add(pieces[0])
                aliases[pieces[0]]=word
    names=list(dict.fromkeys(names)); aliases={k:v for k,v in aliases.items() if k not in collisions and k not in names}
    return names,aliases


def _binding(data,jid,cid,scenes,terms,aliases):
    return dict(version=VERSION,source=data['source_sha256'],sub=data['subtitle_sha256'],
                job=jid,clip=cid,spec=signature(cut_spec(scenes)),vocab=signature([terms,aliases]))


def build_review(jobdir,data,jid,cid,draft,video,run,*,decoder=None,corrector=None,model_name="small"):
    from backend.services.caption_term_audio import decode_term_readings
    from backend.services.caption_term_correction import suggest_fixes
    path = receipt_file(jobdir,cid,'caption-terms')
    try:
        names,aliases=vocabulary(jobdir.parent)
    except (OSError,ValueError,TypeError,KeyError):
        # A corrupt optional inbox must not stop editorial work or revive an old corrected preview.
        atomic(path,{'version':VERSION,'status':'invalid_vocabulary','fixes':[]})
        return {'status':'unavailable','checked':0,'heard':0,'corrected':0,'term_count':0,'changed_terms':0}
    evidence=_binding(data,jid,cid,draft['scenes'],names,aliases)
    fixes=[]; checked=0; heard=0; status='unavailable'; matched_terms=set()
    try:
        args=(video,draft,data['cues'],names,run)
        listens=decoder(*args) if decoder else decode_term_readings(*args,model_name=model_name)
        for n,rows,pair,scoped in listens:
            if not pair or len(pair)!=2 or not pair[0]: continue
            heard+=len(rows)
            if not pair[1] or not scoped: continue
            checked+=len(rows)
            patches=(corrector or suggest_fixes)(rows,scoped,[{'hinted':False,'words':pair[0]},
                {'hinted':True,'words':pair[1]}],supported_aliases={k:v for k,v in aliases.items() if v in scoped})
            for f in patches:
                fixes.append([n,f['cue'],f['before'],f['after']]);matched_terms.update(f['terms'])
        status='checked' if checked else 'unavailable'
    except (JobStopped, ProjectDeleted, ServiceRestarted, CaptionError):
        raise
    except (OSError,ValueError,RuntimeError,ImportError,SubprocessError):
        fixes=[]; checked=heard=0; matched_terms.clear()
    evidence.update(postcut_asr=postcut_model.binding(model_name),status=status,checked=checked,heard=heard,fixes=fixes)
    evidence['checksum']=signature(evidence)
    atomic(path,evidence)
    return {'status':status,'checked':checked,'heard':heard,'corrected':len(fixes),'term_count':len(names),
            'changed_terms':len(matched_terms)}


def load_review(jobdir,data,jid,cid,scenes):
    try:
        r=_json_file(receipt_file(jobdir,cid,'caption-terms'),256*1024)
        if not isinstance(r,dict) or not postcut_model.compatible(r,data,jid):return None
        checksum=r.pop('checksum',None)
        if checksum!=signature(r):return None
        names,aliases=vocabulary(jobdir.parent)
        if any(r[k]!=v for k,v in _binding(data,jid,cid,scenes,names,aliases).items()):return None
        if (r['status'] not in ('checked','unavailable') or not isinstance(r['fixes'],list)
                or type(r['checked']) is not int or type(r['heard']) is not int
                or not 0<=len(r['fixes'])<=r['checked']<=r['heard']<=3000
                or bool(r['checked'])!=(r['status']=='checked')):return None
        rows={c['id']:c for c in data['cues']};seen=set()
        for n,k,old,new in r['fixes']:
            c=rows[k]
            if (type(n) is not int or not 0<=n<len(scenes) or (n,k) in seen or old!=c['text']
                    or old!=c.get('original_text',old) or not isinstance(new,str) or not new.strip() or old==new
                    or len(new)>550 or not new.isprintable() or not any(t in new for t in names)
                    or not scenes[n]['start']-1e-6<=c['start']<c['end']<=scenes[n]['end']+1e-6):return None
            seen.add((n,k))
        return {**r,'token':f'{jid}:{cid}:{signature(r)}'}
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError):
        return None
