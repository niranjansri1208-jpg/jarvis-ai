"""J.A.R.V.I.S. 2.6 — Cinematic Armor Engine: Modern OpenGL 3.3 Core GLSL PBR Renderer.

Replaces legacy fixed-function OpenGL (`glBegin`/`glEnd`) with a programmable shader pipeline:
- GLSL 330 Core Cook-Torrance Microfacet PBR shaders (`DistributionGGX`, `GeometrySmith`, `FresnelSchlick`)
- Real glTF 2.0 `pbrMetallicRoughness` material factors & embedded RGBA PNG texture uploads
- Procedural Stark Lab Studio IBL environment reflections + Fresnel metallic sheen
- Directional FBO Shadow-Map depth pass with 3x3 PCF soft shadows + ground contact occlusion
- Sweeping Nanotech transformation wave & Hologram-to-Solid PBR dissolve in fragment shader
- Cached GPU `VAO` / `VBO` / `EBO` mesh buffers (interleaved POSITION + NORMAL + TEXCOORD_0)
- Automatic `CPU_QPAINTER_FALLBACK` on shader/driver error and honest active-backend reporting
  (`GPU_GLSL_PBR_ACTIVE` ONLY after shaders compile/link AND `paintGL()` completes a real frame).
"""

from __future__ import annotations

import ctypes
import logging
import math
from dataclasses import dataclass
from typing import Any, Callable, Optional

import numpy as np
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from jarvis.core.armor_assembly import Mesh3D, PbrMaterialData

logger = logging.getLogger("jarvis.gpu_viewport")

try:
    from PySide6.QtOpenGLWidgets import QOpenGLWidget  # type: ignore
    _HAS_QT_OPENGL = True
except Exception:
    QOpenGLWidget = None  # type: ignore
    _HAS_QT_OPENGL = False

try:
    from PySide6.QtGui import QSurfaceFormat  # type: ignore
except Exception:
    QSurfaceFormat = None  # type: ignore

try:
    from OpenGL import GL as gl  # type: ignore
    _HAS_PYOPENGL = True
except Exception:
    gl = None  # type: ignore
    _HAS_PYOPENGL = False


def probe_gpu_opengl_libraries() -> tuple[bool, str]:
    """Check only whether QtOpenGLWidgets + PyOpenGL libraries are importable (not whether GPU is active)."""
    if _HAS_QT_OPENGL and _HAS_PYOPENGL:
        return True, "OPENGL_LIBS_PRESENT"
    return False, "CPU_QPAINTER_FALLBACK"


probe_gpu_opengl_support = probe_gpu_opengl_libraries


# ── Modern GLSL 330 Core Shaders ──────────────────────────────────────────────

SHADOW_VERTEX_SHADER_330 = """#version 330 core
layout(location = 0) in vec3 a_pos;
uniform mat4 u_model;
uniform mat4 u_light_vp;
void main() {
    gl_Position = u_light_vp * u_model * vec4(a_pos, 1.0);
}
"""

SHADOW_FRAGMENT_SHADER_330 = """#version 330 core
void main() {
    // Depth written automatically to shadow FBO depth attachment
}
"""

PBR_VERTEX_SHADER_330 = """#version 330 core
layout(location = 0) in vec3 a_pos;
layout(location = 1) in vec3 a_normal;
layout(location = 2) in vec2 a_uv;

uniform mat4 u_model;
uniform mat4 u_view;
uniform mat4 u_proj;
uniform mat4 u_light_vp;

out vec3 v_world_pos;
out vec3 v_world_normal;
out vec2 v_uv;
out vec4 v_light_space_pos;

void main() {
    vec4 world_p = u_model * vec4(a_pos, 1.0);
    v_world_pos = world_p.xyz;
    v_world_normal = normalize(mat3(transpose(inverse(u_model))) * a_normal);
    v_uv = a_uv;
    v_light_space_pos = u_light_vp * world_p;
    gl_Position = u_proj * u_view * world_p;
}
"""

