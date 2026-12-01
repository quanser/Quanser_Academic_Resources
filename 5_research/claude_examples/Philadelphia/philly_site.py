"""Center City Philadelphia as a site for the Cities pipeline.

The road, building and traffic code lives in ../Cities and is used as is.
This module puts that folder on the import path, registers the site with
campus_sites, and points its data file here instead of into Cities. Import
it before anything from Cities:

    import philly_site  # noqa: F401
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CITIES_DIR = os.path.normpath(os.path.join(HERE, os.pardir, "Cities"))
if CITIES_DIR not in sys.path:
    sys.path.insert(0, CITIES_DIR)

import concept_path  # noqa: F401,E402  (puts ../Concept on the path)
import campus_sites  # noqa: E402

NAME = "philadelphia"

campus_sites.CAMPUS_SITES[NAME] = {
    "query": "Philadelphia City Hall, Philadelphia, Pennsylvania, USA",
    # the middle of City Hall's courtyard, where Broad meets Market
    "centre": (39.95239, -75.16364),
    "drives_on_left": False,
    "radius_m": 550,
    "min_building_area_m2": 150,
    "description": "Center City Philadelphia around City Hall",
}

DATA_PATH = os.path.join(HERE, f"{NAME}_city.json")
_cities_data_path = campus_sites.data_path


def data_path(name):
    return DATA_PATH if name == NAME else _cities_data_path(name)


campus_sites.data_path = data_path
