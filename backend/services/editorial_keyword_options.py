"""Offer IDs of actual source words, never suggested replacements or acoustic observations."""
import re
from backend.services.studio.cjk_segment import break_units

STOP={'但是','可是','不过','因为','所以','然后','现在','这个','那个','我们','他们','就是','这个事情','的话','其实','觉得','这种','那种','一个','一些','是的','当时','东西','这样','那样','比较','可能','什么','怎么','也就','就是这样'}
WORD=re.compile(r'^[\w+-]+$',re.UNICODE)


def menus(anchors):
    from backend.services.editorial_hearing import normalize,VAGUE
    result={}
    for role,rows in anchors.items():
        line=''.join(r['text'] for r in rows)
        # Work in ordinary displayed wording, while returning an exact contiguous source slice.
        try:
            from backend.services.local_emphasis import simplified
            form=simplified(line)
        except RuntimeError:form=line
        if len(form)!=len(line):form=line
        spans=[];offset=0
        for unit in break_units(form):
            a=form.find(unit,offset)
            if a<0:continue
            b=a+len(unit);offset=b
            if not WORD.fullmatch(unit):continue
            spans.append((a,b))
        options=[]
        for width in (1,2,3):
            for i in range(len(spans)-width+1):
                g=spans[i:i+width]
                if any(b!=a for (_,b),(a,_) in zip(g,g[1:])):continue
                item=line[g[0][0]:g[-1][1]]
                key=normalize(item)
                if (2<=len(key)<=8 and key not in STOP|VAGUE and item not in options
                        and not any(t in key for t in ('就是说','我觉得'))):
                    options.append(item)
                if len(options)>=96:break
            if len(options)>=96:break
        result[role]={'k'+str(n+1):v for n,v in enumerate(options)}
    return result


def choose(anchors,ask):
    opts=menus(anchors)
    if not all(opts.values()):return None
    schema={'type':'object','properties':{k:{'type':'array','items':{'type':'string','enum':list(v)},
            'minItems':1,'maxItems':5} for k,v in opts.items()},'required':list(opts),'additionalProperties':False}
    raw=ask(opts,schema)
    if not isinstance(raw,dict) or set(raw)!=set(opts):return None
    out={}
    for k,menu in opts.items():
        ids=raw[k]
        if (not isinstance(ids,list) or not 1<=len(ids)<=5 or any(not isinstance(x,str) for x in ids)):return None
        # An exact offered spelling can also be recovered from runtimes without constrained output.
        if not all(i in menu or i in menu.values() for i in ids):return None
        out[k]=list(dict.fromkeys(menu.get(i,i) for i in ids))
    return out