PBR_FRAGMENT_SHADER_330 = """#version 330 core
in vec3 v_world_pos;
in vec3 v_world_normal;
in vec2 v_uv;
in vec4 v_light_space_pos;

out vec4 frag_color;

uniform vec3 u_cam_pos;
uniform vec4 u_base_color_factor;
uniform float u_metallic_factor;
uniform float u_roughness_factor;
uniform vec3 u_emissive_factor;
uniform vec3 u_holo_color;
uniform float u_solid_morph;
uniform float u_nanotech_wave_y;
uniform float u_time;
uniform float u_scan_y;
uniform int u_has_base_tex;
uniform int u_has_mr_tex;
uniform int u_has_shadow_map;

uniform sampler2D u_base_color_tex;
uniform sampler2D u_mr_tex;
uniform sampler2D u_shadow_map;

const float PI = 3.14159265359;

float DistributionGGX(vec3 N, vec3 H, float roughness) {
    float a = roughness * roughness;
    float a2 = a * a;
    float NdotH = max(dot(N, H), 0.0);
    float NdotH2 = NdotH * NdotH;
    float denom = (NdotH2 * (a2 - 1.0) + 1.0);
    return a2 / max(PI * denom * denom, 0.0001);
}

float GeometrySchlickGGX(float NdotV, float roughness) {
    float r = roughness + 1.0;
    float k = (r * r) / 8.0;
    return NdotV / max(NdotV * (1.0 - k) + k, 0.0001);
}

float GeometrySmith(vec3 N, vec3 V, vec3 L, float roughness) {
    float NdotV = max(dot(N, V), 0.0);
    float NdotL = max(dot(N, L), 0.0);
    return GeometrySchlickGGX(NdotV, roughness) * GeometrySchlickGGX(NdotL, roughness);
}

vec3 FresnelSchlickRoughness(float cosTheta, vec3 F0, float roughness) {
    return F0 + (max(vec3(1.0 - roughness), F0) - F0) * pow(clamp(1.0 - cosTheta, 0.0, 1.0), 5.0);
}

// Procedural Stark Industries Studio HDRI Environment Reflection
vec3 sampleStarkStudioEnv(vec3 R, float roughness) {
    float y = clamp(R.y, -1.0, 1.0);
    vec3 floor_col = vec3(0.03, 0.05, 0.09);
    vec3 horizon_col = vec3(0.14, 0.34, 0.48);
    vec3 zenith_col = vec3(0.24, 0.30, 0.42);
    vec3 env = y >= 0.0 ? mix(horizon_col, zenith_col, pow(y, 0.65)) : mix(horizon_col * 0.55, floor_col, pow(-y, 0.55));
    // Overhead Stark studio softbox strip reflection
    float softbox = smoothstep(0.65, 0.96, R.y) * smoothstep(0.55, 0.10, abs(R.x));
    env += vec3(1.25, 1.22, 1.18) * softbox * (1.0 - roughness * 0.65);
    // Cyan rim light reflection band
    float rim_band = pow(max(dot(normalize(R), normalize(vec3(0.75, 0.25, -0.60))), 0.0), mix(28.0, 4.0, roughness));
    env += vec3(0.22, 0.78, 1.0) * rim_band * 0.95;
    return env;
}

float computeShadow(vec4 lightSpacePos, vec3 N, vec3 L) {
    if (u_has_shadow_map == 0) {
        return 0.0;
    }
    vec3 proj = lightSpacePos.xyz / max(lightSpacePos.w, 0.0001);
    proj = proj * 0.5 + 0.5;
    if (proj.z > 1.0 || proj.x < 0.0 || proj.x > 1.0 || proj.y < 0.0 || proj.y > 1.0) {
        return 0.0;
    }
    float bias = max(0.0035 * (1.0 - dot(N, L)), 0.0012);
    float shadow = 0.0;
    vec2 texel = vec2(1.0 / 1024.0);
    for (int x = -1; x <= 1; ++x) {
        for (int y = -1; y <= 1; ++y) {
            float pcf_depth = texture(u_shadow_map, proj.xy + vec2(x, y) * texel).r;
            shadow += (proj.z - bias > pcf_depth) ? 1.0 : 0.0;
        }
    }
    return (shadow / 9.0) * 0.65;
}

void main() {
    vec3 N = normalize(v_world_normal);
    vec3 V = normalize(u_cam_pos - v_world_pos);
    vec3 R = reflect(-V, N);

    // Sample actual glTF PBR metallic-roughness textures
    vec4 base_sample = (u_has_base_tex != 0) ? texture(u_base_color_tex, v_uv) : vec4(1.0);
    vec3 albedo = u_base_color_factor.rgb * base_sample.rgb;
    float alpha = u_base_color_factor.a * base_sample.a;

    float metallic = clamp(u_metallic_factor, 0.0, 1.0);
    float roughness = clamp(u_roughness_factor, 0.06, 1.0);
    if (u_has_mr_tex != 0) {
        vec4 mr = texture(u_mr_tex, v_uv);
        roughness = clamp(roughness * mr.g, 0.06, 1.0);
        metallic = clamp(metallic * mr.b, 0.0, 1.0);
    }

    vec3 F0 = mix(vec3(0.04), albedo, metallic);

    // 3-Point Cinematic Studio Lights
    vec3 light_dirs[3];
    vec3 light_cols[3];
    light_dirs[0] = normalize(vec3(-2.4, 3.8, 3.6));
    light_cols[0] = vec3(2.8, 2.72, 2.55);   // Warm studio key light
    light_dirs[1] = normalize(vec3(2.8, 1.6, -3.2));
    light_cols[1] = vec3(0.55, 1.45, 2.05);  // Stark cyan rim light
    light_dirs[2] = normalize(vec3(1.4, -1.8, 3.0));
    light_cols[2] = vec3(0.60, 0.66, 0.78);  // Lower fill light

    float shadow = computeShadow(v_light_space_pos, N, light_dirs[0]);
    vec3 Lo = vec3(0.0);
    for (int i = 0; i < 3; ++i) {
        vec3 L = light_dirs[i];
        vec3 H = normalize(V + L);
        float NDF = DistributionGGX(N, H, roughness);
        float G = GeometrySmith(N, V, L, roughness);
        vec3 F = FresnelSchlickRoughness(max(dot(H, V), 0.0), F0, roughness);

        vec3 kS = F;
        vec3 kD = (vec3(1.0) - kS) * (1.0 - metallic);
        float NdotL = max(dot(N, L), 0.0);
        vec3 specular = (NDF * G * F) / max(4.0 * max(dot(N, V), 0.0) * NdotL, 0.001);
        float atten = (i == 0) ? (1.0 - shadow) : 1.0;
        Lo += (kD * albedo / PI + specular) * light_cols[i] * NdotL * atten;
    }

    // IBL Environment Reflection + Ground Contact Shadow AO
    vec3 F_env = FresnelSchlickRoughness(max(dot(N, V), 0.0), F0, roughness);
    vec3 env_spec = sampleStarkStudioEnv(R, roughness) * F_env;
    vec3 env_diff = sampleStarkStudioEnv(N, 0.92) * (1.0 - F_env) * (1.0 - metallic) * albedo * 0.45;
    float ground_ao = smoothstep(-1.55, -0.65, v_world_pos.y) * 0.35 + 0.65;
    vec3 pbr_color = (env_diff + env_spec + Lo) * ground_ao + u_emissive_factor;

    // Cinematic Nanotech Wave & Hologram Dissolve
    float fresnel_holo = pow(1.0 - max(dot(N, V), 0.0), 2.6);
    float scan_pulse = exp(-abs(v_world_pos.y - u_scan_y) * 14.0) * 0.55;
    vec3 holo_col = u_holo_color * (0.45 + fresnel_holo * 1.45 + scan_pulse);

    // Local nanotech crystallization progress sweeps outward from chest reactor
    float dist_from_reactor = length(v_world_pos - vec3(0.0, 0.36, 0.08));
    float wave_front = u_solid_morph * 2.6 - dist_from_reactor;
    float local_solid = smoothstep(-0.18, 0.18, wave_front);
    float nano_edge = exp(-abs(wave_front) * 14.0) * step(0.01, u_solid_morph) * step(u_solid_morph, 0.99);
    float hex_shimmer = 0.65 + 0.35 * sin((v_world_pos.x * 48.0 + v_world_pos.y * 48.0) + u_time * 9.0);
    vec3 nano_glow = vec3(0.20, 0.92, 1.0) * nano_edge * 2.2 * hex_shimmer;

    vec3 final_hdr = mix(holo_col, pbr_color, local_solid) + nano_glow;
    float final_alpha = mix(max(0.32, fresnel_holo * 0.85), alpha, local_solid);

    // ACES Filmic Tone Mapping + Gamma 2.2
    vec3 mapped = (final_hdr * (2.51 * final_hdr + 0.03)) / (final_hdr * (2.43 * final_hdr + 0.59) + 0.14);
    mapped = pow(clamp(mapped, 0.0, 1.0), vec3(1.0 / 2.2));
    frag_color = vec4(mapped, clamp(final_alpha, 0.0, 1.0));
}
"""


