"""Topology optimisation (optimize_topology) without FreeCAD or a solver: the filter, the update, the
loop against a solver that is a formula, the cut from densities to a shape, its surface, and the
CalculiX input. tests/freecad/test_topology_freecad.py runs the tool with the real Gmsh and CalculiX."""

import itertools
import math
import struct

import pytest

from openfillet.tools import ToolError, build_registry
from openfillet.tools import topology as topo
from openfillet.tools import topology_tools

# ----------------------------------------------------------------------
# a box of nx x ny x nz cubes, each cut into six tetrahedra that fit their neighbours'
# ----------------------------------------------------------------------


def grid(nx, ny, nz, h=1.0):
    """(nodes, tets) of a box mesh; the cube (i, j, k) owns the tets 6 * index .. 6 * index + 5."""
    def nid(i, j, k):
        return 1 + i + (nx + 1) * (j + (ny + 1) * k)

    nodes = {nid(i, j, k): (i * h, j * h, k * h)
             for k in range(nz + 1) for j in range(ny + 1) for i in range(nx + 1)}
    tets = []
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                for order in itertools.permutations(range(3)):
                    at = [i, j, k]
                    tet = [nid(*at)]
                    for axis in order:
                        at[axis] += 1
                        tet.append(nid(*at))
                    tets.append(tuple(tet))
    return nodes, tets


def cube_of(e):
    return e // 6


def keep_cubes(tets, cubes):
    wanted = set(cubes)
    return [cube_of(e) in wanted for e in range(len(tets))]


def edge_count(tris):
    count = {}
    for a, b, c in tris:
        for u, w in ((a, b), (b, c), (c, a)):
            count[(min(u, w), max(u, w))] = count.get((min(u, w), max(u, w)), 0) + 1
    return count


# ----------------------------------------------------------------------
# the mesh as the optimiser sees it
# ----------------------------------------------------------------------

def test_measures_adjacency_and_extents_of_a_box():
    nodes, tets = grid(4, 2, 1, h=2.5)
    volumes, centroids = topo.tet_measures(nodes, tets)
    assert sum(volumes) == pytest.approx(10.0 * 5.0 * 2.5)
    assert all(v == pytest.approx(2.5 ** 3 / 6.0) for v in volumes)
    across = topo.face_adjacency(tets)
    # every inner face is shared by two elements; the box has 2 triangles per cube face on its surface
    outer = sum(1 for nb in across for n in nb if n < 0)
    assert outer == 2 * 2 * (4 * 2 + 2 * 1 + 4 * 1)
    assert all(e in across[n] for e, nb in enumerate(across) for n in nb if n >= 0)
    # the box's own length, width and height, from second moments (exact for the mesh)
    assert topo.principal_extents(nodes, tets, volumes, centroids) == pytest.approx([10.0, 5.0, 2.5], rel=1e-6)
    assert topo.element_size(volumes) == pytest.approx((6 * math.sqrt(2) * 2.5 ** 3 / 6.0) ** (1 / 3))


def test_size_for_bulk_and_sheet():
    # a cube: about `elements` tetrahedra of TET_FILL x size^3 each
    size = topo.size_for(1000.0, 600.0, 5000)
    assert topo.TET_FILL * size ** 3 * 5000 == pytest.approx(1000.0)
    # a sheet thinner than that: one layer of flat elements, so the count goes with size^2
    sheet = topo.size_for(300.0 * 200.0 * 1.0, 2 * 300.0 * 200.0 + 2 * 500.0, 15000)
    assert sheet > 1.0 and topo.FLAT_FILL * sheet ** 2 * (2 * 60000.0 / 121000.0) * 15000 == pytest.approx(60000.0)
    with pytest.raises(ToolError):
        topo.size_for(0.0, 1.0, 100)


def test_corner_forces_and_six_node_triangles():
    tet = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10)  # mid-side nodes of edges 1-2, 2-3, 3-1, 1-4, 2-4, 3-4
    forces = {5: [6.0, 0.0, 0.0], 9: [0.0, 4.0, 0.0], 3: [0.0, 0.0, 1.0]}
    out = topo.corner_forces([tet], forces)
    assert out == {1: [3.0, 0.0, 0.0], 2: [3.0, 2.0, 0.0], 4: [0.0, 2.0, 0.0], 3: [0.0, 0.0, 1.0]}
    assert [sum(f[k] for f in out.values()) for k in range(3)] == [6.0, 4.0, 1.0]
    assert topo.six_node_triangle(tet, (1, 2, 4)) == (1, 2, 4, 5, 9, 8)
    assert topo.six_node_triangle(tet, (3, 2, 1)) == (3, 2, 1, 6, 5, 7)


