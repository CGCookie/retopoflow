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

from contextlib import contextmanager
from collections.abc import Sequence, Iterable

from bpy.types import Context, Scene
from bpy.types import Object as BObject
from mathutils import Vector, Matrix
from mathutils.bvhtree import BVHTree

from .maths import bounds_distance

# Checking a CURVE/SURFACE/META/FONT object for faces converts it to a mesh, so cache the result by object name.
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
            # to_mesh can fail, e.g. on invalid geometry or a curve with an unlinked GN modifier
            result = False
        else:
            result = bool(eval_mesh.polygons)
            eval_obj.to_mesh_clear()
        has_faces_cache[obj.name] = result
        return result
    else:
        return False

# Names of sources whose BVH Blender has already built, so warmups skip them.
# Blender rebuilds a BVH only when the source's geometry changes.
source_bvh_built : set[str] = set()

def has_nonuniform_scale(matrix_world : Matrix) -> bool:
    UNIFORM_SCALE_TOLERANCE = 1e-4
    sx, sy, sz = matrix_world.to_scale()
    sx, sy, sz = abs(sx), abs(sy), abs(sz)
    return max(sx, sy, sz) > min(sx, sy, sz) * (1.0 + UNIFORM_SCALE_TOLERANCE)

def source_xform_tuple(obj : BObject) -> tuple:
    ''' Returns (obj, matrix_world, inverse, inverse 3x3, has non-uniform scale) for the snapping calls.
    Build it once per stroke, not once per vert. '''
    M  = obj.matrix_world
    Mi = M.inverted_safe()
    return (obj, M, Mi, Mi.to_3x3(), has_nonuniform_scale(M))

# name -> (matrix_world, (vert count, face count), tree). Only holds sources with non-uniform scale.
source_world_bvh_cache : dict[str, tuple[Matrix, int, BVHTree]] = {}

def clear_source_world_bvh_cache():
    source_world_bvh_cache.clear()

# name -> (matrix_world, world-space AABB as (min x, min y, min z, max x, max y, max z))
source_world_bounds_cache : dict[str, tuple[Matrix, tuple[float, float, float, float, float, float]]] = {}

def clear_source_bounds_caches():
    ''' Clear the cached source bounds and the set of built BVHs. '''
    source_world_bounds_cache.clear()
    source_bvh_built.clear()

def invalidate_source_caches(obj_name : str):
    ''' Clear everything cached for one object. Call it when the object's geometry changes. '''
    has_faces_cache.pop(obj_name, None)
    source_world_bvh_cache.pop(obj_name, None)
    source_world_bounds_cache.pop(obj_name, None)
    source_bvh_built.discard(obj_name)

def source_world_bounds(obj : BObject, M : Matrix) -> tuple[float, float, float, float, float, float]:
    ''' World-space AABB of obj's bounding box, cached per object.
    Reading it does not build the BVH. '''
    cached = source_world_bounds_cache.get(obj.name)
    if cached and cached[0] == M: return cached[1]
    corners = [M @ Vector(c) for c in obj.bound_box]
    bounds = (
        min(c.x for c in corners), min(c.y for c in corners), min(c.z for c in corners),
        max(c.x for c in corners), max(c.y for c in corners), max(c.z for c in corners),
    )
    source_world_bounds_cache[obj.name] = (M.copy(), bounds)
    return bounds

# The source last snapped to
snapped_source : tuple[str, bool] = ('', False)   # (name, has unapplied non-uniform scale)

def note_snapped_source(obj : BObject):
    global snapped_source
    snapped_source = (obj.name, has_nonuniform_scale(obj.matrix_world))

def nonuniformly_scaled_snap_source() -> 'str | None':
    ''' Name of the source last snapped to, if it has unapplied non-uniform scale. '''
    name, scaled = snapped_source
    return name if scaled else None

def sources_nearest_first(sources : Iterable, point_world : Vector | Sequence[float]) -> 'list[tuple[float, BObject | tuple]]':
    ''' Returns (bounds distance, source) pairs sorted by distance from point_world to each source's bounding box.
    sources holds objects, or tuples that start with the object and its matrix_world. Ties put the last snapped source first. '''
    # A nearest search can stop at the first source whose bounds distance is past its best hit,
    # so far sources are never queried and their BVHs are never built.
    name = snapped_source[0]
    ordered = []
    for src in sources:
        obj, M = (src[0], src[1]) if isinstance(src, tuple) else (src, src.matrix_world)
        ordered.append((bounds_distance(source_world_bounds(obj, M), point_world), obj.name != name, len(ordered), src))
    ordered.sort()
    return [(dist, src) for (dist, _, _, src) in ordered]

def source_world_bvh(context:Context, obj:BObject, M:Matrix) -> 'BVHTree | None':
    ''' World-space BVH of obj's evaluated mesh, cached until its matrix or its vert and face counts change. '''
    cached = source_world_bvh_cache.get(obj.name)
    try:
        eval_obj = obj.evaluated_get(context.evaluated_depsgraph_get())
        # Compare counts on the evaluated mesh first. to_mesh() copies the whole mesh,
        # and Relax and Tweak call this once per vert per pass.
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
    ''' List the valid sources once and reuse the list for every query inside the block.
    Only wrap a single synchronous call that does not hide, show, add or remove objects. '''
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
