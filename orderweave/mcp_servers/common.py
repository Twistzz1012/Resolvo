from __future__ import annotations

from typing import Any, Callable

from ..domain import DomainError


def safe_call(fn: Callable[..., dict[str, Any]], /, **kwargs: Any) -> dict[str, Any]:
    try:
        return fn(**kwargs)
    except DomainError as exc:
        return exc.as_dict()
    except Exception as exc:  # keep tool errors structured and returnable to the model
        return {"ok": False, "error": {"code": "INTERNAL_ERROR", "message": f"工具执行异常：{type(exc).__name__}"}}

