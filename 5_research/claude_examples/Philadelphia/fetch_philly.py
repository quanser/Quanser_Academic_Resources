"""One-time OSM download of Center City Philadelphia: roads and buildings.

    python fetch_philly.py              # needs network; writes philadelphia_city.json
    python fetch_philly.py --osm-api    # if Overpass is refusing requests
"""

import sys

import philly_site
import fetch_campus

# fetch_campus imported data_path by name before philly_site could patch it
fetch_campus.data_path = philly_site.data_path

if __name__ == "__main__":
    fetch_campus.USE_OSM_API = "--osm-api" in sys.argv
    fetch_campus.fetch(philly_site.NAME)
