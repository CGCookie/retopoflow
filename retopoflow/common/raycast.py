'''
Copyright (C) 2024 CG Cookie
http://cgcookie.com
hello@cgcookie.com

Created by Jonathan Denning, Jonathan Lampel

    This program is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with this program.  If not, see <http://www.gnu.org/licenses/>.
'''

import bpy

import math
from contextlib import contextmanager
from typing import Callable, TypeAlias, cast
from collections.abc import Sequence, Iterable

from bpy.types import Context, Event, Scene, Region, RegionView3D
from bpy.types import Object as BObject
from mathutils import Vector, Matrix
from mathutils.bvhtree import BVHTree
from bpy_extras.view3d_utils import location_3d_to_region_2d

from .maths import (
    point_to_bvec3, vector_to_bvec3, point_to_bvec4, vector_to_bvec4, direction_to_bvec3,
    xform_point, xform_vector, xform_direction, xform_normal,
)

def mouse_from_event(event:Event) -> tuple[int, int]:
    return (event.mouse_region_x, event.mouse_region_y)

def vec_forward(context : Context) -> Vector:
    # TODO: remove invert!
    r3d = context.space_data.region_3d
    return r3d.view_matrix.to_3x3().inverted_safe() @ Vector((0,0,-1))
def vec_right(context : Context) -> Vector:
    # TODO: remove invert!
    r3d = context.space_data.region_3d
    return r3d.view_matrix.to_3x3().inverted_safe() @ Vector((1,0,0))
def vec_up(context : Context) -> Vector:
    # TODO: remove invert!
    r3d = context.space_data.region_3d
    return r3d.view_matrix.to_3x3().inverted_safe() @ Vector((0,1,0))

def distance_between_locations(a:Vector, b:Vector) -> float:
    a, b = point_to_bvec3(a), point_to_bvec3(b)
    return (a - b).length

def view_ray_floats(region:Region, rv3d:RegionView3D, coord:Sequence[float]) -> tuple[tuple[float, float, float], ...] | None:
    ''' World-space (origin, unnormalized direction, view forward) of the view ray through `coord`, as python doubles. '''
    P, V = rv3d.window_matrix, rv3d.view_matrix
    p00, p11, p22 = P[0][0], P[1][1], P[2][2]
    if not p00 or not p11: return None
    dx = 2.0 * coord[0] / region.width - 1.0
    dy = 2.0 * coord[1] / region.height - 1.0
    # Rows of the view rotation. The view matrix is rigid, so the inverse rotation is the transpose.
    r0, r1, r2 = V[0], V[1], V[2]
    def to_world(x, y, z):
        return (r0[0]*x + r1[0]*y + r2[0]*z, r0[1]*x + r1[1]*y + r2[1]*z, r0[2]*x + r1[2]*y + r2[2]*z)
    eye = to_world(-r0[3], -r1[3], -r2[3])
    forward = (-r2[0], -r2[1], -r2[2])
    if rv3d.is_perspective:
        # NDC xy = (P00 x + P02 z + P03) / -z, so the view-space point through the pixel at z = -1 is:
        d = to_world((dx + P[0][2] - P[0][3]) / p00, (dy + P[1][2] - P[1][3]) / p11, -1.0)
        return eye, d, forward
    # Ortho rays run along the view axis and start on the near clip plane (NDC z = -1)
    if not p22: return None
    z = (-1.0 - P[2][3]) / p22
    o = to_world((dx - P[0][3] - P[0][2]*z) / p00, (dy - P[1][3] - P[1][2]*z) / p11, z)
    return (o[0] + eye[0], o[1] + eye[1], o[2] + eye[2]), forward, forward

def view_ray(region:Region, rv3d:RegionView3D, coord:Sequence[float]) -> tuple[Vector, Vector] | None:
    '''
    World-space origin and unit direction of the view ray through region pixel `coord`.
    Use instead of bpy_extras region_2d_to_origin_3d / region_2d_to_vector_3d, which can be off by
    up to a few pixels at small clip starts in large scenes (#1803).
    '''
    ray = view_ray_floats(region, rv3d, coord)
    if not ray: return None
    o, d, _ = ray
    length = math.sqrt(d[0]*d[0] + d[1]*d[1] + d[2]*d[2])
    if not length: return None
    return Vector(o), Vector((d[0]/length, d[1]/length, d[2]/length))

def region_2d_to_location_3d_stable(region, rv3d, coord, depth_location) -> Vector | None:
    '''
    Point under `coord` on the plane through depth_location that faces the view.
    Use instead of bpy_extras region_2d_to_location_3d, which jumps in ortho views with large clip ranges
    and loses precision at small perspective clip starts.
    '''
    ray = view_ray_floats(region, rv3d, coord)
    if not ray: return None
    (ox, oy, oz), (dxr, dyr, dzr), (fx, fy, fz) = ray
    px, py, pz = depth_location[0], depth_location[1], depth_location[2]
    denom = dxr*fx + dyr*fy + dzr*fz
    if abs(denom) < 1e-12: return None
    t = ((px-ox)*fx + (py-oy)*fy + (pz-oz)*fz) / denom
    return Vector((ox + dxr*t, oy + dyr*t, oz + dzr*t))

def prettyprint_matrices(*args, format='% 7.3f'):
    # assuming all matrices and labels are same size!!
    # assuming all values are -100 < v < 100
    # https://en.wikipedia.org/wiki/Box-drawing_characters
    count = len(args) // 2
    labels   = args[0::2]
    matrices = args[1::2]
    l = len(matrices[0])
    spc = ' ' * len(labels[0])

    line = []
    for j in range(count):
        w = len(matrices[j])
        line.append(spc + '┌' + (' '*(w*8-1)) + ' ┐')
    print('  '.join(line))

    for i in range(l):
        line = []
        for j in range(count):
            label, M = labels[j], matrices[j]
            lbl = label if i==(l-1)//2 else spc
            vals = ' '.join(format%v for v in M[i])
            line.append(lbl + '│' + vals + ' │')
        print('  '.join(line))

    line = []
    for j in range(count):
        w = len(matrices[j])
        line.append(spc + '└' + (' '*(w*8-1)) + ' ┘')
    print('  '.join(line))

