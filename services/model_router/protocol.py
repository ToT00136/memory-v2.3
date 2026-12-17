"""Versioned, deliberately limited text/tool protocol intersection.

No arbitrary vendor fields are forwarded. Unsupported semantics are rejected.
"""
import copy
import json
from .errors import RouterError

OPENAI = 'openai_chat'
ANTHROPIC = 'anthropic_messages'
PROTOCOLS = {OPENAI, ANTHROPIC}
FINISH_TO_IR = {OPENAI: {'stop': 'stop', 'length': 'length', 'tool_calls': 'tools', 'content_filter': 'refusal'},
                ANTHROPIC: {'end_turn': 'stop', 'stop_sequence': 'stop_sequence', 'max_tokens': 'length', 'tool_use': 'tools', 'refusal': 'refusal'}}
FINISH_FROM_IR = {OPENAI: {'stop': 'stop', 'stop_sequence': 'stop', 'length': 'length', 'tools': 'tool_calls', 'refusal': 'content_filter'},
                  ANTHROPIC: {'stop': 'end_turn', 'stop_sequence': 'stop_sequence', 'length': 'max_tokens', 'tools': 'tool_use', 'refusal': 'refusal'}}


def check_fields(value, allowed, code='unsupported_parameter'):
    if not isinstance(value, dict):
        raise RouterError('invalid_request')
    if set(value) - set(allowed):
        raise RouterError(code)


def nonempty(value):
    if not isinstance(value, str) or not value or len(value) > 256:
        raise RouterError('invalid_request')
    return value


def json_object(value):
    try:
        result = json.loads(value) if isinstance(value, str) else copy.deepcopy(value)
        if not isinstance(result, dict):
            raise ValueError()
        json.dumps(result, allow_nan=False)
        return result
    except (ValueError, TypeError):
        raise RouterError('invalid_tool_arguments') from None


def text_blocks(value, *, null_ok=False):
    if value is None and null_ok:
        return []
    if isinstance(value, str):
        return [{'type': 'text', 'text': value}]
    if not isinstance(value, list):
        raise RouterError('invalid_request')
    result = []
    for block in value:
        check_fields(block, {'type', 'text'}, 'unsupported_capability')
        if block.get('type') != 'text' or not isinstance(block.get('text'), str):
            raise RouterError('unsupported_capability')
        result.append(copy.deepcopy(block))
    return result


def validate_schema(schema):
    if not isinstance(schema, dict) or schema.get('type') != 'object':
        raise RouterError('unsupported_tool_schema')
    # This is a schema transport, not an executor. Keep a common JSON-schema subset.
    allowed = {'type', 'description', 'properties', 'required', 'additionalProperties',
               'items', 'enum', 'const', 'minimum', 'maximum', 'minLength', 'maxLength',
               'minItems', 'maxItems', 'anyOf', 'oneOf', 'allOf', 'title', 'default', 'format'}
    def walk(node):
        if not isinstance(node, dict) or set(node) - allowed:
            raise RouterError('unsupported_tool_schema')
        for child in node.get('properties', {}).values():
            walk(child)
        if isinstance(node.get('items'), dict):
            walk(node['items'])
        for key in ('anyOf', 'oneOf', 'allOf'):
            for child in node.get(key, []):
                walk(child)
        if isinstance(node.get('additionalProperties'), dict):
            walk(node['additionalProperties'])
    walk(schema)
    return copy.deepcopy(schema)