# ── Pure-NumPy 4x4 Column-Major Matrix Helpers ────────────────────────────────

def mat4_identity() -> np.ndarray:
    return np.eye(4, dtype=np.float32)


def mat4_perspective(fov_deg: float, aspect: float, z_near: float, z_far: float) -> np.ndarray:
    f = 1.0 / math.tan(math.radians(fov_deg) * 0.5)
    asp = max(0.1, float(aspect))
    m = np.zeros((4, 4), dtype=np.float32)
    m[0, 0] = f / asp
    m[1, 1] = f
    m[2, 2] = (z_far + z_near) / (z_near - z_far)
    m[2, 3] = (2.0 * z_far * z_near) / (z_near - z_far)
    m[3, 2] = -1.0
    return m


def mat4_ortho(left: float, right: float, bottom: float, top: float, z_near: float, z_far: float) -> np.ndarray:
    m = np.eye(4, dtype=np.float32)
    m[0, 0] = 2.0 / (right - left)
    m[1, 1] = 2.0 / (top - bottom)
    m[2, 2] = -2.0 / (z_far - z_near)
    m[0, 3] = -(right + left) / (right - left)
    m[1, 3] = -(top + bottom) / (top - bottom)
    m[2, 3] = -(z_far + z_near) / (z_far - z_near)
    return m


def mat4_look_at(eye: tuple[float, float, float], center: tuple[float, float, float], up: tuple[float, float, float]) -> np.ndarray:
    e = np.array(eye, dtype=np.float32)
    c = np.array(center, dtype=np.float32)
    u = np.array(up, dtype=np.float32)
    f = c - e
    f = f / max(1e-6, float(np.linalg.norm(f)))
    s = np.cross(f, u)
    s = s / max(1e-6, float(np.linalg.norm(s)))
    up_v = np.cross(s, f)
    m = np.eye(4, dtype=np.float32)
    m[0, 0:3] = s
    m[1, 0:3] = up_v
    m[2, 0:3] = -f
    m[0, 3] = -float(np.dot(s, e))
    m[1, 3] = -float(np.dot(up_v, e))
    m[2, 3] = float(np.dot(f, e))
    return m


def _rot_xyz(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx, ry, rz = math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    mx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]], dtype=np.float32)
    my = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]], dtype=np.float32)
    mz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]], dtype=np.float32)
    return mz @ my @ mx


