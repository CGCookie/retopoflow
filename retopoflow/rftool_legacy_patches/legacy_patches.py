'''
Copyright (C) 2026 CG Cookie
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

# pyright: reportUninitializedInstanceVariable = false
# pyright: reportImplicitOverride = false
# pyright: reportUnusedParameter = false
# pyright: reportUnannotatedClassAttribute = false

import bpy
from bpy.types import (
    Context,
    UILayout,
    WorkSpaceTool,
    Event,
)

from ..rfglobals import RFGlobals
from ..rftool_base import RFTool_Base
from ..rfoverlay_base import RFOverlay_Base
from ..rfoverlays.overlays import overlay_names
from ..rfoverlays.curve_overlay import create_curve_overlay_logic
from bmesh.types import BMesh
from mathutils import Vector
from ..common.curves import QuadStripChainProvider, LoopStripChainProvider, ChainProvider, ChainSpec
from ..rfoperators.curve_edit import create_curve_edit_operator, create_curve_toggle_handle_type_operator

from ...addon_common.common import bmesh_ops as bmops
from ...addon_common.common.blender import event_modifier_check
from ...addon_common.common.blender_cursors import Cursors
from ...addon_common.common.resetter import Resetter

from ..common.bpy_helper import BL_OPTIONS, internal_bl_idname
from ..common.bmesh import get_bmesh_emesh
from ..common.icons import get_path_to_blender_icon
from ..common.sources import listed_sources
from ..common.interface import draw_tool_settings, draw_tool_panels
from ..common.operator import (
    execute_operator,
    RFOperator,
    RFOperator_Execute, RFOperator_Invoke,
    RFKeyMaps,
    chain_rf_keymaps,
    poll_retopoflow,
    BLKeyMaps,
    hotkey_operator,
)

from ..rfoperators.quickswitch import RFOperator_Relax_QuickSwitch, RFOperator_Tweak_QuickSwitch
from ..rfoperators.topo_rotate import RFOperator_TopoRotate, get_perimeter_bmedges
from ..rfoperators.transform import RFOperator_Translate
from ..rfoperators.select import RFOperator_ClickSelect


from ..preferences import RF_Prefs

from .legacy_patches_logic import LegacyPatches_Logic, DrawGesture, PatchSettings, MAIN_OP_IDNAME, PATCH_SETTING_NAMES


_solve_items = []   # Blender keeps no reference to the strings a dynamic enum hands back, so this does

def setting_values(src):
    ''' PATCH_SETTING_NAMES read off `src`. Solve is a dynamic enum, which keeps its index when the items
    change under it, so reading one can fail outright; its automatic choice stands in until the next
    rebuild puts the index back. '''
    out = {}
    for name in PATCH_SETTING_NAMES:
        try: out[name] = getattr(src, name)
        except Exception: out[name] = getattr(PatchSettings, name)
    return out


def solve_items(self, context):
    ''' The kinds of fill the current selection could take, ranked, best first: the live ranking on the
    tool, the last fill's on the Fill operator, whose redo panel this is. '''
    global _solve_items
    _solve_items = LegacyPatches_Logic.solve_items(redo=getattr(self, 'bl_idname', '') == RFOperator_LegacyPatches_Fill.bl_idname)
    return _solve_items or [('NONE', 'None', 'Nothing to fill', 0)]


# The main operator never runs (there is no stroke or brush), so RFCore.km_context stays 'init' and
# every keymap entry that should show in the status bar needs km_context 'init'.

class LegacyPatches_Properties:
    ''' Settings shared by the tool, where they are edited, and the fill operator, where the redo
    panel edits them again. '''

    split_angle: bpy.props.FloatProperty(
        name='Split Angle',
        description='How far the boundary must bend at a vertex for it to count as a corner between two strips',
        subtype='ANGLE',
        default=PatchSettings.split_angle,
        min=0.17453293,     # 10 degrees
        max=2.35619449,     # 135 degrees
    )
    smooth: bpy.props.IntProperty(
        name='Smooth',
        description=('How smoothly the patch is interpolated. 0 keeps a linear blend.'),
        min=0,
        soft_max=10,
        max=50,
        default=PatchSettings.smooth,
    )

    # how densely a two-sided patch (a bridge or a loft) is filled across the gap; mirrors Contours
    span_insert_mode: bpy.props.EnumProperty(
        name='Span Count Method',
        description='Controls how many loops are created across a two-sided patch',
        items=[
            ('FIXED',   'Fixed',   'Uses the Crosses value exactly as set', 0),
            ('AVERAGE', 'Average', 'Matches the average edge length of the two sides so the new quads stay even', 1),
            ('LENGTH',  'Length',  'Sizes each loop to match a world space distance', 2),
        ],
        default=PatchSettings.span_insert_mode,
    )
    crosses: bpy.props.IntProperty(
        name='Crosses',
        description='Loops created between the two sides, not counting the sides themselves. 0 bridges them with a single band of quads',
        min=0,
        soft_max=32,
        max=256,
        default=PatchSettings.crosses,
    )
    span_length: bpy.props.FloatProperty(
        name='Segment Length',
        description='World space distance for each loop across a two-sided patch',
        default=PatchSettings.span_length,
        min=0.001,
        soft_max=10.0,
        subtype='DISTANCE',
    )
    solve: bpy.props.EnumProperty(
        name='Solve',
        description='Which kind of fill the selection gets',
        items=solve_items,
    )

    # the fills LegacyPatches_Logic.solutions_for ranks for a loop, and the placement of the chosen one
    solution: bpy.props.IntProperty(
        name='Solution',
        description='The topology strategy used to fill.',
        min=1,
        soft_max=16,
        default=PatchSettings.solution,
    )
    offset: bpy.props.IntProperty(
        name='Offset',
        description='The possible variations of each solution, such as rotating, mirroring, or moving the center pole',
        soft_min=-32,
        soft_max=32,
        default=PatchSettings.offset,
    )
    steps: bpy.props.IntProperty(
        name='Steps',
        description='Rows of quads to step outward from a boundary run that has nothing to fill',
        min=1,
        soft_max=16,
        max=256,
        default=PatchSettings.steps,
    )
    step_scale: bpy.props.FloatProperty(
        name='Distance',
        description=('How far each stepped row reaches, against the spacing of the run it steps from. '
                     'Only the rows that extrude are affected: one that lands on existing geometry still lands on it'),
        min=0.01,
        soft_min=0.05,
        soft_max=4.0,
        max=16.0,
        default=PatchSettings.step_scale,
    )
    twist: bpy.props.IntProperty(
        name='Twist',
        description='Rotate which vertex of one loop pairs with which vertex of the other when lofting',
        soft_min=-32,
        soft_max=32,
        default=PatchSettings.twist,
    )

    # Not a patch setting, so it is absent from PATCH_SETTING_NAMES and the Fill redo panel. It lives
    # on the mixin anyway because that is the class Reset Tool Settings reads for this tool, and
    # __annotations__ does not inherit.
    select_loops: bpy.props.BoolProperty(
        name = 'Tweak Loops',
        description = 'Select and transform loops while tweaking edges with the mouse',
        default = False
    )
    show_curve_handles: bpy.props.BoolProperty(
        name = 'Curve Handles',
        description = 'Show Bézier curve control handles on selected edge strips and loops',
        default = False
    )


