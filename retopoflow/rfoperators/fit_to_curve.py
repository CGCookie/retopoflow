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

import math

import bpy
import bmesh
from bpy.props import BoolProperty, EnumProperty, FloatProperty
from mathutils import Vector

from ..common.bmesh import get_bmesh_emesh
from ..common.bmesh_attributes import is_bmvert_pinned
from ..common.curves import (
    LoopStripChainProvider, fit_centerline_spline, ts_at_arc_fracs, interior_relax_data, relax_interior_verts,
)
from ..common.segments import chord_fracs
from ..common.operator import RFRegisterClass
from ..rfprops.rfprops_curve_handles import bend_tolerance_from_density
from ..rftool_contours.path_placement import place_ring_facs


def fit_chain_cos(cos, *, cyclic, bend_tolerance_factor, sharp_angle, forced_sharp_indices, spacing):
    ''' Fit a spline through cos the same way our curve handles do, and return a position on it for each of cos. '''
    n = len(cos)
    spline, knots, corners = fit_centerline_spline(
        cos, cyclic=cyclic,
        bend_tolerance_factor=bend_tolerance_factor,
        sharp_angle=sharp_angle,
        forced_sharp_indices=forced_sharp_indices,
    )
    if not spline.cbs:
        return None

    # Sections run between these positions in knots.
    nk = len(knots)
    corner_bounds = [j for j, k in enumerate(knots) if k in corners]
    bounds = list(range(nk)) if spacing == 'KEEP' else (corner_bounds or [0])
    pairs = list(zip(bounds, bounds[1:]))
    if cyclic:
        pairs.append((bounds[-1], bounds[0] + nk))

    is_loop = cyclic and not corner_bounds and spacing != 'KEEP'

    new_cos = [None] * n
    for ja, jb in pairs:
        ka = knots[ja]
        kb = knots[jb % nk] + (n if jb >= nk else 0)
        if kb <= ka:
            continue
        segs = [(ja + i) % len(spline.cbs) for i in range(jb - ja)]
        orig_fracs = chord_fracs([cos[k % n] for k in range(ka, kb + 1)], False)
        fracs = [i / (kb - ka) for i in range(kb - ka + 1)]
        if spacing == 'KEEP':
            fracs = orig_fracs
        elif spacing == 'SHAPE' and kb - ka >= 2:
            # Space points so they best define the shape, like Contours curvature
            path = []
            for seg in segs:
                for _, p, _ in spline.cbs[seg].get_tessellate_uniform():
                    p = Vector(p)
                    if not path or (p - path[-1]).length > 1e-9:
                        path.append(p)
            if is_loop and len(path) > 1 and (path[-1] - path[0]).length <= 1e-9:
                path.pop()
            path_length = sum((b - a).length for a, b in zip(path, path[1:] + (path[:1] if is_loop else [])))
            if is_loop:
                # Pair each vert with its nearest fitted spot. Vert kb is vert ka again.
                facs = place_ring_facs(path, True, orig_fracs[:-1], path_length, 1.0, 0.0)
                fracs = facs + facs[:1]
            else:
                facs = place_ring_facs(path, False, fracs, path_length, 1.0, 0.0)
                fracs = [0.0] + facs[1:-1] + [1.0]
        if is_loop:
            # Turn the loop to the verts' average spot, so neighboring loops don't twist
            diffs = [o - f for o, f in zip(orig_fracs[:-1], fracs[:-1])]
            offset = math.atan2(sum(math.sin(math.tau * d) for d in diffs), sum(math.cos(math.tau * d) for d in diffs)) / math.tau
            fracs = [(f + offset) % 1.0 for f in fracs]
        for k, t in zip(range(ka, kb + 1), ts_at_arc_fracs(spline.cbs, fracs, segs)):
            new_cos[k % n] = Vector(spline.eval(t))
    return new_cos


