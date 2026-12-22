"""Public client entry points. Offline imports do not load the socket client."""

__all__ = ['Client', 'ControlError']


def __getattr__(name):
    if name not in __all__:
        raise AttributeError(name)
    from . import client
    value = getattr(client, name)
    globals()[name] = value
    return value
