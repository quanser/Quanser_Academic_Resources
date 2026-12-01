# Philadelphia

A static Center City Philadelphia set in QLabs for promotional images. The
camera looks north up South Broad Street to City Hall. A QCar crosses Broad
on Walnut Street, seen side-on, with traffic at the lights and people on
the crosswalks.

The streets, sidewalks, crosswalks, signals and OSM buildings come from the
`../Cities` pipeline, imported and not copied. This folder adds the site, a crop, city
colours, window facades and hand-built landmarks.

## Running

Open QLabs in **Open World > Plane**, then:

```
python fetch_philly.py                     # once, needs network; writes philadelphia_city.json
python philly_scene.py                     # build (about 3 minutes) and put the camera on the hero view
python philly_scene.py --view broad_high   # move the camera only: hero | hero_along | broad | broad_high | aerial
python philly_scene.py --preview map.png   # top-down map of the crop, no QLabs needed
python snap.py hero --size 1920 1080       # save a picture to output/
python snap.py x y z pitch yaw [name]      # any viewpoint; pitch > 0 looks down
```

Environment variables, set before building:

- `PHILLY_HOUR`: time of day (default 16.5).
- `PHILLY_STREET`: the street the hero car crosses Broad on (default `Walnut Street`; also `Sansom Street` or `Chestnut Street`). The car drives the street's real one-way direction. Chestnut is so close to City Hall that its south pavilion hides the tower.
- `PHILLY_HERO=along`: puts the hero car driving up Broad toward City Hall instead, with the camera behind it.

## Files

| File | Purpose |
|---|---|
| `philly_site.py` | Puts `../Cities` on the path, registers the site (centred on City Hall, right-hand traffic) and keeps its data file here. |
| `fetch_philly.py` | Runs the Cities OSM fetch for this site. |
| `landmarks.py` | City Hall with its tower, clocks, dome and William Penn; One and Two Liberty Place; Comcast Center. Also `Shapes`, a batched basic-shape spawner. |
| `philly_scene.py` | Crop, colours, facades, hero QCar, pedestrians, camera views. |
| `snap.py` | Captures a free-camera image. |

## Notes

- **Crop:** `CROP` keeps streets and buildings for a few blocks around Broad Street. Towers over 60 m are kept from the whole fetch so the skyline still shows.
- **Facades:** only buildings within 75 m of Broad, south of City Hall, get windows: a dark glass body with masonry floor bands and piers. Everything else is a plain box with a cornice.
- **Landmark heights:** OSM has no heights for Liberty Place or Comcast Center (they fall back to 8 m), so the landmarks replace their OSM footprints by name, using published heights.
- **Colours:** QLabs takes material colours as linear values, so the palettes are picked as sRGB and converted (`landmarks.linear`). Without this, everything renders washed out.
- **Batched spawns:** shapes are spawned by actor number without waiting for replies (from 1,000,000 for landmarks and 2,000,000 for buildings). This keeps the roughly 3,000 shapes to a few seconds of traffic.
- **Pedestrians:** crossers are sent across once when the scene builds, so they are mid-stride for the first half minute or so. Rebuild to reset them.
