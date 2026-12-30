"""Personal assistant utilities: safe calculator, live weather, clock, notes, reminders, calendar, tasks."""

from __future__ import annotations

import ast
import math
import operator
import re
import time
from datetime import datetime, timedelta
from typing import Any, Callable

import requests

from jarvis.database import JarvisDatabase

# ── Safe AST Math Evaluator ───────────────────────────────────────────────────

_BINARY_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_SAFE_FUNCS: dict[str, Callable[..., float]] = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "sin": lambda x: math.sin(math.radians(x)),
    "cos": lambda x: math.cos(math.radians(x)),
    "tan": lambda x: math.tan(math.radians(x)),
    "log": math.log10,
    "ln": math.log,
    "pow": math.pow,
    "factorial": math.factorial,
}

_SAFE_CONSTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
}


def safe_calculate(expression: str) -> str:
    """Safely evaluate a mathematical expression using Python's AST (never eval())."""
    cleaned = expression.strip().lower()
    replacements = [
        ("×", "*"),
        ("÷", "/"),
        ("^", "**"),
        ("plus", "+"),
        ("minus", "-"),
        ("multiplied by", "*"),
        ("times", "*"),
        ("divided by", "/"),
        ("into", "*"),
        ("over", "/"),
        ("square root of", "sqrt"),
    ]
    for src, dst in replacements:
        cleaned = cleaned.replace(src, dst)

    # Allow natural phrasing like "sqrt 144" -> "sqrt(144)"
    cleaned = re.sub(r"\bsqrt\s+(\d+(?:\.\d+)?)", r"sqrt(\1)", cleaned)

    if not cleaned or len(cleaned) > 160:
        raise ValueError("Expression is empty or too long.")

    tree = ast.parse(cleaned, mode="eval")

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id in _SAFE_CONSTS:
                return _SAFE_CONSTS[node.id]
            raise ValueError(f"Unknown constant: {node.id}")
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPS:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 1000:
                raise ValueError("Exponent too large.")
            return _BINARY_OPS[type(node.op)](left, right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fname = node.func.id
            if fname not in _SAFE_FUNCS:
                raise ValueError(f"Unsupported function: {fname}")
            args = [_eval(arg) for arg in node.args]
            return float(_SAFE_FUNCS[fname](*args))
        raise ValueError("Unsupported mathematical operation.")

    result = _eval(tree)
    if math.isclose(result, round(result), rel_tol=1e-12, abs_tol=1e-12):
        return str(int(round(result)))
    return f"{result:.6f}".rstrip("0").rstrip(".")


# ── Open-Meteo Weather Service (Free, No API Key Required) ────────────────────

_WMO_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Foggy",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Slight snow",
    80: "Rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    95: "Thunderstorm",
    96: "Thunderstorm with hail",
}


