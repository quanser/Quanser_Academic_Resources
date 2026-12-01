"""Parts are widget cylinders.

Conveyors only carry widgets, but a widget cannot be addressed once spawned:
there is no way to read its position, move it or delete it on its own. So
each part carries "id:defect" in its properties string, beam sensors read it
back, and the production loop keeps its own record of where every part is.
Shredders delete parts that fall in.
"""

from qvl.widget import QLabsWidget

import layout as L


class Part:
    def __init__(self, id, defective):
        self.id = id
        self.defective = defective
        self.state = "belt"          # belt -> picking -> scrap | qc | tote -> rack -> shipped
        self.inspected = False

    @property
    def tag(self):
        return f"{self.id}:{int(self.defective)}"


def parse_tag(properties):
    """Part id from a widget properties string, or None if it is not one of ours."""
    try:
        return int(properties.split(":")[0])
    except (ValueError, AttributeError):
        return None


def spawn_part(qlabs, id, location, defective):
    part = Part(id, defective)
    ok = QLabsWidget(qlabs).spawn(location=location, rotation=[0, 0, 0], scale=[L.PART_SIZE] * 3,
                                  configuration=QLabsWidget.CYLINDER,
                                  color=L.PART_DEFECT_COLOR if defective else L.PART_GOOD_COLOR,
                                  measuredMass=L.PART_MASS, properties=part.tag)
    if not ok:
        raise RuntimeError(f"spawning part {id} failed (QLabs is not responding)")
    return part
