"""Execution of Python code supplied through the profile editors."""

from types import CodeType


def run_profile_code(code: CodeType, inputs: dict) -> dict:
    """Run a trusted profile script in a fresh namespace and return its variables.

    Scripts have the same permissions as QGIS, including during preview.
    Copying the namespace keeps names from leaking between profiles, but
    does not sandbox Python or copy the input arrays and QGIS objects.
    """
    if not isinstance(code, CodeType):
        raise TypeError('Expected compiled profile code')
    namespace = inputs.copy()
    # The profile editors intentionally execute Python supplied by the user.
    exec(code, namespace)  # nosec B102
    return namespace
