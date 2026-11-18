"""Locate the GMP supervisor shipped in a platform wheel."""

import os
from pathlib import Path


def bundled_gmp_executable():
    """Return the installed supervisor path, or raise FileNotFoundError."""
    filename = 'd0.exe' if os.name == 'nt' else 'd0'
    executable = Path(__file__).resolve().parent / '_native' / filename
    if not executable.is_file():
        raise FileNotFoundError('This blind_tipl installation has no bundled GMP executable. '
                                'Install a platform wheel or supply --gmp EXE.')
    return executable
