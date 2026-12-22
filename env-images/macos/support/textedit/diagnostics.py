"""envelopes: preserve structured failures, filter diagnostics via common.core."""

from common.core import ActionError, exception_diag, run_action as common_run_action


def error_detail(exc, code="SCRIPT_FAILED", step="script"):
    detail = dict(exc.detail) if isinstance(exc, ActionError) else dict(code=code, step=step)
    detail.setdefault("diag", exception_diag(exc))
    return detail


def failure(exc, code="SCRIPT_FAILED", step="script"):
    return {"ok": False, "error": error_detail(exc, code, step)}


def run_action(action, function, stream):
    def diagnosed():
        try:
            return function()
        except ActionError as exc:
            exc.detail = error_detail(exc)
            raise

    return common_run_action(action, diagnosed, stream)
