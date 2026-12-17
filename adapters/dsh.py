"""DSH native-session compatibility boundary, not a model HTTP protocol.

The existing JS host uses agent.followup(createUserMessage(...)) and
agent.cancel({kind: 'user'}). Inject its native bridge explicitly; never locate
or launch desktop DSH, discover credentials, or edit global configuration.
"""


class DshCompatAdapter:
    protocol = 'dsh_native_session'

    def __init__(self, native_followup, native_cancel, create_user_message):
        if not all(callable(fn) for fn in (native_followup, native_cancel, create_user_message)):
            raise TypeError('explicit native bridge functions required')
        self._followup, self._cancel, self._message = native_followup, native_cancel, create_user_message

    def followup(self, text, *, source):
        if not isinstance(text, str) or not text or not isinstance(source, dict):
            raise ValueError('text and native source are required')
        message = self._message({'content': [{'type': 'text', 'text': text}], 'source': dict(source)})
        return self._followup(message)

    def cancel(self):
        return self._cancel({'kind': 'user'})

    @staticmethod
    def migration_input(dsh_config):
        # These names are migration hints; the private protocol needs an explicit
        # adapter, not a fabricated OpenAI-compatible endpoint.
        return {'legacyProtocol': 'dsh_native_session', 'providerHint': dsh_config.get('provider'),
                'modelHint': dsh_config.get('model'), 'requiresExplicitProfile': True}
