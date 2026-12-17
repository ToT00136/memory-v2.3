"""Bounded SSE framing and stateful text/tool stream conversion."""
import codecs
import json
from .errors import RouterError
from .protocol import (OPENAI, ANTHROPIC, FINISH_TO_IR, FINISH_FROM_IR,
                       converted_usage, json_object, nonempty, validate_usage)


def sse(data, event=None):
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    return ((('event: ' + event + '\n') if event else '') + 'data: ' + text + '\n\n').encode('utf-8')


def parse_sse(chunks, *, max_buffer=1048576):
    decoder, buffer = codecs.getincrementaldecoder('utf-8')(), ''
    lines, size = [], 0
    try:
        for chunk in chunks:
            buffer += decoder.decode(chunk)
            if len(buffer.encode('utf-8')) > max_buffer:
                raise RouterError('stream_buffer_exceeded', 502)
            while '\n' in buffer:
                line, buffer = buffer.split('\n', 1)
                line = line.rstrip('\r')
                if line == '':
                    data = '\n'.join(s[5:].lstrip(' ') for s in lines if s.startswith('data:'))
                    lines, size = [], 0
                    if data:
                        if data == '[DONE]':
                            yield '[DONE]'
                        else:
                            try:
                                value = json.loads(data)
                                if not isinstance(value, dict):
                                    raise ValueError()
                            except (ValueError, TypeError):
                                raise RouterError('upstream_protocol_error', 502) from None
                            yield value
                elif not line.startswith(':'):
                    size += len(line.encode('utf-8'))
                    if size > max_buffer:
                        raise RouterError('stream_buffer_exceeded', 502)
                    lines.append(line)
        buffer += decoder.decode(b'', final=True)
        if buffer.strip() or lines:
            raise RouterError('stream_interrupted', 502, outcome_unknown=True)
    except UnicodeError:
        raise RouterError('upstream_protocol_error', 502) from None