def test_mirror_map_pairs_elements_and_refuses_a_lopsided_mesh():
    nodes, tets = grid(4, 2, 2)
    _volumes, centroids = topo.tet_measures(nodes, tets)
    images = topo.mirror_map(centroids, 1, 1.0, 0.75)  # the plane y = 1
    for e, m in enumerate(images):  # the nearest element to the image (this mesh is not its own mirror image)
        image = (centroids[e][0], 2.0 - centroids[e][1], centroids[e][2])
        assert math.dist(centroids[m], image) < 0.75
        assert (centroids[m][1] - 1.0) * (centroids[e][1] - 1.0) < 0  # on the other side of the plane
    with pytest.raises(ToolError, match="not mirror symmetric"):
        topo.mirror_map(centroids, 0, 1.0, 0.75)  # the plane x = 1 leaves half the box without an image


# ----------------------------------------------------------------------
# filter and update
# ----------------------------------------------------------------------

def test_filter_weights_and_neighbours():
    centroids = [(float(i), 0.0, 0.0) for i in range(6)]
    filt = topo.Filter(centroids, 1.5)
    assert [filt.neighbours(e) for e in range(6)] == [2, 3, 3, 3, 3, 2]
    assert filt.links == 16
    # cone weights: radius - distance; a constant field comes back times the sum of the weights
    assert filt.total == pytest.approx([2.0, 2.5, 2.5, 2.5, 2.5, 2.0])
    assert filt.apply([1.0] * 6) == pytest.approx(filt.total)
    assert filt.apply([0, 0, 1, 0, 0, 0]) == pytest.approx([0.0, 0.5, 1.5, 0.5, 0.0, 0.0])
    # an element on its own is its own neighbour
    alone = topo.Filter([(0.0, 0.0, 0.0), (10.0, 0.0, 0.0)], 1.0)
    assert alone.apply([3.0, 5.0]) == pytest.approx([3.0, 5.0])
    with pytest.raises(ToolError, match="min_member_mm is too large"):
        topo.Filter(centroids, 1.5, max_links=10)


def test_sensitivity_filter_keeps_a_uniform_field_and_spreads_a_peak():
    centroids = [(float(i), 0.0, 0.0) for i in range(6)]
    filt = topo.Filter(centroids, 1.5)
    volumes = [2.0] * 6
    assert topo.filter_sensitivities(filt, [0.5] * 6, [-4.0] * 6, volumes) == pytest.approx([-4.0] * 6)
    spread = topo.filter_sensitivities(filt, [0.5] * 6, [0, 0, -4.0, 0, 0, 0], volumes)
    assert spread[2] == pytest.approx(-4.0 * 1.5 / 2.5) and spread[1] == pytest.approx(-4.0 * 0.5 / 2.5)
    assert spread[0] == 0 and spread[4] == 0 and spread[3] == pytest.approx(spread[1])
    assert topo.filter_sensitivities(None, [0.5] * 6, [-1.0] * 6, volumes) == [-1.0] * 6


def test_oc_update_keeps_the_volume_and_the_limits():
    volumes = [1.0, 2.0, 1.0, 3.0, 1.0, 2.0]
    x = [0.5, 0.5, 0.5, 0.5, 1.0, 0.5]
    dc = [-8.0, -1.0, -0.1, -6.0, -5.0, 0.0]
    free = [0, 1, 2, 3, 5]  # element 4 is frozen
    target = 0.5 * sum(volumes[e] for e in free)
    new = topo.oc_update(x, dc, volumes, free, target, move=0.2)
    assert sum(volumes[e] * new[e] for e in free) == pytest.approx(target, rel=1e-12)
    assert new[4] == 1.0
    assert all(abs(new[e] - x[e]) <= 0.2 + 1e-12 and topo.MIN_DENSITY <= new[e] <= 1.0 for e in free)
    # material goes to where the energy per volume is high
    assert new[0] > x[0] and new[3] > x[3] and new[2] < x[2] and new[5] == pytest.approx(0.3)
    # a target the move limit cannot reach: everything goes as far as it may
    assert topo.oc_update([0.5] * 3, [-1.0] * 3, [1.0] * 3, [0, 1, 2], 3.0, move=0.1) == pytest.approx([0.6] * 3)


