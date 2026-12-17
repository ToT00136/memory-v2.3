"""Optional legacy channel policy. Only this adapter discovers WeFlow state."""
import hmac
import json
import pathlib
import re

SCOPE_RE = re.compile(r'^[a-f0-9]{64}$', re.I)

def read_json(path, fallback=None):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return fallback

class LegacyWechatConfiguration:
    def __init__(self, root):
        self.config_file = pathlib.Path(root) / 'config' / 'wechatagent.json'
        self.account_file = pathlib.Path(root) / 'state' / 'weflow' / 'active-account.json'

    def read(self):
        return read_json(self.config_file, {})

    def policy(self, account_scope, chat_key, require_enabled=True):
        from services.MemoryService import ApiError
        cfg = self.read()
        if not isinstance(cfg, dict):
            raise ApiError(503, 'configuration_unavailable')
        memory = cfg.get('memory')
        if not isinstance(memory, dict) or require_enabled and memory.get('enabled') is not True:
            raise ApiError(403, 'memory_disabled')
        if not isinstance(account_scope, str) or not SCOPE_RE.fullmatch(account_scope):
            raise ApiError(400, 'invalid_account_scope')
        if not isinstance(chat_key, str) or not __import__('re').fullmatch(r'wechat:(?:group|private):[0-9]+', chat_key):
            raise ApiError(400, 'invalid_chat_key')
        account = read_json(self.account_file, {})
        if not isinstance(account, dict):
            raise ApiError(503, 'account_state_unavailable')
        active = account.get('id') or account.get('legacyId')
        if not isinstance(active, str) or not active or not hmac.compare_digest(account_scope, active):
            raise ApiError(403, 'account_scope_mismatch')
        wechat = cfg.get('wechat') or {}
        whitelist = (wechat.get('whitelist') or {})
        match = re.fullmatch(r'wechat:(group|private):([0-9]+)', chat_key)
        kind, chat_id = match.groups()
        list_name = 'groups' if kind == 'group' else 'private'
        if chat_id not in set(map(str, whitelist.get(list_name) or [])):
            raise ApiError(403, 'chat_not_whitelisted')
        chats = memory.get('chats')
        if isinstance(chats, dict) and chats and chats.get(chat_key) is not True:
            raise ApiError(403, 'chat_memory_disabled')
        return cfg, memory

    def recovery_chats(self, account_scope):
        from services.MemoryService import ApiError
        cfg=self.read()
        if not isinstance(cfg,dict):raise ApiError(503,'configuration_unavailable')
        memory=cfg.get('memory',{})
        if not isinstance(memory,dict) or memory.get('enabled') is not True or (memory.get('journal') or {}).get('enabled') is not True:
            raise ApiError(403,'journal_disabled')
        account=read_json(self.account_file,{})
        active=account.get('id') or account.get('legacyId') if isinstance(account,dict) else None
        if not isinstance(account_scope,str) or not SCOPE_RE.fullmatch(account_scope) or not isinstance(active,str) or not hmac.compare_digest(account_scope,active):
            raise ApiError(403,'account_scope_mismatch')
        whitelist=(cfg.get('wechat') or {}).get('whitelist') or {};out=[]
        for kind,field in [('private','private'),('group','groups')]:
            for identifier in whitelist.get(field) or []:
                chat='wechat:'+kind+':'+str(identifier)
                try:self.policy(account_scope,chat)
                except ApiError:continue
                out.append(chat)
        return list(dict.fromkeys(out))