def decode_request(body, protocol):
    if protocol not in PROTOCOLS:
        raise RouterError('unsupported_protocol')
    common = {'model', 'messages', 'max_tokens', 'stream', 'temperature', 'top_p', 'tools', 'tool_choice'}
    allowed = common | ({'max_completion_tokens', 'stop', 'n', 'stream_options'} if protocol == OPENAI else {'system', 'stop_sequences'})
    check_fields(body, allowed)
    if body.get('n', 1) != 1:
        raise RouterError('unsupported_capability')
    if 'max_completion_tokens' in body:
        raise RouterError('unsupported_parameter')
    maximum = body.get('max_completion_tokens', body.get('max_tokens', 1024))
    if type(maximum) is not int or maximum < 1:
        raise RouterError('invalid_request')
    if type(body.get('stream', False)) is not bool:
        raise RouterError('invalid_request')
    opts = body.get('stream_options', {})
    check_fields(opts, {'include_usage'})
    if opts and (not body.get('stream') or type(opts.get('include_usage')) is not bool):
        raise RouterError('invalid_request')
    ir = {'source_protocol': protocol, 'model': nonempty(body.get('model')), 'messages': [], 'tools': [], 'max_tokens': maximum,
          'stream': body.get('stream', False), 'include_usage': opts.get('include_usage', False)}
    for parameter in ('temperature', 'top_p'):
        if parameter in body:
            value = body[parameter]
            upper = 2 if parameter == 'temperature' and protocol == OPENAI else 1
            if type(value) not in (int, float) or not 0 <= value <= upper:
                raise RouterError('unsupported_parameter')
            ir[parameter] = value
    stop = body.get('stop' if protocol == OPENAI else 'stop_sequences')
    if stop is not None:
        stop = [stop] if isinstance(stop, str) else stop
        if not isinstance(stop, list) or not 1 <= len(stop) <= 4 or not all(isinstance(s, str) and s for s in stop):
            raise RouterError('invalid_request')
        ir['stop'] = stop
    if protocol == ANTHROPIC and 'system' in body:
        ir['messages'].append({'role': 'system', 'content': text_blocks(body['system'])})
    messages = body.get('messages')
    if not isinstance(messages, list) or not messages:
        raise RouterError('invalid_request')
    calls, results = set(), set()
    for message in messages:
        check_fields(message, {'role', 'content', 'tool_calls', 'tool_call_id'} if protocol == OPENAI else {'role', 'content'})
        role = message.get('role')
        if role not in ({'system', 'developer', 'user', 'assistant', 'tool'} if protocol == OPENAI else {'user', 'assistant'}):
            raise RouterError('unsupported_role_semantics')
        blocks = []
        if protocol == OPENAI:
            if role == 'tool':
                blocks = [{'type': 'tool_result', 'id': nonempty(message.get('tool_call_id')),
                           'content': text_blocks(message.get('content'))}]
                role = 'user'
            else:
                if 'tool_call_id' in message:
                    raise RouterError('invalid_tool_sequence')
                blocks = text_blocks(message.get('content'), null_ok=role == 'assistant')
                for call in message.get('tool_calls', []):
                    check_fields(call, {'id', 'type', 'function'})
                    if role != 'assistant' or call.get('type') != 'function':
                        raise RouterError('invalid_tool_sequence')
                    fn = call.get('function')
                    check_fields(fn, {'name', 'arguments'})
                    blocks.append({'type': 'tool_use', 'id': nonempty(call.get('id')),
                                   'name': nonempty(fn.get('name')), 'input': json_object(fn.get('arguments'))})
        else:
            content = message.get('content')
            if isinstance(content, str):
                blocks = text_blocks(content)
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        raise RouterError('invalid_request')
                    kind = block.get('type')
                    if kind == 'text':
                        blocks.extend(text_blocks([block]))
                    elif kind == 'tool_use' and role == 'assistant':
                        check_fields(block, {'type', 'id', 'name', 'input'})
                        blocks.append({'type': kind, 'id': nonempty(block.get('id')),
                                       'name': nonempty(block.get('name')), 'input': json_object(block.get('input'))})
                    elif kind == 'tool_result' and role == 'user':
                        check_fields(block, {'type', 'tool_use_id', 'content', 'is_error'})
                        if block.get('is_error'):
                            raise RouterError('unsupported_capability')
                        blocks.append({'type': kind, 'id': nonempty(block.get('tool_use_id')),
                                       'content': text_blocks(block.get('content', ''))})
                    else:
                        raise RouterError('unsupported_capability')
            else:
                raise RouterError('invalid_request')
        pending = calls - results
        for block in blocks:
            if pending and block['type'] != 'tool_result':
                raise RouterError('invalid_tool_sequence')
            if block['type'] == 'tool_use':
                if block['id'] in calls:
                    raise RouterError('invalid_tool_sequence')
                calls.add(block['id'])
            if block['type'] == 'tool_result':
                if block['id'] not in calls or block['id'] in results:
                    raise RouterError('invalid_tool_sequence')
                results.add(block['id'])
                pending.discard(block['id'])
        ir['messages'].append({'role': role, 'content': blocks})
    if calls != results:
        raise RouterError('invalid_tool_sequence')
    names = set()
    tools = body.get('tools', [])
    if not isinstance(tools, list):
        raise RouterError('invalid_request')
    for tool in tools:
        if protocol == OPENAI:
            check_fields(tool, {'type', 'function'})
            if tool.get('type') != 'function':
                raise RouterError('unsupported_capability')
            tool = tool.get('function')
            check_fields(tool, {'name', 'description', 'parameters'})
            schema = tool.get('parameters', {'type': 'object', 'properties': {}})
        else:
            check_fields(tool, {'name', 'description', 'input_schema'})
            schema = tool.get('input_schema')
        name = nonempty(tool.get('name'))
        if name in names:
            raise RouterError('invalid_request')
        names.add(name)
        description = tool.get('description', '')
        if not isinstance(description, str):
            raise RouterError('invalid_request')
        ir['tools'].append({'name': name, 'description': description, 'schema': validate_schema(schema)})
    choice = body.get('tool_choice')
    if choice is not None:
        if protocol == OPENAI:
            if isinstance(choice, str) and choice in ('auto', 'required', 'none'):
                ir['tool_choice'] = {'type': {'required': 'any'}.get(choice, choice)}
            elif isinstance(choice, dict):
                check_fields(choice, {'type', 'function'})
                check_fields(choice.get('function'), {'name'})
                if choice.get('type') != 'function':
                    raise RouterError('unsupported_parameter')
                ir['tool_choice'] = {'type': 'tool', 'name': choice['function'].get('name')}
            else:
                raise RouterError('unsupported_parameter')
        else:
            check_fields(choice, {'type', 'name'})
            if choice.get('type') not in ('auto', 'any', 'none', 'tool'):
                raise RouterError('unsupported_parameter')
            ir['tool_choice'] = copy.deepcopy(choice)
        if ir['tool_choice'].get('type') == 'tool' and ir['tool_choice'].get('name') not in names:
            raise RouterError('invalid_request')
    if ir.get('tool_choice', {}).get('type') in ('any', 'tool') and not ir['tools']:
        raise RouterError('invalid_request')
    return ir


