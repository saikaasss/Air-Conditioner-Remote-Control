"""Translate a miot spec instance into an AC controller mapping suggestion.

The output uses the same shape that ``acs.yaml`` expects under
``controller.mapping`` and is consumed by ``MijiaCloudACController``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

# Canonical keys used by MijiaCloudACController and the property->piid lookup
# preferences for each one. Order matters: first match wins.
_PROPERTY_HINTS: Dict[str, List[str]] = {
    "power": ["on", "switch-status", "switch_status"],
    "mode": ["mode"],
    "temperature": ["target-temperature", "target_temperature"],
    "current_temperature": ["temperature", "indoor-temperature", "indoor_temperature"],
    "fan_mode": ["fan-level", "fan_level"],
    "swing_mode": ["vertical-swing", "vertical_swing", "swing-mode", "swing_mode", "horizontal-swing", "horizontal_swing"],
}

# When a `mode` value-list comes back, normalize description -> our canonical name
_MODE_NAME_ALIAS = {
    "auto": "auto",
    "cool": "cool",
    "cooling": "cool",
    "heat": "heat",
    "heating": "heat",
    "dry": "dry",
    "dehumidify": "dry",
    "dehumidification": "dry",
    "fan": "fan_only",
    "fan_only": "fan_only",
    "fan only": "fan_only",
    "wind": "fan_only",
}

_FAN_NAME_ALIAS = {
    "auto": "auto",
    "low": "low",
    "medium": "medium",
    "mid": "medium",
    "middle": "medium",
    "high": "high",
    "strong": "high",
    "quiet": "low",
    "silent": "low",
}


def _normalize_type(prop_type: str) -> str:
    """Strip URN noise and return the bare property short name (e.g. 'on', 'fan-level')."""
    if not prop_type:
        return ""
    if prop_type.startswith("urn:"):
        parts = prop_type.split(":")
        # urn:miot-spec-v2:property:<short-name>:<spec-id>:<vendor-product>:<version>
        if len(parts) >= 4:
            return parts[3]
    return prop_type


def _value_list_to_dict(value_list: List[Dict[str, Any]], alias: Dict[str, str]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for entry in value_list or []:
        desc = (entry.get("description") or "").strip().lower()
        canonical = alias.get(desc, desc.replace(" ", "_"))
        if canonical and canonical not in out:
            out[canonical] = int(entry["value"])
    return out


def build_mapping_suggestion(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Walk the miot spec and produce the best-guess controller mapping.

    Returns a dict with::

        {
          "mapping": { ...keys consumable by MijiaCloudACController... },
          "warnings": [str, ...],
          "raw_services": [{iid, description, properties: [...]}, ...]  # for UI display
        }
    """
    mapping: Dict[str, Any] = {}
    warnings: List[str] = []
    raw_services: List[Dict[str, Any]] = []

    # Build a flat index of (canonical_short_name) -> (siid, piid, prop_dict)
    flat: List[Tuple[str, int, int, Dict[str, Any]]] = []
    for service in spec.get("services", []) or []:
        siid = int(service.get("iid", 0))
        svc_props = []
        for prop in service.get("properties", []) or []:
            piid = int(prop.get("iid", 0))
            short = _normalize_type(prop.get("type") or "").lower()
            flat.append((short, siid, piid, prop))
            svc_props.append({
                "piid": piid,
                "type": short,
                "description": prop.get("description"),
                "format": prop.get("format"),
                "access": prop.get("access") or [],
                "value_list": prop.get("value-list") or [],
                "value_range": prop.get("value-range") or [],
            })
        raw_services.append({
            "siid": siid,
            "description": service.get("description"),
            "properties": svc_props,
        })

    def find(hints: List[str]) -> Optional[Tuple[int, int, Dict[str, Any]]]:
        for hint in hints:
            for short, siid, piid, prop in flat:
                if short == hint:
                    return siid, piid, prop
        return None

    # power
    found = find(_PROPERTY_HINTS["power"])
    if found:
        siid, piid, prop = found
        fmt = prop.get("format")
        entry: Dict[str, Any] = {"kind": "property", "siid": siid, "piid": piid}
        if fmt == "bool":
            entry["on_value"] = True
            entry["off_value"] = False
        else:
            entry["on_value"] = 1
            entry["off_value"] = 0
        mapping["power"] = entry
    else:
        warnings.append("no power/on property found; AC cannot be turned on/off")

    # mode
    found = find(_PROPERTY_HINTS["mode"])
    if found:
        siid, piid, prop = found
        values = _value_list_to_dict(prop.get("value-list", []), _MODE_NAME_ALIAS)
        entry = {"kind": "property", "siid": siid, "piid": piid}
        if values:
            entry["values"] = values
        mapping["mode"] = entry

    # target temperature
    found = find(_PROPERTY_HINTS["temperature"])
    if found:
        siid, piid, _prop = found
        mapping["temperature"] = {"kind": "property", "siid": siid, "piid": piid}

    # current temperature
    found = find(_PROPERTY_HINTS["current_temperature"])
    if found:
        siid, piid, _prop = found
        mapping["current_temperature"] = {"kind": "property", "siid": siid, "piid": piid}

    # fan mode
    found = find(_PROPERTY_HINTS["fan_mode"])
    if found:
        siid, piid, prop = found
        values = _value_list_to_dict(prop.get("value-list", []), _FAN_NAME_ALIAS)
        entry = {"kind": "property", "siid": siid, "piid": piid}
        if values:
            entry["values"] = values
        mapping["fan_mode"] = entry

    # swing - boolean swing mappings are write-only because some devices accept the write
    # but reject readback, which would otherwise create poller noise.
    found = find(_PROPERTY_HINTS["swing_mode"])
    if found:
        siid, piid, prop = found
        fmt = prop.get("format")
        if fmt == "bool":
            mapping["swing_mode"] = {
                "kind": "property",
                "siid": siid,
                "piid": piid,
                "read": False,
                "values": {
                    "off": False,
                    "on": True,
                    "vertical": True,
                    "horizontal": True,
                    "both": True,
                },
            }
            warnings.append("该设备的摆风是开关型属性，已按只写方式配置，轮询时不会读取摆风状态。")
        else:
            entry = {"kind": "property", "siid": siid, "piid": piid}
            values = _value_list_to_dict(prop.get("value-list", []), {})
            if values:
                entry["values"] = values
            mapping["swing_mode"] = entry

    return {"mapping": mapping, "warnings": warnings, "raw_services": raw_services}