def size2D_to_size(
    context : Context,
    depth3D : float,
    *,
    pt : Vector | Sequence[float] | None = None,
) -> float | None:
    '''
    World-space size of one screen pixel at `depth3D`, where `depth3D` is a distance measured along
    the view ray through `pt` or screen center when `pt` is None, i.e. what raycast hits report as `distance`.
    '''
    rgn, r3d = context.region, context.region_data
    if not rgn or not r3d:
        return None

    # window_matrix maps the frame half-width onto NDC 1.0, so 1/m00 is that half-width in world units.
    # absolute in ortho, per unit of axial depth in perspective.
    m00 : float = r3d.window_matrix[0][0]
    if not m00:
        return None
    per_pixel = abs(1.0 / m00) / (rgn.width * 0.5)

    if not r3d.is_perspective:
        return per_pixel  # parallel projection, pixel size does not vary with depth

    # `depth3D` runs along a ray that is generally off-axis, while the frame widens with depth
    # measured along the view direction, so project the ray distance onto the view axis first.
    xy = Vector((pt[0], pt[1])) if pt is not None else Vector((rgn.width * 0.5, rgn.height * 0.5))
    ray = view_ray(rgn, r3d, xy)
    if not ray:
        return None
    vm = r3d.view_matrix
    view_forward = Vector((-vm[2][0], -vm[2][1], -vm[2][2]))  # unit, world space
    return depth3D * ray[1].dot(view_forward) * per_pixel

def ray4_from_screen(context : Context, point_screen : Sequence[float]) -> tuple[Vector, Vector] | tuple[None, None]:
    ''' view_ray as 4D vectors: origin with w=1 and unit direction with w=0. '''
    if not context.region_data: return (None, None)
    ray = view_ray(context.region, context.region_data, point_screen)
    if not ray: return (None, None)
    o, d = ray
    return Vector((*o, 1.0)), Vector((*d, 0.0))

def ray_from_mouse(context : Context, event : Event) -> tuple[Vector, Vector] | tuple[None, None]:
    return ray4_from_screen(context, (event.mouse_region_x, event.mouse_region_y))

def direction_from_mouse(context, event) -> Vector:
    if not context.region_data: return (None, None)
    return ray4_from_screen(context, (event.mouse_region_x, event.mouse_region_y))[1]

def direction_from_point(context : Context, point_screen_or_world : Vector) -> Vector | None:
    if not context.region_data:
        return None

    if len(point_screen_or_world) > 2:
        point_screen = location_3d_to_region_2d(context.region, context.region_data, point_screen_or_world)
        if not point_screen:
            return None
    else:
        point_screen = point_screen_or_world

    return ray4_from_screen(context, point_screen)[1]

def ray_from_point(context:Context, point_screen_or_world:Vector|Sequence[float]) -> tuple[Vector|None, Vector|None]:
    # if point is 2d, treat as being in screen space
    # if 3d, treat as world space
    if not context.region_data or not point_screen_or_world: return (None, None)
    if len(point_screen_or_world) > 2:
        point_screen : Sequence[float] = location_3d_to_region_2d(context.region, context.region_data, point_screen_or_world)
        if not point_screen: return (None, None)
    else:
        point_screen : Sequence[float] = point_screen_or_world
    return ray4_from_screen(context, point_screen)

def ray_from_point_through_point(context, pt0_world, pt1_world):
    if not context.region_data: return (None, None)
    d01 = (pt1_world - pt0_world).normalized()
    return (
        Vector((pt0_world[0], pt0_world[1], pt0_world[2], 1.0)),
        Vector((d01[0], d01[1], d01[2], 0.0)),
    )

def plane_normal_from_points(context, p0, p1):
    if not context.region_data: return (None, None)
    if len(p0) > 2:
        p0 = location_3d_to_region_2d(context.region, context.region_data, p0)
        if not p0: return (None, None)
    if len(p1) > 2:
        p1 = location_3d_to_region_2d(context.region, context.region_data, p1)
        if not p1: return (None, None)
    w, h = context.area.width, context.area.height
    ray = view_ray(context.region, context.region_data, (w/2, h/2))
    if not ray: return (None, None)
    q0 = ray[0]
    q1 = region_2d_to_location_3d_stable(context.region, context.region_data, p0, context.edit_object.location)
    q2 = region_2d_to_location_3d_stable(context.region, context.region_data, p1, context.edit_object.location)
    d0 = (q1 - q0).normalized()
    d1 = (q2 - q0).normalized()
    # the following does _not_ work with orthographic projection, because directions are parallel
    #d0 = region_2d_to_vector_3d(context.region, context.region_data, p0).normalized()
    #d1 = region_2d_to_vector_3d(context.region, context.region_data, p1).normalized()
    return d0.cross(d1).normalized()

def is_xray_enabled(context : Context) -> bool:
    ''' Whether the viewport is drawing the scene see-through. '''
    shading = getattr(context.space_data, 'shading', None)
    if not shading:
        return False
    if shading.type == 'WIREFRAME':
        return shading.show_xray_wireframe
    if shading.type in {'SOLID', 'MATERIAL'}:
        return shading.show_xray
    return False

def is_point_occluded(context : Context, point_world : Vector, *, offset : float | None = None, sources : Sequence[tuple] | None = None, use_xray : bool = False) -> bool:
    ''' Whether a world-space point sits behind a source surface.
    `offset` is how far the point may poke through the source before it counts as occluded,
    defaulting to the retopology overlay offset.
    `use_xray` makes xray view skip occlusion. '''
    if use_xray and is_xray_enabled(context):
        return False  # the source is drawn see-through, so it hides nothing
    if not context.region_data:
        return False
    eye, direction = ray_from_point(context, point_world)
    if not direction:
        return False
    if offset is None:
        offset = context.space_data.overlay.retopology_offset

    p = point_to_bvec3(point_world)
    d = direction.xyz

    # Step off the surface toward the viewer so the point's own face is not the occluder.
    # Floored because the user can zero the retopology offset.
    # Scaled by the coordinates because that is what governs the float32 noise in the hit position.
    nudge = max(offset, 1e-6 * max(1.0, p.length))

    # Cast from the point back toward the viewer rather than forward from the view origin,
    # otherwise ortho view with a distant clip plane gives huge rounding errors.
    ray = (
        Vector((*(p - d * nudge), 1.0)),
        Vector((*(-d), 0.0)),
    )
    hit = raycast_ray_valid_sources(context, ray, world=True, respect_clip_planes=True, sources=sources)
    if hit is None:
        return False
    if not context.region_data.is_perspective:
        return True
    # The ray has no end. Ignore hits behind the eye in perspective view (#1802)
    return (eye.xyz - hit).dot(-d) > 0.0

