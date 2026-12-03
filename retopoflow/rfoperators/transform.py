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

import bmesh
import bpy
from bpy.types import Context
from bpy_extras.view3d_utils import location_3d_to_region_2d
from mathutils import Vector

import heapq

from ..preferences import RF_Prefs
from ..common.accel import SourceCache, Accel
from ..common.bmesh import (
    get_bmesh_emesh,
    get_bmv_avg_edge_len,
    NearestBMVert, NearestBMEdge, NearestBMFace,
)
from ..common.object import mirror_settings, mirror_matrices
from ..common.bmesh_maths import is_bmvert_hidden, orient_bmf_normals
from ..common.operator import execute_operator, RFOperator, RFKeyMaps
from ..common.raycast import (
    raycast_point_capped_valid_sources,
    region_2d_to_location_3d_stable,
    nearest_point_valid_sources,
    nearest_normal_valid_sources,
    MatrixInfo,
)
from ..common.maths import (
    proportional_edit,
    xform_direction,
    normal_to_bvec3, normal_to_bvec4,
    point_to_bvec3, point_to_bvec4,
    xform_normal,
)
from ...addon_common.common import bmesh_ops as bmops
from ...addon_common.common.colors import Color4
from ..common.snapping import SourceSnapMixin, source_snap_radius, source_snap_settings
from ..common.selection import try_drag_select, hovered_bmelem


def sync_projection_from_blender(context):
    '''Sync RF projection from Blender's snap_elements_individual.
    Called on tool switch so that if the user changed Blender's projection
    setting manually, RF picks it up. Does NOT sync snap_elements_base bools
    — those are user-controlled via RF's UI and pushed to Blender via update callbacks.'''
    snapping = context.scene.retopoflow.snapping
    ts = context.scene.tool_settings

    # Sync projection (only when RF is managing a specific mode)
    if snapping.projection in ('SCREEN_SPACE', 'WORLD_SPACE'):
        elements_individual = ts.snap_elements_individual
        if 'FACE_PROJECT' in elements_individual:
            snapping.projection = 'SCREEN_SPACE'
        elif 'FACE_NEAREST' in elements_individual:
            snapping.projection = 'WORLD_SPACE'
from ...addon_common.common.maths import sign_threshold
from ..common.drawing import Drawing, CC_2D_POINTS

from ..rfoverlays.proportional_edit_overlay import ProportionalEditOverlay


def translate_uses_native(context):
    ''' Whether Translate hands off to Blender's transform rather than running RF's own. Shared with
    the UI so a panel can show whichever Auto Merge setting is actually going to apply. '''
    return bool(context.scene.retopoflow.snapping.snap_vertex) # Vertex is the master toggle


def native_snap_elements(context) -> set[str]:
    ''' The snap element flags the Also Snap To toggles ask for, under Blender's names. '''
    snapping = context.scene.retopoflow.snapping
    elements = set()
    if snapping.snap_vertex:             elements.add('VERTEX')
    if snapping.snap_edge:               elements.add('EDGE')
    if snapping.snap_edge_center:        elements.add('EDGE_MIDPOINT')
    if snapping.snap_edge_perpendicular: elements.add('EDGE_PERPENDICULAR')
    if snapping.snap_face_center and bpy.app.version >= (5, 1, 0):
        elements.add('FACE_MIDPOINT')
    return elements


def slide_plan(bm):
    """ The Blender slide operator that fits the current selection, paired with its clamp setting.
    None when the selection has no direction to slide along. """
    selected_edges = bmops.get_all_selected_bmedges(bm)
    selected_verts = bmops.get_all_selected_bmverts(bm)
    verts_in_selected_edges = {bmv for bme in selected_edges for bmv in bme.verts}
    has_unconnected_vert = any(bmv not in verts_in_selected_edges for bmv in selected_verts)
    # vert slide walks the edges connected to each vert, so it works without faces
    use_vert_slide = not bool(selected_edges) or has_unconnected_vert
    if not use_vert_slide and not any(len(bme.link_faces) for bme in selected_edges):
        return None
    slide_op = bpy.ops.transform.vert_slide if use_vert_slide else bpy.ops.transform.edge_slide
    clamp = use_vert_slide or not any([e.is_boundary for e in selected_edges])
    return (slide_op, clamp)