def test_levels_and_sensitivities():
    scale = topo.level_stiffness(5, penalty=3.0, void=1e-6)
    assert scale[0] == pytest.approx(1e-6) and scale[-1] == pytest.approx(1.0)
    assert scale[2] == pytest.approx(1e-6 + (1 - 1e-6) * 0.125)
    assert topo.to_levels([0.0, 0.12, 0.13, 0.5, 1.0], 5) == [0, 0, 1, 2, 4]
    # dc/dx = -2 U p x^(p-1) / stiffness: for a solid element of energy U it is -2 p U
    dc = topo.sensitivities([2.0, 2.0], [1.0, 0.5], [4, 2], levels=5)
    assert dc[0] == pytest.approx(-12.0, rel=1e-5)
    assert dc[1] == pytest.approx(-2 * 2.0 * 3 * 0.25 / scale[2], rel=1e-5)


# ----------------------------------------------------------------------
# the loop, with a formula for a solver
# ----------------------------------------------------------------------

class ParallelBars:
    """Bars side by side between two rigid plates under a force F: the bars stretch alike, so bar e of
    stiffness k_e s(x_e) holds the energy k_e s (F / sum(k s))^2 / 2, and the compliance is
    F^2 / sum(k s). With the same volume each, the stiffest design keeps the bars with the largest k."""

    def __init__(self, k, force=10.0):
        self.k, self.force, self.calls = list(k), force, 0

    def __call__(self, level_of):
        self.calls += 1
        scale = topo.level_stiffness()
        stiff = [k * scale[level] for k, level in zip(self.k, level_of)]
        u = self.force / sum(stiff)
        return [0.5 * s * u * u for s in stiff]


def test_optimize_keeps_the_stiff_bars_and_the_volume():
    k = [1.0 + e for e in range(20)]  # bar 19 is the stiffest
    volumes = [2.0] * 20
    seen = []
    solver = ParallelBars(k)
    out = topo.optimize(volumes, 0.5, solver, progress=lambda i, c, ch: seen.append((i, c, ch)))
    assert out.converged and out.stopped == "converged" and out.iterations == solver.calls == len(seen)
    assert sum(v * x for v, x in zip(volumes, out.density)) == pytest.approx(0.5 * 40.0, rel=1e-9)
    assert all(x > 0.95 for x in out.density[10:]) and all(x < 0.05 for x in out.density[:10])
    history = [c for c, _change in out.history]
    assert history[-1] < 0.5 * history[0] and all(b <= a * 1.0001 for a, b in zip(history, history[1:]))
    # the best design with half the bars solid: F^2 / sum of the ten largest k
    assert history[-1] == pytest.approx(100.0 / sum(k[10:]), rel=0.01)
    keep = topo.threshold(out.density, volumes, [], 0.5)
    assert keep == [False] * 10 + [True] * 10


def test_optimize_frozen_elements_mirror_and_limits():
    k = [1.0 + e for e in range(20)]
    volumes = [2.0] * 20
    # the weakest bar is frozen solid: the others share what is left
    out = topo.optimize(volumes, 0.5, ParallelBars(k), frozen=[0])
    assert out.density[0] == 1.0 and sum(v * x for v, x in zip(volumes, out.density)) == pytest.approx(20.0)
    assert sum(1 for x in out.density if x > 0.95) == 10 and all(x > 0.95 for x in out.density[11:])
    # mirror images get the same density, although the bars differ
    mirror = [19 - e for e in range(20)]
    sym = topo.optimize(volumes, 0.5, ParallelBars(k), mirror=[mirror])
    assert all(sym.density[e] == pytest.approx(sym.density[19 - e], abs=1e-9) for e in range(20))
    # the iteration limit and the time limit stop the loop and say so
    short = topo.optimize(volumes, 0.5, ParallelBars(k), max_iterations=3)
    assert short.iterations == 3 and not short.converged and short.stopped == "iterations"
    ticks = itertools.count()
    timed = topo.optimize(volumes, 0.5, ParallelBars(k), deadline=6.5, clock=lambda: float(next(ticks)))
    assert timed.stopped == "time" and not timed.converged and 1 <= timed.iterations <= 4
    with pytest.raises(ToolError, match="leaves nothing to place"):
        topo.optimize(volumes, 0.5, ParallelBars(k), frozen=range(12))
    with pytest.raises(ToolError, match="element energies"):
        topo.optimize(volumes, 0.5, lambda level_of: [1.0])


