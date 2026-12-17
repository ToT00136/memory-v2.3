"""Legacy WeChat growth transport authentication; never imported by generic Core."""
import hashlib
import hmac
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def authenticated_body(file,body):
    # Legacy HMAC authenticates local transport only. ExistingStore has no
    # trusted execution verifier; a transport envelope cannot grant one.
    target=Path(file).resolve()
    if not target.is_relative_to(ROOT) or target.name!='memory.sqlite3' or target.parent.name!='memory' or target.parent.parent.name!='state':raise ValueError('fixed local memory database required')
    root=target.parents[2];payload=body.get('payload');signature=body.get('authentication')
    if not isinstance(payload,str) or not isinstance(signature,str):raise ValueError('producer authentication required')
    token=(root/'state/memory-token.txt').read_text(encoding='utf-8').strip()
    expected=hmac.new(token.encode(),b'growth/producer/v1\0'+payload.encode('utf-8'),hashlib.sha256).hexdigest()
    if not token or not hmac.compare_digest(signature,expected):raise ValueError('producer authentication failed')
    data=json.loads(payload);cfg=json.loads((root/'config/wechatagent.json').read_text(encoding='utf-8-sig'));account=json.loads((root/'state/weflow/active-account.json').read_text(encoding='utf-8-sig'))
    mem=cfg.get('memory',{});chat=data.get('chatKey','');parts=chat.split(':');wl=cfg.get('wechat',{}).get('whitelist',{})
    if mem.get('enabled') is not True or mem.get('growth',{}).get('enabled') is not True or data.get('accountScope')!=(account.get('id') or account.get('legacyId')):raise ValueError('inactive growth scope')
    if len(parts)!=3 or parts[0]!='wechat' or parts[1] not in {'group','private'} or parts[2] not in set(map(str,wl.get('groups' if parts[1]=='group' else 'private',[]))):raise ValueError('chat not allowed')
    if mem.get('chats') and mem['chats'].get(chat) is not True:raise ValueError('chat memory disabled')
    return data