def is_point_hidden(context : Context, co_edit : Vector, *,
                    use_offset : bool = True, sources : Sequence[tuple] | None = None,
                    use_xray : bool = False) -> bool:
    ''' is_point_occluded for a point in edit-object space. '''
    if not context.edit_object:
        return True

    M = context.edit_object.matrix_world
    co_world : Vector = M @ point_to_bvec4(co_edit)
    offset : float = context.space_data.overlay.retopology_offset if use_offset else 0.0
    return is_point_occluded(context, co_world.xyz, offset=offset, sources=sources, use_xray=use_xray)

# Testing whether a CURVE/SURFACE/META/FONT object has faces requires tessellation,
# so we don't want to do this every single raycast.
has_faces_cache : dict[str, bool] = {}

def clear_has_faces_cache():
    has_faces_cache.clear()

def has_faces(context, obj):
    if obj.type == 'MESH' and bool(obj.data.polygons):
        return True
    elif obj.type in ['CURVE', 'SURFACE', 'META', 'FONT']:
        cached = has_faces_cache.get(obj.name)
        if cached is not None:
            return cached
        depsgraph = context.evaluated_depsgraph_get()
        eval_obj = obj.evaluated_get(depsgraph)
        eval_mesh = eval_obj.to_mesh()
        if not eval_mesh:
            # Conversion to mesh can fail (e.g. invalid geometry, a curve object with an unlinked GN modifier, etc.)
            result = False
        else:
            result = bool(eval_mesh.polygons)
            eval_obj.to_mesh_clear()
        has_faces_cache[obj.name] = result
        return result
    else:
        return False


GeometryQueryResult : TypeAlias = tuple[bool, Vector, Vector, int]
GEOMETRY_QUERY_MISS : GeometryQueryResult = (False, Vector(), Vector(), -1) # (hit, location, normal, face index)

# Names of sources whose BVH Blender has built (as far as we know) so warmups can skip them.
# Blender keeps the BVH on the evaluated mesh, which only rebuilds when the source's geometry changes.
source_bvh_built : set[str] = set()

def source_ray_cast(obj : BObject, *args : ..., **kwargs : ...) -> GeometryQueryResult:
    ''' obj.ray_cast, treating a source with no evaluated mesh as a miss. '''
    try:
        result = cast(GeometryQueryResult, obj.ray_cast(*args, **kwargs))
    except RuntimeError:
        has_faces_cache.pop(obj.name, None)  # stale: re-test faces on the next pass
        return GEOMETRY_QUERY_MISS
    # A miss may have been rejected by the bounding box before the BVH was built, but a hit needed it
    if result[0]: source_bvh_built.add(obj.name)
    return result

def source_closest_point_on_mesh(obj : BObject, *args : ..., **kwargs : ...) -> GeometryQueryResult:
    ''' obj.closest_point_on_mesh, treating a source with no evaluated mesh as a miss.
    This builds obj's BVH even when nothing is within `distance`, so check source_world_bounds first. '''
    try:
        result = cast(GeometryQueryResult, obj.closest_point_on_mesh(*args, **kwargs))
    except RuntimeError:
        has_faces_cache.pop(obj.name, None)  # stale: re-test faces on the next pass
        return GEOMETRY_QUERY_MISS
    source_bvh_built.add(obj.name)
    return result

def source_closest_points_on_mesh(obj : BObject, points : list, distances : list | None = None) -> list[GeometryQueryResult]:
    ''' source_closest_point_on_mesh for many points. distances holds a max distance per point, inf for no limit. '''
    cpom = obj.closest_point_on_mesh
    try:
        if distances is None:
            results = [cpom(p) for p in points]
        else:
            results = [cpom(p) if d == math.inf else cpom(p, distance=d) for p, d in zip(points, distances)]
    except RuntimeError:
        has_faces_cache.pop(obj.name, None)  # stale: re-test faces on the next pass
        return [GEOMETRY_QUERY_MISS] * len(points)
    source_bvh_built.add(obj.name)
    return results

def has_nonuniform_scale(matrix_world : Matrix) -> bool:
    UNIFORM_SCALE_TOLERANCE = 1e-4
    sx, sy, sz = matrix_world.to_scale()
    sx, sy, sz = abs(sx), abs(sy), abs(sz)
    return max(sx, sy, sz) > min(sx, sy, sz) * (1.0 + UNIFORM_SCALE_TOLERANCE)

def source_xform_tuple(obj : BObject) -> tuple:
    '''The (obj, matrix_world, inverse, inverse 3x3, non-uniform scale) tuple the snapping calls expect.
    Building it once per stroke keeps the scale check out of the per-vertex path.'''
    M  = obj.matrix_world
    Mi = M.inverted_safe()
    return (obj, M, Mi, Mi.to_3x3(), has_nonuniform_scale(M))

# name -> (matrix_world, triangle count, tree). Only non-uniformly scaled sources are ever cached here.
source_world_bvh_cache : dict[str, tuple[Matrix, int, BVHTree]] = {}

def clear_source_world_bvh_cache():
    source_world_bvh_cache.clear()

# name -> (matrix_world, world-space AABB as (min x, min y, min z, max x, max y, max z))
source_world_bounds_cache : dict[str, tuple[Matrix, tuple[float, float, float, float, float, float]]] = {}

def clear_source_bounds_caches():
    ''' Forget source bounds and which BVHs are built. Sources may have changed while RF was not running. '''
    source_world_bounds_cache.clear()
    source_bvh_built.clear()

def invalidate_source_caches(obj_name : str):
    ''' Drop what this module cached about one object after its geometry changed. '''
    has_faces_cache.pop(obj_name, None)
    source_world_bvh_cache.pop(obj_name, None)
    source_world_bounds_cache.pop(obj_name, None)
    source_bvh_built.discard(obj_name)

