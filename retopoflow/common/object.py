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
from bpy.types import Context, MirrorModifier
from mathutils import Matrix
from collections.abc import Iterator


def clear_transforms(obj):
    obj.location = [0, 0, 0]
    obj.rotation_axis_angle = [0, 0, 0, 0]
    obj.rotation_euler = [0, 0, 0]
    obj.rotation_quaternion = [0, 0, 0, 0]
    obj.scale = [1, 1, 1]


def iter_mirror_modifiers(obj : bpy.types.Object|None) -> Iterator[MirrorModifier]:
    ''' The mirror modifiers that are visible and have an axis enabled, and are in the same space
        as the first one. A second modifier with a different mirror obj is ignored. '''
    if not obj: return
    space = None
    for mod in obj.modifiers:
        if mod.type != 'MIRROR': continue
        if not mod.show_viewport: continue
        if not any(mod.use_axis): continue
        mod_space = mod.mirror_object or obj
        if space is None: space = mod_space
        if mod_space != space: continue
        yield mod             # pyright: ignore [reportReturnType]

def mirror_threshold(context: Context) -> float|None:
    ''' The largest merge threshold of the respected Mirror modifiers, or None without one. '''
    return max((mod.merge_threshold for mod in iter_mirror_modifiers(context.edit_object)), default=None)

def mirror_space_object(context: Context) -> bpy.types.Object:
    ''' The object whose local axis planes are the mirror planes. '''
    mod = next(iter_mirror_modifiers(context.edit_object), None)
    return (mod.mirror_object if mod else None) or context.edit_object

def mirror_matrices(context: Context) -> tuple[Matrix, Matrix]:
    ''' Matrices from edit-object local space to mirror space and back.
    Mirror tests compare mirror-space coordinates against 0. '''
    obj = context.edit_object
    space = mirror_space_object(context)
    if space == obj: return Matrix.Identity(4), Matrix.Identity(4)
    to_mirror = space.matrix_world.inverted_safe() @ obj.matrix_world
    return to_mirror, to_mirror.inverted_safe()

def mirror_settings(context: Context) -> tuple[set[str], float, bool]:
    ''' The clipping Mirror modifiers' (axes, merge threshold, clip) for the edit object. '''
    # Compare the threshold against mirror-space coordinates as is, like Blender does.
    axes, threshold, clip = set(), 0.0, False
    for mod in iter_mirror_modifiers(context.edit_object):
        if not mod.use_clip: continue
        if mod.use_axis[0]: axes.add('x')
        if mod.use_axis[1]: axes.add('y')
        if mod.use_axis[2]: axes.add('z')
        threshold = max(threshold, mod.merge_threshold)
        clip = True
    return axes, threshold, clip

def has_mirror_x(context:Context) -> bool:
    return any(mod.use_axis[0] for mod in iter_mirror_modifiers(context.edit_object))   # pyright: ignore [reportIndexIssue]
def has_mirror_y(context:Context) -> bool:
    return any(mod.use_axis[1] for mod in iter_mirror_modifiers(context.edit_object))   # pyright: ignore [reportIndexIssue]
def has_mirror_z(context:Context) -> bool:
    return any(mod.use_axis[2] for mod in iter_mirror_modifiers(context.edit_object))   # pyright: ignore [reportIndexIssue]
