"""Uniform error handling for tool functions.

Every tool follows the same contract:
- ``ValueError`` (bad input, including the library's pydantic validation errors)
  propagates unchanged so the caller sees exactly what to fix.
- Any other exception is re-raised as ``Exception("Failed to <action>: <cause>")``.
- With ``health=True``, a pydantic ``ValidationError`` (stored data the library
  can't parse) is wrapped too, with a pointer to ``repair_growth_units`` when
  legacy growth units are the likely cause.
"""

import functools
import inspect

from pydantic import ValidationError


def tool_errors(action: str, *, health: bool = False):
    """Decorate an async tool so its errors follow the contract above.

    Args:
        action: Completes the sentence "Failed to ...", e.g. "start sleep session".
        health: Wrap data-validation errors with the legacy-growth-units hint.
    """

    def decorate(func):
        signature = inspect.signature(func)

        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            try:
                return await func(*args, **kwargs)
            except ValidationError as e:
                if not health:
                    raise
                from .legacy import health_error_message

                child_uid = signature.bind_partial(*args, **kwargs).arguments.get("child_uid")
                raise Exception(f"Failed to {action}: {await health_error_message(child_uid, e)}") from e
            except ValueError:
                raise
            except Exception as e:
                if health:
                    from .legacy import health_error_message

                    child_uid = signature.bind_partial(*args, **kwargs).arguments.get("child_uid")
                    message = await health_error_message(child_uid, e)
                else:
                    message = str(e)
                raise Exception(f"Failed to {action}: {message}") from e

        return wrapper

    return decorate