def source_world_bounds(obj : BObject, M : Matrix) -> tuple[float, float, float, float, float, float]:
    ''' World-space AABB around obj's bounding box, which encloses its evaluated geometry.
    Reading it never builds the BVH, so it can rule a source out before any query touches it. '''
    cached = source_world_bounds_cache.get(obj.name)
    if cached and cached[0] == M: return cached[1]
    corners = [M @ Vector(c) for c in obj.bound_box]
    bounds = (
        min(c.x for c in corners), min(c.y for c in corners), min(c.z for c in corners),
        max(c.x for c in corners), max(c.y for c in corners), max(c.z for c in corners),
    )
    source_world_bounds_cache[obj.name] = (M.copy(), bounds)
    return bounds

def bounds_distance(bounds : tuple[float, float, float, float, float, float], point : Vector | Sequence[float]) -> float:
    ''' Distance from point to the AABB, 0 inside. Nothing inside the box can be closer than this. '''
    x, y, z = point[0], point[1], point[2]
    x0, y0, z0, x1, y1, z1 = bounds
    dx = x0 - x if x < x0 else (x - x1 if x > x1 else 0.0)
    dy = y0 - y if y < y0 else (y - y1 if y > y1 else 0.0)
    dz = z0 - z if z < z0 else (z - z1 if z > z1 else 0.0)
    return math.sqrt(dx*dx + dy*dy + dz*dz)

def ray_bounds_distance(bounds : tuple[float, float, float, float, float, float], origin : Vector | Sequence[float], direction : Vector | Sequence[float]) -> float | None:
    ''' Distance along the ray to where it enters the AABB (0 if it starts inside), or None if it misses. '''
    t_near, t_far = 0.0, math.inf
    for axis in range(3):
        o, d = origin[axis], direction[axis]
        lo, hi = bounds[axis], bounds[axis + 3]
        if abs(d) < 1e-12:
            if o < lo or o > hi: return None
            continue
        t0, t1 = (lo - o) / d, (hi - o) / d
        if t0 > t1: t0, t1 = t1, t0
        t_near, t_far = max(t_near, t0), min(t_far, t1)
        if t_near > t_far: return None
    return t_near

# Which source the user is currently working on
_snapped_source : tuple[str, bool] = ('', False)   # (name, carries unapplied non-uniform scale)

def note_snapped_source(obj : BObject):
    global _snapped_source
    _snapped_source = (obj.name, has_nonuniform_scale(obj.matrix_world))

def nonuniformly_scaled_snap_source() -> 'str | None':
    '''Name of the source last snapped to when it carries unapplied non-uniform scale.'''
    name, scaled = _snapped_source
    return name if scaled else None

def sources_nearest_first(sources : Iterable, point_world : Vector | Sequence[float]) -> 'list[tuple[float, BObject | tuple]]':
    ''' (bounds distance, source) pairs for `sources` (objects, or tuples whose first two items are the object and its
    matrix_world), sorted by distance from point_world to each source's bounding box, the last snapped source first when tied. '''
    # Nothing on a source can be closer than its bounds distance, so a nearest search can stop at the first one past its best hit.
    # That keeps far sources from ever being queried, thus skipping the need to build their BVH.
    name = _snapped_source[0]
    ordered = []
    for src in sources:
        obj, M = (src[0], src[1]) if isinstance(src, tuple) else (src, src.matrix_world)
        ordered.append((bounds_distance(source_world_bounds(obj, M), point_world), obj.name != name, len(ordered), src))
    ordered.sort()
    return [(dist, src) for (dist, _, _, src) in ordered]

def source_world_bvh(context:Context, obj:BObject, M:Matrix) -> 'BVHTree | None':
    '''BVH over obj's evaluated mesh baked into world space, cached until its matrix or mesh changes.'''
    cached = source_world_bvh_cache.get(obj.name)
    try:
        eval_obj = obj.evaluated_get(context.evaluated_depsgraph_get())
        # Cache hit check has to be cheap: Relax and Tweak call this once per vert per pass.
        # The evaluated mesh's counts are free to read, whereas to_mesh() copies the whole mesh.
        data = eval_obj.data
        if cached and cached[0] == M and isinstance(data, bpy.types.Mesh):
            if (len(data.vertices), len(data.polygons)) == cached[1]:
                return cached[2]
        mesh = eval_obj.to_mesh()
        if not mesh or not mesh.polygons:
            eval_obj.to_mesh_clear()
            return None
        sig = (len(mesh.vertices), len(mesh.polygons))
        if cached and cached[0] == M and cached[1] == sig:
            eval_obj.to_mesh_clear()
            return cached[2]
        mesh.calc_loop_triangles()
        verts = [M @ v.co for v in mesh.vertices]
        tris  = [tuple(t.vertices) for t in mesh.loop_triangles]
        eval_obj.to_mesh_clear()
    except RuntimeError:
        has_faces_cache.pop(obj.name, None)  # stale: re-test faces on the next pass
        return None
    tree = BVHTree.FromPolygons(verts, tris, all_triangles=True)  # pyright: ignore [reportArgumentType]
    source_world_bvh_cache[obj.name] = (M.copy(), sig, tree)
    return tree

def source_nearest_point_normal(context:Context, obj:BObject, M:Matrix, Mi:Matrix, point_world:Vector, *, nonuniform:'bool | None'=None, need_normal:bool=True, max_distance:'float | None'=None) -> 'tuple[Vector, Vector | None] | None':
    ''' World-space closest point on obj and its world normal. `max_distance` (world) lets the BVH skip anything farther away.
    A point beyond it may still come back, so callers should have their own distance check. '''
    if nonuniform is None: nonuniform = has_nonuniform_scale(M)
    if nonuniform:
        tree = source_world_bvh(context, obj, M)
        if tree is not None:
            pt = Vector((point_world[0], point_world[1], point_world[2]))
            co_world, no_world, _idx, _dist = tree.find_nearest(pt) if max_distance is None else tree.find_nearest(pt, max_distance)
            if co_world is None: return None
            return (co_world, no_world)
        # No evaluated mesh to build from: fall through to the local query rather than losing the source.
    elif obj.name in source_world_bvh_cache:
        # Scale is applied (or was never there), so drop any world BVH built for this source earlier.
        # That frees a tree we will not use again, and keeps the cache honest for the status bar warning.
        del source_world_bvh_cache[obj.name]
    point_local = Mi @ Vector((point_world[0], point_world[1], point_world[2], 1.0))
    if max_distance is None:
        result, co, normal, _idx = source_closest_point_on_mesh(obj, point_local.xyz)
    else:
        # The Frobenius norm of Mi bounds how far a world distance can stretch in local space, regardless of scale or shear
        Mi3 = Mi.to_3x3()
        local_distance = max_distance * math.sqrt(Mi3[0].length_squared + Mi3[1].length_squared + Mi3[2].length_squared)
        result, co, normal, _idx = source_closest_point_on_mesh(obj, point_local.xyz, distance=local_distance)
    if not result: return None
    co_world = (M @ Vector((co[0], co[1], co[2], 1.0))).xyz
    if not need_normal: return (co_world, None)
    return (co_world, xform_normal(Mi.transposed(), normal))

