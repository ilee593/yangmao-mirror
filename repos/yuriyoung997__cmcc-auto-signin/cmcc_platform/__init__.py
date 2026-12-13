"""Platform adapters for the application."""


def current(definitions, base, python):
    """Create a scheduler for the running operating system."""
    import sys
    from .scheduler import WindowsScheduler, LaunchdScheduler, SystemdScheduler
    if sys.platform == 'win32':
        cls = WindowsScheduler
    elif sys.platform == 'darwin':
        cls = LaunchdScheduler
    elif sys.platform.startswith('linux'):
        cls = SystemdScheduler
    else:
        raise NotImplementedError('Unsupported platform: ' + sys.platform)
    return cls(definitions, base, python)