def test_stalled_needs_flat_compliance_and_quiet_densities():
    flat = [(1.0, 0.01)] * (topo.STALL_WINDOW + 1)
    assert topo.stalled(flat)
    assert not topo.stalled(flat[:-1])
    assert not topo.stalled([(1.0, 0.01)] * topo.STALL_WINDOW + [(1.0, 0.2)])
    assert not topo.stalled([(1.1, 0.01)] + [(1.0, 0.01)] * topo.STALL_WINDOW)


# ----------------------------------------------------------------------
# from densities to a shape
# ----------------------------------------------------------------------

def test_threshold_hits_the_share_and_keeps_frozen_elements():
    nodes, tets = grid(6, 3, 2)
    volumes, centroids = topo.tet_measures(nodes, tets)
    x = [c[0] / 6.0 for c in centroids]  # denser towards +x
    frozen = [0, 1, 2]  # in the corner where the density is lowest
    for share in (0.2, 0.5, 0.8):
        keep = topo.threshold(x, volumes, frozen, share)
        kept = sum(v for v, k in zip(volumes, keep) if k) / sum(volumes)
        assert abs(kept - share) <= max(volumes) / sum(volumes)
        assert all(keep[e] for e in frozen)
        lowest_kept = min(x[e] for e in range(len(x)) if keep[e] and e not in frozen)
        assert all(keep[e] for e in range(len(x)) if x[e] > lowest_kept + 1e-12)


def test_components_loose_pieces_and_closed_voids():
    nodes, tets = grid(5, 1, 1)
    across = topo.face_adjacency(tets)
    keep = keep_cubes(tets, [0, 1, 3, 4])  # two pieces with a gap between them
    groups = topo.components(across, keep)
    assert [len(g) for g in groups] == [12, 12]
    assert topo.drop_loose(across, keep, anchors=[0]) == 12
    assert keep == keep_cubes(tets, [0, 1])
    # a cube missing from the middle of a 3 x 3 x 3 block is closed in; one missing from a face is not
    nodes, tets = grid(3, 3, 3)
    across = topo.face_adjacency(tets)
    assert topo.enclosed_voids(across, keep_cubes(tets, set(range(27)) - {13})) == 1
    assert topo.enclosed_voids(across, keep_cubes(tets, set(range(27)) - {4})) == 0


def test_elements_on_faces_and_near_points():
    nodes, tets = grid(4, 1, 1)
    volumes, centroids = topo.tet_measures(nodes, tets)
    across = topo.face_adjacency(tets)
    tris, source = topo.boundary_triangles(nodes, tets, across, [True] * len(tets))
    face = [1 if all(nodes[n][0] == 0.0 for n in t) else 2 for t in tris]  # "face 1": the end x = 0
    on = topo.elements_on(tets, across, tris, face, [1])
    assert on and all(cube_of(e) == 0 for e in on) and len(on) == 2
    near = topo.elements_near(centroids, [nodes[n] for t, f in zip(tris, face) if f == 1 for n in t], 1.0)
    assert set(on) <= set(near) and all(centroids[e][0] < 1.0 for e in near)
    assert topo.elements_near(centroids, [(0.0, 0.0, 0.0)], 0.0) == []


def test_boundary_of_kept_elements_is_watertight_and_faces_outwards():
    nodes, tets = grid(3, 2, 2)
    across = topo.face_adjacency(tets)
    for cubes, volume in ((range(12), 12.0), ([0, 1, 2, 5, 8, 11], 6.0)):
        keep = keep_cubes(tets, cubes)
        tris, source = topo.boundary_triangles(nodes, tets, across, keep)
        assert all(n == 2 for n in edge_count(tris).values())
        assert topo.non_manifold(tris) == ([], [])
        assert topo.enclosed_volume(nodes, tris) == pytest.approx(volume)  # positive: the normals point out
        assert all(keep[e] and (other < 0 or not keep[other]) for e, other in source)