def encode_request(ir, protocol, model):
    out = {'model': model, 'messages': [], 'max_tokens': ir['max_tokens'], 'stream': ir['stream']}
    for key in ('temperature', 'top_p'):
        if key in ir:
            if protocol == ANTHROPIC and key == 'temperature' and ir[key] > 1:
                raise RouterError('unsupported_parameter')
            out[key] = ir[key]
    if 'stop' in ir:
        out['stop' if protocol == OPENAI else 'stop_sequences'] = ir['stop']
    if protocol == OPENAI and ir['stream']:
        out['stream_options'] = {'include_usage': True}
    if ir['tools']:
        out['tools'] = []
        for tool in ir['tools']:
            if protocol == OPENAI:
                out['tools'].append({'type': 'function', 'function': {'name': tool['name'], 'description': tool['description'], 'parameters': tool['schema']}})
            else:
                out['tools'].append({'name': tool['name'], 'description': tool['description'], 'input_schema': tool['schema']})
    if 'tool_choice' in ir:
        choice = ir['tool_choice']
        if protocol == ANTHROPIC:
            out['tool_choice'] = choice
        elif choice['type'] == 'tool':
            out['tool_choice'] = {'type': 'function', 'function': {'name': choice['name']}}
        else:
            out['tool_choice'] = {'any': 'required'}.get(choice['type'], choice['type'])
    seen_conversation = False
    for message in ir['messages']:
        role, blocks = message['role'], message['content']
        if protocol == ANTHROPIC:
            if role == 'developer':
                raise RouterError('unsupported_role_semantics')
            if role == 'system':
                if seen_conversation:
                    raise RouterError('unsupported_role_semantics')
                out.setdefault('system', []).extend(blocks)
                continue
            seen_conversation = True
            content = []
            for b in blocks:
                if b['type'] == 'tool_result':
                    content.append({'type': 'tool_result', 'tool_use_id': b['id'], 'content': b['content']})
                else:
                    content.append(copy.deepcopy(b))
            out['messages'].append({'role': role, 'content': content})
        else:
            if ir.get('source_protocol') == ANTHROPIC:
                reject_interleaved_tools(blocks)
            current = {'role': role, 'content': ''}
            for b in blocks:
                if b['type'] == 'text':
                    # Preserve content order; text after tool results becomes its own message.
                    current['content'] += b['text']
                elif b['type'] == 'tool_use':
                    current.setdefault('tool_calls', []).append({'id': b['id'], 'type': 'function',
                        'function': {'name': b['name'], 'arguments': json.dumps(b['input'], ensure_ascii=False)}})
                else:
                    if current['content'] or current.get('tool_calls'):
                        out['messages'].append(current)
                        current = {'role': role, 'content': ''}
                    out['messages'].append({'role': 'tool', 'tool_call_id': b['id'], 'content': ''.join(x['text'] for x in b['content'])})
            if current['content'] or current.get('tool_calls') or not blocks:
                out['messages'].append(current)
    return out


def reject_interleaved_tools(blocks):
    seen_tool = False
    for block in blocks:
        if block['type'] == 'tool_use':
            seen_tool = True
        elif block['type'] == 'text' and seen_tool:
            raise RouterError('unsupported_capability')


