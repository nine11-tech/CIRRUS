"""Synthetic factories for `service_images.py` stop checks (#208). Standard library only.

Each lets a service image reach its main loop with no peer at all: no database, broker, Swift or
Keystone, and no model weights. The stop check mounts this folder read-only into the image and
names these factories in the services' own factory settings. Nothing here is deployable.
"""
PROJECT = '1' * 32


class Validator:
    """A token validator that accepts nothing."""

    def validate(self, *_args, **_kwargs):
        raise PermissionError('synthetic validator: no token is valid')

    __call__ = validate


def validator():
    return Validator()


class IdleDatabase:
    """A connection whose finalization outbox is always empty."""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, *_args, **_kwargs):
        return self

    def fetchone(self):
        return None


def no_database():
    raise OSError('synthetic: no database')


def attendance():
    """Attendance HTTP (`--factory ... --mode http`, chart #205): serves, every database call fails."""
    return {'connect': no_database, 'validator': Validator(), 'dependencies': {}, 'project_id': PROJECT}


def attendance_outbox():
    """The finalizer (`--mode outbox`): polls an outbox that stays empty."""
    return {'connect': IdleDatabase, 'publisher': object()}


def recognition(max_photo_bytes):
    """The Recognition worker's (storage, recognize): never called, as no message arrives."""
    def recognize(*_args, **_kwargs):
        raise RuntimeError('synthetic: no models')
    return object(), recognize
