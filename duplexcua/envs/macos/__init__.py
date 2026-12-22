"""The macOS suite environment: desktop applications in a disposable virtual machine.

The following work without a virtual machine: its items (``tasks/macos/`` in the dataset,
:mod:`duplexcua.tasks.macos`), its scoring from recorded trials (:mod:`duplexcua.scoring.suites.macos`) and the
trace format. Running a trial needs the environment itself, whose place is this package:

``suite.py``
    :class:`~duplexcua.envs.macos.suite.MacosRuntime`, what the batch driver and the command line use.
``profile.py``, ``env.py``
    the platform profile (:class:`duplexcua.api.PlatformProfile`) and the environment
    (:class:`duplexcua.api.Environment`) on a client of the service in the virtual machine.
``env-images/macos/`` (in the repository)
    the source of that service.

The agent's audio runs next to the virtual machine, so the suite also needs the remote voice link
(:mod:`duplexcua.runner.remote`).
"""
