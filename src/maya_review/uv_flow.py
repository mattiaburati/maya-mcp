"""Read Maya meshes, trace quad rows and evaluate UV candidates without modifying a scene."""

from collections import defaultdict
from math import dist, floor, hypot, isfinite, sqrt


def snapshot(shape, uv_set=None):
    """Call in Maya with the full DAG path to one non-intermediate mesh shape."""
    import maya.api.OpenMaya as om

    selection = om.MSelectionList()
    selection.add(shape)
    path = selection.getDagPath(0)
    mesh = om.MFnMesh(path)
    uv_set = uv_set or mesh.currentUVSetName()
    return dict(name=path.fullPathName(), uv_set=uv_set,
                p=[list(v)[:3] for v in mesh.getPoints(om.MSpace.kWorld)],
                faces=list(map(list, mesh.getVertices())),
                tri=list(map(list, mesh.getTriangleOffsets())),
                ids=list(map(list, mesh.getAssignedUVs(uv_set))),
                uv=[list(pair) for pair in zip(*mesh.getUVs(uv_set))])


def edge(a, b):
    return (a, b) if a < b else (b, a)


def components(size, links):
    parent = list(range(size))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in links:
        parent[root(a)] = root(b)
    labels = {}
    return [labels.setdefault(root(i), len(labels)) for i in range(size)]


class Topology:
    def __init__(self, data):
        counts, self.vertices = data["faces"]
        self.sides = defaultdict(list)
        self.neighbors = defaultdict(set)
        self.irregular = set()
        self.face_links = []
        self.adjacent = defaultdict(set)
        base = 0
        for count in counts:
            face = self.vertices[base:base + count]
            if count < 3 or len(set(face)) != count or len(face) != count:
                raise ValueError(f"Invalid polygon at corner {base}")
            if count != 4:
                self.irregular.update(face)
            for k, a in enumerate(face):
                b = face[(k + 1) % count]
                if not 0 <= a < len(data["p"]):
                    raise ValueError(f"Invalid vertex {a}")
                self.neighbors[a].update((face[k - 1], b))
                self.adjacent[a, b].add(face[k - 1])
                self.adjacent[a, face[k - 1]].add(b)
                pair = base + k, base + (k + 1) % count
                self.face_links.append(pair)
                self.sides[edge(a, b)].append(pair if a < b else pair[::-1])
            base += count
        if base != len(self.vertices):
            raise ValueError("Inconsistent face-corner count")
        for e, sides in self.sides.items():
            if len(sides) == 1:
                self.irregular.update(e)
            elif len(sides) > 2:
                raise ValueError(f"Non-manifold edge {e}")
        self.regular = {a for a, ns in self.neighbors.items()
                        if len(ns) == 4 and a not in self.irregular}

    def trace(self, a, b):
        """Continue across regular quad vertices up to a pole, boundary or closed loop."""
        if edge(a, b) not in self.sides:
            raise ValueError(f"Missing edge {(a, b)}")
        path = [a, b]
        seen = {a, b}
        while b in self.regular:
            opposite = self.neighbors[b] - self.adjacent[b, a] - {a}
            if len(opposite) != 1:
                raise ValueError(f"Ambiguous quad fan at vertex {b}")
            a, b = b, opposite.pop()
            path.append(b)
            if b in seen:
                break
            seen.add(b)
        return path

    def seams(self, ids):
        return {e for e, sides in self.sides.items() if len(sides) == 2 and
                any(ids[i] != ids[j] for i, j in zip(*sides))}

    def turns(self, seams):
        incident = defaultdict(list)
        for a, b in seams:
            incident[a].append(b)
            incident[b].append(a)
        return sorted(b for b, ns in incident.items() if b in self.regular and
                      len(ns) == 2 and ns[1] in self.adjacent[b, ns[0]])

    def split(self, paths):
        """Return UV ids per original face corner, splitting only the requested edges."""
        cuts = set()
        for path in paths:
            if len(path) < 2:
                raise ValueError("A seam needs at least two vertices")
            for a, b in zip(path, path[1:]):
                e = edge(a, b)
                if e not in self.sides:
                    raise ValueError(f"Missing edge {e}")
                if len(self.sides[e]) == 2:
                    cuts.add(e)
        links = (pair for e, sides in self.sides.items() if e not in cuts
                 and len(sides) == 2 for pair in zip(*sides))
        ids = components(len(self.vertices), links)
        missing = cuts - self.seams(ids)
        if missing:
            raise ValueError(f"Ineffective isolated cuts {sorted(missing)[:8]}")
        return ids


def orient(a, b, p):
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def overlaps(triangles):
    """Positive-area intersection by separating axes. Shared vertices and edges are OK."""
    def outside(t, other):
        for a, b in zip(t, (t[1], t[2], t[0])):
            if all(p == a or p == b or orient(a, b, p) <= 0 for p in other):
                return True
        return False

    boxes = []
    for i, t in enumerate(triangles):
        area = orient(*t)
        if not area:
            continue
        x, y = zip(*t)
        boxes.append((min(x), max(x), min(y), max(y), i, t if area > 0 else t[::-1]))
    active = []
    for box in sorted(boxes):
        left, _, low, high, i, t = box
        active = [b for b in active if b[1] > left]
        for _, _, bottom, top, j, other in active:
            if bottom < high and top > low and not outside(t, other) and not outside(other, t):
                yield j, i
        active.append(box)


