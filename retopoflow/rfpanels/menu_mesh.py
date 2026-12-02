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


def draw_paint_vertex_menu_items(self, context):
    self.layout.separator()
    self.layout.operator("retopoflow.segment_mesh")


def draw_vertex_menu_items(self, context):
    self.layout.separator()
    self.layout.operator("retopoflow.space_evenly")
    self.layout.operator("retopoflow.relax_selected")


def draw_edge_menu_items(self, context):
    self.layout.separator()
    self.layout.operator("retopoflow.insert_diamond_junction")
    self.layout.operator_context = 'INVOKE_REGION_WIN'
    self.layout.operator("retopoflow.twist_loop")
    self.layout.operator("retopoflow.fit_to_curve")
    self.layout.operator("retopoflow.edit_as_curve")
    # the fill reads the cursor in invoke(), so it must not run under EXEC either
    self.layout.operator("retopoflow.legacy_patches_fill")


def draw_face_menu_items(self, context):
    self.layout.separator()
    # Topo Rotate, Edit as Curve and Fill Patches all read state in invoke(), so they must not run under EXEC
    self.layout.operator_context = 'INVOKE_REGION_WIN'
    self.layout.operator("retopoflow.toporotate")
    self.layout.operator("retopoflow.fit_to_curve")
    self.layout.operator("retopoflow.edit_as_curve")
    self.layout.operator("retopoflow.legacy_patches_fill")
