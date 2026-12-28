"""Reject numeric assertions absent from their own original quotations.

This is a necessary test, never by itself scientific approval. Never search
conditions, headings, page numbers, or a knowledge card for proof of a value.
"""
from decimal import Decimal,InvalidOperation
import re
import unicodedata

SMALL='zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split()
TENS='zero ten twenty thirty forty fifty sixty seventy eighty ninety'.split()
WORDS={**{word:i for i,word in enumerate(SMALL)},**{w:10*i for i,w in enumerate(TENS)}}
EN=r'(?:'+'|'.join(sorted(WORDS,key=len,reverse=True))+r')'
WORD_NUMBER=re.compile(r'\b(?:'+EN+r'\s+hundred(?:\s+and)?\s+)?'+EN+r'(?:[- ]'+EN+r')?\b',re.I)
DECIMAL=re.compile(r'(?<![a-zA-Z\d_])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?')
SCALE=re.compile(r'(?<=\d)\s*[×x]\s*10\s*(?:\^|\*\*|\s)?\s*([+−-]?\d{1,2})(?![\d.])')
UNIT=re.compile(r'\s*(%|percent\b|per\s+cent\b|‰|小时|分钟|秒钟?|次循环|hours?\b|hrs?\b|h\b|min(?:utes?)?\b|cycles?\b|sec(?:ond)?s?\b|s\b(?![−-]?\d)|ms\b|°\s*C|◦\s*C|℃|[GMk]?Pa\b|[GMk]?N\b|[GMk]?W\b|[cmμnu]?m\b|[mk]?J\b)',re.I)
SPELL={'percent':'%','per cent':'%','小时':'h','hour':'h','hours':'h','hr':'h','hrs':'h','分钟':'min',
       'minute':'min','minutes':'min','秒':'s','秒钟':'s','seconds':'s','second':'s','次循环':'cycle','cycles':'cycle',
       '◦c':'°c','℃':'°c','sec':'s','secs':'s'}
CN_UNITS={'毫米':'mm','微米':'μm','厘米':'cm','纳米':'nm','毫秒':'ms',
          '千帕':'kPa','兆帕':'MPa','吉帕':'GPa','千牛':'kN'}


def spelled(match):
    seq=match[0].lower().replace('-',' ').split()
    if 'hundred' in seq:
        n=100*WORDS[seq[0]]
        seq=[w for w in seq[2:] if w!='and']
    else:n=0
    if len(seq)==2 and (WORDS[seq[0]]<20 or WORDS[seq[1]]>9):return match[0]
    return str(n+sum(WORDS[w] for w in seq))


def unit_at(text,offset):
    # A unit followed by Chinese prose remains a complete unit.
    label=text[offset:offset+8].lstrip()[:2]
    if label in CN_UNITS:return CN_UNITS[label]
    m=UNIT.match(re.sub('[\u3400-\u9fff]',lambda v:v[0] if v[0] in '小时分钟秒次循环' else ' ',text[offset:offset+18]))
    if not m:return ''
    if re.fullmatch(r'(?:[GMkmμnu]?Pa|[GMkmμnu]?N|[GMkmμnu]?W|[mk]?J)',m[1]):return m[1]
    u=' '.join(m[1].lower().split()).replace('° ','°').replace('◦ ','◦')
    return SPELL.get(u,u)


def quantities(text,*,source=False):
    text=unicodedata.normalize('NFKC',text).replace('\u00ad','')
    if source:
        text=WORD_NUMBER.sub(spelled,text)
        text=re.sub(r'(\d)(\s*(?:[-–—~至到]|to)\s*\d+(?:\.\d+)?\s*%)',r'\1%\2',text,flags=re.I)
    values=set()
    def scale(m):
        values.add('10^'+m[1].replace('−','-').lstrip('+'))
        return ' '
    text=SCALE.sub(scale,text)
    for m in DECIMAL.finditer(text):
        v=m[0].replace(',','')
        try:value=format(Decimal(v).normalize(),'f')
        except InvalidOperation:continue
        # Keep unary minus signs in Poisson ratios, stress and strain. A
        # hyphen between the ends of a numeric interval is not a sign.
        before=text[max(0,m.start()-12):m.start()].rstrip()
        if before.endswith(('−','-')) and not re.search(r'[\d%]\s*[-−]$',before) and value!='0':
            value='-'+value
        unit=unit_at(text,m.end())
        if source:values.add(value)
        if unit:values.add(value+unit)
        elif source or '.' in v or len(v)>1:values.add(value)
    return values


def missing(text,excerpts):
    left=quantities(text)
    for excerpt in excerpts:
        if not left:break
        left.difference_update(quantities(excerpt,source=True))
    return sorted(left)
