"""Find native drivers next to this checkout, with legacy paths for direct tests."""

import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
BUILD = ROOT / 'build'
CODEPP = ROOT / 'Codepp'
CODEPP_TESTING = CODEPP / 'Testing'
UTESTS = ROOT / 'UTests'
DOCUMENTS = ROOT / 'Documents'
INFORMATION = ROOT / 'Information'


def ensure_test_paths():
    """Make root modules and UTests helpers importable regardless of the entry point."""
    root_text, utests_text = str(ROOT), str(UTESTS)
    if root_text not in sys.path:
        sys.path.insert(0, root_text)
    if utests_text not in sys.path:
        sys.path.insert(sys.path.index(root_text) + 1, utests_text)


def test_subprocess_env(base=None):
    """Return a subprocess environment with ROOT and UTESTS on PYTHONPATH."""
    env = dict(os.environ if base is None else base)
    entries = []
    existing = env.get('PYTHONPATH', '')
    if existing:
        for item in existing.split(os.pathsep):
            if item and item not in entries:
                entries.append(item)
    for directory in (str(ROOT), str(UTESTS)):
        if directory not in entries:
            entries.append(directory)
    env['PYTHONPATH'] = os.pathsep.join(entries)
    return env


def source_directories():
    """Return the repository directories searched for native and Python sources."""
    return (ROOT, CODEPP, CODEPP_TESTING, UTESTS)


def project_file(name):
    """Resolve a bare repository filename across the organized source directories."""
    candidate = Path(name)
    if candidate.is_absolute():
        return candidate
    for directory in (ROOT, CODEPP, CODEPP_TESTING, UTESTS, DOCUMENTS, INFORMATION):
        path = directory / name
        if path.is_file():
            return path
    return ROOT / name


def native_sanitized():
    return os.environ.get('PID_TEST_SANITIZED') == '1'


def native_timeout(seconds):
    """Allow extra time for native arithmetic under sanitizer instrumentation."""
    return seconds * 6 if native_sanitized() else seconds


def native_executable(name, *, variable=None, legacy=None, legacy_variable=None,
                      require_override=False):
    """Resolve an override, selected native build, or local driver, in that order."""
    for override in (variable, legacy_variable):
        if override and (configured := os.environ.get(override)):
            path = Path(configured).resolve()
            if require_override and not path.is_file():
                raise FileNotFoundError(f'{override} does not exist: {path}')
            return path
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
