"""Tests only: a program a test starts never reaches the internet either
(tests/conftest.py puts this folder first on PYTHONPATH). The guard is
tests/no_internet.py's; then the next sitecustomize on the path runs, as it
would have without this one."""
import os
import runpy
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(_HERE)))
try:
    from tests import no_internet
    no_internet.install()
except Exception:                       # never in a program's way: no guard then
    pass
finally:
    del sys.path[0]
for _entry in sys.path:
    _path = os.path.join(_entry or ".", "sitecustomize.py")
    if os.path.abspath(_entry or ".") != _HERE and os.path.isfile(_path):
        runpy.run_path(_path, run_name="sitecustomize")
        break
