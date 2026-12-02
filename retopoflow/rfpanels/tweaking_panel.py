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
from bpy.types import Context, UILayout
from typing import cast
from ..preferences import RF_Prefs
from ..common.interface import draw_section_header
from ..common.icons import Icon
from ..rftool_base import RFTool_Base
from ..rfoperators.transform import translate_uses_native


def _active_rftool(context):
    tool = context.workspace.tools.from_space_view3d_mode('EDIT_MESH', create=False)
    if not tool or 'retopoflow' not in tool.idname: return None, None

    # get RFTool_Base class corresponding to Blender WorkSpaceTool
    # NOTE: tool.idname might not match an operator, so using rf_operator_idname
    rftool = RFTool_Base.get_rftool_by_workspacetool(tool)
    if not rftool or not rftool.rf_operator_idname: return None, None

    try:
        # WorkSpaceTool.operator_properties throws a RunTime Exception if
        # the specified tool does not have any properties (2026.06.28)
        tool_props = tool.operator_properties(rftool.rf_operator_idname)
    except Exception as _exception:
        tool_props = None
    return rftool, tool_props


def draw_active_tool_options(context, layout):
    if context.space_data.type == 'PREFERENCES': return

    rftool, tool_props = _active_rftool(context)
    if not tool_props: return

    loops = hasattr(tool_props, 'select_loops')
    if loops:
        col = layout.column()
        draw_section_header(context, col, tool_props.bl_rna.name)
        col.prop(tool_props, 'select_loops', text='Loops Mode') # icon_value=Icon.LOOP.icon_id
        col.separator()


def draw_tweak_brush_options(context : Context, layout : UILayout):
    # Lets quick-switch users adjust the Tweak brush without leaving the tool they are in.
    if context.area.type == 'PREFERENCES': return

    from ..rftool_tweak.tweak import draw_tweak_options
    ws = context.workspace
    # The active tool reference is just a handy RNA pointer to draw the properties against;
    # the values themselves live in Tweak_Brush_Modes and RFBrush_Tweak, which is what makes
    # them reachable from here at all (a tool reference only stores its own tool's settings).
    tool = ws.tools.from_space_view3d_mode('EDIT_MESH', create=False) if ws else None
    if not tool or tool.idname == 'retopoflow.tweak': return
    props = tool.operator_properties('retopoflow.tweak')
    if not props: return

    header, panel = layout.panel(idname='RF_tweak_brush', default_closed=True)
    header.label(text='Tweak Brush')
    if panel:
        draw_tweak_options(context, panel, props)


def draw_tweaking_options(context : Context, layout : UILayout):
    if not context.space_data: return

    props = RF_Prefs.get_prefs(context)

    layout.use_property_split = True
    layout.use_property_decorate = False


    draw_active_tool_options(context, layout)

    if context.area.type != 'PREFERENCES':
        header, panel = layout.panel(idname='RF_transform', default_closed=False)
        header.label(text='Transform')
        if panel:
            panel.row(heading='Auto Merge').prop(context.scene.tool_settings, 'use_mesh_automerge', text='Enable', toggle=False)
            col = panel.column()
            col.enabled = context.scene.tool_settings.use_mesh_automerge
            if translate_uses_native(context):
                col.prop(context.scene.tool_settings, 'double_threshold', text='Threshold')
            else:
                col.prop(context.scene.retopoflow, 'automerge_distance', text='Grab')
                col.prop(context.scene.tool_settings, 'double_threshold', text='Other')

    _, tool_props = _active_rftool(context)
    if context.area.type != 'PREFERENCES' and hasattr(tool_props, 'show_curve_handles'):
        header, panel = layout.panel(idname='RF_curve_handles', default_closed=False)
        curve_props = context.scene.retopoflow.curve_handles
        header.use_property_split = False
        header.prop(tool_props, 'show_curve_handles', text='Curve Handles', toggle=False) # icon='IPO_BEZIER',
        if panel:
            sub = panel.column()
            sub.enabled = tool_props.show_curve_handles
            sub.prop(curve_props, 'curve_handle_density', text='Density')
            sub.prop(curve_props, 'curve_corner_angle')

    # Selection is the only section in the preferences, so skip the subpanel there
    if context.area.type == 'PREFERENCES':
        panel = layout
    else:
        header, panel = layout.panel(idname='RF_selection', default_closed=True)
        header.label(text='Selection')
    if panel:
        col = panel.column()
        col.prop(props, 'tweaking_distance', text='Distance')
        row = col.row(heading='Auto Select')
        row.prop(props, 'tweaking_move_hovered_mouse', text='Mouse')
        col.prop(props, 'tweaking_move_hovered_keyboard', text='Keyboard')
        row = col.row(heading='Drag Fallback')
        row.enabled = props.tweaking_move_hovered_mouse
        row.prop(props, 'tweaking_drag_select', text='Selection Tool')


    draw_tweak_brush_options(context, layout)


def draw_tweaking_panel(context : Context, layout : UILayout):
    header, panel = layout.panel(idname='tweak_panel_common', default_closed=True)
    header.label(text="Tweaking")
    # toggles only in the header while collapsed; the open panel draws them itself
    if not panel:
        _, tool_props = _active_rftool(context)
        loops = hasattr(tool_props, 'select_loops')
        curves = hasattr(tool_props, 'show_curve_handles')
        if loops or curves:
            sub = header.row(align=True)
            sub.alignment = 'RIGHT'
            if loops: sub.prop(tool_props, 'select_loops', text='', toggle=True, icon_value=Icon.LOOP.icon_id)
            if curves: sub.prop(tool_props, 'show_curve_handles', text='', toggle=True, icon='IPO_BEZIER')
    if panel:
        draw_tweaking_options(context, panel)


def draw_tweaking_popover(context: Context, layout: UILayout, tool_props):
    loops = hasattr(tool_props, 'select_loops')
    curves = hasattr(tool_props, 'show_curve_handles')
    row = layout.row(align=True)
    if loops: row.prop(tool_props, 'select_loops', text='', toggle=True, icon_value=Icon.LOOP.icon_id)
    if curves: row.prop(tool_props, 'show_curve_handles', toggle=True, text='', icon='IPO_BEZIER')
    row.popover('RF_PT_TweakCommon')


class RFMenu_PT_TweakCommon(bpy.types.Panel):
    bl_label = "Tweaking"
    bl_idname = "RF_PT_TweakCommon"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'HEADER'
    bl_ui_units_x = 12

    def draw(self, context : Context):
        draw_tweaking_options(context, self.layout)


def register():
    bpy.utils.register_class(RFMenu_PT_TweakCommon)

def unregister():
    bpy.utils.unregister_class(RFMenu_PT_TweakCommon)