def quad_grid(bm, boundary_idxs, interior_idxs):
    ''' Rows of vert indices when the outline and its interior form a grid of quads, else None. '''
    inside = set(boundary_idxs) | set(interior_idxs)
    faces = {
        bmf for idx in inside for bmf in bm.verts[idx].link_faces
        if bmf.select and all(bmv.index in inside for bmv in bmf.verts)
    }
    if any(len(bmf.verts) != 4 for bmf in faces):
        return None
    counts = dict.fromkeys(inside, 0)
    for bmf in faces:
        for bmv in bmf.verts:
            counts[bmv.index] += 1
    # Grid corners touch one face, other outline verts two, interior verts four
    corners = [i for i, idx in enumerate(boundary_idxs) if counts[idx] == 1]
    if len(corners) != 4 or any(counts[idx] not in (1, 2) for idx in boundary_idxs):
        return None
    if any(counts[idx] != 4 for idx in interior_idxs):
        return None
    n = len(boundary_idxs)
    sides = [[boundary_idxs[k % n] for k in range(a, b + 1)] for a, b in zip(corners, corners[1:] + [corners[0] + n])]
    if len(sides[0]) != len(sides[2]) or len(sides[1]) != len(sides[3]):
        return None

    # Step across one row of faces at a time, starting from the first side
    rows = [sides[0]]
    used = set()
    for _ in range(len(sides[1]) - 1):
        row = rows[-1]
        nxt = [None] * len(row)
        for i in range(len(row) - 1):
            a, b = bm.verts[row[i]], bm.verts[row[i + 1]]
            bme = next((bme for bme in a.link_edges if bme.other_vert(a) == b), None)
            bmf = bme and next((bmf for bmf in bme.link_faces if bmf in faces and bmf not in used), None)
            if not bmf:
                return None
            used.add(bmf)
            vs = list(bmf.verts)
            ia, ib = vs.index(a), vs.index(b)
            step = ia - ib  # Direction from b to a
            up_a, up_b = vs[(ia + step) % 4].index, vs[(ib - step) % 4].index
            if nxt[i] not in (None, up_a):
                return None
            nxt[i], nxt[i + 1] = up_a, up_b
        rows.append(nxt)
    if rows[-1] != sides[2][::-1] or len(used) != len(faces):
        return None
    return rows


def grid_interior_offsets(grid, orig_cos, offsets):
    ''' Offsets for the interior verts of grid, blended across rows and columns from the outline's offsets. '''
    # Coons patch on the offsets, with each vert's parameters from its original spacing along its row and column
    K, M = len(grid) - 1, len(grid[0]) - 1
    D = [[offsets.get(idx, Vector()) for idx in row] for row in grid]
    us = [chord_fracs([orig_cos[idx] for idx in row], False) for row in grid]
    vs = [chord_fracs([orig_cos[grid[j][i]] for j in range(K + 1)], False) for i in range(M + 1)]
    result = {}
    for j in range(1, K):
        for i in range(1, M):
            u, v = us[j][i], vs[i][j]
            result[grid[j][i]] = (
                (1 - v) * D[0][i] + v * D[K][i] + (1 - u) * D[j][0] + u * D[j][M]
                - ((1 - u) * (1 - v) * D[0][0] + u * (1 - v) * D[0][M] + (1 - u) * v * D[K][0] + u * v * D[K][M])
            )
    return result


def full_strength_moves(bm, chains, *, bend_tolerance_factor, sharp_angle, spacing):
    ''' Fit each (spec, pinned) chain at full strength. Returns [(vert index, original co, offset), ...]
    and leaves the verts at their full-strength positions. '''
    moves = []
    for spec, pinned in chains:
        idxs, cos = spec.deform_bmv_indices, spec.points
        new_cos = fit_chain_cos(
            cos, cyclic=spec.cyclic,
            bend_tolerance_factor=bend_tolerance_factor,
            sharp_angle=sharp_angle,
            forced_sharp_indices=pinned,
            spacing=spacing,
        )
        if new_cos is None:
            continue

        # Interior verts blend across a quad grid, else relax
        # Built before any vert moves, since both use the original positions
        interior, grid = None, None
        if spec.interior_bmv_indices:
            orig_cos = {idx: Vector(co) for idx, co in zip(idxs, cos)}
            grid = quad_grid(bm, idxs, spec.interior_bmv_indices)
            if grid:
                orig_cos.update((idx, bm.verts[idx].co.copy()) for idx in spec.interior_bmv_indices)
            else:
                interior = interior_relax_data(bm, idxs, spec.interior_bmv_indices, orig_cos)

        offsets = {}
        for i, (idx, co) in enumerate(zip(idxs, new_cos)):
            if co is not None and i not in pinned:
                bm.verts[idx].co = co
                offsets[idx] = co - cos[i]
                moves.append((idx, Vector(cos[i]), offsets[idx]))

        if grid:
            for idx, offset in grid_interior_offsets(grid, orig_cos, offsets).items():
                bm.verts[idx].co = orig_cos[idx] + offset
                moves.append((idx, orig_cos[idx], offset))

        if interior:
            relax_interior_verts(bm, interior, 50)
            moves.extend((idx, interior['orig_co'][idx], bm.verts[idx].co - interior['orig_co'][idx]) for idx in interior['indices'])
    return moves


