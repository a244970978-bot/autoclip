"""Conservative written/spoken equivalence with source-time provenance (offline Mandarin).

Never equate homophones, silently guess an elided magnitude, or interpolate a word clock.
Only canonical cardinal numbers round-tripping to their explicit Chinese form get folded.
"""
import re
import sys
import unicodedata

DIGITS='零〇一二两三四五六七八九'
CHINESE=dict(zip(DIGITS,'001223456789'))
UNITS={'十':10,'百':100,'千':1000,'万':10000,'亿':100000000}
CHARS=DIGITS+'十百千万亿'
TAIL=('个百分点|人民币|公斤|千克|毫克|公里|千米|毫升|万元|亿元|小时|分钟|'
      '美元|欧元|英镑|港元|日元|角钱|分钱|块钱|英寸|英尺|海里|平方公里|平方米|立方米|'
      '摄氏度|华氏度|米每秒|公里每小时|公斤每亩|千瓦时|千瓦|毫安时|毫秒|克拉|毫克|毫升|毫米|厘米|分钟|小时|'
      '人次|名|家|户|人|只|条|批|本|瓶|支|班|桌|位|套|台|张|辆|页|倍|成|款|例|种|'
      '元|块|角|分|份|个|件|年|月|天|次|秒|克|吨|米|升|度|%|万|亿')
NUMBER=re.compile(rf'(?P<sign>[+负正-]?)(?P<pct>百分之)?(?P<neg>[+负正-]?)'
                  rf'(?P<int>[0-9{CHARS}]+)(?:(?:点|\.)(?P<frac>[0-9{DIGITS}]+))?')
PROTECTED=re.compile(rf'[a-z]+[a-z0-9]*|[+-正负]*[0-9{CHARS}]+(?:\.[0-9]+)?(?:多|余|来)?(?:{TAIL})?')
# 非常规、非正常 and 不/未/非 qualifiers are not this adverb. Keep ambiguous cases protected.
LOGIC=re.compile(r'没有|不是|不能|不用|不必|不要|不足|不可|不会|并非|除非|只要|只有|如果|必须|至少|最多|'
                 r'上限|下限|之前|之后|不|没|未|无|非(?!常(?:重视|重要|清楚|有用|容易|明确|喜欢|高兴|不错|好))|否|仅')


def _lexical(text, a, b):
    # Only unambiguous lexical 一, never all single-number tokens.
    return (text[a:b]=='一' and (text[b:b+1]=='般' or text[max(0,a-1):a] in ('唯','统')))


class _GuardedNumbers:
    def finditer(self,text):
        return (m for m in PROTECTED.finditer(text) if not _lexical(text,*m.span()))

    def findall(self,text):
        return [m.group() for m in self.finditer(text)]


SPECIAL=_GuardedNumbers()
HAN='零一二三四五六七八九'


def _spell(n):
    if n<10:return HAN[n]
    for scale,unit in ((10**8,'亿'),(10**4,'万'),(1000,'千'),(100,'百'),(10,'十')):
        if n>=scale:
            q,r=divmod(n,scale)
            return _spell(q)+unit+(('零' if r<scale//10 else '')+_spell(r) if r else '')
    raise ValueError('invalid cardinal')


def _integer(raw, following):
    if len(raw)>24:return None
    if all(c in CHINESE or c in '0123456789' for c in raw):
        # A digit string can be an identifier, phone number, year or leading-zero code.
        if (len(raw)>1 and any(c in CHINESE for c in raw)
                and '〇' not in raw and not (following=='年' and len(raw)==4)):
            # 三五元 can mean "three to five", not necessarily thirty-five. No guessing.
            return None
        return ''.join(CHINESE.get(c,c) for c in raw)
    if re.fullmatch(r'[1-9][0-9]{0,10}[万亿]',raw):
        return str(int(raw[:-1])*UNITS[raw[-1]])
    spelling=raw.replace('两','二').replace('〇','零')
    if not all(c in HAN or c in UNITS for c in spelling):return None
    total=section=digit=0
    for i,ch in enumerate(spelling):
        if ch in HAN:
            digit=HAN.index(ch)
        elif ch in '十百千':
            section+=(digit if digit or i else 1)*UNITS[ch]
            digit=0
        else:
            total+=(section+digit)*UNITS[ch]
            section=digit=0
    n=total+section+digit
    if not 0<n<10**12:return None
    exact=_spell(n)
    if spelling!=exact and not (exact.startswith('一十') and spelling==exact[1:]):
        return None  # e.g. 二百三: 203 vs conversational 230; don't interpret.
    return str(n)


def _merged(spans):
    return (min(a for a,_,_ in spans),max(b for _,b,_ in spans),min(p for _,_,p in spans))


def canonical_parts(parts):
    """Return canonical chars and aligned (source onset, offset, probability) per char."""
    chunks=[]; marks=[]
    for text,mark in parts:
        chunk=unicodedata.normalize('NFKC',text).casefold().replace('−','-')
        if sys.platform=='darwin' and not chunk.isascii():
            from backend.services.local_emphasis import simplified
            chunk=simplified(chunk)
        chunks.append(chunk);marks.extend([mark]*len(chunk))
    raw=''.join(chunks)
    out=[]; times=[]

    def literal(a,b):
        for i in range(a,b):
            ch=raw[i]
            if ch.isalnum() or ch in '%+-':
                out.append(ch);times.append(marks[i])
            elif ch=='.' and (raw[i+1:i+2].isdigit() or (i and raw[i-1].isdigit())):
                out.append('.');times.append(marks[i])
            elif (ch in ',、;:，；：/～~' or ch.isspace()) and 0<i<len(raw)-1 and all(
                    v.isdigit() or v in CHARS for v in (raw[i-1],raw[i+1])):
                # "3、5" is a list, not "35". Keep the delimiter in the compared sequence.
                out.append('、' if ch.isspace() else ch);times.append(marks[i])
    last=0
    for m in NUMBER.finditer(raw):
        a,b=m.span()
        literal(last,a);last=b
        if _lexical(raw,a,b):literal(a,b);continue
        integer=_integer(m['int'],raw[b:b+1])
        sign=m['sign'] or m['neg']
        if integer is None or (m['sign'] and m['neg']):
            literal(a,b);continue
        def emit(value,start,end):
            out.extend(value)
            times.extend([_merged(marks[start:end])]*len(value))
        if m['pct']:
            # Reordering a percent prefix is safe only as one *whole* number. Keep the
            # weakest contributing word's probability and the whole original time span.
            value=({'负':'-','正':'+'}.get(sign,sign) + integer +
                   ('.'+''.join(CHINESE.get(c,c) for c in m['frac']) if m['frac'] else '')+'%')
            emit(value,a,b);continue
        if sign:
            emit({'负':'-','正':'+'}.get(sign,sign),a,m.start('int'))
        i,j=m.span('int')
        if len(integer)==j-i and all(c in CHINESE or c.isascii() for c in raw[i:j]):
            for v,idx in zip(integer,range(i,j)):emit(v,idx,idx+1)
        else:
            emit(integer,i,j)
        if m['frac']:
            k,l=m.span('frac');emit('.',k-1,k)
            for idx in range(k,l):emit(CHINESE.get(raw[idx],raw[idx]),idx,idx+1)
    literal(last,len(raw))
    return ''.join(out),times


def normalize(text):
    if not isinstance(text,str):raise ValueError('invalid text')
    return canonical_parts([(text,(0,0,1))])[0]