def test_edge_and_point_contacts_are_found_and_repaired():
    nodes, tets = grid(2, 2, 1)
    across = topo.face_adjacency(tets)
    keep = keep_cubes(tets, [0, 3])  # two cubes that touch along one edge
    tris, _source = topo.boundary_triangles(nodes, tets, across, keep)
    edges, _points = topo.non_manifold(tris)
    assert len(edges) == 1 and {nodes[n][:2] for n in edges[0]} == {(1.0, 1.0)}
    changed, ok = topo.make_manifold(nodes, tets, across, keep)
    assert ok and 0 < changed <= 6  # a few elements at the edge go, nothing is added
    assert sum(keep) == 12 - changed and keep == [k and c in (0, 3) for k, c in zip(keep, map(cube_of, range(24)))]
    tris, _source = topo.boundary_triangles(nodes, tets, across, keep)
    assert topo.non_manifold(tris) == ([], [])
    # with both sides frozen nothing may go: the place is filled instead
    keep = keep_cubes(tets, [0, 3])
    changed, ok = topo.make_manifold(nodes, tets, across, keep, frozen=range(len(tets)))
    assert ok and sum(keep) > 12
    tris, _source = topo.boundary_triangles(nodes, tets, across, keep)
    assert topo.non_manifold(tris) == ([], [])
    # two cubes that touch at one corner only
    nodes, tets = grid(2, 2, 2)
    across = topo.face_adjacency(tets)
    keep = keep_cubes(tets, [0, 7])
    tris, _source = topo.boundary_triangles(nodes, tets, across, keep)
    assert topo.non_manifold(tris) == ([], [1 + 1 + 3 * (1 + 3 * 1)])  # the node in the middle
    changed, ok = topo.make_manifold(nodes, tets, across, keep)
    assert ok and sum(keep) == 6


def test_void_pinching_one_piece_of_material_is_split_on_the_surface():
    # everything kept but two cubes that touch at the middle node: the material around that node is
    # one piece, and the two holes meet in it (as the two sides of a wall one element thick do)
    nodes, tets = grid(2, 2, 2)
    across = topo.face_adjacency(tets)
    keep = [not k for k in keep_cubes(tets, [0, 7])]
    middle = 1 + 1 + 3 * (1 + 3 * 1)
    tris, _source = topo.boundary_triangles(nodes, tets, across, keep)
    assert topo.non_manifold(tris) == ([], [middle])
    changed, ok = topo.make_manifold(nodes, tets, across, keep)
    assert (changed, ok) == (0, True) and sum(keep) == 36  # no element is added or removed for it
    split, copies = topo.split_pinches(tris, 100)
    assert copies == {100: middle} and len(split) == len(tris)
    assert topo.non_manifold(split) == ([], [])
    assert sorted(edge_count(split).values())[-1] == 2 and set(edge_count(split).values()) == {2}
    moved = [t for t in split if 100 in t]
    assert 0 < len(moved) < sum(1 for t in tris if middle in t)  # one of the two fans got the copy
    assert [tuple(middle if n == 100 else n for n in t) for t in split] == tris
    points = dict(nodes)
    points[100] = nodes[middle]
    assert abs(topo.enclosed_volume(points, split) - 6.0) < 1e-9
    # a surface without such points comes back as it was
    whole, _source = topo.boundary_triangles(nodes, tets, across, [True] * len(tets))
    assert topo.split_pinches(whole, 100) == (whole, {})


def test_solidify_keeps_the_share_as_one_solid():
    nodes, tets = grid(12, 6, 4)
    volumes, centroids = topo.tet_measures(nodes, tets)
    across = topo.face_adjacency(tets)
    # dense in a bar along x, with noise from element to element
    x = [min(1.0, max(0.0, 1.2 - 0.4 * abs(c[1] - 3.0) + 0.2 * math.sin(37.0 * e))) for e, c in enumerate(centroids)]
    frozen = [e for e, c in enumerate(centroids) if c[0] < 1.0 and abs(c[1] - 3.0) < 1.0]
    filt = topo.Filter(centroids, 1.0)
    field = topo.smoothed(filt, x, volumes)
    assert max(abs(a - b) for a, b in zip(field, x)) > 0.05 and topo.smoothed(None, x, volumes) == x
    keep, info = topo.solidify(field, volumes, frozen, 0.4, nodes, tets, across)
    assert info["manifold"] and abs(info["share"] - 0.4) <= 0.01
    assert all(keep[e] for e in frozen) and len(topo.components(across, keep)) == 1
    tris, _source = topo.boundary_triangles(nodes, tets, across, keep)
    assert topo.non_manifold(tris) == ([], [])
    assert topo.enclosed_volume(nodes, tris) == pytest.approx(info["share"] * sum(volumes))