def is_valid_source(context:Context, obj:BObject) -> bool:
    scene : Scene|None = context.scene
    if not scene: return False
    ts = scene.tool_settings
    props = getattr(scene, 'retopoflow').snapping
    if obj.mode != 'OBJECT': return False
    if not obj.visible_get(): return False
    if not has_faces(context, obj): return False
    if props.snap_object:
        return obj == props.snap_object
    else:
        if props.snap_collection and obj not in [x for x in props.snap_collection.objects]:
            return False
        if ts.use_snap_selectable and obj.hide_select:
            return False
        if props.snap_only_selected and not obj.select_get():
            return False
        return True

scoped_sources : list[BObject] | None = None

@contextmanager
def listed_sources(context:Context):
    ''' List the valid sources once for every query made inside this block.
    Only wrap one synchronous call that does not hide, show, add or remove objects. '''
    global scoped_sources
    if scoped_sources is not None:
        # already inside a block
        yield
        return
    scoped_sources = [ obj for obj in context.view_layer.objects if is_valid_source(context, obj) ]
    try:
        yield
    finally:
        scoped_sources = None

def iter_all_valid_sources(context:Context) -> Iterable[BObject]:
    if scoped_sources is not None:
        yield from scoped_sources
        return
    yield from (
        obj
        for obj in context.view_layer.objects
        if is_valid_source(context, obj)
    )

CLIP_MAX_SKIPS = 16    # max out-of-clip-region hits to punch through before giving up
CLIP_SKIP_NUDGE = 1e-4 # world-space distance to advance the ray origin past a rejected hit

def is_point_in_clip_region(context: Context, co_world) -> bool:
    '''
    Returns True if Alt+B clip region is not used or the world-space point is inside the region.
    Accepts a 3 or 4 component sequence (e.g. a plain Vector or a homogeneous bvec4).
    Uses rv3d.clip_planes: six world-space half-plane equations (ax+by+cz+d >= 0 = inside).
    '''
    rv3d = context.region_data
    if not rv3d or not rv3d.use_clip_planes:
        return True
    x, y, z = co_world[0], co_world[1], co_world[2]
    for p in rv3d.clip_planes:
        if p[0]*x + p[1]*y + p[2]*z + p[3] < 0:
            return False
    return True

def make_hidden_tester(context: Context, obj) -> 'Callable[[Vector, Vector, float], bool]':
    '''
    Returns a fast per-object occlusion tester that calls obj.ray_cast() directly,
    bypassing raycast_valid_sources for speed, skipping hits outside the active Alt+B clip region.

    Signature of the returned callable: hidden_tester(ray_e_world, ray_d_world, max_distance) -> bool
    where ray_e_world is a ray origin, ray_d_world is a 3 or 4D direction, all in world space units.
    Returns True if the source mesh occludes this ray (hit inside clip region found).
    '''
    M  = obj.matrix_world
    Mi = M.inverted_safe()
    def hidden_tester(ray_e_world: Vector, ray_d_world: Vector, max_distance: float) -> bool:
        ray_d3      = Vector(ray_d_world[:3])          # ensure 3D: input may be 4D (w=0)
        ray_d_local = direction_to_bvec3(Mi @ ray_d_world)
        cur_e       = Vector(ray_e_world[:3])          # world-space origin, advances past clipped hits
        dist_spent  = 0.0
        for _ in range(CLIP_MAX_SKIPS):
            dist_left = max_distance - dist_spent
            if dist_left <= 0: return False
            ray_e_local = point_to_bvec3(Mi @ cur_e)
            result, co, normal, idx = source_ray_cast(obj, ray_e_local, ray_d_local, distance=dist_left)
            if not result: return False
            co_world = (M @ Vector((*co, 1.0))).to_3d()
            if not is_point_in_clip_region(context, co_world):
                dist_to_hit = (co_world - cur_e).length
                cur_e       = cur_e + ray_d3 * (dist_to_hit + CLIP_SKIP_NUDGE)
                dist_spent += dist_to_hit + CLIP_SKIP_NUDGE
                continue
            return True
        return False
    return hidden_tester


