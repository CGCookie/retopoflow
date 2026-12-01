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
from ..preferences import RF_Prefs
from ..common.interface import draw_expandable_enum

MASKING_PROP_NAMES = (
    'mask_boundary',
    'mask_angle', 'mask_angle_threshold',
    'mask_seams', 'mask_sharps', 'mask_creases', 'mask_bevel_weights',
    'include_corners', 'include_pinned',
)

def seed_masking_props(context, props):
    ''' Copy the scene's masking settings onto an operator's matching props.
    Call from invoke() while RF is running so each fresh run starts from the sidebar settings. '''
    scene_props = context.scene.retopoflow
    for name in MASKING_PROP_NAMES:
        setattr(props, name, getattr(scene_props, name))


def draw_pinning_options(context, layout):
    prefs = RF_Prefs.get_prefs(context)
    props = context.scene.retopoflow

    layout.use_property_split = True
    layout.use_property_decorate = False
    draw_expandable_enum(context, layout, props, 'mask_angle', text='Sharp Angles')
    row = layout.row()
    row.enabled = props.mask_angle != 'INCLUDE'
    row.prop(props, 'mask_angle_threshold', text='Threshold')
    draw_expandable_enum(context, layout, props, 'mask_creases', text='Creases')
    draw_expandable_enum(context, layout, props, 'mask_bevel_weights', text='Bevels')
    draw_expandable_enum(context, layout, props, 'mask_seams', text='Seams')
    draw_expandable_enum(context, layout, props, 'mask_sharps', text='Sharps')

    layout.row(heading='Include').prop(props, 'include_all_islands')
    layout.prop(props, 'include_corners')
    layout.prop(props, 'include_occluded')
    if prefs.setup_pinning:
        layout.prop(props, 'include_pinned')

    if prefs.setup_pinning:
        layout.separator()
        row = layout.row()
        row.operator('retopoflow.pinverts', text='Pin', icon='PINNED')
        row.operator('retopoflow.unpinverts', text='Unpin', icon='UNPINNED')


class RFMenu_PT_Pinning(bpy.types.Panel):
    bl_label = "Pinning"
    bl_idname = "RF_PT_Pinning"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'HEADER'

    def draw(self, context):
        draw_pinning_options(context, self.layout)


def draw_masking_options(context, layout):
    props = context.scene.retopoflow

    layout.use_property_split = True
    layout.use_property_decorate = False

    draw_expandable_enum(context, layout, props, 'mask_selected', text='Selected')
    draw_expandable_enum(context, layout, props, 'mask_boundary', text='Boundary')
    # layout.prop(props, 'mask_symmetry', text="Symmetry")  # TODO: Implement
    draw_pinning_options(context, layout)

def draw_masking_panel(context, layout):
    header, panel = layout.panel(idname='masking_panel', default_closed=True)
    # outside the brush tools these settings only affect Tweak and Relax, so say so
    tool = context.workspace.tools.from_space_view3d_mode('EDIT_MESH', create=False)
    is_brush_tool = tool and tool.idname in {'retopoflow.tweak', 'retopoflow.relax'}
    header.label(text="Masking" if is_brush_tool else "Brush Masking")
    # pin/unpin only in the header while collapsed; the open panel has its own pair
    if not panel and RF_Prefs.get_prefs(context).setup_pinning:
        sub = header.row(align=True)
        sub.alignment = 'RIGHT'
        sub.operator('retopoflow.pinverts', text='', icon='PINNED')
        sub.operator('retopoflow.unpinverts', text='', icon='UNPINNED')
    if panel:
        draw_masking_options(context, panel)

class RFMenu_PT_Masking(bpy.types.Panel):
    bl_label = "Masking"
    bl_idname = "RF_PT_Masking"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'HEADER'

    def draw(self, context):
        draw_masking_options(context, self.layout)


def register():
    bpy.utils.register_class(RFMenu_PT_Masking)
    bpy.utils.register_class(RFMenu_PT_Pinning)

def unregister():
    bpy.utils.unregister_class(RFMenu_PT_Masking)
    bpy.utils.unregister_class(RFMenu_PT_Pinning)