def test_smoothing_keeps_the_volume_the_faces_and_the_edges():
    nodes, tets = grid(8, 6, 3)
    volumes, centroids = topo.tet_measures(nodes, tets)
    across = topo.face_adjacency(tets)
    # a block with a round hole through it: the hole's wall is stepped
    keep = [(c[0] - 4.0) ** 2 + (c[1] - 3.0) ** 2 > 2.0 ** 2 for c in centroids]
    tris, source = topo.boundary_triangles(nodes, tets, across, keep)
    fixed, slide = topo.surface_constraints(nodes, tris, source)
    smooth = topo.taubin(nodes, tris, 10, fixed=fixed, slide=slide)
    before, after = topo.enclosed_volume(nodes, tris), topo.enclosed_volume(smooth, tris)
    assert before == pytest.approx(sum(v for v, k in zip(volumes, keep) if k))
    assert after == pytest.approx(before, rel=0.02)
    moved = [n for n in smooth if max(abs(smooth[n][k] - nodes[n][k]) for k in range(3)) > 1e-9]
    assert moved and not set(moved) & fixed
    # the box's corners and its faces away from the hole stay; the hole's rim slides in the top and bottom faces
    assert all(n in fixed for n in smooth if nodes[n][0] in (0.0, 8.0) or nodes[n][1] in (0.0, 6.0))
    assert slide and all(nodes[n][2] in (0.0, 3.0) and abs(abs(normal[2]) - 1.0) < 1e-9 for n, normal in slide.items())
    assert all(smooth[n][2] == pytest.approx(nodes[n][2]) for n in slide)
    # the wall of the hole is rounder: its nodes are nearer to one radius than before
    wall = [n for n in moved if n not in slide]
    spread = lambda pts: max(math.hypot(pts[n][0] - 4.0, pts[n][1] - 3.0) for n in wall) - \
        min(math.hypot(pts[n][0] - 4.0, pts[n][1] - 3.0) for n in wall)  # noqa: E731
    assert wall and spread(smooth) < spread(nodes)
    # without a constraint and with unequal steps the surface shrinks: lam alone is plain smoothing
    plain = topo.taubin(nodes, tris, 10, lam=0.5, mu=0.0)
    assert topo.enclosed_volume(plain, tris) < 0.97 * before


def test_stl_bytes():
    nodes, tets = grid(1, 1, 1)
    across = topo.face_adjacency(tets)
    tris, _source = topo.boundary_triangles(nodes, tets, across, [True] * 6)
    data = topo.stl_bytes(nodes, tris, "Bracket optimized")
    assert len(data) == 84 + 50 * 12 and data[:17] == b"Bracket optimized"
    assert struct.unpack_from("<I", data, 80)[0] == 12
    volume = 0.0
    for i in range(12):
        n = struct.unpack_from("<12f", data, 84 + 50 * i)
        a, b, c = n[3:6], n[6:9], n[9:12]
        cross = [(b[1] - a[1]) * (c[2] - a[2]) - (b[2] - a[2]) * (c[1] - a[1]),
                 (b[2] - a[2]) * (c[0] - a[0]) - (b[0] - a[0]) * (c[2] - a[2]),
                 (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])]
        assert sum(cross[k] * n[k] for k in range(3)) > 0  # the stored normal is the triangle's own
        assert math.sqrt(sum(v * v for v in n[:3])) == pytest.approx(1.0, rel=1e-6)
        volume += sum(a[k] * (b[(k + 1) % 3] * c[(k + 2) % 3] - b[(k + 2) % 3] * c[(k + 1) % 3]) for k in range(3)) / 6.0
    assert volume == pytest.approx(1.0)


# ----------------------------------------------------------------------
# CalculiX input and output
# ----------------------------------------------------------------------

