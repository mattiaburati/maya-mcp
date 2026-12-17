"""Plan seams on a Maya snapshot. All indices refer to the original mesh."""
from collections import defaultdict
from heapq import heappop, heappush
from itertools import accumulate
from math import acos, degrees, dist, hypot, isfinite

from .uv_flow import Topology, components, edge


def normal(points):
    # Newell's method also handles non-triangular Maya polygons.
    xyz = [0., 0., 0.]
    for p, q in zip(points, points[1:] + points[:1]):
        for i in range(3):
            j, k = (i + 1) % 3, (i + 2) % 3
            xyz[i] += (p[j] - q[j]) * (p[k] + q[k])
    length = hypot(*xyz)
    if not length:
        raise ValueError("Undefined polygon normal")
    return [v / length for v in xyz]


def path_edges(paths):
    return {edge(a, b) for path in paths for a, b in zip(path, path[1:])}


class MeshQuery(Topology):
    def __init__(self, mesh):
        super().__init__(mesh)
        self.points = mesh["p"]
        counts = mesh["faces"][0]
        self.starts = list(accumulate(counts, initial=0))
        self.owner = [i for i, n in enumerate(counts) for _ in range(n)]
        self.faces = {e: [self.owner[a] for a, _ in sides] for e, sides in self.sides.items()}
        directed = set(self.face_links)
        for e, links in self.sides.items():
            if len(links) == 2 and (links[0] in directed) == (links[1] in directed):
                raise ValueError(f"Inconsistent winding at edge {e}")
        self.normals = [normal([self.points[i] for i in self.vertices[a:b]])
                        for a, b in zip(self.starts, self.starts[1:])]
        self.length = {e: dist(self.points[e[0]], self.points[e[1]]) for e in self.faces}
        self.angle = {}
        for e, faces in self.faces.items():
            if not self.length[e]:
                raise ValueError(f"Zero-length edge {e}")
            if len(faces) == 2:
                p, q = (self.normals[i] for i in faces)
                cosine = sum(a * b for a, b in zip(p, q))
                self.angle[e] = degrees(acos(max(-1., min(1., cosine))))

    def inspect_face(self, face):
        """One-ring context to turn a diagnostic face index into candidate cuts."""
        if face not in range(len(self.normals)):
            raise ValueError(f"Unknown face {face}")
        edges = []
        for i in range(self.starts[face], self.starts[face + 1]):
            _, j = self.face_links[i]
            e = edge(self.vertices[i], self.vertices[j])
            edges.append(dict(edge=e, adjacent=self.faces[e], angle=self.angle.get(e),
                              length=self.length[e], points=[self.points[v] for v in e]))
        return dict(face=face, normal=self.normals[face], edges=edges)

    def region(self, faces):
        selected = set(faces)
        if not selected or any(i not in range(len(self.normals)) for i in selected):
            raise ValueError("Expected nonempty region of original face indices")
        return {e for e, fs in self.faces.items() if sum(f in selected for f in fs) == 1}

    def loop(self, a, b):
        forward = self.trace(a, b)
        if forward[-1] == a:
            return forward
        backward = self.trace(b, a)
        return backward[2:][::-1] + forward

    def loops(self, limit=12, *, faces=None, min_angle=0):
        """Rank distinct full rows touching the query, with seed and world bounds."""
        region = None if faces is None else set(faces)
        if region is not None and any(i not in range(len(self.normals)) for i in region):
            raise ValueError("Invalid face selection")
        seen, rows = set(), []
        for e, angle in self.angle.items():
            if e in seen or angle < min_angle or (
                    region is not None and region.isdisjoint(self.faces[e])):
                continue
            path = self.loop(*e)
            edges = path_edges([path])
            seen.update(edges)
            rows.append(dict(seed=e, ends=[path[0], path[-1]], count=len(edges),
                             length=sum(self.length[k] for k in edges),
                             crease=max(self.angle[k] for k in edges),
                             bounds=[(min(axis), max(axis)) for axis in
                                     zip(*(self.points[i] for i in path))]))
        rows.sort(key=lambda r: (-r["length"], -r["crease"], r["seed"]))
        return dict(total=len(rows), rows=rows[:limit])

    def route(self, start, end, *, crease=0., turn=1., avoid=()):
        """Shortest path with directional state. Penalize flat edges and sharp turns."""
        if start == end or start not in self.neighbors or end not in self.neighbors:
            raise ValueError("Expected two distinct mesh vertices")
        if any(not isfinite(x) or x < 0 for x in (crease, turn)):
            raise ValueError("Path weights must be finite and nonnegative")
        blocked = {edge(*pair) for pair in avoid}
        if blocked - self.faces.keys():
            raise ValueError("Unknown excluded edge")
        initial = (-1, start)
        costs, parent = {initial: 0.}, {}
        queue = [(0., initial)]
        while queue:
            cost, state = heappop(queue)
            if cost != costs[state]:
                continue
            a, b = state
            if b == end:
                path = [b]
                while state != initial:
                    state = parent[state]
                    path.append(state[1])
                return path[::-1]
            for c in self.neighbors[b]:
                e = edge(b, c)
                if c == a or e in blocked or e not in self.angle:
                    continue
                bend = 0.
                if a >= 0:
                    p, q, r = (self.points[i] for i in (a, b, c))
                    dot = sum((y-x)*(z-y) for x, y, z in zip(p, q, r))
                    bend = max(0., 1 - dot / (self.length[edge(a, b)] * self.length[e]))
                score = cost + self.length[e] * (1 + crease * (1-self.angle[e]/180) + turn*bend)
                if score < costs.get((b, c), float("inf")):
                    costs[b, c], parent[b, c] = score, state
                    heappush(queue, (score, (b, c)))
        raise ValueError(f"No interior route from {start} to {end}")

    def plan(self, *, loops=(), regions=(), routes=(), paths=(), remove=()):
        """Compile a serializable plan to unique interior cuts and certify chart topology."""
        rows = [self.loop(*seed) for seed in loops]
        rows.extend(self.route(**spec) for spec in routes)
        rows.extend(paths)
        for row in rows:
            if len(row) < 2:
                raise ValueError("Empty seam path")
        cuts = path_edges(rows)
        for faces in regions:
            cuts.update(self.region(faces))
        if cuts - self.faces.keys():
            raise ValueError(f"Invalid seam edges {sorted(cuts - self.faces.keys())[:8]}")
        excluded = {edge(*e) for e in remove}
        if excluded - cuts:
            raise ValueError("Cannot remove an edge outside the plan")
        cuts = (cuts - excluded) & self.angle.keys()
        ids = self.split(sorted(cuts))
        charts = self.charts(ids)
        return dict(paths=sorted(cuts), turns=self.turns(cuts), charts=charts,
                    non_disk=[c["face"] for c in charts if c["chi"] != 1 or not c["boundary"]])

    def charts(self, ids):
        seams = self.seams(ids)
        labels = components(len(self.normals), (fs for e, fs in self.faces.items()
                                                 if len(fs) == 2 and e not in seams))
        groups = defaultdict(list)
        for i, label in enumerate(labels):
            groups[label].append(i)
        result = []
        for group in groups.values():
            vertices, boundary, sides = set(), 0, 0
            for face in group:
                for i in range(self.starts[face], self.starts[face+1]):
                    _, j = self.face_links[i]
                    e = edge(self.vertices[i], self.vertices[j])
                    vertices.add(ids[i])
                    boundary += e in seams or len(self.faces[e]) == 1
                    sides += 1
            result.append(dict(face=group[0], faces=len(group), boundary=boundary,
                               chi=len(vertices) - (sides+boundary)//2 + len(group)))
        return result