def mat4_trs(
    position: tuple[float, float, float] = (0.0, 0.0, 0.0),
    rotation_deg: tuple[float, float, float] = (0.0, 0.0, 0.0),
    scale_xyz: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> np.ndarray:
    m = np.eye(4, dtype=np.float32)
    rot = _rot_xyz(rotation_deg[0], rotation_deg[1], rotation_deg[2])
    scl = np.diag([float(scale_xyz[0]), float(scale_xyz[1]), float(scale_xyz[2])]).astype(np.float32)
    m[0:3, 0:3] = rot @ scl
    m[0, 3] = float(position[0])
    m[1, 3] = float(position[1])
    m[2, 3] = float(position[2])
    return m


# ── Cached GPU Mesh Buffer Object ─────────────────────────────────────────────

@dataclass
class GpuMeshBuffers:
    vao: int
    vbo: int
    ebo: int
    index_count: int
    triangle_count: int
    base_color_tex: int = 0
    mr_tex: int = 0


def _unwrap_gl_handle(val: Any) -> int:
    if isinstance(val, (list, tuple, np.ndarray)):
        return int(val[0])
    return int(val)


# ── Modern OpenGL 3.3 Core Cinematic PBR Shader Pipeline ──────────────────────

class CinematicPbrShaderPipeline:
    """Manages GLSL 330 Core PBR & Shadow shaders, FBO shadow map, and VAO/VBO/Texture cache."""

    def __init__(self, gl_mod: Any) -> None:
        self.gl = gl_mod
        self.pbr_program: int = 0
        self.shadow_program: int = 0
        self.shadow_fbo: int = 0
        self.shadow_tex: int = 0
        self.shadow_size: int = 1024
        self.shader_compiled: bool = False
        self._mesh_cache: dict[int, GpuMeshBuffers] = {}
        self._uniform_cache: dict[tuple[int, str], int] = {}
        self.vaos_created: int = 0
        self.textures_uploaded: int = 0
        self.shadow_passes: int = 0
        self.draw_calls: int = 0

    def _compile_shader(self, source: str, shader_type: int) -> int:
        shader = int(self.gl.glCreateShader(shader_type))
        self.gl.glShaderSource(shader, source)
        self.gl.glCompileShader(shader)
        status = int(self.gl.glGetShaderiv(shader, self.gl.GL_COMPILE_STATUS))
        if not status:
            log = ""
            if hasattr(self.gl, "glGetShaderInfoLog"):
                raw_log = self.gl.glGetShaderInfoLog(shader)
                log = raw_log.decode("utf-8", errors="ignore") if isinstance(raw_log, bytes) else str(raw_log)
            raise RuntimeError(f"GLSL shader compilation failed: {log}")
        return shader

    def _link_program(self, vert_src: str, frag_src: str) -> int:
        vs = self._compile_shader(vert_src, self.gl.GL_VERTEX_SHADER)
        fs = self._compile_shader(frag_src, self.gl.GL_FRAGMENT_SHADER)
        prog = int(self.gl.glCreateProgram())
        self.gl.glAttachShader(prog, vs)
        self.gl.glAttachShader(prog, fs)
        self.gl.glLinkProgram(prog)
        status = int(self.gl.glGetProgramiv(prog, self.gl.GL_LINK_STATUS))
        if hasattr(self.gl, "glDeleteShader"):
            self.gl.glDeleteShader(vs)
            self.gl.glDeleteShader(fs)
        if not status:
            log = ""
            if hasattr(self.gl, "glGetProgramInfoLog"):
                raw_log = self.gl.glGetProgramInfoLog(prog)
                log = raw_log.decode("utf-8", errors="ignore") if isinstance(raw_log, bytes) else str(raw_log)
            raise RuntimeError(f"GLSL program link failed: {log}")
        return prog

    def initialize(self) -> None:
        g = self.gl
        g.glEnable(g.GL_DEPTH_TEST)
        g.glDepthFunc(g.GL_LEQUAL)
        g.glEnable(g.GL_BLEND)
        g.glBlendFunc(g.GL_SRC_ALPHA, g.GL_ONE_MINUS_SRC_ALPHA)
        g.glClearColor(0.024, 0.035, 0.067, 1.0)

        self.pbr_program = self._link_program(PBR_VERTEX_SHADER_330, PBR_FRAGMENT_SHADER_330)
        self.shadow_program = self._link_program(SHADOW_VERTEX_SHADER_330, SHADOW_FRAGMENT_SHADER_330)

        # Create offscreen directional Shadow Map FBO (if FBO extensions available)
        if hasattr(g, "glGenFramebuffers") and hasattr(g, "glFramebufferTexture2D"):
            self.shadow_fbo = _unwrap_gl_handle(g.glGenFramebuffers(1))
            self.shadow_tex = _unwrap_gl_handle(g.glGenTextures(1))
            g.glBindTexture(g.GL_TEXTURE_2D, self.shadow_tex)
            g.glTexImage2D(
                g.GL_TEXTURE_2D, 0, g.GL_DEPTH_COMPONENT,
                self.shadow_size, self.shadow_size, 0,
                g.GL_DEPTH_COMPONENT, g.GL_FLOAT, None,
            )
            g.glTexParameteri(g.GL_TEXTURE_2D, g.GL_TEXTURE_MIN_FILTER, g.GL_NEAREST)
            g.glTexParameteri(g.GL_TEXTURE_2D, g.GL_TEXTURE_MAG_FILTER, g.GL_NEAREST)
            g.glBindFramebuffer(g.GL_FRAMEBUFFER, self.shadow_fbo)
            g.glFramebufferTexture2D(
                g.GL_FRAMEBUFFER, g.GL_DEPTH_ATTACHMENT, g.GL_TEXTURE_2D, self.shadow_tex, 0
            )
            g.glBindFramebuffer(g.GL_FRAMEBUFFER, 0)

        self.shader_compiled = True

    def _loc(self, program: int, name: str) -> int:
        key = (program, name)
        loc = self._uniform_cache.get(key)
        if loc is None:
            loc = int(self.gl.glGetUniformLocation(program, name))
            self._uniform_cache[key] = loc
        return loc

    def _upload_rgba_texture(self, rgba: Optional[np.ndarray]) -> int:
        if rgba is None or rgba.ndim != 3 or rgba.shape[2] != 4:
            return 0
        g = self.gl
        tex_id = _unwrap_gl_handle(g.glGenTextures(1))
        h, w = int(rgba.shape[0]), int(rgba.shape[1])
        g.glBindTexture(g.GL_TEXTURE_2D, tex_id)
        g.glTexImage2D(
            g.GL_TEXTURE_2D, 0, g.GL_RGBA, w, h, 0,
            g.GL_RGBA, g.GL_UNSIGNED_BYTE, np.ascontiguousarray(rgba, dtype=np.uint8),
        )
        g.glTexParameteri(g.GL_TEXTURE_2D, g.GL_TEXTURE_MIN_FILTER, g.GL_LINEAR)
        g.glTexParameteri(g.GL_TEXTURE_2D, g.GL_TEXTURE_MAG_FILTER, g.GL_LINEAR)
        g.glBindTexture(g.GL_TEXTURE_2D, 0)
        self.textures_uploaded += 1
        return tex_id

    def get_or_upload_mesh(self, mesh: Mesh3D) -> Optional[GpuMeshBuffers]:
        key = id(mesh)
        cached = self._mesh_cache.get(key)
        if cached is not None:
            return cached
        verts = np.asarray(mesh.vertices, dtype=np.float32)
        n_verts = len(verts)
        if n_verts == 0 or not mesh.faces:
            return None

        tri_indices: list[int] = []
        for face in mesh.faces:
            if len(face) < 3:
                continue
            i0 = int(face[0])
            for k in range(1, len(face) - 1):
                i1, i2 = int(face[k]), int(face[k + 1])
                if i0 < n_verts and i1 < n_verts and i2 < n_verts:
                    tri_indices.extend((i0, i1, i2))
        if not tri_indices:
            return None

        if mesh.normals is not None and len(mesh.normals) == n_verts:
            normals = np.asarray(mesh.normals, dtype=np.float32)
        else:
            normals = np.zeros_like(verts, dtype=np.float32)
            for i in range(0, len(tri_indices), 3):
                a, b, c = tri_indices[i], tri_indices[i + 1], tri_indices[i + 2]
                fn = np.cross(verts[b] - verts[a], verts[c] - verts[a])
                normals[a] += fn
                normals[b] += fn
                normals[c] += fn
            lens = np.linalg.norm(normals, axis=1, keepdims=True)
            lens[lens < 1e-6] = 1.0
            normals = (normals / lens).astype(np.float32)

        if mesh.uvs is not None and len(mesh.uvs) == n_verts:
            uvs = np.asarray(mesh.uvs, dtype=np.float32)
        else:
            uvs = np.zeros((n_verts, 2), dtype=np.float32)

        # Interleaved VBO: [px, py, pz, nx, ny, nz, u, v] (8 float32 = 32 bytes)
        interleaved = np.ascontiguousarray(np.hstack([verts, normals, uvs]), dtype=np.float32)
        idx_arr = np.ascontiguousarray(tri_indices, dtype=np.uint32)

        g = self.gl
        vao = _unwrap_gl_handle(g.glGenVertexArrays(1))
        vbo = _unwrap_gl_handle(g.glGenBuffers(1))
        ebo = _unwrap_gl_handle(g.glGenBuffers(1))

        g.glBindVertexArray(vao)
        g.glBindBuffer(g.GL_ARRAY_BUFFER, vbo)
        g.glBufferData(g.GL_ARRAY_BUFFER, interleaved.nbytes, interleaved, g.GL_STATIC_DRAW)

        g.glBindBuffer(g.GL_ELEMENT_ARRAY_BUFFER, ebo)
        g.glBufferData(g.GL_ELEMENT_ARRAY_BUFFER, idx_arr.nbytes, idx_arr, g.GL_STATIC_DRAW)

        stride = 8 * 4
        g.glEnableVertexAttribArray(0)
        g.glVertexAttribPointer(0, 3, g.GL_FLOAT, g.GL_FALSE, stride, ctypes.c_void_p(0))
        g.glEnableVertexAttribArray(1)
        g.glVertexAttribPointer(1, 3, g.GL_FLOAT, g.GL_FALSE, stride, ctypes.c_void_p(12))
        g.glEnableVertexAttribArray(2)
        g.glVertexAttribPointer(2, 2, g.GL_FLOAT, g.GL_FALSE, stride, ctypes.c_void_p(24))
        g.glBindVertexArray(0)

        bc_tex = 0
        mr_tex = 0
        if isinstance(mesh.material, PbrMaterialData):
            bc_tex = self._upload_rgba_texture(mesh.material.base_color_texture_rgba)
            mr_tex = self._upload_rgba_texture(mesh.material.metallic_roughness_texture_rgba)

        buf = GpuMeshBuffers(
            vao=vao,
            vbo=vbo,
            ebo=ebo,
            index_count=len(idx_arr),
            triangle_count=len(idx_arr) // 3,
            base_color_tex=bc_tex,
            mr_tex=mr_tex,
        )
        self._mesh_cache[key] = buf
        self.vaos_created += 1
        return buf

    def begin_shadow_pass(self, light_vp: np.ndarray) -> None:
        if not self.shadow_fbo or not self.shadow_program:
            return
        g = self.gl
        g.glViewport(0, 0, self.shadow_size, self.shadow_size)
        g.glBindFramebuffer(g.GL_FRAMEBUFFER, self.shadow_fbo)
        g.glClear(g.GL_DEPTH_BUFFER_BIT)
        g.glUseProgram(self.shadow_program)
        g.glUniformMatrix4fv(self._loc(self.shadow_program, "u_light_vp"), 1, g.GL_TRUE, light_vp)
        self.shadow_passes += 1

    def draw_shadow_mesh(self, mesh: Mesh3D, model: np.ndarray) -> None:
        if not self.shadow_fbo or not self.shadow_program:
            return
        buf = self.get_or_upload_mesh(mesh)
        if buf is None:
            return
        g = self.gl
        g.glUniformMatrix4fv(self._loc(self.shadow_program, "u_model"), 1, g.GL_TRUE, model)
        g.glBindVertexArray(buf.vao)
        g.glDrawElements(g.GL_TRIANGLES, buf.index_count, g.GL_UNSIGNED_INT, ctypes.c_void_p(0))
        g.glBindVertexArray(0)

    def end_shadow_pass(self, viewport_w: int, viewport_h: int) -> None:
        if not self.shadow_fbo:
            return
        g = self.gl
        g.glBindFramebuffer(g.GL_FRAMEBUFFER, 0)
        g.glViewport(0, 0, max(1, viewport_w), max(1, viewport_h))

    def begin_pbr_pass(
        self,
        view: np.ndarray,
        proj: np.ndarray,
        light_vp: np.ndarray,
        cam_pos: tuple[float, float, float],
        *,
        solid_morph: float,
        nanotech_wave_y: float,
        time_sec: float,
        scan_y: float,
        holo_rgb: tuple[float, float, float],
    ) -> None:
        g = self.gl
        g.glUseProgram(self.pbr_program)
        g.glUniformMatrix4fv(self._loc(self.pbr_program, "u_view"), 1, g.GL_TRUE, view)
        g.glUniformMatrix4fv(self._loc(self.pbr_program, "u_proj"), 1, g.GL_TRUE, proj)
        g.glUniformMatrix4fv(self._loc(self.pbr_program, "u_light_vp"), 1, g.GL_TRUE, light_vp)
        g.glUniform3f(self._loc(self.pbr_program, "u_cam_pos"), float(cam_pos[0]), float(cam_pos[1]), float(cam_pos[2]))
        g.glUniform3f(self._loc(self.pbr_program, "u_holo_color"), float(holo_rgb[0]), float(holo_rgb[1]), float(holo_rgb[2]))
        g.glUniform1f(self._loc(self.pbr_program, "u_solid_morph"), float(solid_morph))
        g.glUniform1f(self._loc(self.pbr_program, "u_nanotech_wave_y"), float(nanotech_wave_y))
        g.glUniform1f(self._loc(self.pbr_program, "u_time"), float(time_sec))
        g.glUniform1f(self._loc(self.pbr_program, "u_scan_y"), float(scan_y))

        # Bind shadow map on texture unit 2
        if self.shadow_tex:
            g.glActiveTexture(g.GL_TEXTURE2)
            g.glBindTexture(g.GL_TEXTURE_2D, self.shadow_tex)
            g.glUniform1i(self._loc(self.pbr_program, "u_shadow_map"), 2)
            g.glUniform1i(self._loc(self.pbr_program, "u_has_shadow_map"), 1)
        else:
            g.glUniform1i(self._loc(self.pbr_program, "u_has_shadow_map"), 0)

    def draw_pbr_mesh(
        self,
        mesh: Mesh3D,
        model: np.ndarray,
        *,
        base_color_rgba: tuple[float, float, float, float],
        metallic: float = 0.90,
        roughness: float = 0.22,
        emissive_rgb: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> int:
        buf = self.get_or_upload_mesh(mesh)
        if buf is None:
            return 0
        g = self.gl
        p = self.pbr_program
        g.glUniformMatrix4fv(self._loc(p, "u_model"), 1, g.GL_TRUE, model)
        g.glUniform4f(
            self._loc(p, "u_base_color_factor"),
            float(base_color_rgba[0]), float(base_color_rgba[1]), float(base_color_rgba[2]), float(base_color_rgba[3]),
        )
        g.glUniform1f(self._loc(p, "u_metallic_factor"), float(metallic))
        g.glUniform1f(self._loc(p, "u_roughness_factor"), float(roughness))
        g.glUniform3f(self._loc(p, "u_emissive_factor"), float(emissive_rgb[0]), float(emissive_rgb[1]), float(emissive_rgb[2]))

        if buf.base_color_tex:
            g.glActiveTexture(g.GL_TEXTURE0)
            g.glBindTexture(g.GL_TEXTURE_2D, buf.base_color_tex)
            g.glUniform1i(self._loc(p, "u_base_color_tex"), 0)
            g.glUniform1i(self._loc(p, "u_has_base_tex"), 1)
        else:
            g.glUniform1i(self._loc(p, "u_has_base_tex"), 0)

        if buf.mr_tex:
            g.glActiveTexture(g.GL_TEXTURE1)
            g.glBindTexture(g.GL_TEXTURE_2D, buf.mr_tex)
            g.glUniform1i(self._loc(p, "u_mr_tex"), 1)
            g.glUniform1i(self._loc(p, "u_has_mr_tex"), 1)
        else:
            g.glUniform1i(self._loc(p, "u_has_mr_tex"), 0)

        g.glBindVertexArray(buf.vao)
        g.glDrawElements(g.GL_TRIANGLES, buf.index_count, g.GL_UNSIGNED_INT, ctypes.c_void_p(0))
        g.glBindVertexArray(0)
        self.draw_calls += 1
        return buf.triangle_count


# ── Mounted Hardware OpenGL 3.3 Core Canvas Widget ────────────────────────────

_BaseGLWidget = QOpenGLWidget if (_HAS_QT_OPENGL and QOpenGLWidget is not None) else QWidget


class GpuOpenGLArmorCanvas(_BaseGLWidget):  # type: ignore[misc]
    """Mounted OpenGL 3.3 Core GLSL PBR canvas with verified shader init and automatic CPU fallback.

    Does NOT claim GPU rendering is active until GLSL 330 shaders compile/link cleanly in
    `initializeGL()` AND `paintGL()` completes at least one real shader frame without error.
    """

    def __init__(self, parent: Optional[QWidget] = None, gl_module: Any = None) -> None:
        super().__init__(parent)
        self._gl = gl_module if gl_module is not None else gl
        self._has_opengl_runtime = (_HAS_QT_OPENGL and self._gl is not None) or (gl_module is not None)
        self._pipeline: Optional[CinematicPbrShaderPipeline] = None
        self._draw_callback: Optional[Callable[[CinematicPbrShaderPipeline, int, int], None]] = None
        self._state_callback: Optional[Callable[[str, str], None]] = None
        self._gl_initialized: bool = False
        self._gpu_failed: bool = False
        self._gpu_error_reason: str = ""
        self._frames_rendered: int = 0
        self._renderer_device_name: str = ""
        self._gl_version_str: str = ""
        self._vp_w: int = 1000
        self._vp_h: int = 640

        if QSurfaceFormat is not None and hasattr(self, "setFormat"):
            try:
                fmt = QSurfaceFormat()
                fmt.setVersion(3, 3)
                fmt.setProfile(QSurfaceFormat.CoreProfile)
                fmt.setDepthBufferSize(24)
                fmt.setSamples(4)
                self.setFormat(fmt)
            except Exception:
                pass
        if hasattr(self, "setAttribute") and hasattr(Qt, "WA_TransparentForMouseEvents"):
            self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    @property
    def pipeline(self) -> Optional[CinematicPbrShaderPipeline]:
        return self._pipeline

    @property
    def is_gpu_active(self) -> bool:
        """True ONLY when GLSL 330 shaders compiled/linked, no error occurred, and >= 1 frame rendered."""
        return (
            self._has_opengl_runtime
            and self._gl_initialized
            and self._pipeline is not None
            and self._pipeline.shader_compiled
            and not self._gpu_failed
            and self._frames_rendered > 0
        )

    @property
    def active_backend(self) -> str:
        if self.is_gpu_active:
            return "GPU_GLSL_PBR_ACTIVE"
        if self._has_opengl_runtime and self._gl_initialized and self._pipeline is not None and self._pipeline.shader_compiled and not self._gpu_failed:
            return "GPU_GLSL_PBR_READY"
        return "CPU_QPAINTER_FALLBACK"

    @property
    def frames_rendered(self) -> int:
        return self._frames_rendered

    @property
    def renderer_device_name(self) -> str:
        return self._renderer_device_name

    @property
    def gl_version_str(self) -> str:
        return self._gl_version_str

    @property
    def fallback_reason(self) -> str:
        return self._gpu_error_reason

    def set_draw_callback(self, cb: Optional[Callable[[CinematicPbrShaderPipeline, int, int], None]]) -> None:
        self._draw_callback = cb

    def set_state_callback(self, cb: Optional[Callable[[str, str], None]]) -> None:
        self._state_callback = cb

    def _trigger_cpu_fallback(self, reason: str) -> None:
        self._gpu_failed = True
        self._gl_initialized = False
        self._gpu_error_reason = str(reason)
        logger.warning("GPU GLSL PBR fallback to CPU QPainter: %s", reason)
        if hasattr(self, "setVisible"):
            try:
                self.setVisible(False)
            except Exception:
                pass
        if self._state_callback is not None:
            try:
                self._state_callback("CPU_QPAINTER_FALLBACK", self._gpu_error_reason)
            except Exception:
                pass

    def initializeGL(self) -> None:
        if not self._has_opengl_runtime or self._gl is None:
            self._trigger_cpu_fallback("OpenGL 3.3 runtime libraries not installed.")
            return
        try:
            self._pipeline = CinematicPbrShaderPipeline(self._gl)
            self._pipeline.initialize()
            if hasattr(self._gl, "glGetString"):
                if hasattr(self._gl, "GL_RENDERER"):
                    raw_name = self._gl.glGetString(self._gl.GL_RENDERER)
                    self._renderer_device_name = raw_name.decode("utf-8", errors="ignore") if isinstance(raw_name, bytes) else str(raw_name or "")
                if hasattr(self._gl, "GL_VERSION"):
                    raw_ver = self._gl.glGetString(self._gl.GL_VERSION)
                    self._gl_version_str = raw_ver.decode("utf-8", errors="ignore") if isinstance(raw_ver, bytes) else str(raw_ver or "")
            self._gl_initialized = True
            self._gpu_failed = False
            if self._state_callback is not None:
                self._state_callback(self.active_backend, self._renderer_device_name or "OpenGL 3.3 GLSL PBR ready")
        except Exception as exc:
            self._trigger_cpu_fallback(f"initializeGL failed: {exc}")

    def resizeGL(self, w: int, h: int) -> None:
        if not self._gl_initialized or self._gpu_failed or self._gl is None:
            return
        try:
            self._vp_w, self._vp_h = max(1, int(w)), max(1, int(h))
            self._gl.glViewport(0, 0, self._vp_w, self._vp_h)
        except Exception as exc:
            self._trigger_cpu_fallback(f"resizeGL failed: {exc}")

    def paintGL(self) -> None:
        if not self._gl_initialized or self._gpu_failed or self._gl is None or self._pipeline is None:
            return
        try:
            self._gl.glViewport(0, 0, self._vp_w, self._vp_h)
            self._gl.glClear(self._gl.GL_COLOR_BUFFER_BIT | self._gl.GL_DEPTH_BUFFER_BIT)
            if self._draw_callback is not None:
                self._draw_callback(self._pipeline, self._vp_w, self._vp_h)
            self._frames_rendered += 1
            if self._frames_rendered == 1 and self._state_callback is not None:
                self._state_callback("GPU_GLSL_PBR_ACTIVE", self._renderer_device_name or "OpenGL 3.3 GLSL PBR active")
        except Exception as exc:
            self._trigger_cpu_fallback(f"paintGL failed: {exc}")


# ── Real 3D GLB Store Preview Widget (GLSL PBR + Automatic CPU Fallback) ──────

class GlbPreview3DWidget(QWidget):
    """Real-time rotating 3D `.glb` mesh preview widget with GLSL PBR rendering + CPU fallback."""

    def __init__(self, parent: Optional[QWidget] = None, gl_module: Any = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(96)
        self.setMaximumHeight(124)
        self._mesh: Optional[Mesh3D] = None
        self._norm_mesh: Optional[Mesh3D] = None
        self._title: str = "NO ITEM"
        self._glb_name: str = ""
        self._accent: QColor = QColor("#38BDF8")
        self._yaw: float = 25.0

        libs_ok, _ = probe_gpu_opengl_libraries()
        self._gpu_preview: Optional[GpuOpenGLArmorCanvas] = None
        if libs_ok or gl_module is not None:
            self._gpu_preview = GpuOpenGLArmorCanvas(self, gl_module=gl_module)
            self._gpu_preview.set_draw_callback(self._render_preview_pbr)
            if hasattr(self._gpu_preview, "setGeometry"):
                self._gpu_preview.setGeometry(0, 0, max(1, self.width()), max(1, self.height()))
            if hasattr(self._gpu_preview, "lower"):
                self._gpu_preview.lower()

    @property
    def active_backend(self) -> str:
        if self._gpu_preview is not None and self._gpu_preview.is_gpu_active:
            return "GPU_GLSL_PBR_ACTIVE"
        return "CPU_QPAINTER_FALLBACK"

    def set_preview(self, mesh: Optional[Mesh3D], title: str, glb_name: str, accent_hex: str) -> None:
        self._mesh = mesh
        self._title = title
        self._glb_name = glb_name
        self._accent = QColor(accent_hex)
        if mesh is not None and len(mesh.vertices) > 0:
            verts = mesh.vertices.astype(np.float32)
            center = np.mean(verts, axis=0)
            centered = verts - center
            span = max(0.05, float(np.max(np.linalg.norm(centered, axis=1))))
            self._norm_mesh = Mesh3D(
                vertices=(centered / span).astype(np.float32),
                faces=mesh.faces,
                edges=mesh.edges,
                source=mesh.source,
                model_path=mesh.model_path,
                normals=mesh.normals,
                uvs=mesh.uvs,
                material=mesh.material,
            )
        else:
            self._norm_mesh = None
        if self._gpu_preview is not None and self._gpu_preview.is_gpu_active:
            self._gpu_preview.update()
        self.update()

    def advance_spin(self, deg: float = 2.4) -> None:
        self._yaw = (self._yaw + deg) % 360.0
        if self._gpu_preview is not None and self._gpu_preview.is_gpu_active:
            self._gpu_preview.update()
        self.update()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if self._gpu_preview is not None and hasattr(self._gpu_preview, "setGeometry"):
            self._gpu_preview.setGeometry(0, 0, max(1, self.width()), max(1, self.height()))

    def _render_preview_pbr(self, pipe: CinematicPbrShaderPipeline, w: int, h: int) -> None:
        if self._norm_mesh is None:
            return
        proj = mat4_perspective(40.0, max(1, w) / float(max(1, h)), 0.1, 25.0)
        view = mat4_look_at((0.0, 0.35, 2.8), (0.0, 0.0, 0.0), (0.0, 1.0, 0.0))
        light_vp = mat4_ortho(-2.0, 2.0, -2.0, 2.0, 0.5, 10.0) @ mat4_look_at((-2.0, 3.0, 3.0), (0.0, 0.0, 0.0), (0.0, 1.0, 0.0))
        model = mat4_trs(rotation_deg=(16.0, self._yaw, 0.0))
        ar, ag, ab = self._accent.red() / 255.0, self._accent.green() / 255.0, self._accent.blue() / 255.0
        mat = self._norm_mesh.material
        pipe.begin_pbr_pass(
            view, proj, light_vp, (0.0, 0.35, 2.8),
            solid_morph=1.0, nanotech_wave_y=2.0, time_sec=self._yaw * 0.05, scan_y=-3.0, holo_rgb=(ar, ag, ab),
        )
        pipe.draw_pbr_mesh(
            self._norm_mesh,
            model,
            base_color_rgba=mat.base_color_factor if mat else (ar, ag, ab, 1.0),
            metallic=mat.metallic_factor if mat else 0.90,
            roughness=mat.roughness_factor if mat else 0.22,
            emissive_rgb=mat.emissive_factor if mat else (0.0, 0.0, 0.0),
        )

    def paintEvent(self, _event: Any) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = max(1, self.width()), max(1, self.height())
        gpu_active = self._gpu_preview is not None and self._gpu_preview.is_gpu_active

        if not gpu_active:
            p.fillRect(0, 0, w, h, QColor("#050A14"))

        p.setPen(QPen(QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 120), 1))
        p.drawRect(0, 0, w - 1, h - 1)

        if self._mesh is None or len(self._mesh.vertices) == 0:
            p.setPen(QColor("#7DD3FC"))
            p.setFont(QFont("Consolas", 8, QFont.Bold))
            p.drawText(8, h // 2, f"3D GLB PREVIEW: {self._title}")
            p.end()
            return

        verts = self._mesh.vertices.astype(np.float32)
        if not gpu_active:
            center = np.mean(verts, axis=0)
            centered = verts - center
            max_span = max(0.05, float(np.max(np.linalg.norm(centered, axis=1))))
            norm_v = centered / max_span

            rmat = _rot_xyz(18.0, self._yaw, 0.0)
            rot_v = norm_v @ rmat.T
            z_cam = 2.7 - rot_v[:, 2]
            z_safe = np.maximum(0.4, z_cam)
            focal = min(w, h) * 0.92
            sx = (rot_v[:, 0] * focal / z_safe) + w * 0.5
            sy = (-rot_v[:, 1] * focal / z_safe) + h * 0.54
            proj2d = np.stack([sx, sy], axis=1)

            key_light = np.array([-0.45, 0.72, 0.53], dtype=np.float32)
            key_light /= float(np.linalg.norm(key_light))
            half_v = key_light + np.array([0.0, 0.0, 1.0], dtype=np.float32)
            half_v /= float(np.linalg.norm(half_v))

            face_items: list[tuple[float, tuple[int, ...]]] = []
            for f in self._mesh.faces:
                if len(f) >= 3 and max(f) < len(rot_v):
                    z_avg = float(np.mean([rot_v[i, 2] for i in f]))
                    face_items.append((z_avg, f))
            face_items.sort(key=lambda item: item[0])

            for _z, f in face_items:
                v0, v1, v2 = rot_v[f[0]], rot_v[f[1]], rot_v[f[2]]
                fn = np.cross(v1 - v0, v2 - v0)
                nlen = float(np.linalg.norm(fn))
                if nlen > 1e-6:
                    fn = fn / nlen
                diff = max(0.22, abs(float(np.dot(fn, key_light))))
                spec = pow(max(0.0, abs(float(np.dot(fn, half_v)))), 22.0) * 0.55
                r = min(255, int(self._accent.red() * diff + 255 * spec))
                g = min(255, int(self._accent.green() * diff + 250 * spec))
                b = min(255, int(self._accent.blue() * diff + 240 * spec))
                poly = QPolygonF([QPointF(float(proj2d[i, 0]), float(proj2d[i, 1])) for i in f])
                p.setBrush(QBrush(QColor(r, g, b, 235)))
                p.setPen(QPen(QColor(min(255, r + 35), min(255, g + 35), min(255, b + 35), 140), 0.7))
                p.drawPolygon(poly)

        p.setPen(QColor("#E2E8F0"))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        p.drawText(6, 13, f"3D GLB: {self._glb_name}")
        p.setPen(QColor("#38BDF8"))
        backend_tag = "GLSL PBR" if gpu_active else "CPU"
        p.drawText(6, h - 5, f"{len(verts)}v / {len(self._mesh.faces)}f [{backend_tag}]")
        p.end()
