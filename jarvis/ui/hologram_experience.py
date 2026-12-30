"""J.A.R.V.I.S. 2.5.8 — Stark Industries Holographic Suit Laboratory (PySide6).

Implements:
- Suit-Specific 3D Hologram Engine across 7 suits (MARK I, III, VII, XLII, XLIV, L, LXXXV) with
  distinct proportions, color palettes, 3D FX overlays, ambient particle fields, vertical armor
  scanning beam, wireframe mode, and smooth orbit/zoom/pan controls over 51 real .glb PBR assets.
- Hybrid Hand + Mouse Interaction System (`HologramInteractionController`) supporting HAND, MOUSE,
  and HYBRID modes with conflict-free single-owner locking.
- Advanced MediaPipe Hand Tracking (Open Palm, Pinch+Drag, Pointing, Two-Finger Pan, Swipe Left/Right,
  Fist Pause/Cancel, Two-Hand Rotate/Zoom) + live 21-point landmark visualization & confidence meter.
- Intelligent Camera Fallback: automatically switches to Mouse Mode on unavailable, denied,
  disconnected, or failing webcam with clear reason display and manual Retry Camera control.
- 8 Draggable, Resizable, Minimizable, Closeable/Reopenable Stark Floating Panels with per-suit
  HUD compositions and Reset Layout.
"""

from __future__ import annotations

import math
import os
import threading
from typing import Any, Optional

import numpy as np
from PySide6.QtCore import QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QFont, QMouseEvent, QPainter, QPen, QPolygonF, QWheelEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from jarvis.core.armor_assembly import (
    ArmorAssemblyEngine,
    ArmorComponent,
    ArmorSection,
    AssemblyState,
    WorkshopMode,
)
from jarvis.core.armory_store import ArmoryCategory, StarkArmoryStore
from jarvis.core.suit_workshop import SuitWorkshopManager
from jarvis.ui.gpu_viewport import (
    CinematicPbrShaderPipeline,
    GlbPreview3DWidget,
    GpuOpenGLArmorCanvas,
    mat4_look_at,
    mat4_ortho,
    mat4_perspective,
    mat4_trs,
    probe_gpu_opengl_libraries,
)
from jarvis.core.hand_tracking import GestureFrameState, HandGesture, HandTrackingWorker
from jarvis.core.interaction_controller import (
    CameraHealthState,
    HologramInteractionController,
    InputSource,
    InteractionMode,
)
from jarvis.ui.stark_panels import (
    ArcReactorVisualWidget,
    HandSkeletonMonitorWidget,
    StarkFloatingPanel,
)


STARK_ARMOR_QSS = """
QDialog, QWidget {
    background-color: #060911;
    color: #E2F4FF;
    font-family: 'Segoe UI', Consolas, sans-serif;
}
QLabel#HudHeader {
    color: #22D3EE;
    font-family: Consolas;
    font-weight: bold;
    font-size: 12px;
    letter-spacing: 1.4px;
}
QPushButton {
    background-color: #0D1524;
    color: #7DD3FC;
    border: 1px solid #1E4976;
    border-radius: 5px;
    padding: 4px 8px;
    font-weight: bold;
    font-size: 11px;
}
QPushButton:hover {
    background-color: #15253E;
    border-color: #22D3EE;
    color: #FFFFFF;
}
QPushButton#ActiveModeBtn {
    background-color: #0E3A52;
    border: 1px solid #22D3EE;
    color: #FFFFFF;
}
QPushButton#WarnBtn {
    border: 1px solid #F59E0B;
    color: #FBBF24;
}
QListWidget, QTextEdit, QComboBox {
    background-color: rgba(8, 13, 24, 210);
    color: #CFEFFF;
    border: 1px solid #1D3557;
    border-radius: 5px;
    font-size: 10px;
}
QProgressBar {
    background-color: #0B101B;
    border: 1px solid #1E4976;
    border-radius: 4px;
    text-align: center;
    color: #E2F4FF;
    font-size: 10px;
    font-weight: bold;
}
QProgressBar::chunk {
    background-color: #22D3EE;
    border-radius: 3px;
}
"""


def _play_attach_chime(_cid: str = "") -> None:
    if os.name == "nt":
        def _beep() -> None:
            try:
                import winsound  # type: ignore
                winsound.Beep(880, 55)
                winsound.Beep(1320, 75)
            except Exception:
                pass
        threading.Thread(target=_beep, daemon=True).start()


def _rot_matrix_xyz(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx, ry, rz = math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    mx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]], dtype=np.float32)
    my = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]], dtype=np.float32)
    mz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]], dtype=np.float32)
    return mz @ my @ mx


class SuitCustomizerDialog(QDialog):
    """Modal Stark Suit Forge dialog for creating, duplicating, and customizing custom Iron Man suits."""

    PALETTE_PRESETS: tuple[tuple[str, str, str, str, str], ...] = (
        ("Classic Red & Gold", "#B91C1C", "#D97706", "#334155", "#38BDF8"),
        ("Endgame Crimson & Royal Gold", "#B91C1C", "#EAB308", "#1F2937", "#38BDF8"),
        ("Stealth Midnight & Cyan", "#1E293B", "#475569", "#0F172A", "#22D3EE"),
        ("Silver Centurion", "#94A3B8", "#DC2626", "#334155", "#38BDF8"),
        ("Iron Patriot Cobalt", "#1D4ED8", "#DC2626", "#334155", "#F8FAFC"),
        ("Mark XLII Champagne Gold", "#D97706", "#B91C1C", "#334155", "#38BDF8"),
        ("Cave-Forge Iron Steel", "#6B7280", "#4B5563", "#1F2937", "#FB923C"),
    )

    def __init__(
        self,
        title: str,
        default_designation: str = "MARK XC (CUSTOM)",
        default_codename: str = "Custom Stark Nanotech Armor",
        default_core: str = "Custom Vibranium-Arc Core",
        default_pri: str = "#B91C1C",
        default_sec: str = "#EAB308",
        default_joint: str = "#1F2937",
        default_emi: str = "#38BDF8",
        default_bulk: float = 1.0,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        self.setStyleSheet(STARK_ARMOR_QSS)

        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.ed_designation = QLineEdit(default_designation)
        self.ed_codename = QLineEdit(default_codename)
        self.ed_core = QLineEdit(default_core)

        self.preset_combo = QComboBox()
        self.preset_combo.addItem("Custom Colors", None)
        for pname, p1, p2, pj, pe in self.PALETTE_PRESETS:
            self.preset_combo.addItem(pname, (p1, p2, pj, pe))
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)

        self.ed_pri = QLineEdit(default_pri)
        self.ed_sec = QLineEdit(default_sec)
        self.ed_joint = QLineEdit(default_joint)
        self.ed_emi = QLineEdit(default_emi)

        self.bulk_combo = QComboBox()
        for lbl, val in (("Sleek Nanotech (0.95x)", 0.95), ("Standard Aviation (1.00x)", 1.00), ("Heavy Combat (1.10x)", 1.10), ("Hulkbuster Exo (1.24x)", 1.24)):
            self.bulk_combo.addItem(lbl, val)
        self.bulk_combo.setCurrentIndex(1)
        for i in range(self.bulk_combo.count()):
            if abs(float(self.bulk_combo.itemData(i) or 1.0) - default_bulk) < 0.04:
                self.bulk_combo.setCurrentIndex(i)
                break

        form.addRow("Suit Designation:", self.ed_designation)
        form.addRow("Codename:", self.ed_codename)
        form.addRow("Power Core:", self.ed_core)
        form.addRow("Armor Finish Preset:", self.preset_combo)
        form.addRow("Primary Armor Hex:", self.ed_pri)
        form.addRow("Secondary / Gold Hex:", self.ed_sec)
        form.addRow("Joint Titanium Hex:", self.ed_joint)
        form.addRow("Emissive / Arc Hex:", self.ed_emi)
        form.addRow("Armor Frame Scale:", self.bulk_combo)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _on_preset_changed(self, _idx: int) -> None:
        data = self.preset_combo.currentData()
        if data:
            p1, p2, pj, pe = data
            self.ed_pri.setText(p1)
            self.ed_sec.setText(p2)
            self.ed_joint.setText(pj)
            self.ed_emi.setText(pe)

    def get_values(self) -> dict[str, Any]:
        bulk = float(self.bulk_combo.currentData() or 1.0)
        return {
            "designation": self.ed_designation.text().strip() or "CUSTOM MARK",
            "codename": self.ed_codename.text().strip() or "Custom Stark Armor",
            "power_core": self.ed_core.text().strip() or "Custom Arc Core",
            "real_primary_color": self.ed_pri.text().strip() or "#B91C1C",
            "real_secondary_color": self.ed_sec.text().strip() or "#EAB308",
            "real_joint_color": self.ed_joint.text().strip() or "#1F2937",
            "real_emissive_color": self.ed_emi.text().strip() or "#38BDF8",
            "proportion_xyz": (bulk, 1.0 + (bulk - 1.0) * 0.45, bulk),
        }