class RFOperator_Slide(RFOperator):
    # Registered as a separate operator because it needs 'UNDO' on while Translate needs it off
    bl_idname = "retopoflow.slide"
    bl_label = 'Slide'
    bl_space_type = "VIEW_3D"
    bl_region_type = "TOOLS"
    bl_options = {'UNDO'}

    def can_init(self, context, event) -> bool:
        # Cancel rather than start and do nothing, so the caller can fall back to a regular grab
        bm, _ = get_bmesh_emesh(context, ensure_lookup_tables=True)
        return slide_plan(bm) is not None

    def init(self, context, event):
        self.bm, self.em = get_bmesh_emesh(context, ensure_lookup_tables=True)

    def finish(self, context):
        self.bm, self.em = None, None # Clear now, otherwise Blender can crash trying to clear them after the bmesh is destroyed

    def update(self, context, event):
        plan = slide_plan(self.bm)
        if plan is None: return {'CANCELLED'}
        slide_op, clamp = plan
        prev_nearest_steps = context.scene.tool_settings.snap_face_nearest_steps
        context.scene.tool_settings.snap_face_nearest_steps = 1 # needed to merge properly
        slide_op('INVOKE_DEFAULT', use_clamp=clamp, use_snap_self=False, use_snap_edit=False)
        context.scene.tool_settings.snap_face_nearest_steps = prev_nearest_steps
        return {'FINISHED'}


