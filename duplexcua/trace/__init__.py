"""Reading, writing and checking traces. The format is defined in :mod:`duplexcua.api.trace` and ``docs/trace.md``."""
from .io import TraceWriter, parse_trace, read_trace
from .timeline import Trace, of
from .validate import validate_trace

__all__ = ["Trace", "TraceWriter", "of", "parse_trace", "read_trace", "validate_trace"]