class Raycast:
    hit        : bool = False
    ray_origin : Vector = Vector()
    ray_dir    : Vector = Vector()
    ray_world  : tuple[Vector, Vector] = (Vector(), Vector())
    distance   : float = float('inf')
    object     : BObject | None = None
    face_index : int = -1
    co_local   : Vector = Vector()
    no_local   : Vector = Vector()
    co_hit     : Vector = Vector()
    no_hit     : Vector = Vector()
    co_world   : Vector = Vector()
    no_world   : Vector = Vector()

    def __init__(
        self,
        context : Context,
        point : Vector | Sequence[float] | None,
        *,
        respect_clip_planes : bool = False,
    ):
        if not point:
            return

        editobj = context.edit_object
        if not editobj:
            return

        ray_world = ray_from_point(context, point)
        ray_origin, ray_dir = ray_world  # 4D: w=1 (point) and w=0 (direction, already normalised)
        if not ray_origin or not ray_dir:
            return

        self.ray_origin = ray_origin
        self.ray_dir = ray_dir
        self.ray_world = (ray_origin, ray_dir)  # ray based on point_world

        Me = editobj.matrix_world
        Mei = Me.inverted_safe()
        Met = Me.transposed()

        for hitobj in iter_all_valid_sources(context):
            M   = hitobj.matrix_world
            Mi  = M.inverted_safe()
            Mit = Mi.transposed()
            #Mt  = M.transposed()

            current_origin = ray_origin  # 4D point, w=1, advances past rejected hits when clipping

            for _ in range(CLIP_MAX_SKIPS if respect_clip_planes else 1):
                ray_local = (
                    Mi @ current_origin,
                    (Mi @ ray_dir).normalized(),
                )
                result, co_hit, no_hit, idx = source_ray_cast(
                    hitobj,
                    point_to_bvec3(ray_local[0]),
                    vector_to_bvec3(ray_local[1]),
                )
                if not result:
                    break

                co_world = point_to_bvec3(M @ point_to_bvec4(co_hit))

                if respect_clip_planes and not is_point_in_clip_region(context, co_world):
                    # hit is outside the clipping region: advance past it and retry.
                    dist_to_hit = distance_between_locations(current_origin, co_world)
                    current_origin = current_origin + ray_dir * (dist_to_hit + CLIP_SKIP_NUDGE)
                    continue

                # Hit is valid
                no_hit = no_hit.normalized()
                no_world  = vector_to_bvec3(Mit @ vector_to_bvec4(no_hit)).normalized()
                dist = distance_between_locations(ray_origin, co_world)
                # print(co_hit, dist)

                if self.hit and self.distance <= dist:
                    break

                co_local = point_to_bvec3(Mei @ point_to_bvec4(co_world))
                no_local = vector_to_bvec3(Met @ vector_to_bvec4(no_world)).normalized()

                self.hit        = True
                self.distance   = dist      # world distance between ray origin and hit point
                self.object     = hitobj    # hit object
                self.face_index = idx       # hit face index
                self.co_local   = co_local  # co wrt edit object
                self.no_local   = no_local  # normal wrt edit object
                self.co_hit     = co_hit    # co wrt hit object
                self.no_hit     = no_hit    # normal wrt hit object
                self.co_world   = co_world  # co wrt world space
                self.no_world   = no_world  # normal wrt world space

                break


def raycast_valid_sources(
    context : Context,
    point : Vector|Sequence[float]|None,
    respect_clip_planes : bool = False,
    sources : Sequence[tuple] | None = None,
) -> dict[str,tuple[Vector,Vector]|float|int|BObject|Vector|Sequence[float]]|None:
    if not point:
        return None
    editobj = context.edit_object
    if not editobj:
        return None

    ray_world = ray_from_point(context, point)
    ray_origin, ray_dir = ray_world  # 4D: w=1 (point) and w=0 (direction, already normalised)

    # print(f'raycast_valid_sources {ray_world=}')
    if not ray_origin or not ray_dir:
        return None


    best : dict[str,tuple[Vector,Vector]|float|int|BObject|Vector|Sequence[float]]|None = None

    Me = editobj.matrix_world
    Mei = Me.inverted_safe()
    Met = Me.transposed()
    # Callers in a tight loop can pass a precomputed `sources` iterable to avoid
    # re-filtering the whole view layer on every call. Same tuple convention as
    # nearest_point_valid_sources (only src[0], the object, is read here) so one
    # precomputed list can be shared between them.
    hitobjs = (src[0] for src in sources) if sources is not None else iter_all_valid_sources(context)
    for hitobj in hitobjs:
        M   = hitobj.matrix_world
        Mi  = M.inverted_safe()
        Mit = Mi.transposed()
        #Mt  = M.transposed()

        current_origin = ray_origin  # 4D point, w=1, advances past rejected hits when clipping

        for _ in range(CLIP_MAX_SKIPS if respect_clip_planes else 1):
            ray_local = (
                Mi @ current_origin,
                (Mi @ ray_dir).normalized(),
            )
            result, co_hit, no_hit, idx = source_ray_cast(
                hitobj,
                point_to_bvec3(ray_local[0]),
                vector_to_bvec3(ray_local[1]),
            )
            if not result:
                break

            co_world = point_to_bvec3(M @ point_to_bvec4(co_hit))

            if respect_clip_planes and not is_point_in_clip_region(context, co_world):
                # hit is outside the clipping region: advance past it and retry.
                dist_to_hit = distance_between_locations(current_origin, co_world)
                current_origin = current_origin + ray_dir * (dist_to_hit + CLIP_SKIP_NUDGE)
                continue

            # Hit is valid
            no_hit = no_hit.normalized()
            no_world  = vector_to_bvec3(Mit @ vector_to_bvec4(no_hit)).normalized()
            dist = distance_between_locations(ray_origin, co_world)
            # print(co_hit, dist)

            if best and cast(float, best['distance']) <= dist:
                break

            co_local = point_to_bvec3(Mei @ point_to_bvec4(co_world))
            no_local = vector_to_bvec3(Met @ vector_to_bvec4(no_world)).normalized()

            best = {
                'ray_world':  (ray_origin, ray_dir),  # ray based on point_world
                'distance':   dist,       # world distance between ray origin and hit point
                'object':     hitobj,    'face_index': idx,        # hit object and face index
                'co_local':   co_local,  'no_local':   no_local,   # co and normal wrt to edit object
                'co_hit':     co_hit,    'no_hit':     no_hit,     # co and normal wrt to hit object
                'co_world':   co_world,  'no_world':   no_world,   # co and normal in world space
            }
            break

    return best

    # if not best: return None

    # if not world:

    # hit = Vector((*(best_hit.xyz / best_hit.w), 1.0))
    # if not world:
    #     M = context.edit_object.matrix_world
    #     Mi = M.inverted()
    #     hit = Mi @ hit
    # return hit.xyz



def raycast_point_valid_sources(context:Context, point_screen_or_world:Vector, **kwargs) -> Vector|None:
    ray_e_world, ray_d_world = ray_from_point(context, point_screen_or_world)
    if not ray_e_world or not ray_d_world: return None
    return raycast_ray_valid_sources(context, (ray_e_world, ray_d_world), **kwargs)