class RFOperator_Translate(SourceSnapMixin, RFOperator):
    bl_idname = "retopoflow.translate"
    bl_label = 'Translate'
    bl_space_type = "VIEW_3D"
    bl_region_type = "TOOLS"
    bl_options = set()

    rf_keymaps : RFKeyMaps = [
        (f'{bl_idname}_grab', {'type': 'G', 'value': 'PRESS'}, None),
        (bl_idname, {'type': 'LEFTMOUSE', 'value': 'CLICK_DRAG'}, None),
    ]
    rf_status = ['LMB: Commit', 'G: Slide', 'MMB: (nothing)', 'RMB: Cancel']

    color_highlight_border = Color4((255/255, 255/255, 40/255, 1.0))
    color_highlight_fill = Color4((255/255, 255/255, 40/255, 0.0))

    use_native: bpy.props.EnumProperty(
        name='Use Native',
        description="Use Blender's built-in translate rather than the custom Retopoflow translate",
        items=[
            ('TRUE', 'True', ''),
            ('FALSE', 'False', ''),
            ('AUTO', 'Follow Preferences', ''),
        ],
        default='AUTO',
    )
    snap_method: bpy.props.EnumProperty(
        name='Snapping Method',
        description='Whether the snapping happens in screen space, world space, or is automatic',
        items=[
            ('PROJECTED', 'Screen Space', ''),
            ('NEAREST', 'World Space', ''),
            ('AUTO', 'Automatic', ''),
        ],
        default='AUTO',
    )
    move_hovered: bpy.props.BoolProperty(
        name='Select and Move Hovered',
        description='If False, currently selected geometry is moved.  If True, hovered geometry is selected then moved.',
        default=True,
    )
    select_loops: bpy.props.BoolProperty(
        name='Select Loops',
        description='Select the edge loops connected to the selection before transforming.',
        default=False,
    )
    use_slide: bpy.props.BoolProperty(
        name='Use Slide',
        description='Slide the selected verts or edges instead of grabbing them.',
        default=False,
    )
    used_keyboard: bpy.props.BoolProperty(
        name='Used Keyboard',
        description='Set as true if the user hit a hotkey to transform rather than used the mouse',
        default=False,
    )
    use_update_normals: bpy.props.BoolProperty(
        name='Update Normals',
        description="Update the normals of the affected faces to try to keep them facing outwards. Disabled when using Blender's native transform",
        default=True
    )

    @staticmethod
    @execute_operator(
        f'{bl_idname}_grab', f'{bl_label} Grab',
        # grab_selected should have the same poll as retopoflow.translate,
        # otherwise translate could think it's available then fail on grab
        fn_poll=lambda context: RFOperator_Translate.poll(context),
    )
    def grab_selected(_context : Context):
        idname = RFOperator_Translate.bl_idname.split('.')[1]
        op = getattr(bpy.ops.retopoflow, f'{idname}')
        op('INVOKE_DEFAULT', used_keyboard=True)

    hovered = None  # what Auto Select picked in can_init, for init to select

    def is_hovering_selected(self, context, co, distance2d) -> bool:
        ''' Whether the press at source point co landed on selected geometry, ignoring the select
        mode. Reads the lookups hovered_bmelem just ran. '''
        if any(elem is not None and elem.select for elem in (self.nearest_bmv.bmv, self.nearest_bmf.bmf)):
            return True
        if co is None: return False
        # the edge lookup drops edges touching selected verts (so dragging a selected loop moves
        # the loop, not one edge), so ask again without that filter
        bme = self.nearest_bme.update(
            context, co, distance2d=distance2d, ignore_selected=False,
            filter_fn=lambda bme: not any(is_bmvert_hidden(context, bmv) for bmv in bme.verts),
        )
        return bme is not None and any(bmv.select for bmv in bme.verts)

    def can_init(self, context, event) -> bool:
        ''' A drag that starts away from geometry goes to the fallback select tool instead. '''
        # init relies on these too; building them here means the BVHs are built once per grab
        self.matrix_world = context.edit_object.matrix_world
        self.matrix_world_inv = self.matrix_world.inverted_safe()
        self.bm, self.em = get_bmesh_emesh(context, ensure_lookup_tables=True)
        self.nearest_bmv = NearestBMVert(self.bm, self.matrix_world, self.matrix_world_inv, ensure_lookup_tables=False)
        self.nearest_bme = NearestBMEdge(self.bm, self.matrix_world, self.matrix_world_inv, ensure_lookup_tables=False)
        self.nearest_bmf = NearestBMFace(self.bm, self.matrix_world, self.matrix_world_inv, ensure_lookup_tables=False)

        prefs = RF_Prefs.get_prefs(context)
        auto_select = prefs.tweaking_move_hovered_keyboard if self.used_keyboard else prefs.tweaking_move_hovered_mouse
        # Auto Select off means "drag anywhere moves the selection", so leave that alone
        if not (self.move_hovered and auto_select): return True
        self.hovered, co = hovered_bmelem(context, event, prefs.tweaking_distance, self.nearest_bmv, self.nearest_bme, self.nearest_bmf)
        if self.hovered or self.used_keyboard: return True
        if try_drag_select(
            context, event,
            hovering_selected=self.is_hovering_selected(context, co, prefs.tweaking_distance),
        ):
            self.release_bmesh_refs()
            return False # makes operator return CANCELLED
        return True

    def init(self, context, event):
        # print(f'STARTING TRANSLATE')
        M = self.matrix_world
        sync_projection_from_blender(context)
        self.tweaking_projection = context.scene.retopoflow.snapping.projection
        if self.use_native == 'AUTO':
            self.use_native = 'TRUE' if translate_uses_native(context) else 'FALSE'

        if self.hovered:
            bmops.deselect_all(self.bm)
            bmops.select(self.bm, self.hovered)
            #self.bm.select_history.validate()
            bmops.flush_selection(self.bm, self.em)

        self.bmvs = list(bmops.get_all_selected_bmverts(self.bm))
        # self.bmvs_co_orig = [Vector(bmv.co) for bmv in self.bmvs]
        # self.bmvs_co2d_orig = [location_3d_to_region_2d(context.region, context.region_data, (self.matrix_world @ Vector((*bmv.co, 1.0))).xyz) for bmv in self.bmvs]

        # Handle loop selection
        active_tool = context.workspace.tools.from_space_view3d_mode('EDIT_MESH', create=False)
        if active_tool and self.used_keyboard == False:
            tool_props = active_tool.operator_properties(active_tool.idname)
            self.select_loops = getattr(tool_props, 'select_loops', False)
        if self.select_loops:
            selected_edges = bmops.get_all_selected_bmedges(self.bm)
            selected_faces = bmops.get_all_selected_bmfaces(self.bm)
            if len(selected_edges) and not len(selected_faces):
                prev_mode = tuple(context.tool_settings.mesh_select_mode)
                context.tool_settings.mesh_select_mode = (False, True, False)
                if bpy.app.version >= (5, 1, 0):
                    bpy.ops.mesh.select_edge_loop_multi(delimit_edge_loop={'NGONS', 'INNER_CORNERS', 'OUTER_CORNERS'})
                else:
                    bpy.ops.mesh.loop_multi_select(ring=False)
                context.tool_settings.mesh_select_mode = prev_mode
                bmops.flush_selection(self.bm, self.em)
                # A wire loop has no direction to slide along, so grab it instead
                self.use_slide = slide_plan(self.bm) is not None
                if not self.use_slide:
                    # self.bmvs was captured before the loop was selected, so pick up the rest of it
                    self.bmvs = list(bmops.get_all_selected_bmverts(self.bm))

        # After loop selection so Auto reads every vert that will move, not just the hovered edge
        if self.tweaking_projection == 'AUTO':
            if self.snap_method == 'AUTO':
                if self.use_screen_space(context, self.bmvs):
                    self.snap_method = 'PROJECTED'
                else:
                    self.snap_method = 'NEAREST'
        elif self.tweaking_projection == 'SCREEN_SPACE':
            self.snap_method = 'PROJECTED'
        elif self.tweaking_projection == 'WORLD_SPACE':
            self.snap_method = 'NEAREST'
        else:  # FOLLOW_BLENDER
            if 'FACE_PROJECT' in context.scene.tool_settings.snap_elements_individual:
                self.snap_method = 'PROJECTED'
            else:
                self.snap_method = 'NEAREST'

        if self.use_native == 'TRUE' and self.use_slide == False:
            new_base = native_snap_elements(context)

            if self.tweaking_projection == 'FOLLOW_BLENDER':
                bpy.ops.transform.translate('INVOKE_DEFAULT')
            else:
                projected = (self.snap_method == 'PROJECTED')
                snap_elements = new_base | {'FACE_PROJECT' if projected else 'FACE_NEAREST'}
                bpy.ops.transform.translate(
                    'INVOKE_DEFAULT',
                    snap=True,
                    snap_elements=snap_elements,
                    use_snap_project=projected,
                )

        # gather neighboring geo
        if self.bmvs and context.tool_settings.use_proportional_edit:
            connected_only = context.tool_settings.use_proportional_connected
            if connected_only:
                all_bmvs = {}
                # NOTE: an exception is thrown if BMVerts are compared, so we are adding in bmv.index
                #       into tuple to break ties with same distances before bmvs are compared
                queue = [(0, bmv.index, bmv) for bmv in self.bmvs]
                while queue:
                    (d, _, bmv) = heapq.heappop(queue)
                    if bmv in all_bmvs: continue
                    all_bmvs[bmv] = d
                    for bmf in bmv.link_faces:
                        for bmv_ in bmf.verts:
                            heapq.heappush(queue, (d + (M @ bmv.co - M @ bmv_.co).length, bmv_.index, bmv_))
            else:
                cos_sel = [M @ bmv.co for bmv in self.bmvs]
                all_bmvs = {}
                for bmv in self.bm.verts:
                    co = M @ bmv.co
                    d = min((co - co_sel).length for co_sel in cos_sel)
                    all_bmvs[bmv] = d

            self.proportional_edit_overlay = ProportionalEditOverlay(context, event, self.bm)
        else:
            all_bmvs = { bmv: 0.0 for bmv in self.bmvs }

        self.data = all_bmvs
        self.last_success = { bmv:Vector(bmv.co) for bmv in all_bmvs }
        self.bmvs = all_bmvs.keys()

        # Source feature snapping
        self.scale_avg = sum(self.matrix_world.to_scale()) / 3
        snapping = context.scene.retopoflow.snapping
        # Skip while native transform is true, it can't use it
        self.source_edge_accel = SourceCache.get(context) if self.use_native != 'TRUE' else None
        self.source_use_fixed, self.source_fixed_distance, self.source_sharp_proximity = source_snap_settings(context)
        self.stickiness = getattr(snapping, 'source_edge_stickiness', 0.5) if self.source_edge_accel else 0.0
        self.snap_init_state()
        grabbed_bmvs = [bmv for bmv in self.bmvs if bmv in self.data and self.data[bmv] == 0.0] if self.source_edge_accel else []
        if self.source_edge_accel and grabbed_bmvs:
            avg_lens = [get_bmv_avg_edge_len(bmv) for bmv in grabbed_bmvs if bmv.link_edges]
            stroke_avg = (sum(avg_lens) / len(avg_lens)) if avg_lens else 1.0
            self.stroke_snap_radius = source_snap_radius(
                stroke_avg * self.scale_avg,
                use_fixed=self.source_use_fixed, fixed_distance=self.source_fixed_distance, avg_edge_factor=self.source_sharp_proximity,
            )
        else:
            self.stroke_snap_radius = 0.0
        all_mesh_verts = [v for v in self.bm.verts if not v.hide] if self.source_edge_accel else []
        self.vert_accel = Accel(context, all_mesh_verts, self.matrix_world) if all_mesh_verts else None

        self.bmvs_co_orig = { bmv: Vector(bmv.co) for bmv in self.bmvs }
        self.bmvs_co2d_orig = {
            bmv: location_3d_to_region_2d(context.region, context.region_data, (M @ Vector((*bmv.co, 1.0))).xyz)
            for bmv in self.bmvs
        }
        self.moving = None
        self.bmfs_moving = None

        self.mirror, self.mirror_threshold, self.mirror_clip = mirror_settings(context)
        self.mirror_to, self.mirror_from = mirror_matrices(context)
        self.mirror_M, self.mirror_Mi = self.matrix_world @ self.mirror_from, self.mirror_to @ self.matrix_world_inv

        self.bmfs = [(bmf, Vector(bmf.normal)) for bmf in { bmf for bmv in self.bmvs for bmf in bmv.link_faces }]
        self.mouse = Vector((event.mouse_region_x, event.mouse_region_y))
        self.mouse_orig = Vector((event.mouse_region_x, event.mouse_region_y))
        self.mouse_prev = Vector((event.mouse_region_x, event.mouse_region_y))
        self.mouse_center = Vector((context.window.width // 2, context.window.height // 2))
        # RFCore.cursor_warp(context, self.mouse_center)  # NOTE: initial warping might not happen right away
        self.delay_delta_update = True
        self.delta = Vector((0, 0))
        self.delta_slow = Vector((0, 0))
        self.slow = False

        self.highlight = set()

        # Cursors.set('NONE')  # PAINT_CROSS

    def release_bmesh_refs(self):
        ''' Drop every BMesh reference while the bmesh is still alive. '''
        # Nothing reads these afterwards but it can crash if released by Blender once the bmesh is gone.
        self.bm, self.em = None, None
        self.bmvs = ()
        self.data = {}
        self.bmvs_co_orig = {}
        self.bmvs_co2d_orig = {}
        self.bmfs = []
        self.moving = None
        self.bmfs_moving = None
        self.highlight = set()
        self.nearest_bmv = None
        self.nearest_bme = None
        self.nearest_bmf = None
        self.vert_accel = None
        self.source_edge_accel = None
        self.proportional_edit_overlay = None

    def finish(self, context):
        self.release_bmesh_refs()
        self.snap_release_state()

    def update(self, context, event):

        if self.use_slide or (event.type == 'G' and event.value == 'PRESS'):
            if slide_plan(self.bm) is not None:
                bpy.ops.retopoflow.slide('INVOKE_DEFAULT')
                self.automerge(context, event)
                return {'FINISHED'}
            self.use_slide = False

        if self.use_native == 'TRUE':
            return {'FINISHED'}

        if event.type in {'RIGHTMOUSE', 'ESC'}:
            self.cancel_reset(context, event)
            # RFCore.cursor_warp(context, self.mouse_orig)
            # print(f'CANCEL TRANSLATE')
            return {'CANCELLED'}

        if event.type == 'LEFTMOUSE':
            # HANDLE MERGE!!!
            self.automerge(context, event)
            # RFCore.cursor_warp(context, self.mouse_orig)
            bpy.ops.ed.undo_push(message='Transform')
            # print(f'COMMIT TRANSLATE')
            return {'FINISHED'}

        if event.type in {'WHEELDOWNMOUSE', 'WHEELUPMOUSE'}:
            if event.type in {'WHEELUPMOUSE'}:
                context.tool_settings.proportional_distance *= 0.90
            if event.type in {'WHEELDOWNMOUSE'}:
                context.tool_settings.proportional_distance /= 0.90
            if self.moving:
                for bmv in self.moving:
                    bmv.co = self.bmvs_co_orig[bmv]
                # normal_flip() doesn't undo with the co reset, so re-orient now
                # before these faces drop out of a shrinking radius
                if self.use_update_normals:
                    self.update_normals(context, event)
            self.moving = None
            self.bmfs_moving = None

        if event.type in {'LEFT_SHIFT', 'RIGHT_SHIFT'} and event.value in {'PRESS', 'RELEASE'}:
            self.slow = (event.value == 'PRESS')
            if event.value == 'RELEASE':
                self.delta += self.delta_slow
                self.delta_slow = Vector((0, 0))

        if self.delay_delta_update:
            self.delay_delta_update = False
        elif event.type in {'MOUSEMOVE', 'WHEELDOWNMOUSE', 'WHEELUPMOUSE'}:
            self.mouse_prev = self.mouse
            self.mouse = Vector((event.mouse_region_x, event.mouse_region_y))
            self.translate(context, event)

        return {'RUNNING_MODAL'}

    def draw_postpixel(self, context):
        if self.highlight and not self.use_native == 'TRUE':
            theme = context.preferences.themes[0]
            with Drawing.draw(context, CC_2D_POINTS) as draw:
                draw.point_size(theme.view_3d.vertex_size + 4)
                draw.border(width=2, color=self.color_highlight_border)
                draw.color(self.color_highlight_fill)
                for bmv in self.highlight:
                    co = self.matrix_world @ bmv.co
                    p = location_3d_to_region_2d(context.region, context.region_data, co)
                    draw.vertex(p)

        if getattr(self, 'proportional_edit_overlay', None):
            self.proportional_edit_overlay.draw_2d(context)

    def automerge_nearest(self, context, bmv, co, pixels, view_dir, to_world_normal):
        ''' nearest_bmv.update() for automerge, with candidates that are selected or hidden behind
        other geometry excluded, and the pixel budget reduced when bmv's surface is close to
        glancing angles to the camera. '''

        # Automerge keeps its whole pixel budget until the dragged vert's surface tilts past this
        AUTOMERGE_FACING_FULL = 0.35

        normal = to_world_normal @ bmv.normal
        if normal.length_squared < 1e-12:
            # A wire vert has no faces to average, so its normal is exactly zero.
            # Keep the whole budget rather than refuse to merge.
            scale = 1.0
        else:
            facing = abs(normal.normalized().dot(view_dir)) # Normalize to account for obj scale!
            scale = min(1.0, facing / AUTOMERGE_FACING_FULL)
        self.nearest_bmv.update(
            context, co,
            distance2d=pixels * scale,
            filter_fn=lambda cand: not cand.select and not is_bmvert_hidden(context, cand),
        )

    def automerge(self, context, event):
        ts = context.tool_settings
        prop_use = ts.use_proportional_edit
        if not ts.use_mesh_automerge or prop_use: return

        pixels = context.scene.retopoflow.automerge_distance
        view_dir = context.region_data.view_rotation @ Vector((0, 0, -1))
        to_world_normal = context.active_object.matrix_world.to_3x3()
        merging = {}
        for bmv in self.bmvs:
            self.automerge_nearest(context, bmv, bmv.co, pixels, view_dir, to_world_normal)
            if not self.nearest_bmv.bmv: continue
            bmv_into = self.nearest_bmv.bmv
            merging[bmv_into] = bmv
        bmesh.ops.weld_verts(self.bm, targetmap=merging)

        if self.use_update_normals:
            self.update_normals(context, event)

        bmesh.update_edit_mesh(self.em)
        context.area.tag_redraw()

    def cancel_reset(self, context, event):
        for bmv, co in self.bmvs_co_orig.items(): bmv.co = co
        for bmf, norm_orig in self.bmfs:
            bmf.normal_update()
            if norm_orig.dot(bmf.normal) < 0: bmf.normal_flip()
        bmesh.update_edit_mesh(self.em)
        context.area.tag_redraw()

    def translate(self, context, event):
        # self.delta += self.mouse - self.mouse_center
        # RFCore.cursor_warp(context, self.mouse_center)
        # self.delta = self.mouse - self.mouse_orig
        if not self.slow:
            self.delta += self.mouse - self.mouse_prev
        else:
            self.delta_slow += (self.mouse - self.mouse_prev) * 0.1
        delta = self.delta + self.delta_slow

        prop_use = context.tool_settings.use_proportional_edit
        prop_dist_world = context.tool_settings.proportional_distance
        prop_falloff = context.tool_settings.proportional_edit_falloff
        automerge_use = context.tool_settings.use_mesh_automerge and not prop_use
        if automerge_use:
            automerge_pixels = context.scene.retopoflow.automerge_distance
            automerge_view_dir = context.region_data.view_rotation @ Vector((0, 0, -1))
            automerge_to_world_normal = context.active_object.matrix_world.to_3x3()

        if self.moving is None:
            self.moving = [
                bmv for bmv in self.bmvs
                if self.data[bmv] <= prop_dist_world
            ]
            self.bmfs_moving = list({ bmf for bmv in self.moving for bmf in bmv.link_faces })

        self.highlight = set()
        for bmv in self.moving:
            distance = self.data[bmv]
            co2d_orig = self.bmvs_co2d_orig[bmv]
            co_orig = self.bmvs_co_orig[bmv]
            if prop_use:
                dist = max(1 - distance / prop_dist_world, 0)
                factor = proportional_edit(prop_falloff, dist)
            else:
                factor = 1

            if self.snap_method == 'PROJECTED':
                # No far-hit cap here, so this is the plain raycast with a nearest surface at current depth fallback.
                co = raycast_point_capped_valid_sources(
                    context, co2d_orig + delta * factor, self.matrix_world @ self.last_success[bmv],
                    respect_clip_planes=True,
                )
                if not co:
                    co = self.last_success[bmv]
            elif self.snap_method == 'NEAREST':
                co_world = region_2d_to_location_3d_stable(context.region, context.region_data, co2d_orig + delta * factor, self.matrix_world @ co_orig)
                co_snapped = nearest_point_valid_sources(context, co_world, world=True, respect_clip_planes=True) if co_world else None
                co = self.matrix_world_inv @ co_snapped if co_snapped else self.last_success[bmv]

            if self.mirror:
                # work in mirror space, where the mirror planes are the axis planes
                Mm, Mmi = self.mirror_M, self.mirror_Mi
                co = self.mirror_to @ co
                co_orig = self.mirror_to @ co_orig
                t = self.mirror_threshold
                zero = {
                    'x': ('x' in self.mirror and (sign_threshold(co.x, t.x) != sign_threshold(co_orig.x, t.x) or sign_threshold(co_orig.x, t.x) == 0)),
                    'y': ('y' in self.mirror and (sign_threshold(co.y, t.y) != sign_threshold(co_orig.y, t.y) or sign_threshold(co_orig.y, t.y) == 0)),
                    'z': ('z' in self.mirror and (sign_threshold(co.z, t.z) != sign_threshold(co_orig.z, t.z) or sign_threshold(co_orig.z, t.z) == 0)),
                }
                # iteratively zero out the component
                for _ in range(1000):
                    d = 0
                    if zero['x']: co.x, d = co.x * 0.95, max(abs(co.x), d)
                    if zero['y']: co.y, d = co.y * 0.95, max(abs(co.y), d)
                    if zero['z']: co.z, d = co.z * 0.95, max(abs(co.z), d)
                    co_world = Mm @ Vector((*co, 1.0))
                    co_world_snapped = nearest_point_valid_sources(context, co_world.xyz / co_world.w, world=True, respect_clip_planes=True)
                    if not co_world_snapped: break
                    co = Mmi @ co_world_snapped
                    if d < 0.001: break  # break out if change was below threshold
                if zero['x']: co.x = 0
                if zero['y']: co.y = 0
                if zero['z']: co.z = 0
                co = self.mirror_from @ co

            # Source feature snapping
            if self.source_edge_accel and self.stroke_snap_radius > 0:
                disp_2d = (self.mouse - self.mouse_prev) * factor
                stroke_disp_2d = self.mouse - self.mouse_orig
                co = self.snap_to_source_feature(bmv, co, factor, context, disp_2d, stroke_disp_2d, free_co=co)


            self.last_success[bmv] = co
            if distance > prop_dist_world: continue
            if automerge_use:
                self.automerge_nearest(context, bmv, co, automerge_pixels, automerge_view_dir, automerge_to_world_normal)
                if self.nearest_bmv.bmv:
                    co = self.nearest_bmv.bmv.co
                    self.highlight.add(self.nearest_bmv.bmv)
            bmv.co = co

        self.highlight.update(self.snapped_verts)

        if self.use_update_normals:
            self.update_normals(context, event)

        bmesh.update_edit_mesh(self.em)
        context.area.tag_redraw()

    def update_normals(self, context, event):
        # self.bmfs is the whole mesh under proportional editing
        # only faces on verts that actually moved should change
        bmfs = self.bmfs_moving if self.bmfs_moving is not None else [bmf for (bmf, _) in self.bmfs]
        orient_bmf_normals(context, bmfs, matinfo=MatrixInfo(context=context))

    def snap_grabbed_set(self):
        return set(self.bmvs)

    def use_screen_space(self, context, bmvs):
        if len(bmvs) > 25:
            return False
        screen_space_max_angle = 80  # degrees, anything past this uses face nearest snapping
        min_facing = math.cos(math.radians(screen_space_max_angle))
        view_dir = context.region_data.view_rotation @ Vector((0, 0, -1))
        for v in bmvs:
            if is_bmvert_hidden(context, v):
                return False
            normal = context.active_object.matrix_world.to_3x3() @ v.normal
            if normal.length_squared < 1e-12:
                continue  # wire vert, no surface to judge
            # Normalize! to_3x3() has obj scale
            facing_camera = normal.normalized().dot(-view_dir)
            if facing_camera < min_facing:
                return False
        return True
