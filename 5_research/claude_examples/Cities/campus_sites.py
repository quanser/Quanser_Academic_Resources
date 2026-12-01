"""The campuses campus_scene.py can build, and how to find each one.

Each site is a geocoder query plus a radius, rather than a boundary polygon.
Polygons looked like the obvious choice and are not: Nominatim returns a
usable one for some campuses and not others. "University of Exeter" matches
Streatham, St Luke's and Penryn together and comes back as a box 113 km
across; "Streatham Campus, Exeter" comes back as a 95 m sliver. Neither is
the campus. A centre point is reliable from either of them, so the radius
does the work instead, and it can be tuned per site without the result
depending on how a particular boundary happens to be mapped.

`radius_m` is measured from the campus centre and wants to be wide enough
that the road network closes into one connected piece -- see
fetch_campus.py, which reports what it had to drop.

`min_building_area_m2` keeps garden sheds and garages out of the scene
without excluding anything a driver would navigate by.

`marked_roads` lists roads to give a centre line whatever their OSM class,
for a road that is painted though tagged too low to qualify.

`drives_on_left` puts give-way signs and traffic lights on the driver's near
kerb. It defaults to True, since the road conventions built in here are UK
ones; set it False for a North American site.

A site need not be a campus. Anywhere with mapped roads works, but the
geocoder is the catch: a company name is usually not a mapped place at all.
"Quanser Consulting Inc, Markham" returns nothing from Nominatim, while its
street address returns a point. Give a street address, or set `centre` to
(lat, lon) and skip geocoding entirely -- that always works, and is worth
using for any site you want pinned exactly rather than placed by a search.
"""

import os

CAMPUS_SITES = {
    "southampton": {
        "query": "Highfield Campus, Southampton",
        "radius_m": 500,
        "min_building_area_m2": 120,
        "description": "University of Southampton, Highfield campus",
    },
    "exeter": {
        "query": "Streatham Campus, Exeter",
        "radius_m": 700,
        "min_building_area_m2": 120,
        "description": "University of Exeter, Streatham campus",
    },
    "waterloo": {
        "query": "University of Waterloo, Waterloo, Ontario, Canada",
        # The query's boundary takes in the north campus and research park,
        # and its middle lands 820 m west-northwest of the main campus.
        "centre": (43.47238837138886, -80.54482898568074),
        # marked on the ground though OSM tags it unclassified
        "marked_roads": ["Ring Road"],
        "drives_on_left": False,
        "radius_m": 700,
        "min_building_area_m2": 120,
        "description": "University of Waterloo, main campus",
    },
    "quanser": {
        # The company is not in OSM and Nominatim returns nothing for its
        # name; the street it sits on is mapped. `centre` pins the site
        # exactly, so it cannot move if the geocoder's ranking changes.
        "query": "119 Spy Court, Markham, Ontario, Canada",
        "centre": (43.85585, -79.35552),
        "drives_on_left": False,
        "radius_m": 400,
        "min_building_area_m2": 120,
        "description": "Quanser Consulting Inc. manufacturer",
    },
    "mathworks": {
        "query": "3 Apple Hill Drive, Natick, Massachusetts, USA",
        "centre": (42.2999114, -71.3511803),
        "drives_on_left": False,
        "radius_m": 400,
        "min_building_area_m2": 120,
        "description": "MathWorks Inc. manufacturer",
    },
}


def site(name):
    """Looks up a site, with a readable error listing what's available."""
    try:
        return CAMPUS_SITES[name]
    except KeyError:
        known = ", ".join(sorted(CAMPUS_SITES))
        raise SystemExit(f"Unknown campus {name!r}. Known campuses: {known}")


def data_path(name):
    """The site's data file, beside this script whatever directory it is run from."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), f"{name}_campus.json")