class RFOperator_LegacyPatches(LegacyPatches_Properties, RFOperator):
    ''' Holds the tool's settings; the modal itself never runs. '''
    bl_idname = MAIN_OP_IDNAME
    bl_label = 'Patches'
    bl_description = 'Fill holes bounded by selected boundary edge strips'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'TOOLS'
    bl_options = set()

    loop_select_op = 'mesh.select_edge_loop_multi' if bpy.app.version >= (5, 1, 0) else 'mesh.loop_multi_select'

    rf_keymaps = [
        (loop_select_op, {'type': 'LEFTMOUSE', 'value': 'DOUBLE_CLICK'}, {'km_context': 'init', 'km_label': 'Select Loop'}),
    ]

    def init(self, context : Context, event : Event):
        pass

    def finish(self, context : Context):
        pass

    def update(self, context : Context, event : Event) -> set[str]:
        return {'PASS_THROUGH'}


class RFOperator_LegacyPatches_ToggleCorner(RFOperator_Invoke):
    bl_idname : str = 'retopoflow.legacy_patches_toggle_corner'
    bl_label : str = 'Toggle Corner'
    bl_description : str = 'Toggle whether the hovered selected vertex is treated as a corner between strips'
    bl_options : BL_OPTIONS = { 'INTERNAL', 'UNDO', 'DEPENDS_ON_CURSOR' }

    # no keymap of its own: RFOperator_LegacyPatches_Draw invokes this when a Ctrl+LMB click lands on a selected boundary vert
    rf_keymaps : RFKeyMaps = []

    def invoke(self, context : Context, event : Event) -> set[str]:
        result = LegacyPatches_Logic.toggle_corner(context, event)
        context.area.tag_redraw()
        return { 'FINISHED' } if result else { 'CANCELLED' }


def fill_patches_owns_f(context : Context) -> bool:
    ''' Whether F belongs to Patches here. Inside a Retopoflow tool it always does; anywhere else it
    is the artist's choice, the same one the pie menu offers. '''
    if context.mode != 'EDIT_MESH': return False
    prefs = RF_Prefs.get_prefs(context)
    if prefs.fill_tool_context == 'ANY_TOOL': return True
    tool = context.workspace.tools.from_space_view3d_mode('EDIT_MESH', create=False)
    return tool is not None and tool.idname.split('.')[0] == 'retopoflow'