def raycast_ray_valid_sources(context:Context, ray_world:tuple[Vector,Vector], *, world:bool=True, respect_clip_planes:bool=False, sources : Sequence[tuple] | None = None) -> Vector|None:
    if ray_world[0] is None: return None

    best_hit = None
    best_dist = float('inf')

    ray_origin, ray_dir = ray_world  # 4D: w=1 (point) and w=0 (direction, already normalised)

    # Same precomputed `sources` convention as raycast_valid_sources.
    # Only src[0] is read here, so one precomputed list can be shared between them.
    hitobjs = (src[0] for src in sources) if sources is not None else iter_all_valid_sources(context)
    # print(f'RAY {ray_world}')
    for obj in hitobjs:
        M = obj.matrix_world
        Mi = M.inverted_safe()

        current_origin = ray_origin   # 4D point, w=1, advances past rejected hits when clipping

        # Loop up to CLIP_MAX_SKIPS times only when clip-plane respecting is on
        for _ in range(CLIP_MAX_SKIPS if respect_clip_planes else 1):
            ray_local = (
                Mi @ current_origin,
                (Mi @ vector_to_bvec4(ray_dir)).normalized(),
            )
            result, co, normal, idx = source_ray_cast(obj, point_to_bvec3(ray_local[0]), vector_to_bvec3(ray_local[1]))
            if not result:
                break

            co_world = M @ Vector((*co, 1.0))

            if respect_clip_planes and not is_point_in_clip_region(context, co_world):
                # hit is outside the Alt+B clipping region: advance past it and retry.
                dist_to_hit = distance_between_locations(current_origin, co_world)
                current_origin = current_origin + ray_dir * (dist_to_hit + CLIP_SKIP_NUDGE)
                continue

            # Hit is valid (inside clipping region, or clipping not active / not respected).
            dist = distance_between_locations(ray_origin, co_world)
            # print(f'  HIT {obj.name} {co_world} {dist}')
            if dist < best_dist:
                best_hit = co_world
                best_dist = dist
            break

    if not best_hit: return None

    hit = Vector((*point_to_bvec3(best_hit), 1.0))
    if not world:
        M = context.edit_object.matrix_world
        Mi = M.inverted_safe()
        hit = Mi @ hit
    return point_to_bvec3(hit)

def raycast_multiple_hits(context:Context, origin:Vector, direction:Vector, n:int) -> list[Vector]:
    '''Cast a ray up to n times, nudging past each hit to collect subsequent intersections.'''
    hits = []
    pt = origin
    for _ in range(n):
        ray = (pt + direction * max(1e-4, pt.length * 1e-5), direction) # Scaled to improve result for huge or tiny objects
        hit = raycast_ray_valid_sources(context, ray, world=True, respect_clip_planes=True)
        if hit is None: break
        hits.append(hit)
        pt = hit
    return hits

def raycast_point_capped_valid_sources(
    context : Context,
    point_screen : Vector,
    co_world_ref : Vector,
    *,
    cap : float = 0.0,
    world : bool = False,
    sources : Sequence[tuple[BObject, Matrix, Matrix]] | None = None,
    respect_clip_planes : bool = True,
) -> Vector | None:
    ''' Screen-space project a point onto the sources, with protection against snapping to
    far away surfaces. When the hit lands farther than `cap` from `co_world_ref`
    (the point's current world position), the same screen point is reprojected onto the nearest
    source surface at that reference's view depth instead of accepting the large jump.
    cap <= 0 accepts any hit (no cap). Returns None when nothing was hit at all. '''
    hit = raycast_valid_sources(context, point_screen, respect_clip_planes=respect_clip_planes, sources=sources)
    hit_co = (Vector(hit['co_world']) if world else Vector(hit['co_local'])) if hit else None
    if hit and (cap <= 0 or (Vector(hit['co_world']) - co_world_ref).length <= cap):
        return hit_co
    co_plane = region_2d_to_location_3d_stable(context.region, context.region_data, point_screen, co_world_ref)
    if co_plane:
        snapped = nearest_point_valid_sources(
            context, point_to_bvec3(co_plane), world=world, sources=sources, respect_clip_planes=respect_clip_planes
        )
        if snapped:
            return snapped
    # Nothing better available: keep the capped hit if there was one, else signal no-move.
    return hit_co

def nearest_point_valid_sources(
    context : Context,
    point_world : Vector,
    *,
    world : bool = True,
    sources : Sequence[tuple[BObject, Matrix, Matrix]] | None = None,
    respect_clip_planes : bool = False,
) -> Vector | None:

    edit_object = context.edit_object
    if not edit_object:
        return None

    point_world = Vector((*point_world, 1.0))
    best_hit = None
    best_obj = None
    best_dist = float('inf')

    # Callers in a tight per-vert loop can pass a precomputed `sources` iterable of
    # (obj, matrix_world, matrix_world_inv[, ...]) tuples to avoid re-filtering the view
    # layer and re-inverting matrices on every call.
    if sources is None:
        sources = [source_xform_tuple(obj) for obj in iter_all_valid_sources(context)]

    for bounds_dist, src in sources_nearest_first(sources, point_world):
        if bounds_dist > best_dist: break
        obj, M, Mi = src[0], src[1], src[2]
        nonuniform = src[4] if len(src) > 4 else None # Index 4 is the non-uniform-scale flag
        found = source_nearest_point_normal(
            context, obj, M, Mi, point_world, nonuniform=nonuniform, need_normal=False,
            max_distance=(best_dist if best_hit is not None else None),
        )
        if not found:
            continue
        co_world = found[0]

        if respect_clip_planes and not is_point_in_clip_region(context, co_world):
            continue

        dist = distance_between_locations(point_world, co_world)
        if dist >= best_dist:
            continue

        best_hit = co_world
        best_dist = dist
        best_obj = obj

    if best_obj: note_snapped_source(best_obj)
    if not best_hit:
        return None

    hit = Vector((*point_to_bvec3(best_hit), 1.0))
    if not world:
        M_eo = edit_object.matrix_world
        Mi_eo = M_eo.inverted_safe()
        hit = Mi_eo @ hit
    return point_to_bvec3(hit)

def slide_onto_mirror_planes(context : Context, co : Vector, zero : tuple[bool, bool, bool], M : Matrix, Mi : Matrix, sources : Sequence[tuple]) -> Vector:
    ''' Slide mirror-space co onto the mirror planes flagged in zero (x, y, z), keeping it on the sources.
    M and Mi map mirror space to world and back. '''
    co = co.copy()
    d_best, stalled = float('inf'), 0
    for _ in range(1000):
        d = 0
        if zero[0]: co.x, d = co.x * 0.95, max(abs(co.x), d)
        if zero[1]: co.y, d = co.y * 0.95, max(abs(co.y), d)
        if zero[2]: co.z, d = co.z * 0.95, max(abs(co.z), d)
        co_world_snapped = nearest_point_valid_sources(context, M @ co, world=True, sources=sources, respect_clip_planes=True)
        if not co_world_snapped: break
        co = Mi @ co_world_snapped
        if d < 0.001: break
        # stop when the surface keeps pushing co back off the plane
        if d < 0.999 * d_best: d_best, stalled = d, 0
        else: stalled += 1
        if stalled > 5: break
    if zero[0]: co.x = 0
    if zero[1]: co.y = 0
    if zero[2]: co.z = 0
    return co