class Armor3DViewportWidget(QWidget):
    """Interactive Stark Lab 3D holographic viewport with suit FX, particles, armor scan, and Hybrid input."""

    component_clicked = Signal(str)
    store_item_snapped = Signal(str, str)

    def __init__(
        self,
        engine: ArmorAssemblyEngine,
        interaction: HologramInteractionController,
        parent: Optional[QWidget] = None,
        armory_store: Optional[StarkArmoryStore] = None,
        gl_module: Any = None,
    ) -> None:
        super().__init__(parent)
        self.engine = engine
        self.interaction = interaction
        self.armory_store = armory_store
        self.setMinimumSize(760, 540)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self._last_mouse: Optional[QPointF] = None
        self._dragging_component: bool = False
        self._panning_viewport: bool = False
        self._orbiting_viewport: bool = False
        self._pan_offset: tuple[float, float] = (0.0, 0.0)
        self._projected_centers: dict[str, tuple[float, float, float]] = {}
        self._projected_store_items: dict[str, tuple[float, float, float]] = {}
        self._dragging_store_item_id: Optional[str] = None
        self.render_mode: str = "REAL_SUIT"  # "REAL_SUIT" or "HOLOGRAM"
        self.solid_morph: float = 1.0         # 0.0 = pure Hologram, 1.0 = solid metallic Real Suit
        self.target_solid_morph: float = 1.0
        self.gpu_libs_available, _ = probe_gpu_opengl_libraries()
        self.gpu_available: bool = self.gpu_libs_available or (gl_module is not None)
        self._gpu_backend_message: str = "CPU QPainter active"
        self.last_gpu_triangles_drawn: int = 0
        self.last_gpu_components_drawn: int = 0
        self._gpu_canvas: Optional[GpuOpenGLArmorCanvas] = None
        if self.gpu_available:
            self._gpu_canvas = GpuOpenGLArmorCanvas(self, gl_module=gl_module)
            self._gpu_canvas.set_draw_callback(self._render_scene_opengl)
            self._gpu_canvas.set_state_callback(self._on_gpu_backend_state_changed)
            if hasattr(self._gpu_canvas, "setGeometry"):
                self._gpu_canvas.setGeometry(0, 0, max(1, self.width()), max(1, self.height()))
            if hasattr(self._gpu_canvas, "lower"):
                self._gpu_canvas.lower()
            if hasattr(self._gpu_canvas, "show"):
                self._gpu_canvas.show()
        self._hand_cursor_world: Optional[tuple[float, float, float]] = None
        self._hand_cursor_px: Optional[tuple[float, float]] = None
        self._hand_gesture_label: str = "NONE"
        self._pulse_phase: float = 0.0
        self._scan_y: float = -1.4
        self.scan_active: bool = True
        self.wireframe_only: bool = False
        self.show_3d_overlay: bool = True
        self.setCursor(Qt.OpenHandCursor)

        # Deterministic lightweight ambient particle seeds (angle, radius, height, speed)
        rng = np.random.default_rng(42)
        self._particles = np.column_stack([
            rng.uniform(0.0, 2.0 * math.pi, 36),
            rng.uniform(0.65, 2.1, 36),
            rng.uniform(-1.35, 1.45, 36),
            rng.uniform(0.18, 0.65, 36),
        ]).astype(np.float32)

    @property
    def is_gpu_rendering_active(self) -> bool:
        return self._gpu_canvas is not None and self._gpu_canvas.is_gpu_active

    @property
    def renderer_backend(self) -> str:
        """Report the ACTUAL active renderer backend (never merely whether libraries exist)."""
        if self._gpu_canvas is not None and self._gpu_canvas.is_gpu_active:
            return "GPU_GLSL_PBR_ACTIVE"
        return "CPU_QPAINTER_FALLBACK"

    def _on_gpu_backend_state_changed(self, backend: str, detail: str) -> None:
        self._gpu_backend_message = f"{backend}: {detail}" if detail else backend
        self.update()

    def _sync_gpu_update(self) -> None:
        if self._gpu_canvas is not None and not self._gpu_canvas._gpu_failed:
            self._gpu_canvas.update()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        if self._gpu_canvas is not None and hasattr(self._gpu_canvas, "setGeometry"):
            self._gpu_canvas.setGeometry(0, 0, max(1, self.width()), max(1, self.height()))

    def _render_scene_opengl(self, pipe: CinematicPbrShaderPipeline, w: int, h: int) -> None:
        """Render all 51 anatomical PBR .glb armor meshes + 3D store .glb items via GLSL 330 Core shaders."""
        suit = self.engine.current_suit
        suit_pri = QColor(getattr(suit, "primary_color", "#38BDF8"))
        suit_glow = QColor(getattr(suit, "glow_color", "#22D3EE"))
        prop_vec = getattr(suit, "proportion_xyz", (1.0, 1.0, 1.0))
        px, py, pz = float(prop_vec[0]), float(prop_vec[1]), float(prop_vec[2])
        pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)
        morph = max(0.0, min(1.0, self.solid_morph))
        nanotech_wave_y = -1.35 + morph * 2.85

        # Camera matrices from Mouse Orbit / Pan / Zoom & Two-Hand Transform
        cam_dist = 5.4 / max(0.35, float(self.engine.camera_zoom))
        yaw_r = math.radians(float(self.engine.camera_yaw))
        pitch_r = math.radians(max(-80.0, min(80.0, float(self.engine.camera_pitch))))
        pan_x = self._pan_offset[0] * 0.0055
        pan_y = -self._pan_offset[1] * 0.0055
        cam_eye = (
            math.sin(yaw_r) * math.cos(pitch_r) * cam_dist - pan_x,
            math.sin(pitch_r) * cam_dist + 0.08 - pan_y,
            math.cos(yaw_r) * math.cos(pitch_r) * cam_dist,
        )
        cam_target = (-pan_x, 0.08 - pan_y, 0.0)
        proj = mat4_perspective(42.0, max(1, w) / float(max(1, h)), 0.1, 50.0)
        view = mat4_look_at(cam_eye, cam_target, (0.0, 1.0, 0.0))
        light_vp = mat4_ortho(-2.6, 2.6, -2.6, 2.6, 0.5, 14.0) @ mat4_look_at((-2.4, 3.8, 3.6), (0.0, 0.0, 0.0), (0.0, 1.0, 0.0))

        comps = self.engine.list_components()
        highlighted = self.interaction.get_highlight()

        # Precompute model matrices for all 51 components
        comp_models: list[tuple[ArmorComponent, np.ndarray]] = []
        for comp in comps:
            if comp.mesh is None:
                continue
            pos = (comp.position[0] * px, comp.position[1] * py, comp.position[2] * pz)
            scl = (comp.scale[0] * px, comp.scale[1] * py, comp.scale[2] * pz)
            comp_models.append((comp, mat4_trs(position=pos, rotation_deg=comp.rotation, scale_xyz=scl)))

        # Pass 1: Directional Shadow Map Depth Pass (into FBO)
        pipe.begin_shadow_pass(light_vp)
        for comp, model in comp_models:
            if comp.mesh is not None:
                pipe.draw_shadow_mesh(comp.mesh, model)
        pipe.end_shadow_pass(w, h)

        # Pass 2: Main Cook-Torrance PBR + Studio IBL + PCF Shadows + Nanotech Morph Pass
        pipe.begin_pbr_pass(
            view,
            proj,
            light_vp,
            cam_eye,
            solid_morph=morph,
            nanotech_wave_y=nanotech_wave_y,
            time_sec=self._pulse_phase,
            scan_y=self._scan_y,
            holo_rgb=(suit_pri.red() / 255.0, suit_pri.green() / 255.0, suit_pri.blue() / 255.0),
        )

        total_tris = 0
        drawn_comps = 0
        g = pipe.gl

        opaque_items = [(c, m) for c, m in comp_models if c.state == AssemblyState.ATTACHED and morph >= 0.85]
        trans_items = [(c, m) for c, m in comp_models if not (c.state == AssemblyState.ATTACHED and morph >= 0.85)]

        def _submit(comp: ArmorComponent, model: np.ndarray) -> None:
            nonlocal total_tris, drawn_comps
            is_sel = comp.component_id == self.engine.selected_id
            is_hi = highlighted == ("component", comp.component_id)
            is_att = comp.state == AssemblyState.ATTACHED
            is_aln = comp.state == AssemblyState.ALIGNING
            zone_fill, _zone_edge, zone_em = self._real_suit_zone_colors(comp.component_id, suit)

            mat = comp.mesh.material if comp.mesh is not None else None
            metallic = mat.metallic_factor if mat is not None else 0.90
            roughness = mat.roughness_factor if mat is not None else 0.22
            emissive = mat.emissive_factor if mat is not None else (0.0, 0.0, 0.0)

            if is_aln:
                rgba = (0.14, 0.86, 0.96, 0.88)
                emissive = (0.18, 0.72, 0.88)
            elif is_sel or is_hi:
                rgba = (0.98, 0.72, 0.14, 0.96)
                emissive = (0.45, 0.30, 0.04)
            elif zone_em and is_att:
                em_boost = 0.85 + 0.35 * pulse
                rgba = (zone_fill.red() / 255.0, zone_fill.green() / 255.0, zone_fill.blue() / 255.0, 1.0)
                emissive = (
                    (suit_glow.red() / 255.0) * em_boost,
                    (suit_glow.green() / 255.0) * em_boost,
                    (suit_glow.blue() / 255.0) * em_boost,
                )
            else:
                # Blend suit metallic theme with glTF PBR baseColorFactor
                z_r, z_g, z_b = zone_fill.red() / 255.0, zone_fill.green() / 255.0, zone_fill.blue() / 255.0
                alpha = 1.0 if is_att else (0.55 + 0.35 * morph)
                rgba = (z_r, z_g, z_b, alpha)

            total_tris += pipe.draw_pbr_mesh(
                comp.mesh,  # type: ignore[arg-type]
                model,
                base_color_rgba=rgba,
                metallic=metallic,
                roughness=roughness,
                emissive_rgb=emissive,
            )
            drawn_comps += 1

        g.glDepthMask(g.GL_TRUE)
        for comp, model in opaque_items:
            _submit(comp, model)

        if trans_items:
            g.glDepthMask(g.GL_FALSE)
            for comp, model in trans_items:
                _submit(comp, model)
            g.glDepthMask(g.GL_TRUE)

        # Pass 3: Render spawned 3D Armory Store .glb items in the same PBR shader pass
        if self.armory_store is not None:
            for sp in self.armory_store.list_spawned():
                item = self.armory_store.get_item(sp.item_id)
                glb_mesh = self.armory_store.load_item_glb_mesh(sp.item_id)
                if item is None or glb_mesh is None or len(glb_mesh.vertices) == 0:
                    continue
                ac = QColor(item.accent_color)
                verts = glb_mesh.vertices.astype(np.float32)
                span = max(0.05, float(np.max(np.linalg.norm(verts - np.mean(verts, axis=0), axis=1))))
                s_norm = 0.24 / span
                s_model = mat4_trs(
                    position=sp.position,
                    rotation_deg=(0.0, (self._pulse_phase * 45.0) % 360.0, 0.0),
                    scale_xyz=(s_norm, s_norm, s_norm),
                )
                mat = glb_mesh.material
                total_tris += pipe.draw_pbr_mesh(
                    glb_mesh,
                    s_model,
                    base_color_rgba=(ac.red() / 255.0, ac.green() / 255.0, ac.blue() / 255.0, 0.96),
                    metallic=mat.metallic_factor if mat is not None else 0.92,
                    roughness=mat.roughness_factor if mat is not None else 0.20,
                    emissive_rgb=(0.35, 0.28, 0.05) if self._dragging_store_item_id == sp.item_id else (0.04, 0.10, 0.14),
                )

        self.last_gpu_triangles_drawn = total_tris
        self.last_gpu_components_drawn = drawn_comps

    def set_hand_cursor(
        self,
        world_pos: Optional[tuple[float, float, float]],
        gesture_label: str,
        screen_px: Optional[tuple[float, float]] = None,
    ) -> None:
        self._hand_cursor_world = world_pos
        self._hand_cursor_px = screen_px
        self._hand_gesture_label = gesture_label
        self.update()

    def apply_pan_delta(self, dx: float, dy: float) -> None:
        self._pan_offset = (
            max(-280.0, min(280.0, self._pan_offset[0] + dx)),
            max(-210.0, min(210.0, self._pan_offset[1] + dy)),
        )
        self._sync_gpu_update()
        self.update()

    def reset_view_offset(self) -> None:
        self._pan_offset = (0.0, 0.0)
        self.update()

    def advance_animation(self) -> None:
        self._pulse_phase = (self._pulse_phase + 0.075) % (2.0 * math.pi)
        if self.engine.mode == WorkshopMode.AUTOMATIC_ASSEMBLY:
            self.engine.step_smooth_assembly(1.0 / 30.0)
        if abs(self.solid_morph - self.target_solid_morph) > 0.001:
            step = 0.085
            if self.solid_morph < self.target_solid_morph:
                self.solid_morph = min(self.target_solid_morph, self.solid_morph + step)
            else:
                self.solid_morph = max(self.target_solid_morph, self.solid_morph - step)
        if self.scan_active:
            self._scan_y += 0.045
            if self._scan_y > 1.55:
                self._scan_y = -1.45
        if self.engine.auto_rotate:
            self.engine.rotate_camera(0.85, 0.0)
        self._sync_gpu_update()
        self.update()

    def _project_points(self, pts_world: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        w, h = max(1, self.width()), max(1, self.height())
        cam_rot = _rot_matrix_xyz(self.engine.camera_pitch, self.engine.camera_yaw, 0.0)
        cam_pts = pts_world @ cam_rot.T
        cam_dist = 5.4 / max(0.35, self.engine.camera_zoom)
        z_cam = cam_dist - cam_pts[:, 2]
        z_safe = np.maximum(0.35, z_cam)
        focal = min(w, h) * 1.15
        sx = (cam_pts[:, 0] * focal / z_safe) + (w * 0.5) + self._pan_offset[0]
        sy = (-cam_pts[:, 1] * focal / z_safe) + (h * 0.52) + self._pan_offset[1]
        return np.stack([sx, sy], axis=1), z_safe

    def _draw_ambient_particles(self, painter: QPainter, suit: Any, pulse: float) -> None:
        p_style = getattr(suit, "particle_style", "TECH_DUST")
        col = QColor(getattr(suit, "secondary_color", "#22D3EE"))
        glow = QColor(getattr(suit, "glow_color", "#38BDF8"))
        pts_world = []
        for ang, rad, y0, spd in self._particles:
            a = float(ang) + self._pulse_phase * float(spd) * (1.6 if p_style == "NANOTECH_SWARM" else 0.7)
            y = float(y0) + math.sin(self._pulse_phase + float(ang)) * (0.18 if p_style == "FORGE_SPARKS" else 0.08)
            pts_world.append([math.cos(a) * float(rad), y, math.sin(a) * float(rad)])
        p2, depths = self._project_points(np.array(pts_world, dtype=np.float32))
        painter.setPen(Qt.NoPen)
        for i in range(len(p2)):
            c = glow if (i % 3 == 0) else col
            alpha = max(35, min(195, int(130 - float(depths[i]) * 12 + 35 * pulse)))
            painter.setBrush(QBrush(QColor(c.red(), c.green(), c.blue(), alpha)))
            rad_px = 2.4 if p_style in ("NANOTECH_SWARM", "FORGE_SPARKS") else 1.7
            painter.drawEllipse(QPointF(float(p2[i, 0]), float(p2[i, 1])), rad_px, rad_px)

    def _draw_suit_hologram_fx(self, painter: QPainter, suit: Any, pulse: float) -> None:
        """Render distinct 3D holographic FX overlays tailored to each of the 7 Iron Man suits."""
        style = getattr(suit, "hologram_style", "CLASSIC_CALIBRATION_RINGS")
        pri = QColor(getattr(suit, "primary_color", "#38BDF8"))
        sec = QColor(getattr(suit, "secondary_color", "#22D3EE"))
        glow = QColor(getattr(suit, "glow_color", "#22D3EE"))
        px, _py, _pz = getattr(suit, "proportion_xyz", (1.0, 1.0, 1.0))

        # Concentric floor emitter rings tinted to active suit
        for radius, alpha, col in ((1.22 * px, 90, pri), (0.76 * px, 130, sec)):
            ring_pts = [
                [math.cos(2.0 * math.pi * i / 24.0 + self._pulse_phase * 0.25) * radius, -1.44,
                 math.sin(2.0 * math.pi * i / 24.0 + self._pulse_phase * 0.25) * radius]
                for i in range(25)
            ]
            p2, _ = self._project_points(np.array(ring_pts, dtype=np.float32))
            rc = QColor(col)
            rc.setAlpha(int(alpha + 28 * pulse))
            painter.setPen(QPen(rc, 1.3))
            for i in range(len(p2) - 1):
                painter.drawLine(QPointF(float(p2[i, 0]), float(p2[i, 1])), QPointF(float(p2[i + 1, 0]), float(p2[i + 1, 1])))

        if style == "INDUSTRIAL_BLUEPRINT_FORGE":
            # MARK I: mechanical drafting blueprint crosshairs + vertical engineering callout ticks
            bp_segs = [
                ([-1.15, 1.35, 0.0], [-1.15, -1.35, 0.0]),
                ([1.15, 1.35, 0.0], [1.15, -1.35, 0.0]),
                ([-1.15, 0.55, 0.0], [1.15, 0.55, 0.0]),
                ([-1.15, -0.35, 0.0], [1.15, -0.35, 0.0]),
            ]
            c = QColor(sec)
            c.setAlpha(125)
            painter.setPen(QPen(c, 1.1, Qt.DashDotLine))
            for a, b in bp_segs:
                p2, _ = self._project_points(np.array([a, b], dtype=np.float32))
                painter.drawLine(QPointF(float(p2[0, 0]), float(p2[0, 1])), QPointF(float(p2[1, 0]), float(p2[1, 1])))

        elif style == "CLASSIC_CALIBRATION_RINGS":
            # MARK III: rotating Stark engineering calibration rings around torso
            for y_off, rad in ((0.48, 0.78), (0.12, 0.65)):
                pts = [
                    [math.cos(2.0 * math.pi * i / 20.0 + self._pulse_phase) * rad, y_off,
                     math.sin(2.0 * math.pi * i / 20.0 + self._pulse_phase) * rad]
                    for i in range(21)
                ]
                p2, _ = self._project_points(np.array(pts, dtype=np.float32))
                c = QColor(sec)
                c.setAlpha(115)
                painter.setPen(QPen(c, 1.2, Qt.DashLine))
                for i in range(len(p2) - 1):
                    painter.drawLine(QPointF(float(p2[i, 0]), float(p2[i, 1])), QPointF(float(p2[i + 1, 0]), float(p2[i + 1, 1])))

        elif style == "COMBAT_THRUSTER_PODS":
            # MARK VII: shoulder pod brackets + dorsal booster plumes
            pods = np.array([
                [-0.52, 0.72, -0.18], [-0.66, 0.86, -0.34],
                [0.52, 0.72, -0.18], [0.66, 0.86, -0.34],
                [-0.22, 0.42, -0.32], [-0.28, 0.12, -0.58],
                [0.22, 0.42, -0.32], [0.28, 0.12, -0.58],
            ], dtype=np.float32)
            p2, _ = self._project_points(pods)
            c = QColor(sec)
            c.setAlpha(int(150 + 70 * pulse))
            painter.setPen(QPen(c, 2.0))
            for i in range(0, len(p2), 2):
                painter.drawLine(QPointF(float(p2[i, 0]), float(p2[i, 1])), QPointF(float(p2[i + 1, 0]), float(p2[i + 1, 1])))
                painter.drawEllipse(QPointF(float(p2[i + 1, 0]), float(p2[i + 1, 1])), 5, 5)

        elif style == "PREHENSILE_FLIGHT_LINKS":
            # MARK XLII: golden prehensile telemetry vectors from core to modular limbs
            core = np.array([[0.0, 0.48, 0.16]], dtype=np.float32)
            targets = np.array([
                [-0.55, 0.62, 0.0], [0.55, 0.62, 0.0],
                [-0.72, 0.05, 0.08], [0.72, 0.05, 0.08],
                [-0.28, -0.78, 0.05], [0.28, -0.78, 0.05],
            ], dtype=np.float32)
            c2, _ = self._project_points(core)
            t2, _ = self._project_points(targets)
            lc = QColor(pri)
            lc.setAlpha(int(130 + 75 * pulse))
            painter.setPen(QPen(lc, 1.3, Qt.DotLine))
            for i in range(len(t2)):
                painter.drawLine(QPointF(float(c2[0, 0]), float(c2[0, 1])), QPointF(float(t2[i, 0]), float(t2[i, 1])))
                painter.drawEllipse(QPointF(float(t2[i, 0]), float(t2[i, 1])), 4, 4)

        elif style == "HULKBUSTER_EXO_ARRAY":
            # MARK XLIV: multi-node high-output Arc Array (chest, shoulders, knees)
            nodes = np.array([
                [0.0, 0.56, 0.30],
                [-0.58, 0.78, 0.20], [0.58, 0.78, 0.20],
                [-0.32, -0.58, 0.24], [0.32, -0.58, 0.24],
            ], dtype=np.float32)
            n2, _ = self._project_points(nodes)
            gc = QColor(glow)
            gc.setAlpha(int(165 + 80 * pulse))
            painter.setPen(QPen(gc, 2.2))
            painter.setBrush(QBrush(QColor(gc.red(), gc.green(), gc.blue(), 75)))
            for i in range(len(n2)):
                painter.drawEllipse(QPointF(float(n2[i, 0]), float(n2[i, 1])), 12 if i == 0 else 7, 12 if i == 0 else 7)

        elif style == "NANOTECH_REPULSOR_WINGS":
            # MARK L (50): fanned Bleeding Edge Nano-Repulsor Wing blades
            wing_segs = [
                ([-0.18, 0.56, -0.22], [-0.92, 0.96, -0.52]),
                ([-0.20, 0.44, -0.22], [-1.06, 0.62, -0.58]),
                ([-0.18, 0.32, -0.22], [-0.88, 0.22, -0.48]),
                ([0.18, 0.56, -0.22], [0.92, 0.96, -0.52]),
                ([0.20, 0.44, -0.22], [1.06, 0.62, -0.58]),
                ([0.18, 0.32, -0.22], [0.88, 0.22, -0.48]),
            ]
            wc = QColor(glow)
            wc.setAlpha(int(155 + 85 * pulse))
            painter.setPen(QPen(wc, 2.0))
            for a, b in wing_segs:
                p2, _ = self._project_points(np.array([a, b], dtype=np.float32))
                painter.drawLine(QPointF(float(p2[0, 0]), float(p2[0, 1])), QPointF(float(p2[1, 0]), float(p2[1, 1])))
                painter.drawEllipse(QPointF(float(p2[1, 0]), float(p2[1, 1])), 4, 4)

        elif style == "ENDGAME_LIGHTNING_REFOCUSER":
            # MARK LXXXV (85): 6-node Back Lightning Refocuser + Holo-Energy Shield ring
            ref_nodes = [
                ([-0.14, 0.64, -0.22], [-0.62, 1.05, -0.44]),
                ([-0.16, 0.54, -0.22], [-0.84, 0.82, -0.48]),
                ([-0.14, 0.44, -0.22], [-0.74, 0.52, -0.44]),
                ([0.14, 0.64, -0.22], [0.62, 1.05, -0.44]),
                ([0.16, 0.54, -0.22], [0.84, 0.82, -0.48]),
                ([0.14, 0.44, -0.22], [0.74, 0.52, -0.44]),
            ]
            gc = QColor(glow)
            gc.setAlpha(int(160 + 85 * pulse))
            sc = QColor(sec)
            sc.setAlpha(int(150 + 70 * pulse))
            for a, b in ref_nodes:
                p2, _ = self._project_points(np.array([a, b], dtype=np.float32))
                painter.setPen(QPen(sc, 1.8))
                painter.drawLine(QPointF(float(p2[0, 0]), float(p2[0, 1])), QPointF(float(p2[1, 0]), float(p2[1, 1])))
                painter.setPen(QPen(gc, 2.2))
                painter.drawEllipse(QPointF(float(p2[1, 0]), float(p2[1, 1])), 5, 5)
            shield_pts = [
                [0.68 + math.cos(2.0 * math.pi * i / 16.0) * 0.28, 0.14 + math.sin(2.0 * math.pi * i / 16.0) * 0.28, 0.32]
                for i in range(17)
            ]
            sp2, _ = self._project_points(np.array(shield_pts, dtype=np.float32))
            painter.setPen(QPen(QColor(glow.red(), glow.green(), glow.blue(), int(135 + 60 * pulse)), 1.5))
            for i in range(len(sp2) - 1):
                painter.drawLine(QPointF(float(sp2[i, 0]), float(sp2[i, 1])), QPointF(float(sp2[i + 1, 0]), float(sp2[i + 1, 1])))

    def set_render_mode(self, mode: str, instant: bool = False) -> None:
        norm = str(mode).strip().upper()
        self.render_mode = "HOLOGRAM" if norm == "HOLOGRAM" else "REAL_SUIT"
        self.target_solid_morph = 0.0 if self.render_mode == "HOLOGRAM" else 1.0
        if instant:
            self.solid_morph = self.target_solid_morph
        self._sync_gpu_update()
        self.update()

    @staticmethod
    def _real_suit_zone_colors(comp_id: str, suit: Any) -> tuple[QColor, QColor, bool]:
        """Map each armor component to authentic multi-zone metallic Iron Man paint (primary, gold/secondary, joint, emissive)."""
        cid = comp_id.lower()
        emissive_ids = {
            "torso_arc_reactor",
            "hand_repulsor_left",
            "hand_repulsor_right",
            "head_eye_left",
            "head_eye_right",
        }
        gold_secondary_ids = {
            "head_faceplate",
            "arm_upper_left",
            "arm_upper_right",
            "leg_thigh_left",
            "leg_thigh_right",
            "torso_abdomen",
            "leg_pelvis",
            "leg_hip_left",
            "leg_hip_right",
        }
        joint_ids = {
            "head_neck",
            "torso_shoulder_conn_left",
            "torso_shoulder_conn_right",
            "arm_elbow_left",
            "arm_elbow_right",
            "arm_wrist_left",
            "arm_wrist_right",
            "leg_knee_left",
            "leg_knee_right",
            "leg_ankle_left",
            "leg_ankle_right",
        }
        if cid in emissive_ids:
            em = QColor(getattr(suit, "real_emissive_color", getattr(suit, "glow_color", "#38BDF8")))
            return em, em, True
        if cid in gold_secondary_ids:
            fill = QColor(getattr(suit, "real_secondary_color", "#D97706"))
            edge = QColor(max(20, int(fill.red() * 0.48)), max(16, int(fill.green() * 0.45)), max(10, int(fill.blue() * 0.42)), 200)
            return fill, edge, False
        if cid in joint_ids:
            fill = QColor(getattr(suit, "real_joint_color", "#334155"))
            edge = QColor(15, 23, 42, 210)
            return fill, edge, False
        fill = QColor(getattr(suit, "real_primary_color", "#B91C1C"))
        edge = QColor(max(18, int(fill.red() * 0.42)), max(12, int(fill.green() * 0.42)), max(12, int(fill.blue() * 0.42)), 205)
        return fill, edge, False

    def _draw_armory_gadgets_and_fx(self, painter: QPainter, prop_vec: np.ndarray, pulse: float) -> None:
        """Render equipped Stark Armory gadgets, grabbable 3D store objects, and live weapon/shield/thruster FX."""
        self._projected_store_items.clear()
        if self.armory_store is None:
            return

        # 1. Equipped gadgets mounted onto the suit
        for item in self.armory_store.list_equipped():
            pos_w = np.array([np.array(item.mount_position, dtype=np.float32) * prop_vec], dtype=np.float32)
            p2, _ = self._project_points(pos_w)
            gx, gy = float(p2[0, 0]), float(p2[0, 1])
            ac = QColor(item.accent_color)
            painter.setPen(QPen(QColor(ac.red(), ac.green(), ac.blue(), 220), 1.8))
            painter.setBrush(QBrush(QColor(ac.red(), ac.green(), ac.blue(), int(95 + 55 * pulse))))
            painter.drawEllipse(QPointF(gx, gy), 7.5, 7.5)

        # 2. Spawned 3D Store Objects ready to grab & drag onto the suit
        for sp in self.armory_store.list_spawned():
            item = self.armory_store.get_item(sp.item_id)
            if item is None:
                continue
            pos_w = np.array([np.array(sp.position, dtype=np.float32)], dtype=np.float32)
            mnt_w = np.array([np.array(item.mount_position, dtype=np.float32) * prop_vec], dtype=np.float32)
            p2, d2 = self._project_points(pos_w)
            m2, _ = self._project_points(mnt_w)
            sx, sy = float(p2[0, 0]), float(p2[0, 1])
            mx, my = float(m2[0, 0]), float(m2[0, 1])
            self._projected_store_items[sp.item_id] = (sx, sy, float(d2[0]))

            ac = QColor(item.accent_color)
            # Guide line to mount slot on suit
            painter.setPen(QPen(QColor(ac.red(), ac.green(), ac.blue(), 155), 1.4, Qt.DotLine))
            painter.drawLine(QPointF(sx, sy), QPointF(mx, my))
            painter.drawEllipse(QPointF(mx, my), 10, 10)

            # Render real .glb 3D mesh for the spawned marketplace armor piece when available
            glb_mesh = self.armory_store.load_item_glb_mesh(sp.item_id)
            if glb_mesh is not None and len(glb_mesh.vertices) > 0:
                verts = glb_mesh.vertices.astype(np.float32)
                centered = verts - np.mean(verts, axis=0)
                span = max(0.05, float(np.max(np.linalg.norm(centered, axis=1))))
                world_m = (centered / span) * 0.24 + np.array(sp.position, dtype=np.float32)
                mp2, _md = self._project_points(world_m)
                painter.setPen(QPen(QColor("#FACC15") if self._dragging_store_item_id == sp.item_id else ac, 1.5))
                painter.setBrush(QBrush(QColor(ac.red(), ac.green(), ac.blue(), 175)))
                for f in glb_mesh.faces[:48]:
                    valid = [idx for idx in f if idx < len(mp2)]
                    if len(valid) >= 3:
                        painter.drawPolygon(QPolygonF([QPointF(float(mp2[idx, 0]), float(mp2[idx, 1])) for idx in valid]))
                r = 16.0
            else:
                r = 14.0 + 2.5 * pulse
                diamond = QPolygonF([
                    QPointF(sx, sy - r),
                    QPointF(sx + r, sy),
                    QPointF(sx, sy + r),
                    QPointF(sx - r, sy),
                ])
                painter.setPen(QPen(QColor("#FACC15") if self._dragging_store_item_id == sp.item_id else ac, 2.2))
                painter.setBrush(QBrush(QColor(ac.red(), ac.green(), ac.blue(), 135)))
                painter.drawPolygon(diamond)
            painter.setPen(QColor("#FFFFFF"))
            painter.setFont(QFont("Consolas", 8, QFont.Bold))
            painter.drawText(int(sx - 46), int(sy - r - 6), f"GRAB: {item.name[:16]}")

        # 3. Live 3D Activation FX
        for fx in self.armory_store.get_active_fx():
            ac = QColor(fx.accent_color)
            orig = np.array(fx.origin, dtype=np.float32) * prop_vec
            o2, _ = self._project_points(np.array([orig], dtype=np.float32))
            ox, oy = float(o2[0, 0]), float(o2[0, 1])

            if fx.fx_type in ("UNIBEAM", "REPULSOR"):
                target = orig + np.array([0.0 if fx.fx_type == "UNIBEAM" else (0.55 if orig[0] >= 0 else -0.55), 0.05, 1.9], dtype=np.float32)
                t2, _ = self._project_points(np.array([target], dtype=np.float32))
                tx, ty = float(t2[0, 0]), float(t2[0, 1])
                painter.setPen(QPen(QColor(ac.red(), ac.green(), ac.blue(), 140), 16 if fx.fx_type == "UNIBEAM" else 10))
                painter.drawLine(QPointF(ox, oy), QPointF(tx, ty))
                painter.setPen(QPen(QColor(255, 255, 255, 240), 5 if fx.fx_type == "UNIBEAM" else 3))
                painter.drawLine(QPointF(ox, oy), QPointF(tx, ty))
            elif fx.fx_type == "SHIELD":
                painter.setPen(QPen(QColor(ac.red(), ac.green(), ac.blue(), 220), 2.5))
                painter.setBrush(QBrush(QColor(ac.red(), ac.green(), ac.blue(), 75)))
                painter.drawEllipse(QPointF(ox, oy), 54 + 8 * pulse, 54 + 8 * pulse)
            elif fx.fx_type == "BLADE":
                tip = orig + np.array([0.55, -0.35, 0.55], dtype=np.float32)
                t2, _ = self._project_points(np.array([tip], dtype=np.float32))
                painter.setPen(QPen(QColor(ac.red(), ac.green(), ac.blue(), 230), 6))
                painter.drawLine(QPointF(ox, oy), QPointF(float(t2[0, 0]), float(t2[0, 1])))
                painter.setPen(QPen(QColor(255, 255, 255, 235), 2))
                painter.drawLine(QPointF(ox, oy), QPointF(float(t2[0, 0]), float(t2[0, 1])))
            elif fx.fx_type in ("MISSILES", "FLAME", "THRUSTER"):
                for spread in (-0.28, 0.0, 0.28):
                    dy = -0.95 if fx.fx_type == "THRUSTER" else 0.25
                    dz = -0.35 if fx.fx_type == "THRUSTER" else 1.25
                    end = orig + np.array([spread, dy, dz], dtype=np.float32)
                    e2, _ = self._project_points(np.array([end], dtype=np.float32))
                    painter.setPen(QPen(QColor(ac.red(), ac.green(), ac.blue(), 220), 4))
                    painter.drawLine(QPointF(ox, oy), QPointF(float(e2[0, 0]), float(e2[0, 1])))
            elif fx.fx_type in ("LIGHTNING", "WINGS"):
                for sgn in (-1.0, 1.0):
                    p_mid = orig + np.array([sgn * 0.55, 0.35 + 0.1 * pulse, -0.2], dtype=np.float32)
                    p_end = orig + np.array([sgn * 1.15, 0.65, 0.45], dtype=np.float32)
                    pts2, _ = self._project_points(np.array([orig, p_mid, p_end], dtype=np.float32))
                    painter.setPen(QPen(QColor(ac.red(), ac.green(), ac.blue(), 230), 3.0))
                    painter.drawLine(QPointF(float(pts2[0, 0]), float(pts2[0, 1])), QPointF(float(pts2[1, 0]), float(pts2[1, 1])))
                    painter.drawLine(QPointF(float(pts2[1, 0]), float(pts2[1, 1])), QPointF(float(pts2[2, 0]), float(pts2[2, 1])))
            else:  # HUD targeting lock
                painter.setPen(QPen(QColor(ac.red(), ac.green(), ac.blue(), 230), 2.0))
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(QPointF(ox, oy), 28 + 6 * pulse, 28 + 6 * pulse)
                painter.drawLine(QPointF(ox - 36, oy), QPointF(ox + 36, oy))
                painter.drawLine(QPointF(ox, oy - 36), QPointF(ox, oy + 36))

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()

        gpu_active = self.is_gpu_rendering_active
        # Stark Lab Deep Midnight Background + subtle scanlines (only in CPU fallback; GPU clears its own framebuffer)
        if not gpu_active:
            painter.fillRect(0, 0, w, h, QColor("#060911"))
            painter.setPen(QPen(QColor(34, 211, 238, 9), 1))
            for sy in range(0, h, 8):
                painter.drawLine(0, sy, w, sy)

        suit = self.engine.current_suit
        suit_pri = QColor(getattr(suit, "primary_color", "#38BDF8"))
        suit_sec = QColor(getattr(suit, "secondary_color", "#22D3EE"))
        suit_glow = QColor(getattr(suit, "glow_color", "#22D3EE"))
        prop_vec = np.array(getattr(suit, "proportion_xyz", (1.0, 1.0, 1.0)), dtype=np.float32)
        pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)

        # 1. 3D Holographic Floor Grid (CPU fallback only; GPU renders grid in OpenGL)
        if not gpu_active:
            grid_pen = QPen(QColor(suit_pri.red(), suit_pri.green(), suit_pri.blue(), 42), 1)
            painter.setPen(grid_pen)
            for g in np.linspace(-2.0, 2.0, 9):
                for seg in (
                    np.array([[g, -1.45, -2.0], [g, -1.45, 2.0]], dtype=np.float32),
                    np.array([[-2.0, -1.45, g], [2.0, -1.45, g]], dtype=np.float32),
                ):
                    p2, _ = self._project_points(seg)
                    painter.drawLine(QPointF(float(p2[0, 0]), float(p2[0, 1])), QPointF(float(p2[1, 0]), float(p2[1, 1])))

        # 1b. Ambient suit-specific atmospheric particles
        self._draw_ambient_particles(painter, suit, pulse)

        # 2. Target attachment sockets + mesh projection
        comps = self.engine.list_components()
        self._projected_centers.clear()
        draw_queue: list[tuple[float, ArmorComponent, np.ndarray, np.ndarray, np.ndarray]] = []
        highlighted = self.interaction.get_highlight()

        for comp in comps:
            if comp.mesh is None:
                continue
            if comp.state != AssemblyState.ATTACHED:
                t_arr = np.array([np.array(comp.target_position, dtype=np.float32) * prop_vec], dtype=np.float32)
                tp2, _ = self._project_points(t_arr)
                tx, ty = float(tp2[0, 0]), float(tp2[0, 1])
                is_sel = comp.component_id == self.engine.selected_id
                sock_col = QColor("#22D3EE") if is_sel else QColor(suit_pri.red(), suit_pri.green(), suit_pri.blue(), 70)
                painter.setPen(QPen(sock_col, 2 if is_sel else 1, Qt.DashLine))
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(QPointF(tx, ty), 9 if is_sel else 4, 9 if is_sel else 4)

            rmat = _rot_matrix_xyz(*comp.rotation)
            scaled = comp.mesh.vertices * np.array(comp.scale, dtype=np.float32) * prop_vec
            pos_scaled = np.array(comp.position, dtype=np.float32) * prop_vec
            world_verts = (scaled @ rmat.T) + pos_scaled
            proj2d, depths = self._project_points(world_verts)
            draw_queue.append((float(np.mean(depths)), comp, proj2d, depths, world_verts))

            cp2, cd = self._project_points(np.array([pos_scaled], dtype=np.float32))
            self._projected_centers[comp.component_id] = (float(cp2[0, 0]), float(cp2[0, 1]), float(cd[0]))

        # 3. Back-to-front depth sort + CPU Lambertian/Blinn-Phong shading (skipped when GPU OpenGL is active)
        if gpu_active:
            draw_queue.clear()
        draw_queue.sort(key=lambda item: item[0], reverse=True)
        key_light = np.array([-0.45, 0.72, 0.53], dtype=np.float32)
        key_light /= max(1e-6, float(np.linalg.norm(key_light)))
        rim_light = np.array([0.55, 0.25, -0.79], dtype=np.float32)
        rim_light /= max(1e-6, float(np.linalg.norm(rim_light)))

        morph = max(0.0, min(1.0, self.solid_morph))
        is_real_suit = morph >= 0.5
        for _depth, comp, proj2d, depths, world_verts in draw_queue:
            is_selected = comp.component_id == self.engine.selected_id
            is_highlighted = highlighted == ("component", comp.component_id)
            is_attached = comp.state == AssemblyState.ATTACHED
            is_aligning = comp.state == AssemblyState.ALIGNING
            is_glow = comp.component_id in ("torso_arc_reactor", "hand_repulsor_left", "hand_repulsor_right", "head_eye_left", "head_eye_right")

            zone_fill, zone_edge, zone_emissive = self._real_suit_zone_colors(comp.component_id, suit)
            holo_r, holo_g, holo_b = max(14, int(suit_pri.red() * 0.55)), max(14, int(suit_pri.green() * 0.55)), max(18, int(suit_pri.blue() * 0.55))
            if is_aligning:
                edge_col = QColor("#22D3EE")
                base_rgba = (34, 211, 238, int(150 + 70 * morph))
            elif is_selected or is_highlighted:
                edge_col = QColor("#FACC15")
                base_rgba = (
                    int(245 + (min(255, zone_fill.red() + 45) - 245) * morph),
                    int(158 + (min(255, zone_fill.green() + 35) - 158) * morph),
                    int(11 + (zone_fill.blue() - 11) * morph),
                    int(130 + ((255 if is_attached else 195) - 130) * morph),
                )
            elif (zone_emissive or is_glow) and is_attached:
                edge_col = zone_fill if is_real_suit else suit_glow
                base_rgba = (
                    int(suit_glow.red() + (zone_fill.red() - suit_glow.red()) * morph),
                    int(suit_glow.green() + (zone_fill.green() - suit_glow.green()) * morph),
                    int(suit_glow.blue() + (zone_fill.blue() - suit_glow.blue()) * morph),
                    int((165 + 75 * pulse) * (1.0 - morph) + 255 * morph),
                )
            elif is_attached:
                edge_col = QColor(
                    int(suit_pri.red() + (zone_edge.red() - suit_pri.red()) * morph),
                    int(suit_pri.green() + (zone_edge.green() - suit_pri.green()) * morph),
                    int(suit_pri.blue() + (zone_edge.blue() - suit_pri.blue()) * morph),
                    int(215 - 15 * morph),
                )
                base_rgba = (
                    int(holo_r + (zone_fill.red() - holo_r) * morph),
                    int(holo_g + (zone_fill.green() - holo_g) * morph),
                    int(holo_b + (zone_fill.blue() - holo_b) * morph),
                    int(148 + (255 - 148) * morph),
                )
            else:
                edge_col = QColor(suit_sec.red(), suit_sec.green(), suit_sec.blue(), 185)
                base_rgba = (
                    int(max(12, int(suit_pri.red() * 0.28)) + (zone_fill.red() - max(12, int(suit_pri.red() * 0.28))) * morph),
                    int(max(14, int(suit_pri.green() * 0.28)) + (zone_fill.green() - max(14, int(suit_pri.green() * 0.28))) * morph),
                    int(max(20, int(suit_pri.blue() * 0.30)) + (zone_fill.blue() - max(20, int(suit_pri.blue() * 0.30))) * morph),
                    int(98 + (175 - 98) * morph),
                )

            if not self.wireframe_only:
                painter.setPen(Qt.NoPen)
                face_items: list[tuple[float, tuple[int, ...]]] = []
                n_pts = len(proj2d)
                for face in comp.mesh.faces:
                    valid = [idx for idx in face if idx < n_pts]
                    if len(valid) >= 3:
                        face_items.append((float(np.mean(depths[valid])), tuple(valid)))
                face_items.sort(key=lambda item: item[0], reverse=True)

                br, bg, bb, ba = base_rgba
                view_dir = np.array([0.0, 0.0, 1.0], dtype=np.float32)
                half_vec = key_light + view_dir
                half_vec /= max(1e-6, float(np.linalg.norm(half_vec)))
                fill_light = np.array([0.35, -0.30, 0.88], dtype=np.float32)
                fill_light /= max(1e-6, float(np.linalg.norm(fill_light)))
                for f_depth, valid in face_items:
                    v0, v1, v2 = world_verts[valid[0]], world_verts[valid[1]], world_verts[valid[2]]
                    normal = np.cross(v1 - v0, v2 - v0)
                    n_len = float(np.linalg.norm(normal))
                    if is_real_suit and zone_emissive and is_attached:
                        shade = 1.05 + 0.18 * pulse
                        spec = 0.35
                    elif n_len > 1e-6:
                        normal = normal / n_len
                        diffuse = max(0.0, float(np.dot(normal, key_light)))
                        fill = max(0.0, float(np.dot(normal, fill_light))) * (0.28 if is_real_suit else 0.22)
                        rim = max(0.0, float(np.dot(normal, rim_light)))
                        spec_exp = 22 if is_real_suit else 14
                        spec_gain = (0.78 if is_real_suit else 0.45) if is_attached else 0.18
                        spec = (max(0.0, float(np.dot(normal, half_vec))) ** spec_exp) * spec_gain
                        shade = (0.34 if is_real_suit else 0.42) + (0.64 if is_real_suit else 0.54) * diffuse + fill + 0.30 * (rim ** 2)
                    else:
                        shade = 0.72
                        spec = 0.0
                    # Subtle depth atmospheric perspective (closer surfaces brighter & crisper)
                    depth_fog = max(0.76, min(1.08, 1.15 - float(f_depth) * 0.045))
                    shade *= depth_fog
                    spec_boost = int(spec * (145 if is_real_suit else 115))
                    sr = min(255, int(br * shade) + spec_boost)
                    sg = min(255, int(bg * shade) + spec_boost)
                    sb = min(255, int(bb * shade) + int(spec_boost * (1.02 if is_real_suit else 1.15)))
                    painter.setBrush(QBrush(QColor(sr, sg, sb, ba)))
                    poly = QPolygonF([QPointF(float(proj2d[idx, 0]), float(proj2d[idx, 1])) for idx in valid])
                    painter.drawPolygon(poly)

            painter.setPen(QPen(edge_col, 1.6 if (is_selected or is_aligning or is_highlighted) else 1.0))
            for a, b in comp.mesh.edges:
                if a < len(proj2d) and b < len(proj2d):
                    painter.drawLine(
                        QPointF(float(proj2d[a, 0]), float(proj2d[a, 1])),
                        QPointF(float(proj2d[b, 0]), float(proj2d[b, 1])),
                    )

            if is_selected and not is_attached:
                c_pt = self._projected_centers.get(comp.component_id)
                t2, _ = self._project_points(np.array([np.array(comp.target_position, dtype=np.float32) * prop_vec], dtype=np.float32))
                if c_pt is not None:
                    guide_col = QColor("#22D3EE") if is_aligning else QColor("#F59E0B")
                    painter.setPen(QPen(guide_col, 1.5, Qt.DotLine))
                    painter.drawLine(QPointF(c_pt[0], c_pt[1]), QPointF(float(t2[0, 0]), float(t2[0, 1])))

        # 3b. Suit-Specific 3D FX Overlay (subtle in Real Suit mode, full in Hologram mode)
        self._draw_suit_hologram_fx(painter, suit, pulse)
        # 3b2. Stark Armory Equipped Gadgets, Grabbable 3D Store Items & Live Weapon FX
        self._draw_armory_gadgets_and_fx(painter, prop_vec, pulse)

        # 3c. Holographic Armor Scanning Plane (when scan_active is enabled)
        if self.scan_active:
            scan_ring = np.array([
                [math.cos(2.0 * math.pi * i / 20.0) * 1.05, self._scan_y, math.sin(2.0 * math.pi * i / 20.0) * 1.05]
                for i in range(21)
            ], dtype=np.float32)
            sp2, _ = self._project_points(scan_ring)
            sc = QColor(suit_glow.red(), suit_glow.green(), suit_glow.blue(), 175)
            painter.setPen(QPen(sc, 1.6))
            for i in range(len(sp2) - 1):
                painter.drawLine(QPointF(float(sp2[i, 0]), float(sp2[i, 1])), QPointF(float(sp2[i + 1, 0]), float(sp2[i + 1, 1])))

        # 4. Hand-Tracking 3D Reticle Cursor
        if self._hand_cursor_world is not None:
            hp2, _ = self._project_points(np.array([self._hand_cursor_world], dtype=np.float32))
            hx, hy = float(hp2[0, 0]), float(hp2[0, 1])
            hc = QColor("#22D3EE") if self._hand_gesture_label == "PINCH" else QColor("#FACC15") if self._hand_gesture_label == "POINTING" else QColor("#38BDF8")
            painter.setPen(QPen(hc, 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QPointF(hx, hy), 14, 14)
            painter.drawLine(QPointF(hx - 20, hy), QPointF(hx + 20, hy))
            painter.drawLine(QPointF(hx, hy - 20), QPointF(hx, hy + 20))

        # 5. Subtle Stark Lab Telemetry Footer
        painter.setPen(QColor("#22D3EE"))
        painter.setFont(QFont("Consolas", 9, QFont.Bold))
        painter.drawText(
            14,
            h - 10,
            f"{suit.designation} [{self.render_mode} {int(self.solid_morph * 100)}% | {self.renderer_backend}]  |  INPUT: {self.interaction.mode.value}  |  "
            f"Drag Piece: Move/Snap  |  Drag Space: Orbit  |  Ctrl+Drag: Pan  |  Wheel: Zoom",
        )
        painter.end()

    # ── Mouse Interaction (Independent Input System via InteractionController) ─

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self.interaction.is_source_allowed(InputSource.MOUSE):
            return
        pos = event.position()
        self._last_mouse = pos
        self._dragging_component = False
        self._panning_viewport = False
        self._orbiting_viewport = False

        if event.button() == Qt.MiddleButton or (event.button() == Qt.LeftButton and bool(event.modifiers() & Qt.ControlModifier)):
            if self.interaction.acquire_interaction(InputSource.MOUSE, "camera", "pan"):
                self._panning_viewport = True
                self.setCursor(Qt.ClosedHandCursor)
            return

        if event.button() == Qt.RightButton:
            if self.interaction.acquire_interaction(InputSource.MOUSE, "camera", "orbit"):
                self._orbiting_viewport = True
                self.engine.auto_rotate = False
                self.setCursor(Qt.ClosedHandCursor)
            return

        if event.button() == Qt.LeftButton:
            self._dragging_store_item_id = None
            # Check grabbable 3D Armory Store objects first
            if self.armory_store is not None:
                best_store_id: Optional[str] = None
                best_store_dist = 34.0
                for sid, (sx, sy, _sd) in self._projected_store_items.items():
                    d = math.hypot(pos.x() - sx, pos.y() - sy)
                    if d < best_store_dist:
                        best_store_dist = d
                        best_store_id = sid
                if best_store_id is not None:
                    if self.interaction.acquire_interaction(InputSource.MOUSE, "store_item", best_store_id):
                        self._dragging_store_item_id = best_store_id
                        self.setCursor(Qt.ClosedHandCursor)
                        self.update()
                        return

            best_id: Optional[str] = None
            best_dist = 28.0
            for cid, (cx, cy, _d) in self._projected_centers.items():
                d = math.hypot(pos.x() - cx, pos.y() - cy)
                if d < best_dist:
                    best_dist = d
                    best_id = cid
            if best_id is not None:
                self.component_clicked.emit(best_id)
                comp = self.engine.get_component(best_id)
                if comp is not None and comp.state != AssemblyState.ATTACHED:
                    if self.interaction.acquire_interaction(InputSource.MOUSE, "component", best_id):
                        self._dragging_component = True
                else:
                    if self.interaction.acquire_interaction(InputSource.MOUSE, "camera", "orbit"):
                        self._orbiting_viewport = True
                        self.engine.auto_rotate = False
            else:
                if self.interaction.acquire_interaction(InputSource.MOUSE, "camera", "orbit"):
                    self._orbiting_viewport = True
                    self.engine.auto_rotate = False
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._last_mouse is None or not self.interaction.is_source_allowed(InputSource.MOUSE):
            return
        pos = event.position()
        dx = pos.x() - self._last_mouse.x()
        dy = pos.y() - self._last_mouse.y()
        self._last_mouse = pos

        if self._panning_viewport and self.interaction.can_manipulate(InputSource.MOUSE, "camera", "pan"):
            self.apply_pan_delta(dx, dy)
            return

        if event.buttons() & Qt.RightButton and self.interaction.can_manipulate(InputSource.MOUSE, "camera", "orbit"):
            self.engine.rotate_camera(dx * 0.65, dy * 0.45)
            self._sync_gpu_update()
            self.update()
            return

        if event.buttons() & Qt.LeftButton:
            if (
                self._dragging_store_item_id
                and self.armory_store is not None
                and self.interaction.can_manipulate(InputSource.MOUSE, "store_item", self._dragging_store_item_id)
            ):
                sp_list = [s for s in self.armory_store.list_spawned() if s.item_id == self._dragging_store_item_id]
                if sp_list:
                    sp = sp_list[0]
                    step = 0.008 / max(0.45, self.engine.camera_zoom)
                    self.armory_store.move_spawned(
                        sp.item_id,
                        (sp.position[0] + dx * step, sp.position[1] - dy * step, sp.position[2]),
                    )
            elif self._dragging_component and self.engine.selected_id and self.interaction.can_manipulate(InputSource.MOUSE, "component", self.engine.selected_id):
                comp = self.engine.get_component(self.engine.selected_id)
                if comp and comp.state != AssemblyState.ATTACHED:
                    step = 0.008 / max(0.45, self.engine.camera_zoom)
                    self.engine.move_selected((comp.position[0] + dx * step, comp.position[1] - dy * step, comp.position[2]))
            elif self.interaction.can_manipulate(InputSource.MOUSE, "camera", "orbit"):
                self.engine.rotate_camera(dx * 0.65, dy * 0.45)
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging_store_item_id and self.armory_store is not None:
            snapped, msg = self.armory_store.try_snap_spawned_to_suit(self._dragging_store_item_id)
            self.store_item_snapped.emit(self._dragging_store_item_id, msg)
        if self._dragging_component and self.engine.selected_id:
            self.engine.attempt_snap(self.engine.selected_id)
        self.interaction.release_interaction(InputSource.MOUSE)
        self._dragging_store_item_id = None
        self._dragging_component = False
        self._panning_viewport = False
        self._orbiting_viewport = False
        self._last_mouse = None
        self.setCursor(Qt.OpenHandCursor)
        self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if not self.interaction.is_source_allowed(InputSource.MOUSE):
            return
        if event.button() == Qt.LeftButton:
            if self.engine.selected_id:
                comp = self.engine.get_component(self.engine.selected_id)
                if comp and comp.state != AssemblyState.ATTACHED:
                    self.engine.move_selected(comp.target_position, comp.target_rotation)
                    self.engine.attempt_snap(comp.component_id)
                    self.update()
                    return
            self.reset_view_offset()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self.interaction.is_source_allowed(InputSource.MOUSE):
            return
        delta = event.angleDelta().y()
        self.engine.zoom_camera(1.10 if delta > 0 else 0.91)
        self._sync_gpu_update()
        self.update()

    def keyPressEvent(self, event: Any) -> None:
        key = event.key()
        if key == Qt.Key_Left:
            self.engine.rotate_camera(-12.0, 0.0)
        elif key == Qt.Key_Right:
            self.engine.rotate_camera(12.0, 0.0)
        elif key == Qt.Key_Up:
            self.engine.rotate_camera(0.0, -8.0)
        elif key == Qt.Key_Down:
            self.engine.rotate_camera(0.0, 8.0)
        elif key in (Qt.Key_Plus, Qt.Key_Equal):
            self.engine.zoom_camera(1.12)
        elif key == Qt.Key_Minus:
            self.engine.zoom_camera(0.89)
        elif key == Qt.Key_1:
            self.engine.set_view_preset("front")
        elif key == Qt.Key_2:
            self.engine.set_view_preset("side")
        elif key == Qt.Key_3:
            self.engine.set_view_preset("rear")
        elif key == Qt.Key_Escape:
            self.engine.cancel_selection()
        elif key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and self.engine.selected_id:
            comp = self.engine.get_component(self.engine.selected_id)
            if comp and comp.state != AssemblyState.ATTACHED:
                self.engine.move_selected(comp.target_position, comp.target_rotation)
                self.engine.attempt_snap(comp.component_id)
        else:
            super().keyPressEvent(event)
            return
        self.update()


class HologramArmorDialog(QDialog):
    """Stark Industries Holographic Suit Laboratory (PySide6 + Hybrid Hand/Mouse + 8 Floating Panels)."""

    sig_gesture_state = Signal(object)
    sig_camera_status = Signal(str)
    sig_camera_fallback = Signal(str, str)

    def __init__(
        self,
        engine: Optional[ArmorAssemblyEngine] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.engine = engine or ArmorAssemblyEngine(on_attach_sound=_play_attach_chime)
        self.interaction = HologramInteractionController(initial_mode=InteractionMode.HYBRID)
        self.workshop = SuitWorkshopManager()
        self.engine.sync_custom_suits(self.workshop.list_custom_suits())
        self.armory_store = StarkArmoryStore(models_dir=self.engine.models_dir)
        self.setWindowTitle("J.A.R.V.I.S. 2.6.0 — Stark Cinematic Armor Engine")
        self.setMinimumSize(1200, 720)
        self.setStyleSheet(STARK_ARMOR_QSS)

        self._hand_worker = HandTrackingWorker(
            on_gesture=self.sig_gesture_state.emit,
            on_status=self.sig_camera_status.emit,
            on_fallback=self.sig_camera_fallback.emit,
        )
        self.sig_gesture_state.connect(self._on_gesture_state)
        self.sig_camera_status.connect(self._on_camera_status)
        self.sig_camera_fallback.connect(self._on_camera_fallback)

        self._panels: dict[str, StarkFloatingPanel] = {}
        self._power_bars: list[tuple[QLabel, QProgressBar]] = []
        self._hand_panel_drag_offset: tuple[float, float] = (0.0, 0.0)
        self._hand_panel_resize_start: tuple[float, float, int, int] = (0.0, 0.0, 250, 170)
        self._hand_hovered_panel: Optional[str] = None
        self._build_ui()

        self.engine.set_mode(WorkshopMode.COMPLETED_ARMOR)
        self.engine.auto_rotate = True
        self._apply_suit_theme_and_panels()
        self._refresh_component_list()
        self._refresh_status_panels()

        # Single consolidated 30 FPS animation timer (zero duplicate loops)
        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._tick_frame)
        self._anim_timer.start(33)

        self._auto_timer = QTimer(self)
        self._auto_timer.timeout.connect(self._tick_auto_assembly)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Row 1: Stark Lab Title + Workflow Modes A–F + Interaction Mode Switcher
        top_bar = QHBoxLayout()
        title = QLabel("STARK INDUSTRIES — HOLOGRAPHIC SUIT LAB")
        title.setObjectName("HudHeader")
        top_bar.addWidget(title)
        top_bar.addStretch()

        self.mode_buttons: dict[WorkshopMode, QPushButton] = {}
        for mode, lbl in (
            (WorkshopMode.HOLOGRAM_WORKSHOP, "A: Workshop"),
            (WorkshopMode.MANUAL_ASSEMBLY, "B: Manual"),
            (WorkshopMode.EXPLODED_VIEW, "C: Exploded"),
            (WorkshopMode.AUTOMATIC_ASSEMBLY, "D: Auto"),
            (WorkshopMode.INSPECTION, "E: Inspect"),
            (WorkshopMode.COMPLETED_ARMOR, "F: Suit"),
        ):
            btn = QPushButton(lbl)
            btn.clicked.connect(lambda _c=False, m=mode: self.activate_mode(m))
            self.mode_buttons[mode] = btn
            top_bar.addWidget(btn)

        self.input_mode_buttons: dict[InteractionMode, QPushButton] = {}
        for imode, lbl in (
            (InteractionMode.HAND, "✋ Hand"),
            (InteractionMode.MOUSE, "🖱 Mouse"),
            (InteractionMode.HYBRID, "⚡ Hybrid"),
        ):
            b = QPushButton(lbl)
            b.clicked.connect(lambda _c=False, m=imode: self._set_interaction_mode(m))
            self.input_mode_buttons[imode] = b
            top_bar.addWidget(b)
        root.addLayout(top_bar)

        # Row 2: Suit Selector + Viewer Controls + Panels Menu + Camera Control
        suit_bar = QHBoxLayout()
        prev_suit_btn = QPushButton("◀ Prev")
        prev_suit_btn.clicked.connect(self._prev_suit)
        self.suit_combo = QComboBox()
        for s in self.engine.suits:
            self.suit_combo.addItem(f"{s.designation} — {s.codename}", s.suit_id)
        self.suit_combo.setCurrentIndex(self.engine.suits.index(self.engine.current_suit))
        self.suit_combo.currentIndexChanged.connect(self._on_suit_combo_changed)
        next_suit_btn = QPushButton("Next ▶")
        next_suit_btn.clicked.connect(self._next_suit)
        suit_bar.addWidget(prev_suit_btn)
        suit_bar.addWidget(self.suit_combo)
        suit_bar.addWidget(next_suit_btn)

        self.create_suit_btn = QPushButton("✨ Create New Suit")
        self.create_suit_btn.clicked.connect(self._create_new_suit_clicked)
        suit_bar.addWidget(self.create_suit_btn)

        self.dup_suit_btn = QPushButton("📋 Duplicate")
        self.dup_suit_btn.clicked.connect(self._duplicate_suit_clicked)
        suit_bar.addWidget(self.dup_suit_btn)

        self.custom_suit_btn = QPushButton("🎨 Customize")
        self.custom_suit_btn.clicked.connect(self._customize_suit_clicked)
        suit_bar.addWidget(self.custom_suit_btn)

        for preset in ("Front", "Side", "Rear"):
            b = QPushButton(preset)
            b.clicked.connect(lambda _c=False, p=preset: (self.engine.set_view_preset(p), self.viewport.update()))
            suit_bar.addWidget(b)

        self.scan_btn = QPushButton("📡 Scan: ON")
        self.scan_btn.setCheckable(True)
        self.scan_btn.setChecked(True)
        self.scan_btn.toggled.connect(self._toggle_scan)
        suit_bar.addWidget(self.scan_btn)

        self.wire_btn = QPushButton("🕸 Wireframe")
        self.wire_btn.setCheckable(True)
        self.wire_btn.toggled.connect(self._toggle_wireframe)
        suit_bar.addWidget(self.wire_btn)

        rot_btn = QPushButton("🔄 Rotate")
        rot_btn.clicked.connect(self._toggle_rotate)
        suit_bar.addWidget(rot_btn)

        self.panels_btn = QPushButton("🪟 Panels ▾")
        self.panels_btn.clicked.connect(self._open_panels_menu)
        suit_bar.addWidget(self.panels_btn)

        reset_lay_btn = QPushButton("↺ Reset Layout")
        reset_lay_btn.clicked.connect(self._reset_panel_layout)
        suit_bar.addWidget(reset_lay_btn)

        self.render_mode_btn = QPushButton("🛡️ Real Suit")
        self.render_mode_btn.setObjectName("ActiveModeBtn")
        self.render_mode_btn.setCheckable(True)
        self.render_mode_btn.setChecked(True)
        self.render_mode_btn.toggled.connect(self._toggle_render_mode)
        suit_bar.addWidget(self.render_mode_btn)

        self.store_btn = QPushButton("🛒 Armory Store")
        self.store_btn.clicked.connect(self._toggle_armory_store_panel)
        suit_bar.addWidget(self.store_btn)

        self.fire_equipped_btn = QPushButton("🔥 Use Equipped")
        self.fire_equipped_btn.setObjectName("WarnBtn")
        self.fire_equipped_btn.clicked.connect(self._use_all_equipped_clicked)
        suit_bar.addWidget(self.fire_equipped_btn)

        self.hand_btn = QPushButton("✋ Start Camera")
        self.hand_btn.clicked.connect(self._toggle_hand_tracking)
        suit_bar.addWidget(self.hand_btn)
        root.addLayout(suit_bar)

        # Full-bleed 3D Real-Suit / Holographic Viewport with 9 Draggable Floating Stark Panels
        self.viewport = Armor3DViewportWidget(self.engine, self.interaction, self, armory_store=self.armory_store)
        self.viewport.component_clicked.connect(self._on_viewport_component_clicked)
        self.viewport.store_item_snapped.connect(self._on_store_item_snapped)
        root.addWidget(self.viewport, 1)

        self._build_floating_panels()
        self._refresh_input_mode_buttons()

    def _build_floating_panels(self) -> None:
        # 1. Arc Reactor Panel
        p_arc = StarkFloatingPanel("arc_reactor", "ARC REACTOR CORE", self.interaction, self.viewport)
        self.arc_widget = ArcReactorVisualWidget(p_arc)
        self.lbl_arc_core = QLabel("")
        self.lbl_arc_core.setWordWrap(True)
        self.lbl_arc_core.setStyleSheet("color: #7DD3FC; font-family: Consolas; font-size: 10px;")
        p_arc.body_layout.addWidget(self.arc_widget, 1)
        p_arc.body_layout.addWidget(self.lbl_arc_core)
        self._panels["arc_reactor"] = p_arc

        # 2. Armor Diagnostics Panel
        p_diag = StarkFloatingPanel("armor_diagnostics", "ARMOR DIAGNOSTICS", self.interaction, self.viewport)
        self.lbl_diag = QLabel("")
        self.lbl_diag.setWordWrap(True)
        self.lbl_diag.setStyleSheet("color: #CFEFFF; font-family: Consolas; font-size: 10px;")
        self.diag_integrity = QProgressBar()
        self.diag_integrity.setRange(0, 100)
        p_diag.body_layout.addWidget(self.diag_integrity)
        p_diag.body_layout.addWidget(self.lbl_diag, 1)
        self._panels["armor_diagnostics"] = p_diag

        # 3. Power Distribution Panel
        p_pow = StarkFloatingPanel("power_distribution", "POWER DISTRIBUTION", self.interaction, self.viewport)
        for _ in range(5):
            row = QHBoxLayout()
            lbl = QLabel("")
            lbl.setFixedWidth(96)
            lbl.setStyleSheet("color: #93C5FD; font-family: Consolas; font-size: 9px;")
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setFixedHeight(14)
            row.addWidget(lbl)
            row.addWidget(bar, 1)
            p_pow.body_layout.addLayout(row)
            self._power_bars.append((lbl, bar))
        self._panels["power_distribution"] = p_pow

        # 4. Suit Blueprint Panel
        p_bp = StarkFloatingPanel("suit_blueprint", "SUIT BLUEPRINT", self.interaction, self.viewport)
        self.lbl_blueprint = QLabel("")
        self.lbl_blueprint.setWordWrap(True)
        self.lbl_blueprint.setStyleSheet("color: #E2F4FF; font-family: Consolas; font-size: 10px;")
        p_bp.body_layout.addWidget(self.lbl_blueprint, 1)
        self._panels["suit_blueprint"] = p_bp

        # 5. Component Inspector Panel
        p_insp = StarkFloatingPanel("component_inspector", "COMPONENT INSPECTOR", self.interaction, self.viewport)
        self.lbl_selected = QLabel("Selected: None")
        self.lbl_selected.setWordWrap(True)
        self.lbl_selected.setStyleSheet("color: #E2F4FF; font-family: Consolas; font-size: 10px;")
        self.lbl_alignment = QLabel("Alignment: —")
        self.lbl_alignment.setStyleSheet("color: #22D3EE; font-family: Consolas; font-size: 10px;")
        btn_row = QHBoxLayout()
        snap_btn = QPushButton("⚡ Snap")
        snap_btn.clicked.connect(self._snap_selected_clicked)
        reset_btn = QPushButton("↺ Reset")
        reset_btn.setObjectName("WarnBtn")
        reset_btn.clicked.connect(self._reset_clicked)
        btn_row.addWidget(snap_btn)
        btn_row.addWidget(reset_btn)
        p_insp.body_layout.addWidget(self.lbl_selected, 1)
        p_insp.body_layout.addWidget(self.lbl_alignment)
        p_insp.body_layout.addLayout(btn_row)
        self._panels["component_inspector"] = p_insp

        # 6. Hand & Input Tracking Monitor Panel
        p_trk = StarkFloatingPanel("tracking_monitor", "HAND & INPUT MONITOR", self.interaction, self.viewport)
        self.skeleton_widget = HandSkeletonMonitorWidget(p_trk)
        self.lbl_gesture = QLabel("Gesture: NONE")
        self.lbl_gesture.setStyleSheet("color: #22D3EE; font-family: Consolas; font-size: 9px;")
        self.lbl_camera = QLabel("Camera: OFFLINE — Mouse Mode Ready")
        self.lbl_camera.setWordWrap(True)
        self.lbl_camera.setStyleSheet("color: #F59E0B; font-family: Consolas; font-size: 9px;")
        self.retry_cam_btn = QPushButton("↻ Retry Camera")
        self.retry_cam_btn.clicked.connect(self._retry_camera_clicked)
        p_trk.body_layout.addWidget(self.skeleton_widget, 1)
        p_trk.body_layout.addWidget(self.lbl_gesture)
        p_trk.body_layout.addWidget(self.lbl_camera)
        p_trk.body_layout.addWidget(self.retry_cam_btn)
        self._panels["tracking_monitor"] = p_trk

        # 7. System Status Panel
        p_sys = StarkFloatingPanel("system_status", "LAB SYSTEM STATUS", self.interaction, self.viewport)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setFixedHeight(16)
        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        p_sys.body_layout.addWidget(self.progress_bar)
        p_sys.body_layout.addWidget(self.log_box, 1)
        self._panels["system_status"] = p_sys

        # 8. Modular Armor Bay Panel
        p_bay = StarkFloatingPanel("assembly_bay", "MODULAR ARMOR BAY (51)", self.interaction, self.viewport)
        self.section_combo = QComboBox()
        self.section_combo.addItem("All Sections", None)
        for sec in ArmorSection:
            self.section_combo.addItem(sec.value.replace("_", " ").title(), sec)
        self.section_combo.currentIndexChanged.connect(self._refresh_component_list)
        self.comp_list = QListWidget()
        self.comp_list.itemClicked.connect(self._on_list_item_clicked)
        p_bay.body_layout.addWidget(self.section_combo)
        p_bay.body_layout.addWidget(self.comp_list, 1)
        self._panels["assembly_bay"] = p_bay

        # 9. Stark Armory Marketplace Panel (34 Individual Armor Pieces & Gadgets + Real 3D GLB Preview)
        p_store = StarkFloatingPanel("armory_store", "STARK ARMORY STORE (34)", self.interaction, self.viewport)
        self.lbl_store_credits = QLabel("")
        self.lbl_store_credits.setStyleSheet("color: #FACC15; font-family: Consolas; font-size: 10px; font-weight: bold;")
        self.store_glb_preview = GlbPreview3DWidget(p_store)
        self.store_cat_combo = QComboBox()
        self.store_cat_combo.addItem(f"All Armor & Gear ({len(self.armory_store.list_items())})", None)
        for cat in ArmoryCategory:
            self.store_cat_combo.addItem(cat.value.title(), cat)
        self.store_cat_combo.currentIndexChanged.connect(self._refresh_armory_store)
        self.store_list = QListWidget()
        self.store_list.itemClicked.connect(self._on_store_item_selected)
        self.lbl_store_desc = QLabel("Select any Iron Man weapon, shield, or upgrade below.")
        self.lbl_store_desc.setWordWrap(True)
        self.lbl_store_desc.setStyleSheet("color: #CFEFFF; font-family: Consolas; font-size: 9px;")

        store_row1 = QHBoxLayout()
        self.btn_store_buy = QPushButton("🛒 Buy")
        self.btn_store_buy.clicked.connect(self._store_buy_clicked)
        self.btn_store_grab = QPushButton("✋ Grab to 3D")
        self.btn_store_grab.clicked.connect(self._store_grab_clicked)
        store_row1.addWidget(self.btn_store_buy)
        store_row1.addWidget(self.btn_store_grab)

        store_row2 = QHBoxLayout()
        self.btn_store_equip = QPushButton("⚡ Equip")
        self.btn_store_equip.clicked.connect(self._store_equip_clicked)
        self.btn_store_use = QPushButton("🔥 Use / Fire")
        self.btn_store_use.setObjectName("WarnBtn")
        self.btn_store_use.clicked.connect(self._store_use_clicked)
        self.btn_store_unequip = QPushButton("✕ Unequip")
        self.btn_store_unequip.clicked.connect(self._store_unequip_clicked)
        store_row2.addWidget(self.btn_store_equip)
        store_row2.addWidget(self.btn_store_use)
        store_row2.addWidget(self.btn_store_unequip)

        p_store.body_layout.addWidget(self.lbl_store_credits)
        p_store.body_layout.addWidget(self.store_glb_preview)
        p_store.body_layout.addWidget(self.store_cat_combo)
        p_store.body_layout.addWidget(self.store_list, 1)
        p_store.body_layout.addWidget(self.lbl_store_desc)
        p_store.body_layout.addLayout(store_row1)
        p_store.body_layout.addLayout(store_row2)
        self._panels["armory_store"] = p_store
        self._refresh_armory_store()

        for panel in self._panels.values():
            panel.sync_from_state()

    def _tick_frame(self) -> None:
        self.viewport.advance_animation()
        self.arc_widget.set_suit(self.engine.current_suit, self.viewport._pulse_phase)
        if hasattr(self, "store_glb_preview"):
            self.store_glb_preview.advance_spin(2.4)

    def _apply_suit_theme_and_panels(self) -> None:
        s = self.engine.current_suit
        saved_loadout = self.workshop.get_loadout(s.suit_id)
        if saved_loadout:
            self.armory_store.set_equipped_ids(saved_loadout)
            if hasattr(self, "store_list"):
                self._refresh_armory_store()
        self.interaction.apply_suit_layout(s.suit_id, max(900, self.viewport.width()), max(520, self.viewport.height()))
        for panel in self._panels.values():
            panel.set_accent(s.primary_color)
            panel.sync_from_state()

        self.lbl_arc_core.setText(f"{s.power_core}\nStyle: {s.hologram_style}")
        self.diag_integrity.setValue(int(s.armor_integrity_pct))
        self.diag_integrity.setFormat(f"INTEGRITY: {s.armor_integrity_pct:.0f}%")
        self.lbl_diag.setText(
            f"Suit: {s.designation}\nMaterial: {s.material}\n"
            f"Particles: {s.particle_style}\nScale: {s.proportion_xyz[0]:.2f}x"
        )
        for idx, (lbl, bar) in enumerate(self._power_bars):
            if idx < len(s.power_distribution):
                name, val = s.power_distribution[idx]
                lbl.setText(name)
                bar.setValue(int(val))
                bar.setFormat(f"{val}%")
        self.lbl_blueprint.setText(
            f"{s.designation} — {s.codename}\n\n"
            f"Notes: {s.blueprint_notes}\n\n"
            f"Systems:\n• " + "\n• ".join(s.key_systems)
        )
        self.viewport.update()

    def _open_panels_menu(self) -> None:
        menu = QMenu(self)
        for st in self.interaction.list_panels():
            act = QAction(st.title, menu)
            act.setCheckable(True)
            act.setChecked(st.visible)
            act.toggled.connect(lambda checked, pid=st.panel_id: self._set_panel_visible(pid, checked))
            menu.addAction(act)
        menu.addSeparator()
        reset_act = QAction("Reset All Panel Positions", menu)
        reset_act.triggered.connect(self._reset_panel_layout)
        menu.addAction(reset_act)
        menu.exec(self.panels_btn.mapToGlobal(self.panels_btn.rect().bottomLeft()))

    def _set_panel_visible(self, panel_id: str, visible: bool) -> None:
        self.interaction.set_panel_visible(panel_id, visible)
        p = self._panels.get(panel_id)
        if p is not None:
            p.sync_from_state()
            if visible:
                p.raise_()

    def _reset_panel_layout(self) -> None:
        self.interaction.reset_layout(self.engine.current_suit.suit_id, max(900, self.viewport.width()), max(520, self.viewport.height()))
        for panel in self._panels.values():
            panel.sync_from_state()
        self.viewport.reset_view_offset()

    def _set_interaction_mode(self, mode: InteractionMode) -> None:
        self.interaction.set_mode(mode)
        self._refresh_input_mode_buttons()
        self.viewport.update()

    def _refresh_input_mode_buttons(self) -> None:
        cur = self.interaction.mode
        for m, btn in self.input_mode_buttons.items():
            btn.setObjectName("ActiveModeBtn" if m == cur else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    # ── Mode & Command Actions ────────────────────────────────────────────

    def activate_mode(self, mode: WorkshopMode) -> None:
        self._auto_timer.stop()
        self.engine.set_mode(mode)
        if mode == WorkshopMode.AUTOMATIC_ASSEMBLY:
            self._auto_timer.start(140)
        for m, btn in self.mode_buttons.items():
            btn.setObjectName("ActiveModeBtn" if m == mode else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._refresh_component_list()
        self._refresh_status_panels()
        self.viewport.update()

    def _tick_auto_assembly(self) -> None:
        attached = self.engine.assemble_next_step()
        self._refresh_component_list()
        self._refresh_status_panels()
        self.viewport.update()
        if attached is None:
            self._auto_timer.stop()

    def apply_voice_command(self, action: str, target: str = "") -> str:
        act = action.strip().lower()
        if act == "exploded":
            self.activate_mode(WorkshopMode.EXPLODED_VIEW)
            return "Exploded view activated, sir."
        if act == "reset":
            self._reset_clicked()
            return "Armor assembly reset, sir."
        if act == "complete":
            self.activate_mode(WorkshopMode.AUTOMATIC_ASSEMBLY)
            return "Initiating full cinematic armor assembly sequence, sir."
        if act == "rotate":
            self._toggle_rotate()
            return "Armor rotation toggled, sir."
        if act == "assemble_section":
            cnt = self.engine.assemble_section(target)
            self._refresh_component_list()
            self._refresh_status_panels()
            self.viewport.update()
            return f"Assembled {target} ({cnt} module(s) locked, {self.engine.progress_percent():.1f}% complete), sir."
        if act == "show_component":
            comp = self.engine.find_component_by_query(target)
            if comp is None:
                return f"Could not locate armor module matching '{target}', sir."
            self.activate_mode(WorkshopMode.INSPECTION)
            self.engine.select_component(comp.component_id, allow_attached_detach=False)
            self._refresh_status_panels()
            self.viewport.update()
            return f"Inspecting {comp.display_name} ({comp.section.value}), sir."
        if act == "next_suit":
            self._next_suit()
            return f"Switched to {self.engine.current_suit.designation} — {self.engine.current_suit.codename}, sir."
        if act == "prev_suit":
            self._prev_suit()
            return f"Switched to {self.engine.current_suit.designation} — {self.engine.current_suit.codename}, sir."
        if act == "select_suit":
            s = self.engine.select_suit(target)
            if s is not None:
                self.suit_combo.blockSignals(True)
                self.suit_combo.setCurrentIndex(self.engine.suits.index(s))
                self.suit_combo.blockSignals(False)
                self._apply_suit_theme_and_panels()
                self._refresh_status_panels()
                return f"Loaded {s.designation} ({s.codename}), sir."
        return "Armor workshop ready, sir."

    # ── UI & Hand-Tracking Handlers ───────────────────────────────────────

    def _refresh_component_list(self) -> None:
        sec = self.section_combo.currentData()
        self.comp_list.clear()
        for c in self.engine.list_components(section=sec):
            badge = "✓" if c.state == AssemblyState.ATTACHED else ("◎" if c.component_id == self.engine.selected_id else "○")
            item = QListWidgetItem(f"{badge} {c.display_name} [{c.state.value}]")
            item.setData(Qt.UserRole, c.component_id)
            self.comp_list.addItem(item)

    def _refresh_status_panels(self) -> None:
        pct = int(round(self.engine.progress_percent()))
        self.progress_bar.setValue(pct)
        self.progress_bar.setFormat(f"ASSEMBLED: {self.engine.attached_count()}/{self.engine.total_count()} ({self.engine.progress_percent():.1f}%)")
        if self.engine.selected_id:
            comp = self.engine.get_component(self.engine.selected_id)
            if comp is not None:
                val = self.engine.validate_attachment(comp.component_id)
                specs = self.engine.get_part_specs(comp.component_id) or {}
                self.lbl_selected.setText(
                    f"Suit: {specs.get('suit', '')} | Part: {comp.display_name}\n"
                    f"Section: {comp.section.value} | Role: {specs.get('subsystem_role', '')}\n"
                    f"Parent: {comp.parent_id or 'ROOT'} | Asset: {comp.asset_status}"
                )
                self.lbl_alignment.setText(f"Alignment: {int(val.alignment_ratio * 100)}% — {val.reason}")
        else:
            self.lbl_selected.setText("Selected: None")
            self.lbl_alignment.setText("Alignment: —")
        self.log_box.setPlainText("\n".join(self.engine.event_log[-14:]))

    def _on_list_item_clicked(self, item: QListWidgetItem) -> None:
        cid = str(item.data(Qt.UserRole) or "")
        if cid:
            if not self.engine.select_component(cid):
                self.engine.inspect_component(cid)
            self._refresh_component_list()
            self._refresh_status_panels()
            self.viewport.update()

    def _on_viewport_component_clicked(self, cid: str) -> None:
        if not self.engine.select_component(cid):
            self.engine.inspect_component(cid)
        self._refresh_component_list()
        self._refresh_status_panels()
        self.viewport.update()

    def _prev_suit(self) -> None:
        s = self.engine.prev_suit()
        self.suit_combo.blockSignals(True)
        self.suit_combo.setCurrentIndex(self.engine.suits.index(s))
        self.suit_combo.blockSignals(False)
        self._apply_suit_theme_and_panels()
        self._refresh_status_panels()

    def _next_suit(self) -> None:
        s = self.engine.next_suit()
        self.suit_combo.blockSignals(True)
        self.suit_combo.setCurrentIndex(self.engine.suits.index(s))
        self.suit_combo.blockSignals(False)
        self._apply_suit_theme_and_panels()
        self._refresh_status_panels()

    def _on_suit_combo_changed(self, _idx: int) -> None:
        sid = str(self.suit_combo.currentData() or "")
        if sid:
            self.engine.select_suit(sid)
            self._apply_suit_theme_and_panels()
            self._refresh_status_panels()

    def _snap_selected_clicked(self) -> None:
        if not self.engine.selected_id:
            return
        comp = self.engine.get_component(self.engine.selected_id)
        if comp is not None and comp.state != AssemblyState.ATTACHED:
            self.engine.move_selected(comp.target_position, comp.target_rotation)
            self.engine.attempt_snap(comp.component_id)
        self._refresh_component_list()
        self._refresh_status_panels()
        self.viewport.update()

    def _reset_clicked(self) -> None:
        self._auto_timer.stop()
        self.engine.reset_assembly()
        self._refresh_component_list()
        self._refresh_status_panels()
        self.viewport.update()

    def _toggle_rotate(self) -> None:
        self.engine.auto_rotate = not self.engine.auto_rotate
        self.viewport.update()

    def _toggle_scan(self, checked: bool) -> None:
        self.viewport.scan_active = bool(checked)
        self.scan_btn.setText("📡 Scan: ON" if checked else "📡 Scan: OFF")
        self.viewport.update()

    def _toggle_wireframe(self, checked: bool) -> None:
        self.viewport.wireframe_only = bool(checked)
        self.viewport.update()

    def _toggle_render_mode(self, checked: bool) -> None:
        if checked:
            self.viewport.set_render_mode("REAL_SUIT")
            self.render_mode_btn.setText("🛡️ Real Suit")
            self.engine._log("Switched 3D renderer to REAL SUIT metallic armor mode.")
        else:
            self.viewport.set_render_mode("HOLOGRAM")
            self.render_mode_btn.setText("🔷 Hologram")
            self.engine._log("Switched 3D renderer to HOLOGRAM wireframe/projection mode.")
        self._refresh_status_panels()

    def _toggle_armory_store_panel(self) -> None:
        st = self.interaction.get_panel("armory_store")
        new_vis = not (st.visible if st is not None else False)
        self._set_panel_visible("armory_store", new_vis)
        if new_vis:
            self._refresh_armory_store()

    def _selected_store_item_id(self) -> Optional[str]:
        item = self.store_list.currentItem()
        if item is None:
            return None
        return str(item.data(Qt.UserRole) or "") or None

    def _refresh_armory_store(self) -> None:
        cat = self.store_cat_combo.currentData()
        equipped = self.armory_store.list_equipped()
        self.lbl_store_credits.setText(
            f"CREDITS: {self.armory_store.credits:,} CR  |  EQUIPPED: {len(equipped)}  |  +{self.armory_store.total_power_bonus()} PWR"
        )
        prev_id = self._selected_store_item_id()
        self.store_list.clear()
        sel_row = 0
        for idx, item in enumerate(self.armory_store.list_items(category=cat)):
            if self.armory_store.is_equipped(item.item_id):
                badge = "⚡"
                tag = "EQUIPPED"
            elif self.armory_store.is_unlocked(item.item_id):
                badge = "✓"
                tag = "OWNED"
            else:
                badge = "🔒"
                tag = f"{item.cost_credits:,} CR"
            row_item = QListWidgetItem(f"{badge} {item.name} [{tag}] (+{item.power_bonus})")
            row_item.setData(Qt.UserRole, item.item_id)
            self.store_list.addItem(row_item)
            if item.item_id == prev_id:
                sel_row = idx
        if self.store_list.count() > 0:
            self.store_list.setCurrentRow(sel_row)
            self._on_store_item_selected(self.store_list.currentItem())

    def _on_store_item_selected(self, item: Optional[QListWidgetItem]) -> None:
        if item is None:
            return
        iid = str(item.data(Qt.UserRole) or "")
        info = self.armory_store.get_item(iid)
        if info is not None:
            self.lbl_store_desc.setText(f"[{info.mount_slot.upper()} | {info.glb_model_ref}] {info.description}")
            glb_mesh = self.armory_store.load_item_glb_mesh(iid)
            self.store_glb_preview.set_preview(glb_mesh, info.name, info.glb_model_ref, info.accent_color)

    def _store_buy_clicked(self) -> None:
        iid = self._selected_store_item_id()
        if not iid:
            return
        _ok, msg = self.armory_store.purchase_or_unlock(iid)
        self.engine._log(f"Armory Store: {msg}")
        self._refresh_armory_store()
        self._refresh_status_panels()

    def _store_grab_clicked(self) -> None:
        iid = self._selected_store_item_id()
        if not iid:
            return
        _ok, msg, _sp = self.armory_store.spawn_for_grab(iid)
        self.engine._log(f"Armory Store: {msg}")
        self._refresh_armory_store()
        self._refresh_status_panels()
        self.viewport.update()

    def _store_equip_clicked(self) -> None:
        iid = self._selected_store_item_id()
        if not iid:
            return
        _ok, msg = self.armory_store.equip_item(iid)
        self.engine._log(f"Armory Store: {msg}")
        self._refresh_armory_store()
        self._refresh_status_panels()
        self.viewport.update()

    def _store_unequip_clicked(self) -> None:
        iid = self._selected_store_item_id()
        if not iid:
            return
        _ok, msg = self.armory_store.unequip_item(iid)
        self.engine._log(f"Armory Store: {msg}")
        self._refresh_armory_store()
        self._refresh_status_panels()
        self.viewport.update()

    def _store_use_clicked(self) -> None:
        iid = self._selected_store_item_id()
        if not iid:
            return
        _ok, msg, _fx = self.armory_store.use_item(iid)
        self.engine._log(f"Armory FX: {msg}")
        self._refresh_armory_store()
        self._refresh_status_panels()
        self.viewport.update()

    def _use_all_equipped_clicked(self) -> None:
        equipped = self.armory_store.list_equipped()
        if not equipped:
            self.engine._log("Armory FX: No gadgets equipped — open Armory Store to equip gear.")
        else:
            for item in equipped:
                self.armory_store.use_item(item.item_id)
            self.engine._log(f"Armory FX: Fired {len(equipped)} equipped Iron Man system(s)!")
        self._refresh_status_panels()
        self.viewport.update()

    def _sync_suit_loadout_save(self) -> None:
        sid = self.engine.current_suit.suit_id
        self.workshop.set_loadout(sid, [i.item_id for i in self.armory_store.list_equipped()])

    def _on_store_item_snapped(self, item_id: str, msg: str) -> None:
        info = self.armory_store.get_item(item_id)
        if info and info.target_component_id and self.armory_store.is_equipped(item_id):
            comp = self.engine.get_component(info.target_component_id)
            if comp is not None:
                comp.set_to_attached()
        self._sync_suit_loadout_save()
        self.engine._log(f"Armory Grab: {msg}")
        self._refresh_armory_store()
        self._refresh_status_panels()
        self.viewport.update()

    def _rebuild_suit_combo(self, select_suit_id: Optional[str] = None) -> None:
        self.suit_combo.blockSignals(True)
        self.suit_combo.clear()
        target_idx = 0
        for idx, s in enumerate(self.engine.suits):
            self.suit_combo.addItem(f"{s.designation} — {s.codename}", s.suit_id)
            if select_suit_id and s.suit_id == select_suit_id:
                target_idx = idx
            elif not select_suit_id and s.suit_id == self.engine.current_suit.suit_id:
                target_idx = idx
        self.suit_combo.setCurrentIndex(target_idx)
        self.suit_combo.blockSignals(False)

    def create_custom_suit(self, **kwargs: Any) -> Any:
        prof = self.workshop.create_new_suit(
            equipped_items=[i.item_id for i in self.armory_store.list_equipped()],
            **kwargs,
        )
        self.engine.register_custom_suit(prof, select=True)
        self._rebuild_suit_combo(prof.suit_id)
        self._apply_suit_theme_and_panels()
        self._refresh_status_panels()
        return prof

    def _create_new_suit_clicked(self) -> None:
        cur = self.engine.current_suit
        dlg = SuitCustomizerDialog(
            "Create New Stark Suit",
            default_designation=f"MARK CUSTOM-{len(self.workshop.list_custom_suits()) + 1}",
            default_codename="Custom Nanotech Armor",
            default_core=cur.power_core,
            default_pri=cur.real_primary_color,
            default_sec=cur.real_secondary_color,
            default_joint=cur.real_joint_color,
            default_emi=cur.real_emissive_color,
            default_bulk=cur.proportion_xyz[0],
            parent=self,
        )
        if dlg.exec():
            vals = dlg.get_values()
            prof = self.create_custom_suit(base_suit_id=cur.suit_id, **vals)
            self.engine._log(f"Created new custom suit: {prof.designation}")

    def _duplicate_suit_clicked(self) -> None:
        cur = self.engine.current_suit
        self._sync_suit_loadout_save()
        prof = self.workshop.duplicate_suit(cur.suit_id)
        if prof is not None:
            self.engine.register_custom_suit(prof, select=True)
            self._rebuild_suit_combo(prof.suit_id)
            self._apply_suit_theme_and_panels()
            self._refresh_status_panels()
            self.engine._log(f"Duplicated suit: {prof.designation}")

    def _customize_suit_clicked(self) -> None:
        cur = self.engine.current_suit
        dlg = SuitCustomizerDialog(
            f"Customize {cur.designation}",
            default_designation=cur.designation,
            default_codename=cur.codename,
            default_core=cur.power_core,
            default_pri=cur.real_primary_color,
            default_sec=cur.real_secondary_color,
            default_joint=cur.real_joint_color,
            default_emi=cur.real_emissive_color,
            default_bulk=cur.proportion_xyz[0],
            parent=self,
        )
        if dlg.exec():
            vals = dlg.get_values()
            prof = self.workshop.customize_suit(
                cur.suit_id,
                equipped_items=[i.item_id for i in self.armory_store.list_equipped()],
                **vals,
            )
            if prof is not None:
                self.engine.register_custom_suit(prof, select=True)
                self._rebuild_suit_combo(prof.suit_id)
                self._apply_suit_theme_and_panels()
                self._refresh_status_panels()
                self.engine._log(f"Saved customized suit: {prof.designation}")

    def _toggle_hand_tracking(self) -> None:
        if self._hand_worker.is_running:
            self._hand_worker.stop()
            self.hand_btn.setText("✋ Start Camera")
            self.viewport.set_hand_cursor(None, "NONE")
            self.skeleton_widget.update_landmarks((), "NONE", 0.0)
        else:
            self.interaction.mark_camera_checking()
            ok, msg = self._hand_worker.start()
            if ok:
                self.interaction.mark_camera_active()
                self.hand_btn.setText("🛑 Stop Camera")
            else:
                self.hand_btn.setText("✋ Start Camera")
            self._on_camera_status(msg)
            self._refresh_input_mode_buttons()

    def _retry_camera_clicked(self) -> None:
        self.interaction.prepare_manual_retry()
        if self._hand_worker.is_running:
            self._hand_worker.stop()
        ok, msg = self._hand_worker.start()
        if ok:
            self.interaction.mark_camera_active()
            self.interaction.set_mode(InteractionMode.HYBRID)
            self.hand_btn.setText("🛑 Stop Camera")
        else:
            self.hand_btn.setText("✋ Start Camera")
        self._on_camera_status(msg)
        self._refresh_input_mode_buttons()

    def _on_camera_status(self, status: str) -> None:
        self.lbl_camera.setText(f"Camera: {status}")
        color = "#22D3EE" if "ACTIVE" in status.upper() else "#F59E0B"
        self.lbl_camera.setStyleSheet(f"color: {color}; font-family: Consolas; font-size: 9px;")

    def _on_camera_fallback(self, code: str, reason: str) -> None:
        state_map = {
            "UNAVAILABLE": CameraHealthState.UNAVAILABLE,
            "PERMISSION_DENIED": CameraHealthState.PERMISSION_DENIED,
            "DISCONNECTED": CameraHealthState.DISCONNECTED,
            "TRACKING_ERROR": CameraHealthState.TRACKING_ERROR,
        }
        self.interaction.trigger_camera_fallback(state_map.get(code, CameraHealthState.UNAVAILABLE), reason)
        self._clear_hand_panel_visuals()
        self.hand_btn.setText("✋ Start Camera")
        self.lbl_camera.setText(f"Fallback ({code}): {reason}")
        self.lbl_camera.setStyleSheet("color: #F59E0B; font-family: Consolas; font-size: 9px;")
        self.skeleton_widget.update_landmarks((), "MOUSE FALLBACK", 0.0)
        self._refresh_input_mode_buttons()
        self.viewport.update()

    def _clear_hand_panel_visuals(self) -> None:
        self._hand_hovered_panel = None
        for panel in self._panels.values():
            panel.set_hand_visual_state("idle")

    def _on_gesture_state(self, state: GestureFrameState) -> None:
        accent = self.engine.current_suit.primary_color
        self.skeleton_widget.update_landmarks(state.landmarks_2d, state.gesture.value, state.confidence, accent)
        self.lbl_gesture.setText(
            f"Gesture: {state.gesture.value} | Hands: {state.hand_count} | Conf: {int(state.confidence * 100)}%"
        )
        if not self.interaction.is_source_allowed(InputSource.HAND):
            return

        vw = max(1, self.viewport.width())
        vh = max(1, self.viewport.height())
        vx = state.cursor_norm_xy[0] * vw
        vy = state.cursor_norm_xy[1] * vh

        if state.hand_count == 0:
            self.viewport.set_hand_cursor(None, "NONE", None)
            hand_lk = self.interaction.get_source_lock(InputSource.HAND)
            if state.event == "RELEASE" and hand_lk and hand_lk.target_kind == "component":
                self.engine.attempt_snap(hand_lk.target_id)
                self._refresh_component_list()
                self._refresh_status_panels()
            self.interaction.release_all_for_source(InputSource.HAND)
            self._clear_hand_panel_visuals()
            return

        # Two-hand transform: resize hovered/active panel if one is highlighted, else orbit + zoom 3D armor
        if state.gesture == HandGesture.TWO_HAND_TRANSFORM:
            if self._hand_hovered_panel and self.interaction.acquire_interaction(
                InputSource.HAND, "panel", self._hand_hovered_panel, operation="resize"
            ):
                pid = self._hand_hovered_panel
                st = self.interaction.get_panel(pid)
                if st is not None:
                    nw = int(round(st.width * state.two_hand_scale_delta))
                    nh = int(round(st.height * state.two_hand_scale_delta))
                    if self.interaction.resize_panel_by_source(InputSource.HAND, pid, nw, nh):
                        panel = self._panels.get(pid)
                        if panel is not None:
                            panel.set_hand_visual_state("resizing")
                            panel.sync_from_state()
                self.viewport.set_hand_cursor(None, "TWO_HAND_RESIZE", None)
                return
            if self.interaction.acquire_interaction(InputSource.HAND, "camera", "two_hand", operation="orbit"):
                self.engine.rotate_camera(state.two_hand_yaw_delta, 0.0)
                self.engine.zoom_camera(state.two_hand_scale_delta)
                self.viewport.set_hand_cursor(None, "TWO_HAND", None)
            return

        self.viewport.set_hand_cursor(state.cursor_world, state.gesture.value, (vx, vy))

        if state.event == "PAN":
            if self.interaction.acquire_interaction(InputSource.HAND, "camera", "pan", operation="pan"):
                self.viewport.apply_pan_delta(state.pan_delta_xy[0], state.pan_delta_xy[1])
            return

        # Hover feedback for floating panels under hand cursor (never triggers panel buttons)
        hit = self.interaction.hit_test_panel(vx, vy)
        hand_lk = self.interaction.get_source_lock(InputSource.HAND)
        if hand_lk is None or hand_lk.target_kind != "panel":
            hovered_pid = hit[0] if (hit is not None and hit[1] != "button") else None
            if hovered_pid != self._hand_hovered_panel:
                if self._hand_hovered_panel and self._hand_hovered_panel in self._panels:
                    self._panels[self._hand_hovered_panel].set_hand_visual_state("idle")
                self._hand_hovered_panel = hovered_pid
                if hovered_pid and hovered_pid in self._panels:
                    self._panels[hovered_pid].set_hand_visual_state("hover")
                    self.interaction.set_highlight(InputSource.HAND, "panel", hovered_pid)

        if state.event == "HIGHLIGHT":
            if hit is None:
                picked = self.engine.pick_nearest_floating(state.cursor_world, max_distance=0.45)
                if picked is not None:
                    self.interaction.set_highlight(InputSource.HAND, "component", picked.component_id)
            return

        if state.event == "SWIPE_NEXT" and self.engine.selected_id is None and hand_lk is None:
            self._next_suit()
            self.engine._log(f"Hand swipe: switched to {self.engine.current_suit.designation}")
            self._refresh_status_panels()
            return
        if state.event == "SWIPE_PREV" and self.engine.selected_id is None and hand_lk is None:
            self._prev_suit()
            self.engine._log(f"Hand swipe: switched to {self.engine.current_suit.designation}")
            self._refresh_status_panels()
            return

        if state.event == "GRAB":
            if hit is not None:
                pid, region = hit
                if region == "button":
                    # Explicitly block accidental hand activation of minimize/close buttons
                    return
                st = self.interaction.get_panel(pid)
                panel = self._panels.get(pid)
                if st is not None and panel is not None:
                    if region == "resize_corner":
                        if self.interaction.acquire_interaction(InputSource.HAND, "panel", pid, operation="resize"):
                            self.interaction.bring_panel_to_front(pid)
                            panel.raise_()
                            panel.set_hand_visual_state("resizing")
                            self._hand_panel_resize_start = (vx, vy, st.width, st.height)
                    else:
                        if self.interaction.acquire_interaction(InputSource.HAND, "panel", pid, operation="move"):
                            self.interaction.bring_panel_to_front(pid)
                            panel.raise_()
                            panel.set_hand_visual_state("grabbed")
                            self._hand_panel_drag_offset = (vx - st.x, vy - st.y)
                return

            # Check spawned 3D Armory Store gadgets first so the user can pinch-grab & equip them by hand!
            nearest_store_id: Optional[str] = None
            nearest_store_d = 0.75
            cx, cy, cz = state.cursor_world
            for sp in self.armory_store.list_spawned():
                d = math.sqrt((sp.position[0] - cx) ** 2 + (sp.position[1] - cy) ** 2 + (sp.position[2] - cz) ** 2)
                if d < nearest_store_d:
                    nearest_store_d = d
                    nearest_store_id = sp.item_id
            if nearest_store_id is not None:
                self.interaction.acquire_interaction(InputSource.HAND, "store_item", nearest_store_id, operation="move")
                return

            picked = self.engine.pick_nearest_floating(state.cursor_world)
            if picked is not None:
                self.interaction.acquire_interaction(InputSource.HAND, "component", picked.component_id, operation="move")

        elif state.event == "MOVE":
            hand_lk = self.interaction.get_source_lock(InputSource.HAND)
            if hand_lk is not None and hand_lk.target_kind == "panel":
                pid = hand_lk.target_id
                panel = self._panels.get(pid)
                if hand_lk.operation == "resize":
                    sx, sy, ow, oh = self._hand_panel_resize_start
                    nw = int(round(ow + (vx - sx)))
                    nh = int(round(oh + (vy - sy)))
                    if self.interaction.resize_panel_by_source(InputSource.HAND, pid, nw, nh) and panel is not None:
                        panel.sync_from_state()
                else:
                    ox, oy = self._hand_panel_drag_offset
                    if self.interaction.move_panel(InputSource.HAND, pid, int(round(vx - ox)), int(round(vy - oy)), bounds_w=vw, bounds_h=vh) and panel is not None:
                        panel.sync_from_state()
                return
            if hand_lk is not None and hand_lk.target_kind == "store_item":
                if self.interaction.can_manipulate(InputSource.HAND, "store_item", hand_lk.target_id):
                    self.armory_store.move_spawned(hand_lk.target_id, state.cursor_world)
                return
            if hand_lk is not None and hand_lk.target_kind == "component":
                if self.interaction.can_manipulate(InputSource.HAND, "component", hand_lk.target_id):
                    self.engine.move_selected(state.cursor_world)

        elif state.event == "RELEASE":
            hand_lk = self.interaction.get_source_lock(InputSource.HAND)
            if hand_lk is not None and hand_lk.target_kind == "store_item":
                _snapped, msg = self.armory_store.try_snap_spawned_to_suit(hand_lk.target_id)
                self.engine._log(f"Hand Armory Grab: {msg}")
                self._refresh_armory_store()
            elif hand_lk is not None and hand_lk.target_kind == "component":
                self.engine.attempt_snap(hand_lk.target_id)
                self._refresh_component_list()
            self.interaction.release_all_for_source(InputSource.HAND)
            self._clear_hand_panel_visuals()

        elif state.event == "CANCEL":
            self.engine.cancel_selection()
            self.interaction.release_all_for_source(InputSource.HAND)
            self._clear_hand_panel_visuals()
            self._refresh_component_list()

        self._refresh_status_panels()

    def closeEvent(self, event: Any) -> None:  # type: ignore[override]
        self._auto_timer.stop()
        self._anim_timer.stop()
        self._hand_worker.stop(timeout=2.0)
        super().closeEvent(event)
