"""Find native drivers next to this checkout, with legacy paths for direct tests."""

import os
from pathlib import Path


BUILD = Path(__file__).resolve().parent / 'build'


def native_timeout(seconds):
    """Allow extra time for native arithmetic under sanitizer instrumentation."""
    return seconds * 6 if os.environ.get('PID_TEST_SANITIZED') == '1' else seconds


def native_executable(name, *, variable=None, legacy=None):
    if variable and (configured := os.environ.get(variable)):
        return Path(configured).resolve()
    suffix = '.exe' if os.name == 'nt' else ''
    configured_dir = os.environ.get('PID_TEST_NATIVE_DIR')
    if configured_dir:
        return Path(configured_dir).resolve() / (name + suffix)
    primary = BUILD / (name + suffix)
    if primary.is_file():
        return primary
    if legacy:
        candidate = BUILD / (legacy + suffix)
        if candidate.is_file():
            return candidate
    return primary
