from pydantic_core import ErrorDetails


class LexeException(Exception): ...


class LexeError(LexeException): ...


class ConfigError(LexeError):
    _errors: list[ErrorDetails]

    def __init__(self, errors: list[ErrorDetails]) -> None:
        self._errors = errors

    def error_msg(self, err: ErrorDetails):
        loc = '.'.join(map(str, err['loc']))
        msg = err['msg']
        msg_type = err['type']
        if msg_type == 'missing':
            msg = msg_type
        if msg_type == 'value_error':
            msg = msg.removeprefix('Value error, ')
        return f'{loc}: {msg}' if loc else msg

    def errors(self):
        return [self.error_msg(err) for err in self._errors]