class RFOperator_LegacyPatches_Fill(LegacyPatches_Properties, RFOperator_Execute):
    bl_idname : str = 'retopoflow.legacy_patches_fill'
    bl_label : str = 'Auto Fill (Retopoflow)'
    bl_description : str = ('Fill the holes bounded by the selected boundary edges; a patch of selected faces is joined into one n-gon. '
                            'Whatever this cannot fill as a patch is closed with one edge or face, as New Edge/Face would')
    bl_options : BL_OPTIONS = { 'UNDO', 'REGISTER' }

    # An unspecified modifier in a tool keymap means "not held", so keys that must work while Ctrl is
    # down for the cursor pick need a Ctrl twin. F has none: Ctrl+F is Blender's Face menu. Ctrl+LMB
    # also fills, but lives in RFOperator_LegacyPatches_Draw, which owns the mouse while Ctrl is held.
    rf_keymaps : RFKeyMaps = [
        ( bl_idname, { 'type': 'F',            'value': 'PRESS' },
          {'km_context': 'init', 'km_label': 'Fill', 'km_poll': lambda _context: bool(LegacyPatches_Logic.previz)} ),
        ( bl_idname, { 'type': 'RET',          'value': 'PRESS' }, None ),
        ( bl_idname, { 'type': 'RET',          'value': 'PRESS', 'ctrl': 1 }, None ),
        ( bl_idname, { 'type': 'NUMPAD_ENTER', 'value': 'PRESS' }, None ),
        ( bl_idname, { 'type': 'NUMPAD_ENTER', 'value': 'PRESS', 'ctrl': 1 }, None ),
    ]

    # set by the keymap item's shim only, so fill_patches_owns_f governs the key and not the menu entry
    hotkey: bpy.props.BoolProperty(
        name='From Hotkey',
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def invoke(self, context : Context, event : Event) -> set[str]:
        # Outside a Retopoflow tool the key is the artist's unless they have said otherwise. The tool
        # keymaps, the menu entry and Enter carry no hotkey flag, so this never stands in their way.
        if self.hotkey and not fill_patches_owns_f(context):
            return { 'PASS_THROUGH' }

        # A fresh fill settles where the cursor was and whether Ctrl was down; a redo skips invoke and
        # keeps both, so changing Smooth or Steps after the fact cannot flip a wire run to its other side.
        # Once a quad is previewed it stays fillable, so Enter and the redo panel also count as Ctrl.
        LegacyPatches_Logic.mouse_locked = (event.mouse_x, event.mouse_y)
        LegacyPatches_Logic.ctrl_locked = (bool(event.ctrl) or LegacyPatches_Logic.nearest_active
                                           or LegacyPatches_Logic.ctrl_forced)

        # a fresh fill starts from the tool's settings (a redo comes straight to execute with the redo panel's);
        # outside the tool the operator's own last values stand, at the automatic Solution and Offset.
        # This operator's Type items are the last fill's, so the fill about to happen takes the live
        # ranking first, or a Type the tool shows could not be set here
        LegacyPatches_Logic.filled_solve_ranked = list(LegacyPatches_Logic.solve_ranked)
        src = LegacyPatches_Logic.tool_props(context)
        if src:
            for name, value in setting_values(src).items():
                try: setattr(self, name, value)
                except Exception: pass      # a Solve this selection does not offer; the rebuild resets it
        else:
            self.steps = PatchSettings.steps
            self.step_scale = PatchSettings.step_scale
            self.solution, self.offset = 1, 0
        settings = PatchSettings(**setting_values(self))

        # rebuild for the selection as it is now, with the settings the fill will use: outside the tool no overlay
        # keeps a preview alive, and inside it a preview left from the last selection must not decide the key's fate
        try:
            with listed_sources(context):
                LegacyPatches_Logic._recompute(context, settings)
        except ReferenceError:
            LegacyPatches_Logic._clear_products()
        if not LegacyPatches_Logic.previz:
            # a patch of connected faces joins into one n-gon, which is what F means there; Blender's own F would
            # only lay an n-gon over the top. The undo step is pushed by hand: while an UNDO operator runs, Blender
            # pushes no step for the operators it calls, and without one Ctrl+Z jumped back past the join and the
            # next fill's redo landed on the quads it had joined
            if LegacyPatches_Logic.selection_is_face_patch(context):
                try:
                    if bpy.ops.mesh.dissolve_faces() == { 'FINISHED' }:
                        bpy.ops.ed.undo_push(message='Dissolve Faces')
                except RuntimeError:
                    pass
                context.area.tag_redraw()
                return { 'CANCELLED' }
            # Anything else is what Blender's own F would make of it
            return self._fill_contextual(context)
        # the fill re-reads the selection itself; if it finds nothing after all, the same stands in
        if not self._fill(context):
            return self._fill_contextual(context)
        return { 'FINISHED' }

    def _fill_contextual(self, context : Context) -> set[str]:
        if LegacyPatches_Logic.fill_contextual(context):
            context.area.tag_redraw()
            return { 'FINISHED' }
        return { 'CANCELLED' }

    def _fill(self, context : Context) -> bool:
        settings = PatchSettings(**setting_values(self))
        if not LegacyPatches_Logic.fill(context, settings): return False
        # The rebuild may have landed on a different kind of fill than was asked for, a Solve that could
        # not build having given way to one that could. It writes that back to the tool, but the redo
        # panel here draws this operator's own properties, so they have to be told as well.
        solved = LegacyPatches_Logic.solved_as
        if solved and solved != settings.solve:
            try: self.solve = solved
            except Exception: pass
        context.area.tag_redraw()
        return True

    def execute(self, context : Context) -> set[str]:
        # the redo panel's path: a patch where the settings now make one, else the plain edge or face again.
        if not self._fill(context) and self._fill_contextual(context) != { 'FINISHED' }:
            self.rf_report({'WARNING'}, LegacyPatches_Logic.error or 'Patches: nothing to fill. Select boundary edges forming a rectangle, L, C, two parallel strips, a single strip to step outward, or four vertices, or hold Ctrl and hover between four nearby vertices')
            return { 'CANCELLED' }
        return { 'FINISHED' }

    def draw(self, context : Context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        draw_patches_props(layout, self, header=False, redo=True)


class RFOperator_LegacyPatches_EdgeFaceAdd(RFOperator_Execute):
    ''' Blender's own F, moved to Alt+F wherever Patches has taken F. Poll-gated on the same test, so
    where Patches does not own F this falls through to whatever Alt+F normally does. '''
    bl_idname : str = 'retopoflow.legacy_patches_edge_face_add'
    bl_label : str = 'New Edge/Face from Vertices'
    bl_description : str = 'Add an edge or face to the selected vertices'
    bl_options : BL_OPTIONS = { 'INTERNAL' }

    rf_keymaps : RFKeyMaps = []     # its keymap item is registered with the fill's, in the Mesh keymap

    @classmethod
    def poll(cls, context : Context) -> bool:
        return poll_retopoflow(context) and fill_patches_owns_f(context)

    def execute(self, context : Context) -> set[str]:
        # `True` is the call's undo argument: this shim is INTERNAL and pushes nothing itself, so
        # without it the face lands with no undo step and no redo panel at all
        try:
            return bpy.ops.mesh.edge_face_add('INVOKE_DEFAULT', True)
        except RuntimeError:
            return { 'CANCELLED' }


class RFOperator_LegacyPatches_Draw(RFOperator):
    ''' Owns the mouse while Ctrl is held: a click fills the previewed patch or toggles a corner, a
    drag draws a path and creates whatever the cursor passes over.

    A modal rather than a Ctrl+LMB keymap item because Blender only synthesizes a CLICK when nothing
    took the PRESS, which made a CLICK binding unreliable. PolyPen, Strokes, Contours and PolyStrips
    take Ctrl+LMB the same way: a modal started by Ctrl PRESS that consumes the LMB PRESS and
    swallows the later CLICK so shortest-path select cannot fire on it. '''
    bl_idname : str = 'retopoflow.legacy_patches_draw'
    bl_label : str = 'Patches Draw'
    bl_description : str = 'Ctrl+LMB fills the previewed patch; Ctrl+LMB drag creates every patch the cursor passes over'
    bl_space_type : str = 'VIEW_3D'
    bl_region_type : str = 'TOOLS'
    bl_options : BL_OPTIONS = { 'INTERNAL' }

    rf_patches_passive : bool = True    # only reads the mouse, so the preview may keep rebuilding while this runs

    rf_keymaps : RFKeyMaps = [
        (bl_idname, {'type': 'LEFT_CTRL',  'value': 'PRESS'}, {'km_context': 'init', 'km_label': 'Pick / Draw'}),
        (bl_idname, {'type': 'RIGHT_CTRL', 'value': 'PRESS'}, None),
        (bl_idname, {'type': 'MOUSEMOVE',  'value': 'ANY', 'ctrl': True}, None),    # Ctrl already down when the cursor enters the area
    ]

    gesture : DrawGesture | None = None

    @classmethod
    def can_start(cls, context : Context) -> bool:
        return not cls.is_running()

    def init(self, context : Context, event : Event):
        self.gesture = DrawGesture()

    def finish(self, context : Context):
        if self.gesture: self.gesture.finish(context)    # closes any drag in progress

    def update(self, context : Context, event : Event) -> set[str]:
        if not event.ctrl:
            return {'FINISHED'}
        ctrl_only = event_modifier_check(event, ctrl=True, shift=False, alt=False, oskey=False)
        assert self.gesture
        ret = self.gesture.handle(context, event, accept_press=ctrl_only)
        return ret if ret is not None else {'PASS_THROUGH'}


class RFOperator_LegacyPatches_DragPole(RFOperator):
    ''' LMB drag on an n-sided fill's pole handle moves the pole freely over the source: the fill takes
    the placement its side counts allow nearest to where the pole is put (the free parameters of an
    8-sided loop, or which side of an odd loop carries the imaginary vertex), pins the pole there and
    lets the rest follow. Claims LMB only while the handle is hovered, so selection works elsewhere. '''
    bl_idname : str = 'retopoflow.legacy_patches_drag_pole'
    bl_label : str = 'Drag Patch Pole'
    bl_description : str = 'Drag the pole of a previewed n-sided patch; the patch takes the nearest layout its side counts allow and the pole stays where it is put'
    bl_space_type : str = 'VIEW_3D'
    bl_region_type : str = 'TOOLS'
    bl_options : BL_OPTIONS = { 'INTERNAL' }

    rf_patches_passive : bool = True    # only reads the mouse, so the preview keeps rebuilding as the pole moves

    rf_keymaps : RFKeyMaps = [
        (bl_idname, {'type': 'LEFTMOUSE', 'value': 'PRESS'}, None),
    ]

    key : tuple | None = None

    @classmethod
    def can_start(cls, context : Context) -> bool:
        return not cls.is_running() and LegacyPatches_Logic.pick_pole_handle(context) is not None

    def init(self, context : Context, event : Event):
        self.key = LegacyPatches_Logic.pick_pole_handle(context)
        if self.key is not None: LegacyPatches_Logic.start_pole_drag(context, self.key)

    def finish(self, context : Context):
        LegacyPatches_Logic.end_pole_drag(context)

    def update(self, context : Context, event : Event) -> set[str]:
        L = LegacyPatches_Logic
        if self.key is None: return {'FINISHED'}
        if event.type == 'MOUSEMOVE':
            L.move_pole_drag(context, event)
            if context.area: context.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            L.end_pole_drag(context)
            return {'FINISHED'}
        if event.type in {'ESC', 'RIGHTMOUSE'} and event.value == 'PRESS':
            L.end_pole_drag(context, cancel=True)
            return {'FINISHED'}
        return {'RUNNING_MODAL'}


# Ctrl+Scroll is the count knob and Shift+Scroll the offset knob, the same split Contours uses. What
# each drives depends on the preview: crosses and twist for a bridge or loft, solution and corner
# offset for a grid fill, steps for an offset. With nothing previewed, the fill just committed is
# re-run with the changed value instead, collapsing onto one undo step so its redo panel stays live.

def refill_with(context : Context, last, **changes) -> bool:
    props = { name: getattr(last, name) for name in PATCH_SETTING_NAMES }
    props.update(changes)
    bpy.ops.ed.undo()
    return bpy.ops.retopoflow.legacy_patches_fill('EXEC_DEFAULT', True, **props) == {'FINISHED'}

def last_fill(context : Context):
    ops = context.window_manager.operators
    last = ops[-1] if ops else None
    return last if last is not None and last.name == RFOperator_LegacyPatches_Fill.bl_label else None


def patches_redo_owns_scroll(context : Context) -> bool:
    ''' Whether a standalone Ctrl or Shift+Scroll belongs to Patches. Only where F did, and only while
    a Patches fill is the operator a redo would re-run: everywhere else the wheel is the viewport's. '''
    return fill_patches_owns_f(context) and last_fill(context) is not None


class LegacyPatches_ScrollHotkey:
    ''' The standalone half of a scroll knob. Its keymap item sits in the Mesh keymap, in front of the
    viewport's own Ctrl/Shift+Wheel pan, so it hands the event straight back whenever there is no fill
    of ours to re-run. The tool keymap's items carry no flag and never ask. '''

    hotkey: bpy.props.BoolProperty(
        name='From Hotkey',
        default=False,
        options={'HIDDEN', 'SKIP_SAVE'},
    )

    def invoke(self, context : Context, event : Event) -> set[str]:
        if self.hotkey and not patches_redo_owns_scroll(context):
            return { 'PASS_THROUGH' }
        return self.execute(context)


def scroll_count(context : Context, sign : int):
    L = LegacyPatches_Logic
    if L.adjust_count(context, sign): return
    last = last_fill(context)
    if last is None: return
    was_bridge, was_grid, _, was_offset, was_quad = L.filled_flags
    if was_bridge:
        refill_with(context, last, span_insert_mode='FIXED', crosses=max(0, L.filled_loops + sign))    # an explicit count stops deriving one
    elif was_grid:
        refill_with(context, last, solution=(last.solution - 1 + sign) % L.filled_solutions + 1)
    elif was_quad:
        refill_with(context, last, crosses=max(0, last.crosses + sign))
    elif was_offset:
        refill_with(context, last, steps=max(1, last.steps + sign))   # a step normally leaves its next step previewed, so this only runs when that was refused

def scroll_offset(context : Context, sign : int, *, allow_toporotate : bool = True):
    L = LegacyPatches_Logic
    if L.adjust_offset(context, sign): return
    last = last_fill(context)
    if last is not None:
        _, was_grid, was_loft, _, _ = L.filled_flags
        if was_grid or was_loft:
            which = 'offset' if was_grid else 'twist'
            refill_with(context, last, **{which: getattr(last, which) + sign})
            return
        if L.filled_free_step:
            refill_with(context, last, step_scale=L.scaled_step(last.step_scale, sign))
            return
    # nothing of ours to turn: topo-rotate the selection, when that can actually happen (it needs
    # selected faces with one closed perimeter, and raises or reports otherwise)
    if not allow_toporotate: return
    if not bpy.ops.retopoflow.toporotate.poll(): return
    bm, _ = get_bmesh_emesh(context)
    bmfs = bmops.get_all_selected_bmfaces(bm)
    if not bmfs or not get_perimeter_bmedges(bmfs): return
    offset = sign
    ops = context.window_manager.operators
    last = ops[-1] if ops else None
    if last is not None and last.name == RFOperator_TopoRotate.bl_label:
        offset = last.offset + sign          # consecutive scrolls collapse onto one undo step
        bpy.ops.ed.undo()
    try:
        bpy.ops.retopoflow.toporotate('EXEC_DEFAULT', True, offset=offset)
    except RuntimeError:
        pass


class RFOperator_LegacyPatches_CountDecrease(LegacyPatches_ScrollHotkey, RFOperator_Execute):
    bl_idname : str = 'retopoflow.legacy_patches_count_decrease'
    bl_label : str = 'Decrease Count'
    bl_description : str = 'Fill with one fewer segment across'
    bl_options : BL_OPTIONS = { 'INTERNAL' }

    # only this half of the pair is labeled, so the status bar shows one "Adjust Count" entry. The
    # arrows do the same job with one hand, which is what holding F leaves you.
    rf_keymaps : RFKeyMaps = [
        ( bl_idname, { 'type': 'WHEELDOWNMOUSE', 'value': 'PRESS', 'ctrl': 1 },
          {'km_context': 'init', 'km_label': 'Adjust Count',
           'km_extra_icons': ['EVENT_DOWN_ARROW', 'EVENT_UP_ARROW']} ),
        ( bl_idname, { 'type': 'DOWN_ARROW', 'value': 'PRESS', 'repeat': True }, None ),
    ]

    def execute(self, context : Context) -> set[str]:
        scroll_count(context, -1)
        context.area.tag_redraw()
        return { 'FINISHED' }


class RFOperator_LegacyPatches_CountIncrease(LegacyPatches_ScrollHotkey, RFOperator_Execute):
    bl_idname : str = 'retopoflow.legacy_patches_count_increase'
    bl_label : str = 'Increase Count'
    bl_description : str = 'Fill with one more segment across'
    bl_options : BL_OPTIONS = { 'INTERNAL' }

    rf_keymaps : RFKeyMaps = [
        ( bl_idname, { 'type': 'WHEELUPMOUSE', 'value': 'PRESS', 'ctrl': 1 }, None ),
        ( bl_idname, { 'type': 'UP_ARROW', 'value': 'PRESS', 'repeat': True }, None ),
    ]

    def execute(self, context : Context) -> set[str]:
        scroll_count(context, +1)
        context.area.tag_redraw()
        return { 'FINISHED' }


class RFOperator_LegacyPatches_OffsetDecrease(LegacyPatches_ScrollHotkey, RFOperator_Execute):
    bl_idname : str = 'retopoflow.legacy_patches_offset_decrease'
    bl_label : str = 'Decrease Offset'
    bl_description : str = ('Rotate the loft pairing or grid fill corners one vertex back, shorten a stepped row '
                            'that extrudes, or topo-rotate the selection')
    bl_options : BL_OPTIONS = { 'INTERNAL' }

    rf_keymaps : RFKeyMaps = [
        ( bl_idname, { 'type': 'WHEELDOWNMOUSE', 'value': 'PRESS', 'shift': 1 }, {'km_context': 'init', 'km_label': 'Offset / Distance'} ),
    ]

    def execute(self, context : Context) -> set[str]:
        scroll_offset(context, -1, allow_toporotate=not self.hotkey)
        context.area.tag_redraw()
        return { 'FINISHED' }


class RFOperator_LegacyPatches_OffsetIncrease(LegacyPatches_ScrollHotkey, RFOperator_Execute):
    bl_idname : str = 'retopoflow.legacy_patches_offset_increase'
    bl_label : str = 'Increase Offset'
    bl_description : str = ('Rotate the loft pairing or grid fill corners one vertex forward, lengthen a stepped row '
                            'that extrudes, or topo-rotate the selection')
    bl_options : BL_OPTIONS = { 'INTERNAL' }

    rf_keymaps : RFKeyMaps = [
        ( bl_idname, { 'type': 'WHEELUPMOUSE', 'value': 'PRESS', 'shift': 1 }, None ),
    ]

    def execute(self, context : Context) -> set[str]:
        scroll_offset(context, +1, allow_toporotate=not self.hotkey)
        context.area.tag_redraw()
        return { 'FINISHED' }


class RFOperator_LegacyPatches_ClearCorners(RFOperator_Execute):
    bl_idname : str = 'retopoflow.legacy_patches_clear_corners'
    bl_label : str = 'Reset Corners'
    bl_description : str = 'Forget all manually toggled corners and placed poles'
    bl_options : BL_OPTIONS = { 'INTERNAL', 'UNDO' }

    rf_keymaps : RFKeyMaps = [
        ( bl_idname, { 'type': 'ESC', 'value': 'PRESS' }, {'km_context': 'init', 'km_label': 'Clear Corners'} ),
    ]

    def execute(self, context : Context) -> set[str]:
        if not LegacyPatches_Logic.clear_corners(context): return { 'CANCELLED' }
        context.area.tag_redraw()
        return { 'FINISHED' }


PATCH_CORNER_COLOR = (1.0, 1.0, 0.0, 1.0)     # the corner control points: the pole's mark, filled yellow


class PatchCornerChainProvider(ChainProvider):
    ''' The corners of every previewed patch boundary as curve control points. One chain per loop or
    string, its knots exactly at the corners, every arm hidden: a hidden Vector arm points at the next
    control point, so dragging a corner reshapes the two sides that meet there and nothing else. '''

    def collect(self, context : Context, bm : BMesh) -> list[ChainSpec] | None:
        L = LegacyPatches_Logic
        L.update(context)           # the corners are a product of the patch rebuild
        if not L.corner_chains: return None
        nverts = len(bm.verts)
        specs = []
        for indices, corners, cyclic in L.corner_chains:
            if len(indices) < 3 or max(indices) >= nverts: continue
            cos = [ bm.verts[i].co.copy() for i in indices ]
            n = len(cos)
            lens = [ (cos[(k + 1) % n] - cos[k]).length for k in range(n if cyclic else n - 1) ]
            avg_len = (sum(lens) / len(lens)) if lens else 1.0

            def current_points(bm : BMesh, _indices : tuple = tuple(indices)) -> list[Vector] | None:
                if max(_indices) >= len(bm.verts): return None
                return [ bm.verts[i].co.copy() for i in _indices ]

            specs.append(ChainSpec(
                points=cos,
                cyclic=cyclic,
                cache_key=('patch', *indices),
                deform_bmv_indices=list(indices),
                label=('', 0),              # the patch preview already labels the sides
                min_spline_points=3,
                coupled=True,
                avg_len=avg_len,
                current_points=current_points,
                forced_sharp_indices=corners,
                knots_only_forced=True,
                hide_arms=True,
                knot_color=PATCH_CORNER_COLOR,
            ))
        return specs or None


class CurveHandlesGate(ChainProvider):
    ''' A provider that only answers while the tool's Curve Handles setting is on. '''
    def __init__(self, provider : ChainProvider):
        self.provider = provider

    def collect(self, context : Context, bm : BMesh) -> list[ChainSpec] | None:
        tool = context.workspace.tools.from_space_view3d_mode('EDIT_MESH', create=False)
        if not tool or not getattr(tool.operator_properties(MAIN_OP_IDNAME), 'show_curve_handles', False): return None
        return self.provider.collect(context, bm)


# The curve handle overlay, as the logic class rather than the finished operator that
# create_curve_overlay would hand back. A tool only gets one rf_overlay slot, so the patch preview
# subclasses this instead of running alongside it.
LegacyPatches_Curve_Overlay = create_curve_overlay_logic(
    MAIN_OP_IDNAME,
    'legacy_patches_overlay',
    'Legacy Patches Overlay',
    # same providers in the same order as PolyPen, PolyStrips and Strokes, gated by Curve Handles:
    # faces win, so loop curves only appear when the selection is edges-only. The patch corners come
    # between them and are always on: a boundary selection's corners are the patch's control points
    [CurveHandlesGate(QuadStripChainProvider()), PatchCornerChainProvider(), CurveHandlesGate(LoopStripChainProvider(only_boundary=True))],
)


class RFOperator_LegacyPatches_Overlay(LegacyPatches_Curve_Overlay, RFOperator):
    ''' The patch preview and the shared curve handle overlay in one modal. '''
    bl_description : str = 'Previews the patches that Fill will create, and the curve handles of the selection'

    # The Ctrl modal only reads the mouse, the same reason it carries rf_patches_passive. Without
    # this the curve rebuild treats it as a foreign op and the handles blink out while Ctrl is held.
    ignore_modal_bl_idnames = LegacyPatches_Curve_Overlay.ignore_modal_bl_idnames | {
        internal_bl_idname(RFOperator_LegacyPatches_Draw.bl_idname),
    }

    def is_done(self):
        RFCore = RFGlobals.RFCore_None
        return RFCore.selected_RFTool_idname != RFTool_LegacyPatches.bl_idname if RFCore else True

    def _curve_handles_enabled(self, context : Context) -> bool:
        return True     # the corner control points are always on; CurveHandlesGate gates the other providers

    pole_hovered : bool = False

    def init(self, context : Context, event : Event):
        super().init(context, event)
        self.pole_hovered = False
        LegacyPatches_Logic.reset_session()
        LegacyPatches_Logic.mouse = (event.mouse_x, event.mouse_y)    # so a wire run can step toward the cursor before it moves

    def update(self, context : Context, event : Event) -> set[str]:
        result = super().update(context, event)    # curve handle hover tracking and cursor
        if result != {'PASS_THROUGH'}: return result    # already covers the tool having changed
        redraw = LegacyPatches_Logic.track_ctrl(context, event)    # every event carries the modifier state
        if event.type in {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}:
            if LegacyPatches_Logic.track_mouse(context, event): redraw = True
            # the pole handle takes the hand, as a curve control point does; the curve overlay above keeps
            # its own hand while one of its handles is hovered
            over_pole = LegacyPatches_Logic.pick_pole_handle(context) is not None
            if over_pole:
                Cursors.set('hand')
            elif self.pole_hovered and not getattr(self, 'hovering', False):
                Cursors.restore()
            if over_pole != self.pole_hovered:
                self.pole_hovered = over_pole
                redraw = True
        if redraw and context.area:
            context.area.tag_redraw()    # passing an event through does not redraw on its own
        return {'PASS_THROUGH'}

    corner_chains_seen : list = []

    def draw_postpixel_overlay(self):
        if not self.is_done():
            context = bpy.context
            L = LegacyPatches_Logic
            L.update(context)
            # the curve overlay only re-collects its chains when the mesh changes; Split Angle moves the corner
            # control points without touching it, so a change in them has to ask for the rebuild
            if L.corner_chains != self.corner_chains_seen:
                self.corner_chains_seen = L.corner_chains
                type(self).depsgraph_version = -42
            L.draw(context)
        # curve handles, no-ops while show_curve_handles is off; after the preview so the corner control
        # points sit on top of its face colour rather than under it
        super().draw_postpixel_overlay()

# AutoSave skips saving while a modal operator is top-most unless it is a known overlay (keyed by label)
overlay_names.add(RFOperator_LegacyPatches_Overlay.bl_label)


RFOperator_LegacyPatches_Edit = create_curve_edit_operator(
    'RFOperator_LegacyPatches_CurveEdit',
    'legacy_patches_edit',
    'Edit Patches Curve',
    'Drag curve control handles to reshape a selected quad strip or edge loop',
    get_overlay=lambda: RFTool_LegacyPatches.rf_overlay,
)

RFOperator_LegacyPatches_ToggleHandleType = create_curve_toggle_handle_type_operator(
    'legacy_patches_toggle_handle_type',
    'Toggle Curve Handle Type',
    'Cycle the hovered curve control point between Aligned, Vector, and Automatic',
    get_overlay=lambda: RFTool_LegacyPatches.rf_overlay,
)


def draw_patches_props(layout : UILayout, props, *, header : bool, redo : bool = False):
    L = LegacyPatches_Logic
    has_bridge, has_grid, has_loft, has_offset, has_quad = (
        L.filled_flags if redo else (L.has_bridge, L.has_grid, L.has_loft, L.has_offset, L.has_quad))
    has_solves = len(LegacyPatches_Logic.solve_items(redo=redo)) > 1
    has_options = has_quad or has_offset or has_grid or has_loft or has_solves

    if redo and has_solves:
        layout.prop(props, 'solve', text='Type')

    if not header:
        layout = layout.column()
        layout.use_property_split = True
        layout.use_property_decorate = False
    if header:
        row = layout.row(align=True)
        row.prop(props, 'span_insert_mode', text='')
        if props.span_insert_mode == 'LENGTH':
            row.prop(props, 'span_length', text='')
        elif props.span_insert_mode == 'FIXED':
            row.prop(props, 'crosses', text='')
    else:
        if not redo or has_bridge:
            layout.prop(props, 'span_insert_mode', text='Method')
            if props.span_insert_mode == 'LENGTH':
                layout.prop(props, 'span_length', text='Distance')
            elif props.span_insert_mode == 'FIXED':
                layout.prop(props, 'crosses', text='Count')
    layout.prop(props, 'split_angle', text='Split Angle')
    if not redo or L.filled_smoothing or has_bridge:
        row = layout.row()
        row.enabled = not (has_bridge and props.span_insert_mode == 'FIXED' and props.crosses == 0)
        row.prop(props, 'smooth')
    if has_options:
        if header:
            layout.separator(type='LINE')
        elif not redo:
            layout.separator()
        if not redo and has_solves:
            layout.prop(props, 'solve', text='Type')
        if has_grid:
            layout.prop(props, 'solution', text='Solution')
            # a fill with one placement has no Offset to turn: the live panels leave the knob out, the redo panel
            # greys it so its rows do not jump as Type and Solution change
            offsets = L.filled_offsets if redo else L.offsets
            if redo:
                row = layout.row()
                row.enabled = offsets > 1
                row.prop(props, 'offset', text='Offset')
            elif offsets > 1:
                layout.prop(props, 'offset', text='Offset')
        if has_quad:
            layout.prop(props, 'crosses', text='Cuts')
        if has_offset:
            layout.prop(props, 'steps')
        if (L.filled_free_step if redo else L.has_free_step):
            layout.prop(props, 'step_scale')
        if has_loft:
            layout.prop(props, 'twist')
        if not header and not redo:
            layout.separator()

    if not redo and (L.has_manual_corners or L.pole_pos):
        layout.operator(RFOperator_LegacyPatches_ClearCorners.bl_idname, icon='X')


class RFTool_LegacyPatches(RFTool_Base):
    bl_idname : str = 'retopoflow.legacy_patches'
    bl_label : str = 'Patches'
    bl_description : str = 'Fill holes bounded by selected boundary edge strips'
    bl_icon : str = get_path_to_blender_icon('patches')
    bl_widget : None = None

    rf_operator_idname : str | None = MAIN_OP_IDNAME
    rf_overlay : type[RFOverlay_Base] | None = RFOperator_LegacyPatches_Overlay

    props = None  # needed to reset properties

    # set while F is held from another tool: a look at a preview, not a tool switch, so the select mode is left alone
    quick_switch : bool = False

    bl_keymap : BLKeyMaps = chain_rf_keymaps(
        RFOperator_LegacyPatches,
        RFOperator_LegacyPatches_Draw,
        RFOperator_LegacyPatches_Fill,
        RFOperator_LegacyPatches_CountDecrease,
        RFOperator_LegacyPatches_CountIncrease,
        RFOperator_LegacyPatches_OffsetDecrease,
        RFOperator_LegacyPatches_OffsetIncrease,
        RFOperator_LegacyPatches_ClearCorners,
        # before Translate: these LMB PRESS operators only claim the event while their handle is hovered
        RFOperator_LegacyPatches_DragPole,
        RFOperator_LegacyPatches_Edit,
        RFOperator_LegacyPatches_ToggleHandleType,
        RFOperator_ClickSelect,
        RFOperator_Translate,
        RFOperator_TopoRotate,
        RFOperator_Relax_QuickSwitch,
        RFOperator_Tweak_QuickSwitch,
    )

    @staticmethod
    def draw_settings(context : Context, layout : UILayout, tool : WorkSpaceTool):
        props = tool.operator_properties(RFOperator_LegacyPatches.bl_idname)
        RFTool_LegacyPatches.props = props

        if context.region.type == 'TOOL_HEADER':
            draw_patches_props(layout, props, header=True)
            draw_tool_settings(context, layout, tool_props=props)
        else:
            header, panel = layout.panel(idname='legacy_patches_panel', default_closed=False)
            header.label(text="Insert")
            if panel:
                draw_patches_props(panel, props, header=False)

            draw_tool_panels(context, layout)

    @classmethod
    def activate(cls, context : Context):
        prefs = RF_Prefs.get_prefs(context)
        cls.resetter = Resetter('LegacyPatches')
        if prefs.setup_selection_mode and not cls.quick_switch:
            cls.resetter['context.tool_settings.mesh_select_mode'] = [True, True, False]    # v3 Patches worked on edge selections
        LegacyPatches_Logic.reset_session()

    @classmethod
    def deactivate(cls, context : Context):
        LegacyPatches_Logic.clear_corners(context)    # don't leave the corner-override layer in the user's mesh
        LegacyPatches_Logic.reset_session()
        if cls.resetter:
            cls.resetter.reset()


@execute_operator('switch_to_legacy_patches', 'RetopoFlow: Switch to Patches', fn_poll=poll_retopoflow)
def switch_rftool(context : Context):
    RFTool_LegacyPatches.activate_tool(context)


Fill_Hotkey = hotkey_operator(RFOperator_LegacyPatches_Fill)
Scroll_Hotkeys = { op: hotkey_operator(op) for op in (
    RFOperator_LegacyPatches_CountDecrease, RFOperator_LegacyPatches_CountIncrease,
    RFOperator_LegacyPatches_OffsetDecrease, RFOperator_LegacyPatches_OffsetIncrease,
) }

# F outside a Patches tool keymap: addon items in the Mesh keymap, which Blender checks before its
# own F. Both items stay put whatever the preference says; each hands the key back when it is not
# theirs, so it falls through to Blender's own F as if these were never here.
keymaps = []

def register():
    keyconfigs = bpy.context.window_manager.keyconfigs.addon
    if not keyconfigs: return
    km = keyconfigs.keymaps.new(name='Mesh')
    kmi = km.keymap_items.new(Fill_Hotkey.bl_idname, 'F', 'PRESS', ctrl=False, shift=False, alt=False)
    keymaps.append((km, kmi))
    # Blender puts Fill on Alt+F, but with F taken there is nowhere else for New Edge/Face to go
    kmi = km.keymap_items.new(RFOperator_LegacyPatches_EdgeFaceAdd.bl_idname, 'F', 'PRESS', ctrl=False, shift=False, alt=True)
    keymaps.append((km, kmi))
    for op, wheel, modifier in (
        (RFOperator_LegacyPatches_CountDecrease,  'WHEELDOWNMOUSE', 'ctrl'),
        (RFOperator_LegacyPatches_CountIncrease,  'WHEELUPMOUSE',   'ctrl'),
        (RFOperator_LegacyPatches_OffsetDecrease, 'WHEELDOWNMOUSE', 'shift'),
        (RFOperator_LegacyPatches_OffsetIncrease, 'WHEELUPMOUSE',   'shift'),
    ):
        kmi = km.keymap_items.new(Scroll_Hotkeys[op].bl_idname, wheel, 'PRESS', **{ modifier: True })
        keymaps.append((km, kmi))

def unregister():
    for km, kmi in keymaps:
        km.keymap_items.remove(kmi)
    keymaps.clear()