def audit(data, *, per_face=False):
    """Measure assigned UVs against the actual Maya triangulation, in world space."""
    mesh = Topology(data)
    uv = data["uv"]
    counts, ids = data["ids"]
    if (counts != data["faces"][0] or len(ids) != len(mesh.vertices)
            or not ids or min(ids) < 0 or max(ids) >= len(uv)):
        raise ValueError("Missing or incomplete UV assignments")
    if any(not isfinite(x) for i in set(ids) for x in uv[i]):
        raise ValueError("Non-finite UV")
    cuts = mesh.seams(ids)
    labels = components(len(uv), ((ids[i], ids[j]) for i, j in mesh.face_links))
    offsets = data["tri"][1]
    if not offsets or len(offsets) != 3 * sum(data["tri"][0]):
        raise ValueError("Invalid triangle offsets")
    tris, flipped, collapsed = [], [], []
    area3 = area2 = weighted = maximum = 0.0
    samples = []
    worst = None
    for i in range(0, len(offsets), 3):
        corners = offsets[i:i + 3]
        a, b, c = (data["p"][mesh.vertices[j]] for j in corners)
        x = dist(a, b)
        if not x:
            raise ValueError(f"Zero-length edge on triangle {i // 3}")
        y = sum((v - u) * (w - u) for u, v, w in zip(a, b, c)) / x
        z = hypot(*(w - u - y * (v - u) / x for u, v, w in zip(a, b, c)))
        if not z:
            raise ValueError(f"Degenerate 3D triangle {i // 3}")
        q = [uv[ids[j]] for j in corners]
        tris.append(q)
        signed = orient(*q)
        area3 += x * z
        area2 += abs(signed)
        if not signed:
            samples.append((x*z, 0., None))
            collapsed.append(i // 3)
            continue
        if signed < 0:
            flipped.append(i // 3)
        # Singular-value ratio of the 3D tangent plane to UV Jacobian.
        u, v = ((q[1][k] - q[0][k]) / x for k in (0, 1))
        r, s = ((q[2][k] - q[0][k] - y * h) / z for k, h in enumerate((u, v)))
        largest = (hypot(u + s, v - r) + hypot(u - s, v + r)) / 2
        ratio = largest ** 2 * x * z / abs(signed)
        samples.append((x*z, abs(signed), ratio))
        weighted += ratio * x * z
        if ratio > maximum:
            maximum, worst = ratio, i // 3
    tiles = sorted({(floor(uv[i][0]), floor(uv[i][1])) for i in set(ids)})
    examples = []
    pair_count = 0
    for pair_count, pair in enumerate(overlaps(tris), start=1):
        if pair_count <= 10:
            examples.append(pair)
    if len(data["tri"][0]) != len(counts):
        raise ValueError("Missing triangle counts per face")
    charts = defaultdict(list)
    first = corner = 0
    for face, count in enumerate(data["tri"][0]):
        if count <= 0:
            raise ValueError(f"No triangles for face {face}")
        group = samples[first:first + count]
        world = sum(t[0] for t in group)
        flat = sum(t[1] for t in group)
        scale = flat * area3 / (world * area2) if flat else 0
        stretch = max((t[2] for t in group if t[2] is not None), default=None)
        charts[labels[ids[corner]]].append(dict(
            face=face, area_ratio=max(scale, 1/scale) if scale else None,
            density=sqrt(flat/world), stretch=stretch))
        first += count
        corner += counts[face]

    def severity(row):
        return max(row["area_ratio"] or float("inf"), row["stretch"] or float("inf"))

    diagnostics = []
    for group in charts.values():
        worst_face = max(group, key=severity)
        diagnostics.append(dict(face=group[0]["face"], faces=len(group), worst=worst_face))
    diagnostics.sort(key=lambda c: -severity(c["worst"]))
    peak = max((item for group in charts.values() for item in group),
               key=lambda item: item["area_ratio"] or float("inf"))
    report = dict(max_area_ratio=peak["area_ratio"], worst_area_face=peak["face"],
                charts=diagnostics, shells=len({labels[i] for i in ids}), seam_edges=len(cuts),
                length=sum(dist(data["p"][a], data["p"][b]) for a, b in cuts),
                turns=mesh.turns(cuts), tiles=tiles, triangles=len(tris),
                density=sqrt(area2 / area3), flipped=flipped, collapsed=collapsed,
                overlap_count=pair_count, overlap_examples=examples,
                mean_stretch=None if collapsed else weighted / area3,
                max_stretch=None if collapsed else maximum, worst_triangle=worst)
    if per_face:
        report["faces"] = sorted((row for group in charts.values() for row in group),
                                 key=lambda row: row["face"])
    return report