class PersonalAssistant:
    """High-level personal assistant actions backed by SQLite and live APIs."""

    def __init__(self, db: JarvisDatabase, default_city: str = "Madurai") -> None:
        self.db = db
        if isinstance(default_city, str) and default_city.strip():
            self.default_city = default_city.strip()
        else:
            self.default_city = str(getattr(getattr(default_city, "settings", None), "default_city", "Madurai") or "Madurai")

    def get_current_time_info(self) -> dict[str, str]:
        now = datetime.now()
        return {
            "time_12h": now.strftime("%I:%M %p").lstrip("0"),
            "time_24h": now.strftime("%H:%M:%S"),
            "date": now.strftime("%A, %B %d, %Y"),
            "iso_date": now.strftime("%Y-%m-%d"),
        }

    def calculate(self, expression: str) -> str:
        val = safe_calculate(expression)
        return f"{expression.strip()} = {val}"

    def _fetch_weather_wttr_fallback(self, target_city: str) -> dict[str, Any]:
        """Fallback live weather provider (wttr.in JSON) when Open-Meteo returns 503/timeout."""
        from urllib.parse import quote

        resp = requests.get(
            f"https://wttr.in/{quote(target_city)}",
            params={"format": "j1"},
            headers={"User-Agent": "JARVIS-Desktop/1.0"},
            timeout=8,
        )
        resp.raise_for_status()
        data = resp.json()
        cur = (data.get("current_condition") or [{}])[0]
        area = (data.get("nearest_area") or [{}])[0]
        area_name = ((area.get("areaName") or [{}])[0]).get("value") or target_city
        country = ((area.get("country") or [{}])[0]).get("value") or ""
        desc = ((cur.get("weatherDesc") or [{}])[0]).get("value") or "Clear"
        return {
            "city": f"{area_name}, {country}".strip(", "),
            "temperature_c": cur.get("temp_C"),
            "feels_like_c": cur.get("FeelsLikeC"),
            "humidity_pct": cur.get("humidity"),
            "wind_kmh": cur.get("windspeedKmph"),
            "condition": desc,
        }

    @staticmethod
    def _clean_weather_city(city: str) -> str:
        cleaned = re.sub(
            r"\b(?:today|now|tonight|tomorrow|right\s+now|alert|alerts|warning|warnings|forecast|report|update|status|condition|conditions|outside|bro|sir|please|pls)\b",
            " ",
            (city or "").strip(),
            flags=re.IGNORECASE,
        )
        return re.sub(r"\s+", " ", cleaned).strip(" ,.?!")

    @staticmethod
    def _compute_weather_alerts(
        code: int,
        temp_c: Any,
        wind_kmh: Any,
        precip_prob: Any = None,
        temp_max: Any = None,
        temp_min: Any = None,
        wind_max: Any = None,
    ) -> list[str]:
        alerts: list[str] = []
        try:
            if code >= 95:
                alerts.append("Thunderstorm / lightning alert")
            elif 51 <= code <= 82:
                alerts.append("Active rain / shower advisory")
            if precip_prob is not None and float(precip_prob) >= 60:
                alerts.append(f"High rain chance ({int(float(precip_prob))}%)")
            if (wind_kmh is not None and float(wind_kmh) >= 35) or (wind_max is not None and float(wind_max) >= 40):
                alerts.append("High wind advisory")
            if (temp_c is not None and float(temp_c) >= 38) or (temp_max is not None and float(temp_max) >= 40):
                alerts.append("Heat advisory")
            if (temp_c is not None and float(temp_c) <= 8) or (temp_min is not None and float(temp_min) <= 6):
                alerts.append("Cold weather advisory")
        except (TypeError, ValueError):
            pass
        return alerts

    def fetch_weather(self, city: str = "") -> dict[str, Any]:
        """Fetch live weather + active alerts via Open-Meteo with transient retry and automatic wttr.in fallback."""
        cleaned_city = self._clean_weather_city(city)
        target_city = cleaned_city or self.default_city
        try:
            geo_resp = requests.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": target_city, "count": 1, "language": "en", "format": "json"},
                headers={"User-Agent": "JARVIS-Desktop/2.6"},
                timeout=8,
            )
            geo_resp.raise_for_status()
            geo_data = geo_resp.json()
            results = geo_data.get("results") or []
            if not results:
                return self._fetch_weather_wttr_fallback(target_city)

            loc = results[0]
            lat, lon = loc["latitude"], loc["longitude"]
            resolved_name = loc.get("name", target_city)
            country = loc.get("country", "")

            wx_resp = None
            for attempt in range(2):
                wx_resp = requests.get(
                    "https://api.open-meteo.com/v1/forecast",
                    params={
                        "latitude": lat,
                        "longitude": lon,
                        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
                        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max",
                        "forecast_days": 1,
                        "timezone": "auto",
                    },
                    headers={"User-Agent": "JARVIS-Desktop/2.6"},
                    timeout=8,
                )
                if wx_resp.status_code in (502, 503, 504) and attempt == 0:
                    time.sleep(0.4)
                    continue
                break

            assert wx_resp is not None
            wx_resp.raise_for_status()
            payload = wx_resp.json()
            current = payload.get("current", {})
            daily = payload.get("daily", {}) or {}
            code = int(current.get("weather_code", 0))
            condition = _WMO_CODES.get(code, f"Weather code {code}")

            def _first(key: str) -> Any:
                vals = daily.get(key)
                return vals[0] if isinstance(vals, list) and vals else None

            temp_c = current.get("temperature_2m")
            wind_kmh = current.get("wind_speed_10m")
            precip_prob = _first("precipitation_probability_max")
            temp_max = _first("temperature_2m_max")
            temp_min = _first("temperature_2m_min")
            wind_max = _first("wind_speed_10m_max")
            alerts = self._compute_weather_alerts(
                code=code,
                temp_c=temp_c,
                wind_kmh=wind_kmh,
                precip_prob=precip_prob,
                temp_max=temp_max,
                temp_min=temp_min,
                wind_max=wind_max,
            )

            return {
                "city": f"{resolved_name}, {country}".strip(", "),
                "temperature_c": temp_c,
                "feels_like_c": current.get("apparent_temperature"),
                "humidity_pct": current.get("relative_humidity_2m"),
                "wind_kmh": wind_kmh,
                "condition": condition,
                "precip_probability_pct": precip_prob,
                "temp_max_c": temp_max,
                "temp_min_c": temp_min,
                "alerts": alerts,
            }
        except Exception:
            return self._fetch_weather_wttr_fallback(target_city)

    def format_weather_reply(self, city: str = "", include_alerts: bool = True) -> str:
        try:
            wx = self.fetch_weather(city)
            base = (
                f"Weather in {wx['city']}: {wx['temperature_c']}°C "
                f"(feels like {wx['feels_like_c']}°C), {wx['condition']}, "
                f"humidity {wx['humidity_pct']}%, wind {wx['wind_kmh']} km/h."
            )
            if include_alerts:
                alerts = wx.get("alerts") or []
                if alerts:
                    base += f" Alerts: {', '.join(alerts)}."
                else:
                    base += " Alerts: No severe weather alerts."
            return base
        except Exception as exc:
            return f"I couldn't fetch live weather right now ({exc}). Please check your internet connection."

    def parse_reminder_time(self, text: str) -> str:
        """Parse simple relative or HH:MM reminder times into YYYY-MM-DD HH:MM."""
        now = datetime.now()
        low = text.lower()
        in_min = re.search(r"in\s+(\d+)\s*(?:min|minute|minutes)", low)
        if in_min:
            target = now + timedelta(minutes=int(in_min.group(1)))
            return target.strftime("%Y-%m-%d %H:%M")

        in_hr = re.search(r"in\s+(\d+)\s*(?:hr|hour|hours)", low)
        if in_hr:
            target = now + timedelta(hours=int(in_hr.group(1)))
            return target.strftime("%Y-%m-%d %H:%M")

        at_time = re.search(r"(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", low)
        if at_time:
            hour = int(at_time.group(1))
            minute = int(at_time.group(2) or 0)
            meridiem = at_time.group(3)
            if meridiem == "pm" and hour < 12:
                hour += 12
            elif meridiem == "am" and hour == 12:
                hour = 0
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if target <= now:
                    target += timedelta(days=1)
                return target.strftime("%Y-%m-%d %H:%M")

        return (now + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M")
