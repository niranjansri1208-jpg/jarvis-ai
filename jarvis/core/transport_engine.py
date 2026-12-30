"""Universal Multi-Modal Transport & Logistics Engine for J.A.R.V.I.S.

Supports every transport category:
- Personal & 2-Wheeler: Walking, Cycle/Bicycle, Bike/Motorcycle/Scooter, Electric Vehicle (EV)
- Road Passenger: Auto-Rickshaw, Car/Cab/Taxi, Bus/Coach
- Commercial & Freight: Van/Tempo/Mini-Truck, Lorry/Heavy Truck/Container, Tractor/Farm Vehicle
- Rail, Air & Sea: Train/Railway, Metro/Subway, Flight/Airplane/Helicopter, Ship/Ferry/Boat

Provides live geocoded distance calculation, realistic ETA & ₹ fuel/fare estimates,
multi-mode comparisons, and direct Google Maps / booking URL generation.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import quote_plus

import requests


@dataclass(frozen=True)
class TransportModeSpec:
    key: str
    name: str
    category: str
    aliases: tuple[str, ...]
    avg_speed_kmh: float
    road_factor: float
    cost_per_km_inr: float
    base_cost_inr: float
    maps_travelmode: str
    booking_url: str
    note: str


TRANSPORT_MODES: dict[str, TransportModeSpec] = {
    "walking": TransportModeSpec(
        key="walking",
        name="Walking",
        category="Personal",
        aliases=("walk", "walking", "on foot", "foot"),
        avg_speed_kmh=5.0,
        road_factor=1.18,
        cost_per_km_inr=0.0,
        base_cost_inr=0.0,
        maps_travelmode="walking",
        booking_url="",
        note="Zero fuel cost; best for short trips under 4 km.",
    ),
    "cycle": TransportModeSpec(
        key="cycle",
        name="Cycle / Bicycle",
        category="Personal",
        aliases=("cycle", "bicycle", "cycling", "bi-cycle", "ebike", "e-bike", "pedaling"),
        avg_speed_kmh=16.0,
        road_factor=1.20,
        cost_per_km_inr=0.0,
        base_cost_inr=0.0,
        maps_travelmode="bicycling",
        booking_url="",
        note="Eco-friendly zero-fuel ride; ideal up to 15 km.",
    ),
    "bike": TransportModeSpec(
        key="bike",
        name="Bike / Motorcycle / Scooter",
        category="Two-Wheeler",
        aliases=("bike", "motorbike", "motorcycle", "scooter", "scooty", "two wheeler", "two-wheeler", "2 wheeler", "rapido"),
        avg_speed_kmh=42.0,
        road_factor=1.22,
        cost_per_km_inr=2.3,
        base_cost_inr=0.0,
        maps_travelmode="two-wheeler",
        booking_url="https://www.rapido.bike/",
        note="Fast in city traffic (~45 km/L petrol).",
    ),
    "auto": TransportModeSpec(
        key="auto",
        name="Auto-Rickshaw",
        category="Road Passenger",
        aliases=("auto", "autorickshaw", "auto-rickshaw", "auto rickshaw", "rickshaw", "tuk tuk", "share auto"),
        avg_speed_kmh=30.0,
        road_factor=1.22,
        cost_per_km_inr=15.0,
        base_cost_inr=35.0,
        maps_travelmode="driving",
        booking_url="https://book.olacabs.com/",
        note="Convenient city point-to-point transport.",
    ),
    "car": TransportModeSpec(
        key="car",
        name="Car / Cab / Taxi",
        category="Road Passenger",
        aliases=("car", "cab", "taxi", "uber", "ola", "sedan", "suv", "jeep", "drive", "driving"),
        avg_speed_kmh=54.0,
        road_factor=1.22,
        cost_per_km_inr=6.5,
        base_cost_inr=0.0,
        maps_travelmode="driving",
        booking_url="https://m.uber.com/",
        note="Comfortable highway/city travel (~16 km/L; cab fare ~₹16-20/km).",
    ),
    "ev": TransportModeSpec(
        key="ev",
        name="Electric Vehicle (EV)",
        category="Personal / Road",
        aliases=("ev", "electric car", "electric vehicle", "electric scooter", "electric bike"),
        avg_speed_kmh=50.0,
        road_factor=1.22,
        cost_per_km_inr=1.2,
        base_cost_inr=0.0,
        maps_travelmode="driving",
        booking_url="",
        note="Low running cost (~₹1.2/km); plan fast-charger stops on long highways.",
    ),
    "van": TransportModeSpec(
        key="van",
        name="Van / Tempo / Mini-Truck",
        category="Commercial Freight",
        aliases=("van", "tempo", "mini truck", "mini-truck", "pickup", "pickup truck", "tata ace", "porter", "delivery van"),
        avg_speed_kmh=45.0,
        road_factor=1.24,
        cost_per_km_inr=9.5,
        base_cost_inr=150.0,
        maps_travelmode="driving",
        booking_url="https://porter.in/",
        note="Ideal for local shifting and 0.75-2 ton commercial loads.",
    ),
    "lorry": TransportModeSpec(
        key="lorry",
        name="Lorry / Heavy Truck / Container",
        category="Heavy Freight",
        aliases=("lorry", "truck", "heavy truck", "container", "tanker", "tipper", "trailer", "goods carrier", "freight"),
        avg_speed_kmh=40.0,
        road_factor=1.25,
        cost_per_km_inr=22.0,
        base_cost_inr=500.0,
        maps_travelmode="driving",
        booking_url="https://www.blackbuck.com/",
        note="Heavy diesel freight (~4-5 km/L); check highway tolls & city no-entry hours.",
    ),
    "tractor": TransportModeSpec(
        key="tractor",
        name="Tractor / Farm Vehicle",
        category="Agricultural",
        aliases=("tractor", "harvester", "farm vehicle"),
        avg_speed_kmh=22.0,
        road_factor=1.25,
        cost_per_km_inr=18.0,
        base_cost_inr=0.0,
        maps_travelmode="driving",
        booking_url="",
        note="Rural/agricultural haulage; avoid expressways with slow-vehicle restrictions.",
    ),
    "bus": TransportModeSpec(
        key="bus",
        name="Bus / Coach",
        category="Public Transit",
        aliases=("bus", "town bus", "setc", "tnstc", "volvo", "coach", "redbus", "sleeper bus"),
        avg_speed_kmh=46.0,
        road_factor=1.24,
        cost_per_km_inr=1.8,
        base_cost_inr=15.0,
        maps_travelmode="transit",
        booking_url="https://www.redbus.in/",
        note="Affordable intercity & town transit (TNSTC/SETC/private coaches).",
    ),
    "train": TransportModeSpec(
        key="train",
        name="Train / Railway",
        category="Rail",
        aliases=("train", "rail", "railway", "express", "vande bharat", "irctc", "passenger train"),
        avg_speed_kmh=68.0,
        road_factor=1.18,
        cost_per_km_inr=1.1,
        base_cost_inr=20.0,
        maps_travelmode="transit",
        booking_url="https://www.irctc.co.in/",
        note="Best value for long-distance intercity travel.",
    ),
    "metro": TransportModeSpec(
        key="metro",
        name="Metro / Suburban Rail",
        category="Urban Rail",
        aliases=("metro", "subway", "monorail", "local train", "suburban"),
        avg_speed_kmh=38.0,
        road_factor=1.15,
        cost_per_km_inr=2.0,
        base_cost_inr=10.0,
        maps_travelmode="transit",
        booking_url="",
        note="Traffic-free urban rapid transit.",
    ),
    "flight": TransportModeSpec(
        key="flight",
        name="Flight / Airplane / Helicopter",
        category="Air",
        aliases=("flight", "plane", "airplane", "aeroplane", "air", "helicopter", "chopper", "jet"),
        avg_speed_kmh=720.0,
        road_factor=1.0,
        cost_per_km_inr=7.5,
        base_cost_inr=1800.0,
        maps_travelmode="driving",
        booking_url="https://www.google.com/travel/flights",
        note="Fastest for 300+ km trips (includes ~90 min airport check-in buffer).",
    ),
    "ship": TransportModeSpec(
        key="ship",
        name="Ship / Ferry / Boat",
        category="Maritime",
        aliases=("ship", "ferry", "boat", "cruise", "cargo ship", "vessel", "steamer"),
        avg_speed_kmh=32.0,
        road_factor=1.12,
        cost_per_km_inr=4.0,
        base_cost_inr=100.0,
        maps_travelmode="transit",
        booking_url="",
        note="Coastal, island, and sea-port passenger or cargo transport.",
    ),
}


@dataclass
class RouteEstimate:
    ok: bool
    message: str
    maps_url: str = ""
    mode_key: str = ""
    distance_km: float = 0.0
    duration_minutes: int = 0
    estimated_cost_inr: int = 0


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _format_duration(minutes: int) -> str:
    hrs, mins = divmod(max(1, minutes), 60)
    if hrs == 0:
        return f"{mins} min"
    return f"{hrs} hr {mins} min" if mins else f"{hrs} hr"


class TransportEngine:
    """Resolves every transport mode, computes routes/ETAs/₹ costs, and builds live navigation links."""

    def __init__(self, default_city: str = "Madurai") -> None:
        self.default_city = default_city

    @staticmethod
    def resolve_mode(text: str) -> Optional[TransportModeSpec]:
        low = (text or "").lower()
        # Check longer aliases first so "mini truck" matches before "truck", "electric bike" before "bike"
        pairs: list[tuple[str, TransportModeSpec]] = []
        for spec in TRANSPORT_MODES.values():
            for alias in spec.aliases:
                pairs.append((alias, spec))
        pairs.sort(key=lambda item: len(item[0]), reverse=True)
        for alias, spec in pairs:
            if re.search(rf"\b{re.escape(alias)}\b", low):
                return spec
        return None

    @staticmethod
    def list_all_modes() -> str:
        by_cat: dict[str, list[str]] = {}
        for spec in TRANSPORT_MODES.values():
            by_cat.setdefault(spec.category, []).append(spec.name)
        lines = [f"Supported Transport Modes ({len(TRANSPORT_MODES)} types):"]
        for cat, names in by_cat.items():
            lines.append(f"- {cat}: {', '.join(names)}")
        lines.append("Try: 'route to Chennai by lorry', 'go to Trichy by bike', 'cycle to Teppakulam', or 'compare transport to Bangalore'.")
        return "\n".join(lines)

    def geocode_place(self, place: str) -> Optional[tuple[float, float, str]]:
        query = (place or "").strip()
        if not query:
            return None
        try:
            resp = requests.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": query, "count": 1, "language": "en", "format": "json"},
                timeout=6,
            )
            if resp.ok:
                results = resp.json().get("results") or []
                if results:
                    r0 = results[0]
                    return float(r0["latitude"]), float(r0["longitude"]), str(r0.get("name", query))
        except Exception:
            pass
        return None

    def build_maps_url(self, origin: str, destination: str, mode: TransportModeSpec) -> str:
        if mode.key == "flight":
            return f"https://www.google.com/travel/flights?q={quote_plus(f'Flights from {origin} to {destination}')}"
        return (
            "https://www.google.com/maps/dir/?api=1"
            f"&origin={quote_plus(origin)}"
            f"&destination={quote_plus(destination)}"
            f"&travelmode={quote_plus(mode.maps_travelmode)}"
        )

    def estimate_trip(self, destination: str, mode_text: str = "car", origin: str = "") -> RouteEstimate:
        orig = (origin or self.default_city or "Madurai").strip()
        dest = (destination or "").strip()
        if not dest:
            return RouteEstimate(ok=False, message="Please specify a destination, sir.")

        spec = self.resolve_mode(mode_text) or TRANSPORT_MODES["car"]
        maps_url = self.build_maps_url(orig, dest, spec)

        geo_o = self.geocode_place(orig)
        geo_d = self.geocode_place(dest)
        if not geo_o or not geo_d:
            return RouteEstimate(
                ok=True,
                message=(
                    f"{spec.name} route ready from {orig} to {dest}. "
                    f"{spec.note} Opening live navigation."
                ),
                maps_url=maps_url,
                mode_key=spec.key,
            )

        straight_km = _haversine_km(geo_o[0], geo_o[1], geo_d[0], geo_d[1])
        dist_km = max(1.0, round(straight_km * spec.road_factor, 1))
        travel_mins = int(round((dist_km / spec.avg_speed_kmh) * 60.0))
        if spec.key == "flight":
            travel_mins += 90  # Airport check-in & boarding buffer
        cost_inr = int(round(spec.base_cost_inr + dist_km * spec.cost_per_km_inr))
        cost_str = "₹0 (no fuel/fare)" if cost_inr == 0 else f"~₹{cost_inr:,}"

        msg = (
            f"{spec.name} from {geo_o[2]} to {geo_d[2]}: ~{dist_km:.1f} km | "
            f"ETA {_format_duration(travel_mins)} | Est. cost {cost_str}. {spec.note}"
        )
        return RouteEstimate(
            ok=True,
            message=msg,
            maps_url=maps_url,
            mode_key=spec.key,
            distance_km=dist_km,
            duration_minutes=travel_mins,
            estimated_cost_inr=cost_inr,
        )

    def compare_all_modes(self, destination: str, origin: str = "") -> RouteEstimate:
        orig = (origin or self.default_city or "Madurai").strip()
        dest = (destination or "").strip()
        if not dest:
            return RouteEstimate(ok=False, message="Please specify a destination to compare transport modes, sir.")

        geo_o = self.geocode_place(orig)
        geo_d = self.geocode_place(dest)
        maps_url = self.build_maps_url(orig, dest, TRANSPORT_MODES["car"])

        if not geo_o or not geo_d:
            return RouteEstimate(
                ok=True,
                message=f"Could not geocode '{dest}' right now, sir. Opening Google Maps route from {orig} to {dest}.",
                maps_url=maps_url,
                mode_key="compare",
            )

        straight_km = _haversine_km(geo_o[0], geo_o[1], geo_d[0], geo_d[1])
        compare_keys = ("cycle", "bike", "auto", "car", "van", "lorry", "bus", "train", "flight")
        lines = [f"Transport Comparison — {geo_o[2]} to {geo_d[2]} (~{straight_km * 1.22:.0f} km road):"]
        for key in compare_keys:
            spec = TRANSPORT_MODES[key]
            d_km = max(1.0, round(straight_km * spec.road_factor, 1))
            mins = int(round((d_km / spec.avg_speed_kmh) * 60.0)) + (90 if key == "flight" else 0)
            cost = int(round(spec.base_cost_inr + d_km * spec.cost_per_km_inr))
            cost_str = "₹0" if cost == 0 else f"~₹{cost:,}"
            lines.append(f"- {spec.name}: {_format_duration(mins)} | {cost_str}")

        return RouteEstimate(
            ok=True,
            message="\n".join(lines),
            maps_url=maps_url,
            mode_key="compare",
            distance_km=round(straight_km * 1.22, 1),
        )
    def get_current_location(self) -> RouteEstimate:
        """Detect live city/region/coordinates via IP geolocation, falling back to default_city."""
        try:
            resp = requests.get("https://ipapi.co/json/", timeout=5)
            if resp.ok:
                d = resp.json()
                city = str(d.get("city") or self.default_city)
                region = str(d.get("region") or "")
                country = str(d.get("country_name") or "India")
                lat, lon = d.get("latitude"), d.get("longitude")
                loc_str = ", ".join(p for p in (city, region, country) if p)
                coord_str = f" ({lat:.4f}, {lon:.4f})" if lat is not None and lon is not None else ""
                maps_url = (
                    f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
                    if lat is not None and lon is not None
                    else f"https://www.google.com/maps/search/?api=1&query={quote_plus(loc_str)}"
                )
                return RouteEstimate(
                    ok=True,
                    message=f"You are currently near {loc_str}{coord_str}, sir.",
                    maps_url=maps_url,
                    mode_key="location",
                )
        except Exception:
            pass
        fallback = self.default_city or "Madurai"
        return RouteEstimate(
            ok=True,
            message=f"Your configured home location is {fallback}, sir.",
            maps_url=f"https://www.google.com/maps/search/?api=1&query={quote_plus(fallback)}",
            mode_key="location",
        )

    def lookup_place(self, place: str) -> RouteEstimate:
        """Locate any city, landmark, or address and return coordinates + Google Maps link."""
        clean = (place or "").strip(" .?!")
        if not clean:
            return RouteEstimate(ok=False, message="Which place or address would you like me to locate, sir?")
        geo = self.geocode_place(clean)
        maps_url = f"https://www.google.com/maps/search/?api=1&query={quote_plus(clean)}"
        if geo:
            lat, lon, resolved = geo
            maps_url = f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
            return RouteEstimate(
                ok=True,
                message=f"{resolved} is located at {lat:.4f}°N, {lon:.4f}°E. Opening it on Google Maps now, sir.",
                maps_url=maps_url,
                mode_key="location",
            )
        return RouteEstimate(
            ok=True,
            message=f"Opening Google Maps to locate '{clean}', sir.",
            maps_url=maps_url,
            mode_key="location",
        )

    def find_nearby(self, what: str, near_city: str = "") -> RouteEstimate:
        """Open Google Maps search for nearby places (hospitals, restaurants, petrol bunks, ATMs)."""
        clean = (what or "").strip(" .?!")
        city = (near_city or self.default_city or "Madurai").strip()
        query = f"{clean} near {city}"
        maps_url = f"https://www.google.com/maps/search/?api=1&query={quote_plus(query)}"
        return RouteEstimate(
            ok=True,
            message=f"Searching for {clean} near {city} on Google Maps, sir.",
            maps_url=maps_url,
            mode_key="nearby",
        )

