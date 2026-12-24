"""
Module: voyagertools
Purpose: Python package of the voyager_tools module, shown as the Atlas
         control panel. The parameter store (paramsstore.py) reads and writes
         the voyagerparams checkout; views.py is the blueprint and the other
         modules hold the logic of the panel's tools.
Inputs:  none at import time.
Outputs: none at import time.
"""

__all__ = ["paramsstore"]
# Kept equal to module.yaml's version field; tests/test_version.py pins the two together.
__version__ = "0.7.0"
