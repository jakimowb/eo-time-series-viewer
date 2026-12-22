"""Runtime checks that also run when Python optimization is enabled."""

from typing import Callable


def require_instance(value, expected, name: str) -> None:
    """Check a type or tuple of types, identifying the offending value by name."""
    try:
        if isinstance(value, expected):
            return
    except TypeError as exc:
        raise TypeError(f'Cannot check the type of {name} against {expected!r}') from exc

    types = expected if isinstance(expected, tuple) else (expected,)
    names = ' or '.join(t.__name__ for t in types)
    raise AssertionError(f'Expected {name} to be {names}, got {type(value).__name__}')


def require(check: Callable[[], object], message: str) -> None:
    """Run a check once, preserving the cause if its inputs prevent evaluation."""
    try:
        if check():
            return
    except (AttributeError, LookupError, TypeError, ValueError) as exc:
        raise AssertionError(message) from exc
    raise AssertionError(message)
