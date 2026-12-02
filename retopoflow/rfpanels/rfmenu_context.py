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
from bpy.types import Menu
from ..preferences import RF_Prefs


class RF_MT_ContextMenu(Menu):
    bl_idname = 'RF_MT_ContextMenu'
    bl_label = 'Retopoflow'

    def draw(self, context):
        layout = self.layout
        layout.operator_context = 'INVOKE_REGION_WIN' # So ops below can seed defaults from RF's scene settings
        layout.operator("retopoflow.legacy_patches_fill", text="Auto Fill")
        layout.operator("retopoflow.relax_selected", text="Relax")
        layout.operator("retopoflow.space_evenly", text="Even")
        layout.operator("retopoflow.twist_loop", text="Twist Loops")
        layout.operator("retopoflow.fit_to_curve", text="Fit to Curve")
        layout.operator("retopoflow.edit_as_curve", text="Edit as Curve")
        layout.operator("retopoflow.toporotate", text="Rotate Topology")
        layout.operator("retopoflow.insert_diamond_junction", text="Diamond Bevel")
        layout.operator("retopoflow.adjust_segment_count", text="Adjust Loop Count")


def draw_context_menu_top(self, context):
    if RF_Prefs.get_prefs(context).context_menu_position != 'TOP': return
    self.layout.menu(RF_MT_ContextMenu.bl_idname)
    self.layout.separator()


def draw_context_menu_bottom(self, context):
    if RF_Prefs.get_prefs(context).context_menu_position != 'BOTTOM': return
    self.layout.separator()
    self.layout.menu(RF_MT_ContextMenu.bl_idname)


def register():
    bpy.utils.register_class(RF_MT_ContextMenu)
    bpy.types.VIEW3D_MT_edit_mesh_context_menu.prepend(draw_context_menu_top)
    bpy.types.VIEW3D_MT_edit_mesh_context_menu.append(draw_context_menu_bottom)


def unregister():
    bpy.types.VIEW3D_MT_edit_mesh_context_menu.remove(draw_context_menu_top)
    bpy.types.VIEW3D_MT_edit_mesh_context_menu.remove(draw_context_menu_bottom)
    bpy.utils.unregister_class(RF_MT_ContextMenu)
