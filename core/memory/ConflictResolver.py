"""Conservative opposition detection for explicit same-slot claims."""
import re

class ConflictResolver:
    NEG = (("不喜欢","喜欢"),("不想","想"),("不在","在"),("不会","会"),("不支持","支持"),("不使用","使用"),("不学","学"),("不正在","正在"),("do not like","like"),("don't like","like"),("does not like","like"),("not learning","learning"),("do not use","use"),("don't use","use"),("is not","is"),("isn't","is"))
    EXCLUSIVE_SLOTS = {"preferred_name","preferred-name","timezone","occupation","location","reply_style","reply-style","communication_style","communication-style","language_preference","language-preference","diet_preference","diet-preference"}
    @classmethod
    def signature(cls, content, slot=None):
        text=' '.join(str(content).casefold().split())
        text=re.sub(r'^(?:请)?(?:记住|记下来|记一下)\s*[,，:：]?\s*','',text)
        text=re.sub(r'^我(?=(?:不)?(?:喜欢|想|支持|使用|学习|学|会|在|正在))','',text)
        text=text.rstrip('。.!！?？,，;； ')
        s=' '.join(str(slot or '').casefold().split())
        for neg,pos in cls.NEG:
            if neg in text:
                return (s,text.replace(neg,pos,1),-1)
        for neg,pos in cls.NEG:
            if pos in text:
                return (s,text,1)
        return None
    @classmethod
    def opposed(cls,a,b):
        x=cls.signature(a.get('claim_text') or a.get('content',''),a.get('slot')); y=cls.signature(b.get('claim_text') or b.get('content',''),b.get('slot'))
        return bool(x and y and x[0]==y[0] and x[1]==y[1] and x[2]!=y[2])
    @classmethod
    def conflicting(cls,a,b):
        if a.get('subject_id')!=b.get('subject_id') or a.get('slot')!=b.get('slot'): return False
        if a.get('time_context')!=b.get('time_context'): return False
        if cls.opposed(a,b): return True
        slot=(a.get('slot') or '').casefold()
        # Different values in these explicitly single-valued profile slots conflict.
        # General skills/interests/languages are multi-valued and intentionally excluded.
        if slot in cls.EXCLUSIVE_SLOTS and all(re.search(r'(?:只|仅|唯一|\bonly\b|\bexclusively\b)',str(x.get('claim_text') or x.get('content','')),re.I) for x in (a,b)):
            return a.get('value')!=b.get('value')
        return False
