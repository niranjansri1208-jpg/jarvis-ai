"""J.A.R.V.I.S. 2.5.8 — Custom Suit Workshop Manager (Save, Load, Duplicate, Customize).

Allows the user to create new Iron Man suits, duplicate existing suits (built-in or custom),
customize metallic palettes, proportions, power cores, and equipped marketplace armor pieces,
and persist them safely to JSON.
"""

from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from jarvis.core.armor_assembly import SUIT_CATALOG, ArmorSuitProfile


def _default_suits_path() -> Path:
    try:
        from jarvis.config import get_app_data_dir
        return Path(get_app_data_dir()) / "custom_suits.json"
    except Exception:
        return Path("data") / "custom_suits.json"


class SuitWorkshopManager:
    """Thread-safe persistent manager for user-created and customized Iron Man suits."""

    def __init__(self, storage_path: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self.storage_path = Path(storage_path) if storage_path else _default_suits_path()
        self._custom_suits: dict[str, ArmorSuitProfile] = {}
        self._suit_loadouts: dict[str, list[str]] = {}
        self.load()

    def load(self) -> list[ArmorSuitProfile]:
        with self._lock:
            self._custom_suits.clear()
            self._suit_loadouts.clear()
            if not self.storage_path.exists():
                return []
            try:
                raw = json.loads(self.storage_path.read_text(encoding="utf-8"))
                for entry in raw.get("suits", []):
                    prof = self._dict_to_profile(entry)
                    self._custom_suits[prof.suit_id] = prof
                    if isinstance(entry.get("equipped_items"), list):
                        self._suit_loadouts[prof.suit_id] = [str(x) for x in entry["equipped_items"]]
            except Exception:
                return []
            return list(self._custom_suits.values())

    def save(self) -> None:
        with self._lock:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": "2.5.8",
                "suits": [
                    self._profile_to_dict(prof, self._suit_loadouts.get(sid, []))
                    for sid, prof in self._custom_suits.items()
                ],
            }
            self.storage_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def list_custom_suits(self) -> list[ArmorSuitProfile]:
        with self._lock:
            return list(self._custom_suits.values())

    def list_all_suits(self) -> list[ArmorSuitProfile]:
        with self._lock:
            return list(SUIT_CATALOG) + list(self._custom_suits.values())

    def get_suit(self, suit_id: str) -> Optional[ArmorSuitProfile]:
        with self._lock:
            for s in SUIT_CATALOG:
                if s.suit_id == suit_id:
                    return s
            return self._custom_suits.get(suit_id)

    def get_loadout(self, suit_id: str) -> list[str]:
        with self._lock:
            return list(self._suit_loadouts.get(suit_id, []))

    def set_loadout(self, suit_id: str, equipped_items: list[str]) -> None:
        with self._lock:
            self._suit_loadouts[suit_id] = [str(x) for x in equipped_items]
            if suit_id in self._custom_suits:
                self.save()

    def create_new_suit(
        self,
        designation: str,
        codename: str = "Custom Stark Armor",
        base_suit_id: str = "mark_85",
        *,
        real_primary_color: Optional[str] = None,
        real_secondary_color: Optional[str] = None,
        real_joint_color: Optional[str] = None,
        real_emissive_color: Optional[str] = None,
        proportion_xyz: Optional[tuple[float, float, float]] = None,
        power_core: Optional[str] = None,
        material: Optional[str] = None,
        equipped_items: Optional[list[str]] = None,
    ) -> ArmorSuitProfile:
        with self._lock:
            base = self.get_suit(base_suit_id) or SUIT_CATALOG[-1]
            sid = f"custom_{uuid.uuid4().hex[:8]}"
            pri = real_primary_color or base.real_primary_color
            sec = real_secondary_color or base.real_secondary_color
            jnt = real_joint_color or base.real_joint_color
            emi = real_emissive_color or base.real_emissive_color
            props = proportion_xyz or base.proportion_xyz
            prof = ArmorSuitProfile(
                suit_id=sid,
                designation=designation.strip() or f"CUSTOM {len(self._custom_suits) + 1}",
                codename=codename.strip() or "Custom Stark Armor",
                material=material or base.material,
                power_core=power_core or base.power_core,
                key_systems=base.key_systems,
                primary_color=pri,
                secondary_color=sec,
                scale_multiplier=base.scale_multiplier,
                glow_color=emi,
                hologram_style=base.hologram_style,
                proportion_xyz=props,
                reactor_output_mw=base.reactor_output_mw,
                armor_integrity_pct=100.0,
                particle_style=base.particle_style,
                power_distribution=base.power_distribution,
                blueprint_notes=f"Custom-forged Stark suit based on {base.designation}.",
                real_primary_color=pri,
                real_secondary_color=sec,
                real_joint_color=jnt,
                real_emissive_color=emi,
            )
            self._custom_suits[sid] = prof
            self._suit_loadouts[sid] = list(equipped_items) if equipped_items is not None else list(self._suit_loadouts.get(base.suit_id, []))
            self.save()
            return prof

    def duplicate_suit(self, source_suit_id: str, new_designation: Optional[str] = None) -> Optional[ArmorSuitProfile]:
        with self._lock:
            src = self.get_suit(source_suit_id)
            if src is None:
                return None
            desig = new_designation or f"{src.designation} (COPY)"
            return self.create_new_suit(
                designation=desig,
                codename=f"{src.codename} — Variant",
                base_suit_id=src.suit_id,
                equipped_items=self.get_loadout(src.suit_id),
            )

    def customize_suit(
        self,
        suit_id: str,
        *,
        designation: Optional[str] = None,
        codename: Optional[str] = None,
        real_primary_color: Optional[str] = None,
        real_secondary_color: Optional[str] = None,
        real_joint_color: Optional[str] = None,
        real_emissive_color: Optional[str] = None,
        proportion_xyz: Optional[tuple[float, float, float]] = None,
        power_core: Optional[str] = None,
        equipped_items: Optional[list[str]] = None,
    ) -> Optional[ArmorSuitProfile]:
        """Customize an existing custom suit (or clone-and-customize if a built-in suit ID is given)."""
        with self._lock:
            if suit_id not in self._custom_suits:
                base = self.get_suit(suit_id)
                if base is None:
                    return None
                return self.create_new_suit(
                    designation=designation or f"{base.designation} (CUSTOM)",
                    codename=codename or base.codename,
                    base_suit_id=base.suit_id,
                    real_primary_color=real_primary_color,
                    real_secondary_color=real_secondary_color,
                    real_joint_color=real_joint_color,
                    real_emissive_color=real_emissive_color,
                    proportion_xyz=proportion_xyz,
                    power_core=power_core,
                    equipped_items=equipped_items,
                )

            cur = self._custom_suits[suit_id]
            pri = real_primary_color or cur.real_primary_color
            sec = real_secondary_color or cur.real_secondary_color
            jnt = real_joint_color or cur.real_joint_color
            emi = real_emissive_color or cur.real_emissive_color
            updated = ArmorSuitProfile(
                suit_id=cur.suit_id,
                designation=designation.strip() if designation else cur.designation,
                codename=codename.strip() if codename else cur.codename,
                material=cur.material,
                power_core=power_core.strip() if power_core else cur.power_core,
                key_systems=cur.key_systems,
                primary_color=pri,
                secondary_color=sec,
                scale_multiplier=cur.scale_multiplier,
                glow_color=emi,
                hologram_style=cur.hologram_style,
                proportion_xyz=proportion_xyz or cur.proportion_xyz,
                reactor_output_mw=cur.reactor_output_mw,
                armor_integrity_pct=cur.armor_integrity_pct,
                particle_style=cur.particle_style,
                power_distribution=cur.power_distribution,
                blueprint_notes=cur.blueprint_notes,
                real_primary_color=pri,
                real_secondary_color=sec,
                real_joint_color=jnt,
                real_emissive_color=emi,
            )
            self._custom_suits[suit_id] = updated
            if equipped_items is not None:
                self._suit_loadouts[suit_id] = list(equipped_items)
            self.save()
            return updated

    def delete_custom_suit(self, suit_id: str) -> bool:
        with self._lock:
            if suit_id not in self._custom_suits:
                return False
            self._custom_suits.pop(suit_id, None)
            self._suit_loadouts.pop(suit_id, None)
            self.save()
            return True

    @staticmethod
    def _profile_to_dict(prof: ArmorSuitProfile, equipped_items: list[str]) -> dict[str, Any]:
        return {
            "suit_id": prof.suit_id,
            "designation": prof.designation,
            "codename": prof.codename,
            "material": prof.material,
            "power_core": prof.power_core,
            "key_systems": list(prof.key_systems),
            "primary_color": prof.primary_color,
            "secondary_color": prof.secondary_color,
            "scale_multiplier": prof.scale_multiplier,
            "glow_color": prof.glow_color,
            "hologram_style": prof.hologram_style,
            "proportion_xyz": list(prof.proportion_xyz),
            "reactor_output_mw": prof.reactor_output_mw,
            "armor_integrity_pct": prof.armor_integrity_pct,
            "particle_style": prof.particle_style,
            "power_distribution": [list(x) for x in prof.power_distribution],
            "blueprint_notes": prof.blueprint_notes,
            "real_primary_color": prof.real_primary_color,
            "real_secondary_color": prof.real_secondary_color,
            "real_joint_color": prof.real_joint_color,
            "real_emissive_color": prof.real_emissive_color,
            "equipped_items": list(equipped_items),
        }

    @staticmethod
    def _dict_to_profile(d: dict[str, Any]) -> ArmorSuitProfile:
        props = d.get("proportion_xyz", [1.0, 1.0, 1.0])
        pdist = d.get("power_distribution", [])
        return ArmorSuitProfile(
            suit_id=str(d["suit_id"]),
            designation=str(d.get("designation", "CUSTOM SUIT")),
            codename=str(d.get("codename", "Custom Stark Armor")),
            material=str(d.get("material", "Gold-Titanium Alloy")),
            power_core=str(d.get("power_core", "Custom Arc Core")),
            key_systems=tuple(str(x) for x in d.get("key_systems", ("Palm Repulsors",))),
            primary_color=str(d.get("primary_color", "#B91C1C")),
            secondary_color=str(d.get("secondary_color", "#D97706")),
            scale_multiplier=float(d.get("scale_multiplier", 1.0)),
            glow_color=str(d.get("glow_color", "#38BDF8")),
            hologram_style=str(d.get("hologram_style", "ENDGAME_LIGHTNING_REFOCUSER")),
            proportion_xyz=(float(props[0]), float(props[1]), float(props[2])),
            reactor_output_mw=float(d.get("reactor_output_mw", 12.0)),
            armor_integrity_pct=float(d.get("armor_integrity_pct", 100.0)),
            particle_style=str(d.get("particle_style", "NANOTECH_SWARM")),
            power_distribution=tuple((str(k), int(v)) for k, v in pdist) if pdist else ArmorSuitProfile.power_distribution,
            blueprint_notes=str(d.get("blueprint_notes", "Custom Stark Industries suit.")),
            real_primary_color=str(d.get("real_primary_color", d.get("primary_color", "#B91C1C"))),
            real_secondary_color=str(d.get("real_secondary_color", d.get("secondary_color", "#D97706"))),
            real_joint_color=str(d.get("real_joint_color", "#334155")),
            real_emissive_color=str(d.get("real_emissive_color", d.get("glow_color", "#38BDF8"))),
        )
