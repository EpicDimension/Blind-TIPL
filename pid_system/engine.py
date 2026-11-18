"""Evaluate PIDs exactly with the Python engine.

Reuse a ``Pool`` to share prepared programs and learned results. Call
``Pool.analyze(pid, limits=None)`` to prepare a program, then pass its initial
state and a finite number of root passes to ``analysis.evaluate``. A STOP
variable is observed at the initial state and after each root pass.

``analysis.first_zero_until`` reports ``FOUND``, ``UP_TO``, or a proved
``NEVER``. Use ``Pool.save`` and ``Pool.load`` to retain the cache in SQLite
across sessions.
"""

from d0 import Evaluation, Pool

from ._gmp import bundled_gmp_executable

__all__ = ["Evaluation", "Pool", "bundled_gmp_executable"]
