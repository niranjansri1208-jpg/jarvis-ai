"""Stark Industries Armor-Piece Marketplace & Equippable Suit Gadget Engine for J.A.R.V.I.S. 2.5.8.

Provides:
- 34 individual Iron Man armor components, weapons, shields, propulsion units, and tactical upgrades
- Real 3D `.glb` model reference (`glb_model_ref`) and `Mesh3D` loader for every marketplace item
- Stark Credits economy (starter items pre-unlocked + one-click buy/unlock)
- Hand Pinch & Mouse Drag pickup + automatic attachment (`try_snap_spawned_to_suit`) to the exact body position
- Interactive Use / Activate triggers with live 3D visual FX states
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional

from jarvis.core.armor_assembly import DEFAULT_MODELS_DIR, Mesh3D, load_glb_or_gltf_mesh


class ArmoryCategory(str, Enum):
    WEAPONS = "WEAPONS"
    DEFENSE = "DEFENSE"
    PROPULSION = "PROPULSION"
    TACTICAL = "TACTICAL"
    ARMOR_PARTS = "ARMOR_PARTS"


@dataclass(frozen=True)
class ArmoryItem:
    item_id: str
    name: str
    category: ArmoryCategory
    cost_credits: int
    mount_slot: str  # "head", "chest", "back", "shoulders", "left_arm", "right_arm", "boots", "legs"
    mount_position: tuple[float, float, float]
    spawn_position: tuple[float, float, float]
    fx_type: str  # "UNIBEAM", "REPULSOR", "SHIELD", "BLADE", "MISSILES", "WINGS", "LIGHTNING", "FLAME", "THRUSTER", "HUD", "ARMOR_LOCK"
    accent_color: str
    power_bonus: int
    description: str
    glb_model_ref: str
    target_component_id: Optional[str] = None
    starter_unlocked: bool = False


@dataclass
class ActiveGadgetFX:
    item_id: str
    name: str
    fx_type: str
    accent_color: str
    origin: tuple[float, float, float]
    expires_at: float


@dataclass
class SpawnedStoreObject:
    """A marketplace armor piece or gadget spawned into the 3D workshop for Hand Pinch or Mouse Drag."""
    item_id: str
    position: tuple[float, float, float]
    equipped: bool = False


ARMORY_CATALOG: tuple[ArmoryItem, ...] = (
    # ── WEAPONS (9) ────────────────────────────────────────────────────────
    ArmoryItem(
        item_id="palm_repulsor_mk2",
        name="Palm Repulsor Mk II",
        category=ArmoryCategory.WEAPONS,
        cost_credits=0,
        mount_slot="right_arm",
        mount_position=(0.62, -0.17, 0.09),
        spawn_position=(1.25, 0.45, 0.25),
        fx_type="REPULSOR",
        accent_color="#38BDF8",
        power_bonus=12,
        description="High-velocity muonic palm repulsor emitter.",
        glb_model_ref="hand_repulsor_right.glb",
        target_component_id="hand_repulsor_right",
        starter_unlocked=True,
    ),
    ArmoryItem(
        item_id="chest_unibeam_amp",
        name="Chest Unibeam Amplifier",
        category=ArmoryCategory.WEAPONS,
        cost_credits=1500,
        mount_slot="chest",
        mount_position=(0.0, 0.75, 0.21),
        spawn_position=(-1.20, 0.55, 0.25),
        fx_type="UNIBEAM",
        accent_color="#22D3EE",
        power_bonus=25,
        description="Focused chest Arc Reactor beam lens for maximum output.",
        glb_model_ref="torso_arc_reactor.glb",
        target_component_id="torso_arc_reactor",
        starter_unlocked=True,
    ),
    ArmoryItem(
        item_id="nano_energy_blade",
        name="Bleeding Edge Nano-Blade",
        category=ArmoryCategory.WEAPONS,
        cost_credits=2200,
        mount_slot="right_arm",
        mount_position=(0.58, 0.14, 0.02),
        spawn_position=(1.30, 0.10, 0.20),
        fx_type="BLADE",
        accent_color="#F59E0B",
        power_bonus=18,
        description="Form-shifting nanoparticle forearm plasma blade.",
        glb_model_ref="arm_forearm_right.glb",
        target_component_id="arm_forearm_right",
    ),
    ArmoryItem(
        item_id="shoulder_micro_missiles",
        name="Shoulder Micro-Missile Pod",
        category=ArmoryCategory.WEAPONS,
        cost_credits=1800,
        mount_slot="shoulders",
        mount_position=(-0.48, 0.88, 0.0),
        spawn_position=(-1.28, 0.85, 0.15),
        fx_type="MISSILES",
        accent_color="#EF4444",
        power_bonus=20,
        description="Multi-target tracking shoulder micro-missile launcher.",
        glb_model_ref="arm_shoulder_left.glb",
        target_component_id="arm_shoulder_left",
    ),
    ArmoryItem(
        item_id="wrist_laser_cutter",
        name="200-Petawatt Wrist Laser",
        category=ArmoryCategory.WEAPONS,
        cost_credits=2600,
        mount_slot="left_arm",
        mount_position=(-0.60, -0.06, 0.03),
        spawn_position=(-1.32, 0.15, 0.22),
        fx_type="REPULSOR",
        accent_color="#EF4444",
        power_bonus=22,
        description="Single-use ultra-high-energy forearm laser sweep.",
        glb_model_ref="arm_wrist_left.glb",
        target_component_id="arm_wrist_left",
    ),
    ArmoryItem(
        item_id="heavy_repulsor_cannon",
        name="Heavy Repulsor Cannon",
        category=ArmoryCategory.WEAPONS,
        cost_credits=3200,
        mount_slot="right_arm",
        mount_position=(0.62, -0.17, 0.04),
        spawn_position=(1.32, -0.25, 0.20),
        fx_type="UNIBEAM",
        accent_color="#67E8F9",
        power_bonus=28,
        description="Overcharged dual-hand nanotech repulsor cannon.",
        glb_model_ref="hand_palm_right.glb",
        target_component_id="hand_palm_right",
    ),
    ArmoryItem(
        item_id="lightning_refocuser",
        name="Back Lightning Refocuser",
        category=ArmoryCategory.WEAPONS,
        cost_credits=4200,
        mount_slot="back",
        mount_position=(0.0, 0.72, -0.14),
        spawn_position=(1.22, 0.88, -0.10),
        fx_type="LIGHTNING",
        accent_color="#A855F7",
        power_bonus=35,
        description="6-node dorsal arc array that absorbs & redirects lightning.",
        glb_model_ref="torso_back_armor.glb",
        target_component_id="torso_back_armor",
    ),
    ArmoryItem(
        item_id="jackhammer_gauntlet",
        name="Hulkbuster Jackhammer Arm",
        category=ArmoryCategory.WEAPONS,
        cost_credits=3800,
        mount_slot="right_arm",
        mount_position=(0.54, 0.60, 0.0),
        spawn_position=(1.36, -0.55, 0.18),
        fx_type="REPULSOR",
        accent_color="#F97316",
        power_bonus=32,
        description="Pneumatic piston-driven heavy impact gauntlet.",
        glb_model_ref="arm_upper_right.glb",
        target_component_id="arm_upper_right",
    ),
    ArmoryItem(
        item_id="mk1_flamethrowers",
        name="Mark I Twin Flamethrowers",
        category=ArmoryCategory.WEAPONS,
        cost_credits=900,
        mount_slot="left_arm",
        mount_position=(-0.58, 0.14, 0.02),
        spawn_position=(-1.25, -0.20, 0.20),
        fx_type="FLAME",
        accent_color="#FB923C",
        power_bonus=14,
        description="Classic Mark I cave-forge twin wrist flamethrowers.",
        glb_model_ref="arm_forearm_left.glb",
        target_component_id="arm_forearm_left",
    ),
    # ── DEFENSE (4) ────────────────────────────────────────────────────────
    ArmoryItem(
        item_id="hard_light_shield",
        name="Holo Hard-Light Shield",
        category=ArmoryCategory.DEFENSE,
        cost_credits=0,
        mount_slot="left_arm",
        mount_position=(-0.62, -0.17, 0.04),
        spawn_position=(-1.22, 0.42, 0.28),
        fx_type="SHIELD",
        accent_color="#22D3EE",
        power_bonus=20,
        description="Projectable translucent hexagonal energy barrier.",
        glb_model_ref="hand_palm_left.glb",
        target_component_id="hand_palm_left",
        starter_unlocked=True,
    ),
    ArmoryItem(
        item_id="nano_gauntlet_matrix",
        name="Endgame Nano-Gauntlet",
        category=ArmoryCategory.DEFENSE,
        cost_credits=5000,
        mount_slot="right_arm",
        mount_position=(0.60, -0.06, 0.03),
        spawn_position=(1.28, 0.65, 0.24),
        fx_type="LIGHTNING",
        accent_color="#FACC15",
        power_bonus=45,
        description="High-capacity gold-titanium infinity energy gauntlet.",
        glb_model_ref="arm_wrist_right.glb",
        target_component_id="arm_wrist_right",
    ),
    ArmoryItem(
        item_id="gold_titanium_plating",
        name="Gold-Titanium Armor Plating",
        category=ArmoryCategory.DEFENSE,
        cost_credits=1600,
        mount_slot="chest",
        mount_position=(0.0, 0.72, 0.08),
        spawn_position=(-1.15, 0.80, 0.18),
        fx_type="SHIELD",
        accent_color="#F59E0B",
        power_bonus=18,
        description="Anti-icing satellite-grade gold-titanium alloy reinforcement.",
        glb_model_ref="torso_chest_front.glb",
        target_component_id="torso_chest_front",
    ),
    ArmoryItem(
        item_id="arc_overload_barrier",
        name="Arc Overload Dome Shield",
        category=ArmoryCategory.DEFENSE,
        cost_credits=2900,
        mount_slot="chest",
        mount_position=(0.0, 0.34, 0.02),
        spawn_position=(1.18, -0.05, 0.25),
        fx_type="SHIELD",
        accent_color="#38BDF8",
        power_bonus=26,
        description="Full-body electromagnetic pulse deflection sphere.",
        glb_model_ref="torso_abdomen.glb",
        target_component_id="torso_abdomen",
    ),
    # ── PROPULSION (3) ─────────────────────────────────────────────────────
    ArmoryItem(
        item_id="nano_repulsor_wings",
        name="Nano-Repulsor Flight Wings",
        category=ArmoryCategory.PROPULSION,
        cost_credits=2800,
        mount_slot="back",
        mount_position=(0.0, 0.72, -0.14),
        spawn_position=(1.25, 0.28, -0.15),
        fx_type="WINGS",
        accent_color="#67E8F9",
        power_bonus=24,
        description="Hypersonic nanotech dorsal flight & stabilization wings.",
        glb_model_ref="torso_back_armor.glb",
        target_component_id="torso_back_armor",
    ),
    ArmoryItem(
        item_id="heavy_thruster_pack",
        name="Mark VII Heavy Thruster Pack",
        category=ArmoryCategory.PROPULSION,
        cost_credits=2100,
        mount_slot="back",
        mount_position=(0.0, 0.72, -0.14),
        spawn_position=(-1.25, -0.52, -0.10),
        fx_type="THRUSTER",
        accent_color="#38BDF8",
        power_bonus=20,
        description="Orbital-altitude twin dorsal rocket booster assembly.",
        glb_model_ref="torso_back_armor.glb",
        target_component_id="torso_back_armor",
    ),
    ArmoryItem(
        item_id="boot_flight_stabilizers",
        name="Boot Jet Flight Stabilizers",
        category=ArmoryCategory.PROPULSION,
        cost_credits=0,
        mount_slot="boots",
        mount_position=(0.18, -1.32, 0.07),
        spawn_position=(-1.18, -0.85, 0.15),
        fx_type="THRUSTER",
        accent_color="#F59E0B",
        power_bonus=15,
        description="Precision vector-thrust boot propulsion jets.",
        glb_model_ref="lower_boot_right.glb",
        target_component_id="lower_boot_right",
        starter_unlocked=True,
    ),
    # ── TACTICAL (2) ───────────────────────────────────────────────────────
    ArmoryItem(
        item_id="arc_core_overclock",
        name="New-Element Arc Overclock",
        category=ArmoryCategory.TACTICAL,
        cost_credits=2400,
        mount_slot="chest",
        mount_position=(0.0, 0.75, 0.21),
        spawn_position=(0.0, 1.28, 0.25),
        fx_type="UNIBEAM",
        accent_color="#22D3EE",
        power_bonus=30,
        description="Boosts suit power output by +30% across all subsystems.",
        glb_model_ref="torso_arc_reactor.glb",
        target_component_id="torso_arc_reactor",
    ),
    ArmoryItem(
        item_id="jarvis_targeting_uplink",
        name="J.A.R.V.I.S. Combat HUD Uplink",
        category=ArmoryCategory.TACTICAL,
        cost_credits=1400,
        mount_slot="head",
        mount_position=(0.0, 1.24, 0.17),
        spawn_position=(-0.95, 1.15, 0.22),
        fx_type="HUD",
        accent_color="#38BDF8",
        power_bonus=16,
        description="Real-time multi-target predictive lock & threat telemetry.",
        glb_model_ref="head_faceplate.glb",
        target_component_id="head_faceplate",
    ),
    # ── INDIVIDUAL ARMOR COMPONENTS (16 — Total 34 Marketplace Items) ──────
    ArmoryItem(
        item_id="armor_helmet_crown",
        name="Mark LXXXV Helmet Crown",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=1200,
        mount_slot="head",
        mount_position=(0.0, 1.24, 0.0),
        spawn_position=(1.15, 1.25, 0.18),
        fx_type="HUD",
        accent_color="#EF4444",
        power_bonus=14,
        description="Reinforced crimson gold-titanium cranial shell.",
        glb_model_ref="head_helmet.glb",
        target_component_id="head_helmet",
    ),
    ArmoryItem(
        item_id="armor_faceplate_gold",
        name="Titanium Gold Faceplate",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=1100,
        mount_slot="head",
        mount_position=(0.0, 1.24, 0.17),
        spawn_position=(-1.15, 1.25, 0.22),
        fx_type="HUD",
        accent_color="#FACC15",
        power_bonus=12,
        description="Articulated gold-titanium faceplate with optical HUD lenses.",
        glb_model_ref="head_faceplate.glb",
        target_component_id="head_faceplate",
    ),
    ArmoryItem(
        item_id="armor_jaw_guard",
        name="Articulated Jaw Assembly",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=800,
        mount_slot="head",
        mount_position=(0.0, 1.09, 0.11),
        spawn_position=(1.15, 1.05, 0.25),
        fx_type="ARMOR_LOCK",
        accent_color="#EF4444",
        power_bonus=10,
        description="Lower mandibular ballistic armor seal.",
        glb_model_ref="head_jaw.glb",
        target_component_id="head_jaw",
    ),
    ArmoryItem(
        item_id="armor_neck_collar",
        name="Servo Neck Collar Ring",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=700,
        mount_slot="head",
        mount_position=(0.0, 1.01, 0.0),
        spawn_position=(-1.15, 1.00, 0.12),
        fx_type="ARMOR_LOCK",
        accent_color="#64748B",
        power_bonus=9,
        description="360-degree armored cervical actuator collar.",
        glb_model_ref="head_neck.glb",
        target_component_id="head_neck",
    ),
    ArmoryItem(
        item_id="armor_chest_plate",
        name="Heroic Chest Cuirass",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=1900,
        mount_slot="chest",
        mount_position=(0.0, 0.72, 0.08),
        spawn_position=(1.22, 0.72, 0.20),
        fx_type="ARMOR_LOCK",
        accent_color="#EF4444",
        power_bonus=22,
        description="Multi-layered thoracic ballistic cuirass.",
        glb_model_ref="torso_chest_front.glb",
        target_component_id="torso_chest_front",
    ),
    ArmoryItem(
        item_id="armor_abdomen_ribs",
        name="Segmented Abdomen Plates",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=1300,
        mount_slot="chest",
        mount_position=(0.0, 0.34, 0.02),
        spawn_position=(-1.22, 0.35, 0.18),
        fx_type="ARMOR_LOCK",
        accent_color="#F59E0B",
        power_bonus=15,
        description="Flexible gold-titanium abdominal articulation plates.",
        glb_model_ref="torso_abdomen.glb",
        target_component_id="torso_abdomen",
    ),
    ArmoryItem(
        item_id="armor_shoulder_right",
        name="Right Pauldron Armor",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=1050,
        mount_slot="shoulders",
        mount_position=(0.48, 0.88, 0.0),
        spawn_position=(1.32, 0.90, 0.15),
        fx_type="ARMOR_LOCK",
        accent_color="#EF4444",
        power_bonus=13,
        description="Aerodynamic right shoulder pauldron shell.",
        glb_model_ref="arm_shoulder_right.glb",
        target_component_id="arm_shoulder_right",
    ),
    ArmoryItem(
        item_id="armor_bicep_left",
        name="Left Gold Bicep Shell",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=950,
        mount_slot="left_arm",
        mount_position=(-0.54, 0.60, 0.0),
        spawn_position=(-1.35, 0.60, 0.15),
        fx_type="ARMOR_LOCK",
        accent_color="#F59E0B",
        power_bonus=11,
        description="Contoured left upper-arm gold-titanium sleeve.",
        glb_model_ref="arm_upper_left.glb",
        target_component_id="arm_upper_left",
    ),
    ArmoryItem(
        item_id="armor_elbow_left",
        name="Left Servo Elbow Joint",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=750,
        mount_slot="left_arm",
        mount_position=(-0.56, 0.38, 0.0),
        spawn_position=(-1.35, 0.38, 0.18),
        fx_type="ARMOR_LOCK",
        accent_color="#64748B",
        power_bonus=10,
        description="High-torque armored left elbow rotary actuator.",
        glb_model_ref="arm_elbow_left.glb",
        target_component_id="arm_elbow_left",
    ),
    ArmoryItem(
        item_id="armor_elbow_right",
        name="Right Servo Elbow Joint",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=750,
        mount_slot="right_arm",
        mount_position=(0.56, 0.38, 0.0),
        spawn_position=(1.35, 0.38, 0.18),
        fx_type="ARMOR_LOCK",
        accent_color="#64748B",
        power_bonus=10,
        description="High-torque armored right elbow rotary actuator.",
        glb_model_ref="arm_elbow_right.glb",
        target_component_id="arm_elbow_right",
    ),
    ArmoryItem(
        item_id="armor_waist_belt",
        name="Modular Waist Utility Belt",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=900,
        mount_slot="legs",
        mount_position=(0.0, 0.12, 0.0),
        spawn_position=(1.25, 0.12, 0.22),
        fx_type="ARMOR_LOCK",
        accent_color="#EF4444",
        power_bonus=12,
        description="Reinforced pelvic stabilizer and micro-cell storage belt.",
        glb_model_ref="lower_waist.glb",
        target_component_id="lower_waist",
    ),
    ArmoryItem(
        item_id="armor_thigh_left",
        name="Left Gold Thigh Cuisses",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=1150,
        mount_slot="legs",
        mount_position=(-0.18, -0.36, 0.0),
        spawn_position=(-1.28, -0.36, 0.15),
        fx_type="ARMOR_LOCK",
        accent_color="#F59E0B",
        power_bonus=14,
        description="Heavy-duty gold-titanium left femoral armor.",
        glb_model_ref="lower_thigh_left.glb",
        target_component_id="lower_thigh_left",
    ),
    ArmoryItem(
        item_id="armor_thigh_right",
        name="Right Gold Thigh Cuisses",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=1150,
        mount_slot="legs",
        mount_position=(0.18, -0.36, 0.0),
        spawn_position=(1.28, -0.36, 0.15),
        fx_type="ARMOR_LOCK",
        accent_color="#F59E0B",
        power_bonus=14,
        description="Heavy-duty gold-titanium right femoral armor.",
        glb_model_ref="lower_thigh_right.glb",
        target_component_id="lower_thigh_right",
    ),
    ArmoryItem(
        item_id="armor_knee_left",
        name="Left Kinetic Knee Guard",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=850,
        mount_slot="legs",
        mount_position=(-0.18, -0.64, 0.08),
        spawn_position=(-1.25, -0.64, 0.22),
        fx_type="ARMOR_LOCK",
        accent_color="#64748B",
        power_bonus=11,
        description="Shock-absorbing left patellar impact plate.",
        glb_model_ref="lower_knee_left.glb",
        target_component_id="lower_knee_left",
    ),
    ArmoryItem(
        item_id="armor_shin_left",
        name="Left Crimson Shin Greave",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=1250,
        mount_slot="legs",
        mount_position=(-0.18, -0.94, 0.05),
        spawn_position=(-1.30, -0.94, 0.18),
        fx_type="ARMOR_LOCK",
        accent_color="#EF4444",
        power_bonus=15,
        description="Supersonic-rated crimson left tibial greave.",
        glb_model_ref="lower_shin_left.glb",
        target_component_id="lower_shin_left",
    ),
    ArmoryItem(
        item_id="armor_boot_left",
        name="Left Flight Stabilizer Boot",
        category=ArmoryCategory.ARMOR_PARTS,
        cost_credits=1350,
        mount_slot="boots",
        mount_position=(-0.18, -1.32, 0.07),
        spawn_position=(-1.20, -1.25, 0.22),
        fx_type="THRUSTER",
        accent_color="#EF4444",
        power_bonus=16,
        description="Left armored flight boot with vectoring repulsor sole.",
        glb_model_ref="lower_boot_left.glb",
        target_component_id="lower_boot_left",
    ),
)


class StarkArmoryStore:
    """Thread-safe Stark Armory Marketplace managing credits, GLB previews, grabbed objects, equipped gear, and live FX."""

    def __init__(self, initial_credits: int = 35_000, models_dir: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._credits = max(0, int(initial_credits))
        self.models_dir = Path(models_dir) if models_dir else DEFAULT_MODELS_DIR
        self._items: dict[str, ArmoryItem] = {item.item_id: item for item in ARMORY_CATALOG}
        self._unlocked: set[str] = {item.item_id for item in ARMORY_CATALOG if item.starter_unlocked}
        self._equipped: set[str] = {"palm_repulsor_mk2", "boot_flight_stabilizers"}
        self._spawned: dict[str, SpawnedStoreObject] = {}
        self._active_fx: list[ActiveGadgetFX] = []
        self._glb_cache: dict[str, Optional[Mesh3D]] = {}

    @property
    def credits(self) -> int:
        with self._lock:
            return self._credits

    def list_items(self, category: Optional[ArmoryCategory] = None) -> list[ArmoryItem]:
        with self._lock:
            if category is None:
                return list(ARMORY_CATALOG)
            return [i for i in ARMORY_CATALOG if i.category == category]

    def get_item(self, item_id: str) -> Optional[ArmoryItem]:
        with self._lock:
            return self._items.get(item_id)

    def load_item_glb_mesh(self, item_id: str) -> Optional[Mesh3D]:
        """Load and cache the real binary .glb 3D mesh for a marketplace item."""
        with self._lock:
            if item_id in self._glb_cache:
                return self._glb_cache[item_id]
            item = self._items.get(item_id)
            if item is None:
                return None
            glb_path = self.models_dir / item.glb_model_ref
            if not glb_path.exists():
                self._glb_cache[item_id] = None
                return None
            try:
                mesh = load_glb_or_gltf_mesh(glb_path)
                self._glb_cache[item_id] = mesh
                return mesh
            except Exception:
                self._glb_cache[item_id] = None
                return None

    def is_unlocked(self, item_id: str) -> bool:
        with self._lock:
            return item_id in self._unlocked

    def is_equipped(self, item_id: str) -> bool:
        with self._lock:
            return item_id in self._equipped

    def list_equipped(self) -> list[ArmoryItem]:
        with self._lock:
            return [self._items[iid] for iid in self._equipped if iid in self._items]

    def set_equipped_ids(self, item_ids: list[str]) -> None:
        """Restore a saved suit loadout (unlocking any listed items cleanly)."""
        with self._lock:
            valid = {iid for iid in item_ids if iid in self._items}
            self._unlocked.update(valid)
            self._equipped = valid

    def list_spawned(self) -> list[SpawnedStoreObject]:
        with self._lock:
            return list(self._spawned.values())

    def purchase_or_unlock(self, item_id: str) -> tuple[bool, str]:
        with self._lock:
            item = self._items.get(item_id)
            if item is None:
                return False, f"Unknown armory item: {item_id}"
            if item_id in self._unlocked:
                return True, f"{item.name} is already unlocked."
            if self._credits < item.cost_credits:
                return False, f"Insufficient Stark Credits ({self._credits:,} CR < {item.cost_credits:,} CR)."
            self._credits -= item.cost_credits
            self._unlocked.add(item_id)
            return True, f"Acquired {item.name} (-{item.cost_credits:,} CR). Ready to grab & equip!"

    def spawn_for_grab(self, item_id: str) -> tuple[bool, str, Optional[SpawnedStoreObject]]:
        """Unlock (if affordable) and spawn an item into the 3D lab so the user can grab & drag it onto the suit."""
        with self._lock:
            item = self._items.get(item_id)
            if item is None:
                return False, f"Unknown item: {item_id}", None
            if item_id not in self._unlocked:
                ok, msg = self.purchase_or_unlock(item_id)
                if not ok:
                    return False, msg, None
            obj = SpawnedStoreObject(item_id=item_id, position=item.spawn_position, equipped=False)
            self._spawned[item_id] = obj
            return True, f"Spawned {item.name} (.glb) in 3D bay — grab & drag onto {item.mount_slot}!", obj

    def move_spawned(self, item_id: str, new_pos: tuple[float, float, float]) -> bool:
        with self._lock:
            obj = self._spawned.get(item_id)
            if obj is None:
                return False
            obj.position = (float(new_pos[0]), float(new_pos[1]), float(new_pos[2]))
            return True

    def try_snap_spawned_to_suit(self, item_id: str, snap_radius: float = 0.95) -> tuple[bool, str]:
        """Automatically attach a grabbed store item when dragged near its correct body position."""
        with self._lock:
            obj = self._spawned.get(item_id)
            item = self._items.get(item_id)
            if obj is None or item is None:
                return False, "Item not in 3D bay."
            dx = obj.position[0] - item.mount_position[0]
            dy = obj.position[1] - item.mount_position[1]
            dz = obj.position[2] - item.mount_position[2]
            dist = (dx * dx + dy * dy + dz * dz) ** 0.5
            if dist <= snap_radius:
                self._spawned.pop(item_id, None)
                self._equipped.add(item_id)
                return True, f"Auto-attached {item.name} onto {item.mount_slot}!"
            return False, f"Move {item.name} closer to {item.mount_slot} ({dist:.2f}m away) or click Equip."

    def equip_item(self, item_id: str) -> tuple[bool, str]:
        with self._lock:
            item = self._items.get(item_id)
            if item is None:
                return False, f"Unknown item: {item_id}"
            if item_id not in self._unlocked:
                ok, msg = self.purchase_or_unlock(item_id)
                if not ok:
                    return False, msg
            self._spawned.pop(item_id, None)
            self._equipped.add(item_id)
            return True, f"Equipped {item.name} on {item.mount_slot} (+{item.power_bonus} power)."

    def unequip_item(self, item_id: str) -> tuple[bool, str]:
        with self._lock:
            item = self._items.get(item_id)
            if item is None:
                return False, f"Unknown item: {item_id}"
            self._equipped.discard(item_id)
            return True, f"Unequipped {item.name}."

    def use_item(self, item_id: str, duration_sec: float = 2.4) -> tuple[bool, str, Optional[ActiveGadgetFX]]:
        """Activate an equipped suit gadget or armor lock and emit a live 3D visual effect."""
        with self._lock:
            item = self._items.get(item_id)
            if item is None:
                return False, f"Unknown item: {item_id}", None
            if item_id not in self._equipped:
                ok, msg = self.equip_item(item_id)
                if not ok:
                    return False, msg, None
            fx = ActiveGadgetFX(
                item_id=item.item_id,
                name=item.name,
                fx_type=item.fx_type,
                accent_color=item.accent_color,
                origin=item.mount_position,
                expires_at=time.monotonic() + max(0.5, float(duration_sec)),
            )
            self._active_fx.append(fx)
            return True, f"ACTIVATED {item.name.upper()} ({item.fx_type})!", fx

    def get_active_fx(self, now: Optional[float] = None) -> list[ActiveGadgetFX]:
        t = time.monotonic() if now is None else float(now)
        with self._lock:
            self._active_fx = [fx for fx in self._active_fx if fx.expires_at > t]
            return list(self._active_fx)

    def total_power_bonus(self) -> int:
        with self._lock:
            return sum(self._items[iid].power_bonus for iid in self._equipped if iid in self._items)
