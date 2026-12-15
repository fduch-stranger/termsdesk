class DomainError(Exception):
    status = 400
    code = 'validation_error'

    def __init__(self, message, field_errors=None):
        super().__init__(message)
        self.message = message
        self.field_errors = field_errors or {}


class Conflict(DomainError):
    status = 409
    code = 'conflict'


class Forbidden(DomainError):
    status = 403
    code = 'forbidden'


class Unavailable(DomainError):
    status = 404
    code = 'not_found'