class StreamDecoder:
    def __init__(self, protocol, *, max_arguments=262144):
        self.protocol, self.max_arguments = protocol, max_arguments
        self.tools, self.blocks, self.usage = {}, {}, {}
        self.started, self.finished, self.done = False, None, False
        self.stop_sequence = None

    def _finish(self, reason):
        if self.finished is not None:
            raise RouterError('upstream_protocol_error', 502)
        try:
            self.finished = FINISH_TO_IR[self.protocol][reason]
        except KeyError:
            raise RouterError('upstream_protocol_error', 502) from None
        ids = set()
        for tool in self.tools.values():
            if not tool.get('id') or not tool.get('name') or tool['id'] in ids:
                raise RouterError('upstream_protocol_error', 502)
            ids.add(tool['id'])
            json_object(tool['arguments'] or '{}')
        return {'type': 'finish', 'reason': self.finished, 'stop_sequence': self.stop_sequence}

    def decode(self, chunks):
        try:
            yield from self._decode(chunks)
        except RouterError:
            raise
        except (KeyError, TypeError, ValueError, AttributeError, IndexError):
            raise RouterError('upstream_protocol_error', 502, outcome_unknown=True) from None

    def _decode(self, chunks):
        for data in parse_sse(chunks):
            if self.done:
                raise RouterError('upstream_protocol_error', 502)
            if data == '[DONE]':
                if self.protocol != OPENAI or self.finished is None:
                    raise RouterError('stream_interrupted', 502, outcome_unknown=True)
                self.done = True
                yield {'type': 'done', 'usage': self.usage or None}
                continue
            if 'error' in data or data.get('type') == 'error':
                raise RouterError('stream_interrupted', 502, outcome_unknown=True)
            if self.protocol == OPENAI:
                if not self.started:
                    self.started = True
                    yield {'type': 'start', 'id': data.get('id', 'router-stream'), 'usage': None}
                if data.get('usage'):
                    self.usage.update(validate_usage(data['usage']))
                    yield {'type': 'usage', 'usage': self.usage.copy()}
                choices = data.get('choices', [])
                if len(choices) > 1:
                    raise RouterError('unsupported_capability', 502)
                for choice in choices:
                    if choice.get('index', 0) != 0:
                        raise RouterError('unsupported_capability', 502)
                    delta = choice.get('delta', {})
                    if self.finished is not None and delta:
                        raise RouterError('upstream_protocol_error', 502)
                    if set(delta) - {'role', 'content', 'tool_calls', 'refusal'}:
                        raise RouterError('unsupported_capability', 502)
                    if delta.get('refusal'):
                        raise RouterError('upstream_refusal', 422)
                    if delta.get('content'):
                        yield {'type': 'text', 'text': delta['content']}
                    for fragment in delta.get('tool_calls', []):
                        index = fragment.get('index')
                        if type(index) is not int or index < 0 or index > 128:
                            raise RouterError('upstream_protocol_error', 502)
                        fn = fragment.get('function', {})
                        if index not in self.tools:
                            self.tools[index] = {'id': nonempty(fragment.get('id')), 'name': nonempty(fn.get('name')), 'arguments': ''}
                            yield {'type': 'tool_start', 'index': index, 'id': self.tools[index]['id'], 'name': self.tools[index]['name']}
                        tool = self.tools[index]
                        if fragment.get('id', tool['id']) != tool['id'] or fn.get('name', tool['name']) != tool['name']:
                            raise RouterError('upstream_protocol_error', 502)
                        arguments = fn.get('arguments', '')
                        if not isinstance(arguments, str):
                            raise RouterError('upstream_protocol_error', 502)
                        tool['arguments'] += arguments
                        if sum(len(t['arguments'].encode('utf-8')) for t in self.tools.values()) > self.max_arguments:
                            raise RouterError('stream_buffer_exceeded', 502)
                        if arguments:
                            yield {'type': 'tool_delta', 'index': index, 'arguments': arguments}
                    if choice.get('finish_reason') is not None:
                        yield self._finish(choice['finish_reason'])
            else:
                kind = data.get('type')
                if kind == 'ping':
                    continue
                if kind == 'message_start':
                    if self.started:
                        raise RouterError('upstream_protocol_error', 502)
                    self.started = True
                    message = data.get('message', {})
                    self.usage.update(validate_usage(message.get('usage')) or {})
                    yield {'type': 'start', 'id': message.get('id', 'router-stream'), 'usage': self.usage.copy() or None}
                    continue
                if not self.started:
                    raise RouterError('upstream_protocol_error', 502)
                if self.finished is not None and kind not in ('message_stop', 'message_delta'):
                    raise RouterError('upstream_protocol_error', 502)
                if kind == 'content_block_start':
                    index, block = data.get('index'), data.get('content_block', {})
                    if type(index) is not int or index < 0 or index in self.blocks or index > 128:
                        raise RouterError('upstream_protocol_error', 502)
                    self.blocks[index] = block.get('type')
                    if block.get('type') == 'text':
                        yield {'type': 'text_start', 'index': index}
                        if block.get('text'):
                            yield {'type': 'text', 'text': block['text']}
                    elif block.get('type') == 'tool_use':
                        initial = block.get('input', {})
                        if initial:
                            raise RouterError('upstream_protocol_error', 502)
                        self.tools[index] = {'id': nonempty(block.get('id')), 'name': nonempty(block.get('name')), 'arguments': ''}
                        yield {'type': 'tool_start', 'index': index, 'id': block['id'], 'name': block['name']}
                    else:
                        raise RouterError('unsupported_capability', 502)
                elif kind == 'content_block_delta':
                    index, delta = data.get('index'), data.get('delta', {})
                    if self.blocks.get(index) == 'text' and delta.get('type') == 'text_delta':
                        yield {'type': 'text', 'text': delta['text']}
                    elif self.blocks.get(index) == 'tool_use' and delta.get('type') == 'input_json_delta':
                        arguments = delta.get('partial_json')
                        if not isinstance(arguments, str):
                            raise RouterError('upstream_protocol_error', 502)
                        self.tools[index]['arguments'] += arguments
                        if sum(len(t['arguments'].encode('utf-8')) for t in self.tools.values()) > self.max_arguments:
                            raise RouterError('stream_buffer_exceeded', 502)
                        yield {'type': 'tool_delta', 'index': index, 'arguments': arguments}
                    else:
                        raise RouterError('upstream_protocol_error', 502)
                elif kind == 'content_block_stop':
                    index = data.get('index')
                    if index not in self.blocks or self.blocks[index] == 'closed':
                        raise RouterError('upstream_protocol_error', 502)
                    if index in self.tools:
                        json_object(self.tools[index]['arguments'] or '{}')
                        yield {'type': 'tool_end', 'index': index}
                    else:
                        yield {'type': 'text_end', 'index': index}
                    self.blocks[index] = 'closed'
                elif kind == 'message_delta':
                    self.usage.update(validate_usage(data.get('usage')) or {})  # Cumulative, never add.
                    yield {'type': 'usage', 'usage': self.usage.copy() or None}
                    reason = data.get('delta', {}).get('stop_reason')
                    if reason is not None:
                        self.stop_sequence = data['delta'].get('stop_sequence')
                        yield self._finish(reason)
                elif kind == 'message_stop':
                    if self.finished is None or any(b != 'closed' for b in self.blocks.values()):
                        raise RouterError('stream_interrupted', 502, outcome_unknown=True)
                    self.done = True
                    yield {'type': 'done', 'usage': self.usage.copy() or None}
                else:
                    raise RouterError('unsupported_capability', 502)
        if not self.done:
            raise RouterError('stream_interrupted', 502, outcome_unknown=True)


