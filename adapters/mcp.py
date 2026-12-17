"""Read-only MCP over the authenticated v2 SDK. No database/filesystem discovery."""
import json
import time
from memory_sdk import MemoryClient, MemoryError

VIEWS = {'self', 'user', 'third-person', 'hypothetical'}
TOOLS = [
    {'name':'memory_search', 'description':'Search registered memory views; no raw history export.',
     'inputSchema':{'type':'object','properties':{'query':{'type':'string'},'limit':{'type':'integer','minimum':1,'maximum':24},
                     'perspectives':{'type':'array','items':{'enum':sorted(VIEWS)},'minItems':1,'maxItems':4}},
                    'required':['query'],'additionalProperties':False},
     'annotations':{'readOnlyHint':True}},
    {'name':'memory_capabilities', 'description':'Authorized v2 capabilities, not database inventory.',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False},'annotations':{'readOnlyHint':True}},
]


class MCPBridge:
    def __init__(self, configuration, token_provider, audit, *, transport=None):
        if set(configuration) - {'baseUrl','scope','subjectIds','tokenEnv','readPerspectives'}:
            raise ValueError('unknown MCP configuration field')
        self.scope = configuration['scope']
        self.subjects = configuration['subjectIds']
        self.views = configuration.get('readPerspectives',['self'])
        if (not isinstance(self.scope,dict) or set(self.scope)!={'tenantId','workspaceId','namespace'}
                or any(not isinstance(v,str) or not v for v in self.scope.values())
                or not isinstance(self.subjects,list) or not 1<=len(self.subjects)<=32
                or any(not isinstance(v,str) or not v for v in self.subjects)
                or not isinstance(self.views,list) or not self.views or not set(self.views)<=VIEWS):
            raise ValueError('explicit MCP scope/subjects/views required')
        self.client = MemoryClient(configuration['baseUrl'],token_provider,transport=transport)
        self.audit = audit
        self.initialized = False

    def handle(self, message):
        request_id = message.get('id') if isinstance(message,dict) else None
        try:
            if not isinstance(message,dict) or message.get('jsonrpc')!='2.0':
                raise ValueError('invalid_request')
            method = message.get('method')
            if method == 'notifications/initialized':
                return None
            if 'id' not in message:
                return None
            if method == 'initialize':
                self.initialized = True
                version = message.get('params',{}).get('protocolVersion')
                return self.reply(request_id,{'protocolVersion':version if version in ('2024-11-05','2025-03-26','2025-06-18') else '2025-06-18',
                    'capabilities':{'tools':{}},'serverInfo':{'name':'memory-v2-sdk-bridge','version':'2.3.0'}})
            if not self.initialized:
                raise ValueError('initialize_required')
            if method == 'ping':
                return self.reply(request_id,{})
            if method == 'tools/list':
                return self.reply(request_id,{'tools':TOOLS})
            if method != 'tools/call':
                return self.error(request_id,-32601,'method_not_found')
            params = message.get('params',{})
            name, args = params.get('name'), params.get('arguments',{})
            event = {'at':int(time.time()*1000),'tool':name if name in {t['name'] for t in TOOLS} else 'unknown',
                     'subjectCount':len(self.subjects),'status':'rejected'}
            try:
                if not isinstance(args,dict):
                    raise ValueError('invalid_arguments')
                if name == 'memory_capabilities' and not args:
                    value = self.client.capabilities(self.scope)
                elif name == 'memory_search' and set(args)<= {'query','limit','perspectives'}:
                    if not isinstance(args.get('query'),str) or not 1<=len(args['query'])<=4000:
                        raise ValueError('invalid_query')
                    limit = args.get('limit',8)
                    views = args.get('perspectives',self.views)
                    if type(limit) is not int or not 1<=limit<=24 or not isinstance(views,list) or not views or not set(views)<=set(self.views):
                        raise ValueError('invalid_read_bounds')
                    value = self.client.recall({'scope':self.scope,'subjectIds':self.subjects,
                        'query':args['query'],'limit':limit,'perspectives':views})
                else:
                    raise ValueError('tool_or_arguments_not_allowed')
                event.update(status='ok',requestId=value.get('requestId'),memoryGeneration=value.get('memoryGeneration'))
                self.audit(event)  # Required before content is released; no query/text/token in audit.
                return self.reply(request_id,{'content':[{'type':'text','text':json.dumps(value,ensure_ascii=False)}]})
            except MemoryError as error:
                event.update(status='denied',code=error.code)
                self.audit(event)
                return self.reply(request_id,{'isError':True,'content':[{'type':'text','text':error.code}]})
            except (ValueError,TypeError,KeyError,AttributeError):
                self.audit(event)
                return self.error(request_id,-32602,'invalid_tool_arguments')
            except OSError:
                event.update(status='unavailable')
                self.audit(event)
                return self.error(request_id,-32603,'transport_unavailable')
        except (ValueError,TypeError,KeyError,AttributeError):
            return self.error(request_id,-32600,'invalid_request')
        except OSError:
            return self.error(request_id,-32603,'audit_or_transport_unavailable')

    @staticmethod
    def reply(request_id, result):
        return {'jsonrpc':'2.0','id':request_id,'result':result}

    @staticmethod
    def error(request_id, code, message):
        return {'jsonrpc':'2.0','id':request_id,'error':{'code':code,'message':message}}


def main():
    import argparse
    import os
    import sys
    from pathlib import Path
    from core.utf8_io import configure_utf8_io
    configure_utf8_io()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--audit', type=Path, required=True)
    args = parser.parse_args()
    config = args.config.resolve()
    audit = args.audit.resolve()
    if any(part.casefold() == 'state' for path in (config,audit) for part in path.parts):
        parser.error('use explicit bridge configuration/audit outside state')
    value = json.loads(config.read_text(encoding='utf-8-sig'))
    token_env = value.get('tokenEnv')
    if not isinstance(token_env,str) or not os.environ.get(token_env):
        parser.error('configured token environment is required')
    audit.parent.mkdir(parents=True,exist_ok=True)
    def record(event):
        with audit.open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(event,ensure_ascii=False,separators=(',',':'))+'\n')
            stream.flush()
    bridge = MCPBridge(value,lambda:os.environ.get(token_env,''),record)
    while True:
        line = sys.stdin.buffer.readline(262145)
        if not line:
            break
        if len(line)>262144 or not line.endswith(b'\n'):
            response=bridge.error(None,-32700,'message_limit_or_framing_error')
            if not line.endswith(b'\n'):
                while line and not line.endswith(b'\n'):
                    line=sys.stdin.buffer.readline(262145)
        else:
            try:
                response=bridge.handle(json.loads(line.decode('utf-8')))
            except (ValueError,UnicodeError):
                response=bridge.error(None,-32700,'parse_error')
        if response is not None:
            print(json.dumps(response,ensure_ascii=False,separators=(',',':')),flush=True)


if __name__ == '__main__':
    main()
