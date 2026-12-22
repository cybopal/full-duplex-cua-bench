"""``python -m duplexcua.cli`` is the same as the ``duplexcua`` command."""
import sys

from .main import main

sys.exit(main())