def test_level_deck_has_one_material_per_level_in_use():
    nodes, tets = grid(2, 1, 1)
    deck = topo.LevelDeck(nodes, tets, 210000.0, 0.3, [("NS1_1", 1, 0.0, [1, 4, 7]), ("NS1_2", 2, 0.5, [1])],
                          {3: [0.0, -5.0, 0.0], 6: [0.0, 0.0, 0.0]}, ["*EQUATION", "2", "9,1,1.,9,2,-1."])
    scale = topo.level_stiffness(5)
    text = deck.text([4] * 6 + [0, 2, 2, 4, 0, 2], scale)
    lines = text.splitlines()
    assert "*ELEMENT, TYPE=C3D4, ELSET=Eall" in lines and lines[lines.index("*ELEMENT, TYPE=C3D4, ELSET=Eall") + 1] == \
        "1,%d,%d,%d,%d" % tets[0][:4]
    assert [ln for ln in lines if ln.startswith("*MATERIAL")] == ["*MATERIAL, NAME=M0", "*MATERIAL, NAME=M2",
                                                                  "*MATERIAL, NAME=M4"]
    assert lines[lines.index("*ELSET, ELSET=L0") + 1] == "7,11,"
    assert lines[lines.index("*ELSET, ELSET=L4") + 1] == "1,2,3,4,5,6,10,"
    moduli = [float(lines[i + 2].split(",")[0]) for i, ln in enumerate(lines) if ln.startswith("*MATERIAL")]
    assert moduli == pytest.approx([210000.0 * scale[0], 210000.0 * scale[2], 210000.0])
    assert "*SOLID SECTION, ELSET=L2, MATERIAL=M2" in lines
    step = lines[lines.index("*STEP"):]
    assert step[:3] == ["*STEP", "*STATIC", "*BOUNDARY"] and "NS1_1,1,1,0." in step and "NS1_2,2,2,0.5" in step
    assert step[step.index("*CLOAD") + 1] == "3,2,-5" and "6,2,0" not in text
    assert step[-3:] == ["*EL PRINT, ELSET=Eall", "ELSE", "*END STEP"]
    assert lines.index("*EQUATION") < lines.index("*STEP")
    # every element is in exactly one set, whatever the levels
    again = deck.text([1] * 12, scale)
    assert again.count("*MATERIAL") == 1 and deck.elements == 12


DAT = """
                        S T E P       1


                                INCREMENT     1


 internal energy (element, energy) for set EALL and time  0.1000000E+01

         1  1.066378E-03
         2  1.623394E-04
         3  5.270111E-03

 total internal energy for set EALL and time  0.1000000E+01

        6.498828E-03
"""


def test_read_element_energies():
    assert topo.read_element_energies(DAT, 3) == pytest.approx([1.066378e-3, 1.623394e-4, 5.270111e-3])
    with pytest.raises(ToolError, match="2 of the 3 elements"):
        topo.read_element_energies(DAT.replace("         3  5.270111E-03\n", ""), 3)
    with pytest.raises(ToolError, match="0 of the 3 elements"):
        topo.read_element_energies("", 3)


# ----------------------------------------------------------------------
# the tool's inputs and wiring
# ----------------------------------------------------------------------

def test_keep_percent_iterations_and_time_estimate():
    assert topology_tools.keep_share(None) == 0.5 and topology_tools.keep_share(30) == pytest.approx(0.3)
    for bad in (5, 95, 0, 150):
        with pytest.raises(ToolError, match="keep_percent is the share of the design space to keep, from 10 to 90"):
            topology_tools.keep_share(bad)
    assert topology_tools.iteration_limit(None) == topology_tools.DEFAULT_ITERATIONS
    with pytest.raises(ToolError, match="max_iterations must be from 10 to 200"):
        topology_tools.iteration_limit(3)
    small, large = topology_tools.estimate_s(6000, 10000), topology_tools.estimate_s(36000, 60000)
    assert 0 < small[0] < large[0] and 0 < small[1] < large[1]


def test_tool_is_registered_in_the_simulation_group():
    from openfillet.agent.toolsets import GROUPS, group_of

    reg = build_registry()
    tool = [t for t in reg if t.name == "optimize_topology"][0]
    assert tool.mutates  # it adds the mesh object: one undo step
    props = tool.parameters["properties"]
    assert tool.parameters["required"] == ["object"]
    assert {"fixed_faces", "supports", "symmetry_faces", "loads", "keep_percent", "keep_faces", "keep_depth_mm",
            "min_member_mm", "symmetry", "mesh", "max_iterations", "time_limit_s", "export", "overwrite", "plot",
            "view", "material"} <= set(props)
    # loads that depend on the layout are not offered
    assert not {"gravity", "rotation", "temperature_change", "displacements", "springs"} & set(props)
    assert props["mesh"]["enum"] == list(topology_tools.MESHES) and props["plot"]["enum"] == topology_tools.PLOTS
    assert group_of("optimize_topology") == "simulation" and "topology" in GROUPS["simulation"][0]