class RFOperator_FitToCurve(RFRegisterClass, bpy.types.Operator):
    bl_idname = "retopoflow.fit_to_curve"
    bl_label = "Fit to Curve (Retopoflow)"
    bl_description = (
        "Fit a smooth curve to each selected edge loop, or to the outline of the selected faces, "
        "and move the vertices onto it"
    )
    bl_options = {'REGISTER', 'UNDO'}

    rf_label = "Fit to Curve"

    # (key, moves) from the last fit, see execute
    full_strength_cache = (None, None)

    factor: FloatProperty(
        name='Factor',
        description='How far vertices move toward the curve',
        subtype='FACTOR',
        min=0.0, max=1.0, default=1.0,
    )
    density: FloatProperty(
        name='Detail',
        description='How closely the curve follows the selection. Higher values give the curve more control points',
        subtype='FACTOR',
        min=0.1, max=1.0, default=0.5,
    )
    preserve_corners: BoolProperty(
        name='Preserve Corners',
        description='Keep vertices that bend more than the corner angle in place as sharp corners',
        default=True,
    )
    corner_angle: FloatProperty(
        name='Corners',
        description='Vertices that bend more than this angle stay in place as sharp corners',
        subtype='ANGLE',
        min=math.radians(10), max=math.radians(170), default=math.radians(50),
    )
    spacing: EnumProperty(
        name='Spacing',
        description='How vertices are spaced along the curve',
        items=[
            ('EVEN', 'Even', 'Space vertices evenly between corners'),
            ('SHAPE', 'Shape', 'Place vertices where they best capture the shape of the curve, closer together on tight bends'),
            ('KEEP', 'Keep', 'Keep the relative spacing of the vertices'),
        ],
        default='EVEN',
    )

    @classmethod
    def poll(cls, context):
        return context.mode == 'EDIT_MESH'

    def invoke(self, context, event):
        # Start from the curve handle settings, so the fit matches the curve handles in the Retopoflow tools
        curve_props = context.scene.retopoflow.curve_handles
        self.density = curve_props.curve_handle_density
        self.corner_angle = curve_props.curve_corner_angle
        return self.execute(context)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop(self, 'factor', slider=True)
        layout.prop(self, 'density', slider=True)
        row = layout.row(heading='Corner Angle')
        row.prop(self, 'preserve_corners', text='')
        row.separator()
        sub = row.row()
        sub.enabled = self.preserve_corners
        sub.prop(self, 'corner_angle', text='')
        layout.row().prop(self, 'spacing', expand=True)

    def execute(self, context):
        bm, em = get_bmesh_emesh(context, ensure_lookup_tables=True)
        specs = LoopStripChainProvider(only_boundary=True, use_limits=False).collect(context, bm) or []
        # Two edges have no shape to fit
        specs = [spec for spec in specs if len(spec.points) >= 3]
        if not specs:
            self.rf_report({'WARNING'}, 'Fit to Curve: select edge loops or faces')
            return {'CANCELLED'}

        # Pinned verts become corners, so the curve passes through them
        chains = [
            (spec, {i for i, idx in enumerate(spec.deform_bmv_indices) if is_bmvert_pinned(bm, bm.verts[idx], ensure_lookup_table=False)})
            for spec in specs
        ]

        # No deflection angle exceeds pi, so only pinned verts become corners
        sharp_angle = self.corner_angle if self.preserve_corners else math.pi

        # The fit and the interior relax don't depend on Factor, so redo reuses the last
        # full-strength offsets as long as everything else matches
        key = (
            context.edit_object.name, self.density, sharp_angle, self.spacing,
            tuple(
                (
                    spec.cyclic, tuple(spec.deform_bmv_indices), tuple(tuple(co) for co in spec.points),
                    tuple(sorted(pinned)), tuple(spec.interior_bmv_indices),
                    tuple(tuple(bm.verts[idx].co) for idx in spec.interior_bmv_indices),
                )
                for spec, pinned in chains
            ),
        )
        cached_key, moves = type(self).full_strength_cache
        if key != cached_key:
            moves = full_strength_moves(
                bm, chains,
                bend_tolerance_factor=bend_tolerance_from_density(self.density),
                sharp_angle=sharp_angle,
                spacing=self.spacing,
            )
            type(self).full_strength_cache = (key, moves)

        for idx, orig, offset in moves:
            bm.verts[idx].co = orig + offset * self.factor

        bmesh.update_edit_mesh(em)
        return {'FINISHED'}
