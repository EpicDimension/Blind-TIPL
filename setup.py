"""Build a universal wheel or a wheel with a staged native supervisor."""

import os
from pathlib import Path
from shutil import copy2
import sys
from sysconfig import get_platform
from tempfile import TemporaryDirectory

from setuptools import Distribution, setup
from setuptools.command.install_lib import install_lib


def native_commands(directory, platform):
    try:
        from setuptools.command.bdist_wheel import bdist_wheel
    except ImportError:
        from wheel.bdist_wheel import bdist_wheel

    platforms = {
        'win32': ('win_amd64', 'd0.exe'),
        'linux': ('linux_x86_64', 'd0'),
    }
    host_platform, filename = platforms.get(sys.platform, (None, None))
    host_tag = get_platform().replace('-', '_')
    if platform != host_platform or platform != host_tag:
        raise ValueError(f'Unsupported native wheel platform {platform!r} on {host_tag}')
    executable = directory / filename
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError(f'Expected a staged executable at {executable}')
    payload = sorted(directory.iterdir())
    if any(not path.is_file() for path in payload):
        raise ValueError('Native staging must contain only files to include in the wheel')

    class NativeDistribution(Distribution):
        def has_ext_modules(self):
            # Use platlib even though the executable has no Python ABI.
            return True

    class NativeInstallLib(install_lib):
        def run(self):
            super().run()
            destination = Path(self.install_dir) / 'pid_system' / '_native'
            destination.mkdir()
            for path in payload:
                copy2(path, destination / path.name)

    class NativeWheel(bdist_wheel):
        def get_tag(self):
            return 'py3', 'none', platform

        def run(self):
            with TemporaryDirectory(prefix='blind-native-wheel-') as directory:
                self.bdist_dir = str(Path(directory) / 'install')
                super().run()

    return dict(distclass=NativeDistribution,
                cmdclass={'bdist_wheel': NativeWheel, 'install_lib': NativeInstallLib})


native_dir = os.environ.get('BLIND_TIPL_NATIVE_DIR')
native_platform = os.environ.get('BLIND_TIPL_WHEEL_PLATFORM')
if bool(native_dir) != bool(native_platform):
    raise ValueError('Set BLIND_TIPL_NATIVE_DIR and BLIND_TIPL_WHEEL_PLATFORM together')
setup(**(native_commands(Path(native_dir).resolve(), native_platform) if native_dir else {}))