def decode_response(body, protocol):
    try:
        if protocol == OPENAI:
            choices = body['choices']
            if len(choices) != 1 or choices[0].get('index', 0) != 0:
                raise RouterError('unsupported_capability', 502)
            choice, blocks = choices[0], []
            msg = choice['message']
            if set(msg) - {'role', 'content', 'tool_calls', 'refusal'}:
                raise RouterError('unsupported_capability', 502)
            if msg.get('role') != 'assistant':
                raise RouterError('upstream_protocol_error', 502)
            if msg.get('refusal'):
                raise RouterError('upstream_refusal', 422)
            if msg.get('content') is not None:
                blocks.extend(text_blocks(msg['content']))
            for call in msg.get('tool_calls', []):
                if call.get('type') != 'function':
                    raise RouterError('unsupported_capability', 502)
                blocks.append({'type': 'tool_use', 'id': nonempty(call['id']), 'name': nonempty(call['function']['name']),
                               'input': json_object(call['function']['arguments'])})
            reason = FINISH_TO_IR[protocol][choice['finish_reason']]
            usage = body.get('usage')
        else:
            if body.get('role') != 'assistant':
                raise RouterError('upstream_protocol_error', 502)
            blocks = []
            for block in body['content']:
                if block.get('type') == 'text':
                    blocks.extend(text_blocks([block]))
                elif block.get('type') == 'tool_use':
                    blocks.append({'type': 'tool_use', 'id': nonempty(block['id']), 'name': nonempty(block['name']), 'input': json_object(block['input'])})
                else:
                    raise RouterError('unsupported_capability', 502)
            reason = FINISH_TO_IR[protocol][body['stop_reason']]
            usage = body.get('usage')
        tool_ids = [b['id'] for b in blocks if b['type'] == 'tool_use']
        if len(tool_ids) != len(set(tool_ids)):
            raise RouterError('upstream_protocol_error', 502)
        validate_usage(usage)
        return {'id': body.get('id', 'router-response'), 'content': blocks, 'finish': reason,
                'stop_sequence': body.get('stop_sequence'), 'usage': usage, 'usage_protocol': protocol}
    except (KeyError, IndexError, TypeError, ValueError):
        raise RouterError('upstream_protocol_error', 502) from None


def validate_usage(usage):
    if usage is None:
        return None
    if not isinstance(usage, dict) or len(json.dumps(usage)) > 16384:
        raise RouterError('upstream_protocol_error', 502)
    def check(value):
        if isinstance(value, dict):
            if not all(isinstance(k, str) for k in value):
                raise RouterError('upstream_protocol_error', 502)
            for nested in value.values():
                check(nested)
        elif value is not None and (type(value) is not int or value < 0):
            raise RouterError('upstream_protocol_error', 502)
    check(usage)
    return usage


def converted_usage(usage, source, target):
    validate_usage(usage)
    if usage is None or source == target:
        return copy.deepcopy(usage)
    if source == OPENAI:
        return {k: usage[v] for k, v in [('input_tokens', 'prompt_tokens'), ('output_tokens', 'completion_tokens')] if v in usage}
    result = {k: usage[v] for k, v in [('prompt_tokens', 'input_tokens'), ('completion_tokens', 'output_tokens')] if v in usage}
    if len(result) == 2:
        result['total_tokens'] = result['prompt_tokens'] + result['completion_tokens']
    return result


def encode_response(ir, protocol, alias):
    usage = converted_usage(ir['usage'], ir['usage_protocol'], protocol)
    finish = FINISH_FROM_IR[protocol][ir['finish']]
    if protocol == ANTHROPIC:
        result = {'id': ir['id'], 'type': 'message', 'role': 'assistant', 'model': alias,
                  'content': ir['content'], 'stop_reason': finish, 'stop_sequence': ir.get('stop_sequence')}
    else:
        if ir['usage_protocol'] == ANTHROPIC:
            reject_interleaved_tools(ir['content'])
        message = {'role': 'assistant', 'content': ''.join(b['text'] for b in ir['content'] if b['type'] == 'text') or None}
        calls = [{'id': b['id'], 'type': 'function', 'function': {'name': b['name'], 'arguments': json.dumps(b['input'], ensure_ascii=False)}}
                 for b in ir['content'] if b['type'] == 'tool_use']
        if calls:
            message['tool_calls'] = calls
        result = {'id': ir['id'], 'object': 'chat.completion', 'created': 0, 'model': alias,
                  'choices': [{'index': 0, 'message': message, 'finish_reason': finish}]}
    if usage is not None:
        result['usage'] = usage
    return result