def nearest_normal_valid_sources(context, point_world, *, world=True):
    best_no_world = None
    best_obj = None
    best_dist = float('inf')
    # print(f'RAY {ray_world}')
    for bounds_dist, obj in sources_nearest_first(iter_all_valid_sources(context), point_world):
        if bounds_dist > best_dist: break
        M = obj.matrix_world
        Mi = M.inverted_safe()
        found = source_nearest_point_normal(context, obj, M, Mi, point_world, max_distance=(best_dist if best_obj else None))
        if not found: continue
        co_world, no_world = found
        dist = distance_between_locations(point_world, co_world)
        # print(f'  HIT {obj.name} {co_world} {dist}')
        if dist >= best_dist: continue
        best_no_world = no_world
        best_dist = dist
        best_obj = obj
    if best_obj: note_snapped_source(best_obj)
    if not best_no_world: return None

    if world: return best_no_world

    M = context.edit_object.matrix_world
    Mt = M.transposed()
    return xform_direction(Mt, best_no_world)

def nearest_point_normal_valid_sources(
    context : Context,
    point_world : Vector,
    *,
    world : bool = True,
    respect_clip_planes : bool = False,
) -> tuple[Vector, Vector] | None:
    ''' Closest point and its normal on any valid source, from a single closest_point_on_mesh query per source.
    Returns (co, no) or None. '''

    obj = context.edit_object
    if not obj:
        return None
    obj_M = obj.matrix_world

    best_co_world = None
    best_no_world = None
    best_obj = None
    best_dist = float('inf')
    for bounds_dist, obj in sources_nearest_first(iter_all_valid_sources(context), point_world):
        if bounds_dist > best_dist: break
        M = obj.matrix_world
        Mi = M.inverted_safe()
        found = source_nearest_point_normal(context, obj, M, Mi, point_world, max_distance=(best_dist if best_obj else None))
        if not found: continue
        co_world, no_world = found
        if respect_clip_planes and not is_point_in_clip_region(context, co_world):
            continue
        dist = distance_between_locations(point_world, co_world)
        if dist >= best_dist: continue
        best_co_world = co_world
        best_no_world = no_world
        best_dist = dist
        best_obj = obj

    if best_obj: note_snapped_source(best_obj)

    if best_co_world is None or best_no_world is None:
        return None

    if world:
        return (best_co_world, best_no_world)

    Mi = obj_M.inverted_safe()
    Mt = obj_M.transposed()
    return (point_to_bvec3(xform_point(Mi, best_co_world)), xform_direction(Mt, best_no_world))


class MatrixInfo:
    M   : Matrix
    Mi  : Matrix
    Mt  : Matrix
    Mit : Matrix

    def __init__(self, *, context:Context|None=None, matrix:Matrix|None=None, object:BObject|None=None):
        assert context or matrix or object, 'Must specify either context, matrix, or object'
        if context:
            object = context.edit_object
        if object:
            matrix = object.matrix_world
        self.M   = matrix
        self.Mi  = matrix.inverted_safe()
        self.Mt  = matrix.transposed()
        self.Mit = self.Mi.transposed()

    def l2w_point(self, point:Vector) -> Vector:
        return xform_point(self.M, point)

    def l2w_normal(self, normal:Vector) -> Vector:
        return xform_normal(self.Mit, normal)

    def l2w_vector(self, vector:Vector) -> Vector:
        return xform_vector(self.M, vector)

    def l2w_direction(self, direction:Vector) -> Vector:
        return xform_direction(self.M, direction)

    def w2l_point(self, point:Vector) -> Vector:
        return xform_point(self.Mi, point)

    def w2l_normal(self, normal:Vector) -> Vector:
        return xform_normal(self.Mt, normal)

    def w2l_vector(self, vector:Vector) -> Vector:
        return xform_vector(self.Mi, vector)

    def w2l_direction(self, direction:Vector) -> Vector:
        return xform_direction(self.Mi, direction)



class FindNearest:
    matinfo : MatrixInfo

    from_point_world : Vector
    from_point_local : Vector

    distance_world : float
    object         : BObject | None
    point_world    : Vector | None
    normal_world   : Vector | None
    point_local    : Vector | None
    normal_local   : Vector | None

    @property
    def found(self):
        return math.isfinite(self.distance_world)

    def __init__(self, context:Context, *, point_world:Vector|None=None, point_local:Vector|None=None, matinfo:MatrixInfo|None=None):
        assert point_world or point_local, f'Must specify either point_world or point_local'

        self.matinfo = matinfo if matinfo else MatrixInfo(context=context)

        if point_world:
            self.from_point_world = point_world
            self.from_point_local = self.matinfo.w2l_point(point_world)
        elif point_local:
            self.from_point_local = point_local
            self.from_point_world = self.matinfo.l2w_point(point_local)

        self.distance_world = float('inf')
        self.object         = None
        self.point_world    = None
        self.normal_world   = None
        self.point_local    = None
        self.normal_local   = None

        # print(f'RAY {ray_world}')
        for bounds_dist, obj in sources_nearest_first(iter_all_valid_sources(context), self.from_point_world):
            if bounds_dist > self.distance_world: break
            M = obj.matrix_world
            found = source_nearest_point_normal(
                context, obj, M, M.inverted_safe(), self.from_point_world,
                max_distance=(self.distance_world if self.object else None),
            )
            if not found: continue
            co_world, no_world = found
            dist = distance_between_locations(self.from_point_world, co_world)
            if dist < self.distance_world:
                self.distance_world = dist
                self.object         = obj
                self.point_world    = co_world
                self.normal_world   = no_world
                self.point_local    = self.matinfo.w2l_point(co_world)
                self.normal_local   = self.matinfo.w2l_normal(no_world)