def encode_stream(events, protocol, source, alias, *, include_usage=False):
    identifier, usage, reason, stop_sequence = 'router-stream', None, None, None
    tool_indices, open_blocks, text_index = {}, set(), None
    next_index, tools_seen = 0, False
    def chat(delta=None, finish=None, meter=None, empty=False):
        result = {'id': identifier, 'object': 'chat.completion.chunk', 'created': 0, 'model': alias,
                  'choices': [] if empty else [{'index': 0, 'delta': delta or {}, 'finish_reason': finish}]}
        if meter is not None:
            result['usage'] = meter
        return sse(result)
    for event in events:
        kind = event['type']
        if kind == 'start':
            identifier = event['id']
            usage = converted_usage(event.get('usage'), source, protocol)
            if protocol == OPENAI:
                yield chat({'role': 'assistant', 'content': ''})
            else:
                message = {'id': identifier, 'type': 'message', 'role': 'assistant', 'model': alias,
                           'content': [], 'stop_reason': None, 'stop_sequence': None}
                if usage is not None:
                    message['usage'] = usage
                yield sse({'type': 'message_start', 'message': message}, 'message_start')
        elif kind == 'text_start':
            if protocol == ANTHROPIC:
                text_index = None
        elif kind == 'text_end':
            if protocol == ANTHROPIC and text_index is not None and text_index in open_blocks:
                yield sse({'type': 'content_block_stop', 'index': text_index}, 'content_block_stop')
                open_blocks.remove(text_index)
                text_index = None
        elif kind == 'text':
            if source == ANTHROPIC and protocol == OPENAI and tools_seen:
                raise RouterError('unsupported_capability', 502)
            if protocol == OPENAI:
                yield chat({'content': event['text']})
            else:
                if text_index is None:
                    text_index, next_index = next_index, next_index + 1
                    open_blocks.add(text_index)
                    yield sse({'type': 'content_block_start', 'index': text_index, 'content_block': {'type': 'text', 'text': ''}}, 'content_block_start')
                yield sse({'type': 'content_block_delta', 'index': text_index, 'delta': {'type': 'text_delta', 'text': event['text']}}, 'content_block_delta')
        elif kind == 'tool_start':
            tools_seen = True
            if protocol == ANTHROPIC and source == OPENAI and text_index is not None:
                if text_index in open_blocks:
                    yield sse({'type': 'content_block_stop', 'index': text_index}, 'content_block_stop')
                    open_blocks.remove(text_index)
                text_index = None
            if protocol == OPENAI:
                tool_indices[event['index']] = len(tool_indices)
                yield chat({'tool_calls': [{'index': tool_indices[event['index']], 'id': event['id'], 'type': 'function', 'function': {'name': event['name'], 'arguments': ''}}]})
            else:
                tool_indices[event['index']] = next_index
                open_blocks.add(next_index)
                yield sse({'type': 'content_block_start', 'index': next_index, 'content_block': {'type': 'tool_use', 'id': event['id'], 'name': event['name'], 'input': {}}}, 'content_block_start')
                next_index += 1
        elif kind == 'tool_end':
            if protocol == ANTHROPIC:
                index = tool_indices[event['index']]
                yield sse({'type': 'content_block_stop', 'index': index}, 'content_block_stop')
                open_blocks.remove(index)
        elif kind == 'tool_delta':
            index = tool_indices[event['index']]
            if protocol == OPENAI:
                yield chat({'tool_calls': [{'index': index, 'function': {'arguments': event['arguments']}}]})
            else:
                yield sse({'type': 'content_block_delta', 'index': index, 'delta': {'type': 'input_json_delta', 'partial_json': event['arguments']}}, 'content_block_delta')
        elif kind == 'usage':
            usage = converted_usage(event['usage'], source, protocol)
        elif kind == 'finish':
            reason, stop_sequence = FINISH_FROM_IR[protocol][event['reason']], event.get('stop_sequence')
        elif kind == 'done':
            usage = converted_usage(event.get('usage'), source, protocol)
            if reason is None:
                raise RouterError('upstream_protocol_error', 502)
            if protocol == OPENAI:
                yield chat(finish=reason)
                if include_usage and usage is not None:
                    yield chat(meter=usage, empty=True)
                yield sse('[DONE]')
            else:
                for index in sorted(open_blocks):
                    yield sse({'type': 'content_block_stop', 'index': index}, 'content_block_stop')
                delta = {'type': 'message_delta', 'delta': {'stop_reason': reason, 'stop_sequence': stop_sequence}}
                if usage is not None:
                    delta['usage'] = usage
                yield sse(delta, 'message_delta')
                yield sse({'type': 'message_stop'}, 'message_stop')
