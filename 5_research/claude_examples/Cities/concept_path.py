"""Puts ../Concept on the import path.

The city scripts build on the hand-made concept scene's shared helpers --
city_roads for spline drawing and road geometry, city_roads_large for the
building palette -- which live in the sibling Concept folder. Import this
before either of them:

    import concept_path  # noqa: F401
"""

import os
import sys

CONCEPT_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            os.pardir, "Concept"))
if CONCEPT_DIR not in sys.path:
    sys.path.insert(0, CONCEPT_DIR)
