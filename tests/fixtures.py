"""Authentic Coppr Cloud, Parser Export, and Pre-Fab Triage test fixtures."""
from __future__ import annotations

import io
import json
import zipfile
from typing import Any, Dict


def esp32_s3_wroom_1_part() -> Dict[str, Any]:
    """41-pin ESP32-S3-WROOM-1 module matching GET /v1/parts schema."""
    pins = [
        {"pin_number": "1", "pin_name": "GND", "electrical_type": "power_in", "signal_roles": ["ground"]},
        {"pin_number": "2", "pin_name": "3V3", "electrical_type": "power_in", "signal_roles": ["power"]},
        {"pin_number": "3", "pin_name": "EN", "electrical_type": "input", "signal_roles": ["enable", "reset"]},
        {"pin_number": "4", "pin_name": "IO4", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "5", "pin_name": "IO5", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "6", "pin_name": "IO6", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "7", "pin_name": "IO7", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "8", "pin_name": "IO15", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "9", "pin_name": "IO16", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "10", "pin_name": "IO17", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "11", "pin_name": "IO18", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "12", "pin_name": "IO8", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "13", "pin_name": "IO19", "electrical_type": "bidirectional", "signal_roles": ["usb_dn"]},
        {"pin_number": "14", "pin_name": "IO20", "electrical_type": "bidirectional", "signal_roles": ["usb_dp"]},
        {"pin_number": "15", "pin_name": "IO3", "electrical_type": "bidirectional", "signal_roles": ["strap"]},
        {"pin_number": "16", "pin_name": "IO46", "electrical_type": "input", "signal_roles": ["strap"]},
        {"pin_number": "17", "pin_name": "IO9", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "18", "pin_name": "IO10", "electrical_type": "bidirectional", "signal_roles": ["spi"]},
        {"pin_number": "19", "pin_name": "IO11", "electrical_type": "bidirectional", "signal_roles": ["spi"]},
        {"pin_number": "20", "pin_name": "IO12", "electrical_type": "bidirectional", "signal_roles": ["spi"]},
        {"pin_number": "21", "pin_name": "IO13", "electrical_type": "bidirectional", "signal_roles": ["spi"]},
        {"pin_number": "22", "pin_name": "IO14", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "23", "pin_name": "IO21", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "24", "pin_name": "IO47", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "25", "pin_name": "IO48", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "26", "pin_name": "IO45", "electrical_type": "bidirectional", "signal_roles": ["strap"]},
        {"pin_number": "27", "pin_name": "IO0", "electrical_type": "bidirectional", "signal_roles": ["boot"]},
        {"pin_number": "28", "pin_name": "IO35", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "29", "pin_name": "IO36", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "30", "pin_name": "IO37", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "31", "pin_name": "IO38", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "32", "pin_name": "IO39", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "33", "pin_name": "IO40", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "34", "pin_name": "IO41", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "35", "pin_name": "IO42", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "36", "pin_name": "RXD0", "electrical_type": "input", "signal_roles": ["rx"]},
        {"pin_number": "37", "pin_name": "TXD0", "electrical_type": "output", "signal_roles": ["tx"]},
        {"pin_number": "38", "pin_name": "IO2", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "39", "pin_name": "IO1", "electrical_type": "bidirectional", "signal_roles": ["gpio"]},
        {"pin_number": "40", "pin_name": "GND", "electrical_type": "power_in", "signal_roles": ["ground"]},
        {"pin_number": "41", "pin_name": "EP", "electrical_type": "power_in", "signal_roles": ["ground", "exposed_pad"]},
    ]
    return {
        "mpn": "ESP32-S3-WROOM-1",
        "manufacturer": "Espressif Systems",
        "description": "2.4 GHz Wi-Fi & Bluetooth 5 (LE) MCU Module, 8MB Flash",
        "lifecycle_status": "active",
        "family": "ESP32-S3-WROOM-1",
        "revision": {
            "id": 1042,
            "label": "rev-2.1",
            "verification_status": "verified",
            "published_at": "2026-11-15T12:00:00Z",
        },
        "categories": [
            {"category_code": "mcu.wireless.wifi_ble", "assignment_role": "primary", "verification_status": "verified"}
        ],
        "facts": [
            {
                "key": "electrical.supply_voltage.operating",
                "kind": "quantity",
                "unit": "V",
                "min": 3.0,
                "typ": 3.3,
                "max": 3.6,
                "value": None,
                "printed": "3.0 ~ 3.6 V",
                "conditions": {"spec_type": "recommended_operating_conditions"},
                "status": "verified",
            },
            {
                "key": "thermal.operating_temperature",
                "kind": "quantity",
                "unit": "degC",
                "min": -40.0,
                "typ": None,
                "max": 85.0,
                "value": None,
                "printed": "-40 to 85 C",
                "conditions": {"spec_type": "recommended_operating_conditions"},
                "status": "verified",
            },
        ],
        "pins": pins,
        "orderables": [
            {
                "code": "ESP32-S3-WROOM-1-N8",
                "package_code": "SMD-41P 18x25.5mm",
                "temperature_grade": "-40C to +85C",
                "lifecycle": "active",
            }
        ],
    }


def icm_42688_p_part() -> Dict[str, Any]:
    """14-pin ICM-42688-P 6-axis MEMS IMU matching GET /v1/parts schema."""
    return {
        "mpn": "ICM-42688-P",
        "manufacturer": "TDK InvenSense",
        "description": "High-Precision 6-Axis MEMS MotionTracking IMU",
        "lifecycle_status": "active",
        "family": "ICM-42688",
        "revision": {
            "id": 2088,
            "label": "rev-1.7",
            "verification_status": "verified",
            "published_at": "2026-11-18T09:30:00Z",
        },
        "categories": [
            {"category_code": "sensor.imu.6axis", "assignment_role": "primary", "verification_status": "verified"}
        ],
        "facts": [
            {
                "key": "electrical.supply_voltage.vdd",
                "kind": "quantity",
                "unit": "V",
                "min": 1.71,
                "typ": 1.8,
                "max": 3.6,
                "value": None,
                "printed": "1.71 to 3.6 V",
                "conditions": {"spec_type": "recommended_operating_conditions"},
                "status": "verified",
            },
        ],
        "pins": [
            {"pin_number": "1", "pin_name": "AP_SDO/AP_AD0", "electrical_type": "bidirectional", "signal_roles": ["sdo"]},
            {"pin_number": "2", "pin_name": "RESV", "electrical_type": "no_connect", "signal_roles": []},
            {"pin_number": "3", "pin_name": "RESV", "electrical_type": "no_connect", "signal_roles": []},
            {"pin_number": "4", "pin_name": "INT1", "electrical_type": "output", "signal_roles": ["interrupt"]},
            {"pin_number": "5", "pin_name": "VDDIO", "electrical_type": "power_in", "signal_roles": ["power"]},
            {"pin_number": "6", "pin_name": "GND", "electrical_type": "power_in", "signal_roles": ["ground"]},
            {"pin_number": "7", "pin_name": "RESV", "electrical_type": "no_connect", "signal_roles": []},
            {"pin_number": "8", "pin_name": "VDD", "electrical_type": "power_in", "signal_roles": ["power"]},
            {"pin_number": "9", "pin_name": "INT2/FSYNC/CLKIN", "electrical_type": "bidirectional", "signal_roles": ["interrupt"]},
            {"pin_number": "10", "pin_name": "RESV", "electrical_type": "no_connect", "signal_roles": []},
            {"pin_number": "11", "pin_name": "RESV", "electrical_type": "no_connect", "signal_roles": []},
            {"pin_number": "12", "pin_name": "AP_CS", "electrical_type": "input", "signal_roles": ["chip_select"]},
            {"pin_number": "13", "pin_name": "AP_SCL/AP_SCLK", "electrical_type": "input", "signal_roles": ["clock"]},
            {"pin_number": "14", "pin_name": "AP_SDA/AP_SDI", "electrical_type": "bidirectional", "signal_roles": ["sdi"]},
        ],
        "orderables": [
            {
                "code": "ICM-42688-P",
                "package_code": "LGA-14 2.5x3.0mm",
                "temperature_grade": "-40C to +85C",
                "lifecycle": "active",
            }
        ],
    }


def usb4105_gf_a_part() -> Dict[str, Any]:
    """17-pin USB4105-GF-A USB-C receptacle matching GET /v1/parts schema."""
    return {
        "mpn": "USB4105-GF-A",
        "manufacturer": "GCT",
        "description": "USB Type-C 2.0 16-Pin Mid-Mount Receptacle with Shield Tabs",
        "lifecycle_status": "active",
        "family": "USB4105",
        "revision": {
            "id": 3105,
            "label": "rev-3.0",
            "verification_status": "verified",
            "published_at": "2026-11-20T15:00:00Z",
        },
        "categories": [
            {"category_code": "connector.usb.type_c", "assignment_role": "primary", "verification_status": "verified"}
        ],
        "facts": [
            {
                "key": "electrical.current_rating.vbus",
                "kind": "quantity",
                "unit": "A",
                "min": None,
                "typ": None,
                "max": 5.0,
                "value": None,
                "printed": "5 A max",
                "conditions": {"spec_type": "absolute_maximum_ratings"},
                "status": "verified",
            },
        ],
        "pins": [
            {"pin_number": "A1/B12", "pin_name": "GND", "electrical_type": "power_in", "signal_roles": ["ground"]},
            {"pin_number": "B1/A12", "pin_name": "GND", "electrical_type": "power_in", "signal_roles": ["ground"]},
            {"pin_number": "A4/B9", "pin_name": "VBUS", "electrical_type": "power_in", "signal_roles": ["vbus"]},
            {"pin_number": "B4/A9", "pin_name": "VBUS", "electrical_type": "power_in", "signal_roles": ["vbus"]},
            {"pin_number": "A5", "pin_name": "CC1", "electrical_type": "passive", "signal_roles": ["cc"]},
            {"pin_number": "B5", "pin_name": "CC2", "electrical_type": "passive", "signal_roles": ["cc"]},
            {"pin_number": "A6", "pin_name": "DP1", "electrical_type": "bidirectional", "signal_roles": ["usb_dp"]},
            {"pin_number": "A7", "pin_name": "DN1", "electrical_type": "bidirectional", "signal_roles": ["usb_dn"]},
            {"pin_number": "B6", "pin_name": "DP2", "electrical_type": "bidirectional", "signal_roles": ["usb_dp"]},
            {"pin_number": "B7", "pin_name": "DN2", "electrical_type": "bidirectional", "signal_roles": ["usb_dn"]},
            {"pin_number": "A8", "pin_name": "SBU1", "electrical_type": "passive", "signal_roles": ["sbu"]},
            {"pin_number": "B8", "pin_name": "SBU2", "electrical_type": "passive", "signal_roles": ["sbu"]},
            {"pin_number": "S1", "pin_name": "SHIELD", "electrical_type": "passive", "signal_roles": ["shield"]},
            {"pin_number": "S2", "pin_name": "SHIELD", "electrical_type": "passive", "signal_roles": ["shield"]},
            {"pin_number": "S3", "pin_name": "SHIELD", "electrical_type": "passive", "signal_roles": ["shield"]},
            {"pin_number": "S4", "pin_name": "SHIELD", "electrical_type": "passive", "signal_roles": ["shield"]},
            {"pin_number": "S5", "pin_name": "SHIELD", "electrical_type": "passive", "signal_roles": ["shield"]},
        ],
        "orderables": [
            {
                "code": "USB4105-GF-A",
                "package_code": "USB-C-16P-SMD",
                "temperature_grade": "-40C to +85C",
                "lifecycle": "active",
            }
        ],
    }


SAMPLE_VERIFIED_KICAD_MOD = """(footprint "NRS4018T2R2MDGJ" (version 20240108) (generator "copper")
  (layer "F.Cu")
  (descr "Taiyo Yuden NRS4018T2R2MDGJ verified manufacturer land pattern")
  (attr smd)
  (fp_text reference "L1" (at 0 -3.0) (layer "F.SilkS")
    (effects (font (size 1 1) (thickness 0.15)))
  )
  (fp_text value "NRS4018T2R2MDGJ" (at 0 3.0) (layer "F.Fab")
    (effects (font (size 1 1) (thickness 0.15)))
  )
  (fp_line (start -2.000 -2.000) (end 2.000 -2.000) (stroke (width 0.120) (type solid)) (layer "F.Fab"))
  (fp_line (start 2.000 -2.000) (end 2.000 2.000) (stroke (width 0.120) (type solid)) (layer "F.Fab"))
  (fp_line (start 2.000 2.000) (end -2.000 2.000) (stroke (width 0.120) (type solid)) (layer "F.Fab"))
  (fp_line (start -2.000 2.000) (end -2.000 -2.000) (stroke (width 0.120) (type solid)) (layer "F.Fab"))
  (fp_line (start -2.400 -2.400) (end 2.400 -2.400) (stroke (width 0.050) (type solid)) (layer "F.CrtYd"))
  (fp_line (start 2.400 -2.400) (end 2.400 2.400) (stroke (width 0.050) (type solid)) (layer "F.CrtYd"))
  (fp_line (start 2.400 2.400) (end -2.400 2.400) (stroke (width 0.050) (type solid)) (layer "F.CrtYd"))
  (fp_line (start -2.400 2.400) (end -2.400 -2.400) (stroke (width 0.050) (type solid)) (layer "F.CrtYd"))
  (pad "1" smd rect (at -1.550 0.000) (size 1.100 3.700) (layers "F.Cu" "F.Paste" "F.Mask"))
  (pad "2" smd rect (at 1.550 0.000) (size 1.100 3.700) (layers "F.Cu" "F.Paste" "F.Mask"))
)
"""

SAMPLE_DRAFT_KICAD_MOD = """(footprint "NRS4018T2R2MDGJ" (version 20240108) (generator "copper")
  (layer "F.Cu")
  (descr "NEEDS REVIEW: this land pattern has not been reviewed by a person.")
  (fp_text user "NEEDS REVIEW" (at 0 0) (layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))
  (attr smd)
  (pad "1" smd rect (at -1.550 0.000) (size 1.100 3.700) (layers "F.Cu" "F.Paste" "F.Mask"))
  (pad "2" smd rect (at 1.550 0.000) (size 1.100 3.700) (layers "F.Cu" "F.Paste" "F.Mask"))
)
"""

SAMPLE_EXPORT_KICAD_SYM = """(kicad_symbol_lib (version 20231120) (generator "copper")
  (symbol "NRS4018T2R2MDGJ" (pin_names (offset 1.016)) (exclude_from_sim no) (in_bom yes) (on_board yes)
    (property "Reference" "L" (at 0.00 5.08 0) (effects (font (size 1.27 1.27))))
    (property "Value" "NRS4018T2R2MDGJ" (at 0.00 -5.08 0) (effects (font (size 1.27 1.27))))
    (property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))
    (property "Datasheet" "https://api.copprlab.com/v1/jobs/job123/source" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))
    (symbol "NRS4018T2R2MDGJ_0_1"
      (rectangle (start -5.08 2.54) (end 5.08 -2.54) (stroke (width 0.254) (type default)) (fill (type background)))
    )
    (symbol "NRS4018T2R2MDGJ_1_1"
      (pin passive line (at -7.62 0.00 0) (length 2.54)
        (name "1" (effects (font (size 1.27 1.27))))
        (number "1" (effects (font (size 1.27 1.27))))
      )
      (pin passive line (at 7.62 0.00 180) (length 2.54)
        (name "2" (effects (font (size 1.27 1.27))))
        (number "2" (effects (font (size 1.27 1.27))))
      )
    )
  )
)
"""


def build_sample_export_zip(*, draft_footprint: bool = False, include_kicad: bool = True) -> bytes:
    """Build a realistic GET /v1/jobs/{id}/export zip matching service/export.py."""
    part_doc = {
        "schema": "copper-parser-api-export/v1",
        "source": {
            "manufacturer": "Taiyo Yuden",
            "mpn": "NRS4018T2R2MDGJ",
            "category": "passive.inductor.power",
            "datasheet_sha256": "a" * 64,
            "datasheet_url": "https://ds.yuden.co.jp/NRS4018T2R2MDGJ.pdf",
            "datasheet_copy_url": "https://api.copprlab.com/v1/jobs/job123/source",
            "pages": 4,
            "job_id": "job1234567890abcdef",
            "parsed_at": "2026-12-03T18:00:00Z",
            "parser": "Coppr Parser API 0.1.0",
        },
        "labels": {"verified": 12, "needs_review": 0},
        "facts": [
            {
                "section": "electrical_characteristics",
                "parameter": "Inductance",
                "symbol": "L",
                "condition": "100 kHz",
                "min": None,
                "typ": "2.2",
                "max": None,
                "rating": None,
                "unit": "uH",
                "status": "verified",
                "anchor": {"page": 1, "table": "t1", "printed": "2.2 uH +/-20%"},
            }
        ],
        "pins": [
            {"number": "1", "name": "1", "package": "NRS4018", "status": "verified", "anchor": {"page": 2}},
            {"number": "2", "name": "2", "package": "NRS4018", "status": "verified", "anchor": {"page": 2}},
        ],
        "orderables": [],
        "graphs": [],
        "packages": [],
        "note": "Parsed and verified against the datasheet's pages.",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("part.json", json.dumps(part_doc, indent=2))
        zf.writestr(
            "facts.csv",
            "section,parameter,symbol,condition,min,typ,max,rating,unit,status,page,table,printed\n"
            "electrical_characteristics,Inductance,L,100 kHz,,2.2,,,uH,verified,1,t1,2.2 uH +/-20%\n",
        )
        zf.writestr("README.md", "# Taiyo Yuden NRS4018T2R2MDGJ: Coppr Parser API export\n")
        if include_kicad:
            zf.writestr("kicad/NRS4018T2R2MDGJ.kicad_sym", SAMPLE_EXPORT_KICAD_SYM)
            zf.writestr(
                "kicad/NRS4018T2R2MDGJ.kicad_mod",
                SAMPLE_DRAFT_KICAD_MOD if draft_footprint else SAMPLE_VERIFIED_KICAD_MOD,
            )
        else:
            draft = {
                "mpn": "NRS4018T2R2MDGJ",
                "manufacturer": "Taiyo Yuden",
                "description": "Taiyo Yuden NRS4018T2R2MDGJ (symbol only)",
                "category": "passive.inductor.power",
                "datasheet_url": "https://ds.yuden.co.jp/NRS4018T2R2MDGJ.pdf",
                "symbol": {
                    "name": "NRS4018T2R2MDGJ",
                    "pins": [
                        {"number": "1", "name": "1", "electrical": "passive"},
                        {"number": "2", "name": "2", "electrical": "passive"},
                    ],
                },
            }
            zf.writestr("coppr/NRS4018T2R2MDGJ.component-draft.json", json.dumps(draft, indent=2))
    return buf.getvalue()


def sample_prefab_triage_json() -> Dict[str, Any]:
    """Authentic copper.prefab_triage/1 document matching prefab_triage.rs."""
    return {
        "schema": "copper.prefab_triage/1",
        "project": "flight_controller_rev3",
        "imported": True,
        "reports": [
            {"report": "readiness", "outcome": "not_ready", "blocking": 2, "risks": 3, "design_revision": "abc123"}
        ],
        "tier1": [
            {
                "rank": 1,
                "tier": 1,
                "basis": "verified",
                "code": "review.interfaces.usb_c_receptacle.missing_cc_pulldown",
                "state": "failed",
                "blocks": True,
                "count": 1,
                "subjects": ["J1"],
                "what": "J1 CC1/CC2 pins lack 5.1 kOhm Rd pull-downs to GND",
                "source": {"text": "USB Type-C Spec 2.1 + Coppr Cloud rev 3105 (USB4105-GF-A)", "scope": "item"},
                "risk": "the USB-C receptacle is wired against the Type-C pin assignment: no power contract",
                "fix": "Add separate 5.1 kOhm 1% resistors from J1.CC1 and J1.CC2 to GND.",
                "items": ["review.interfaces.usb_c_receptacle"],
                "reports": ["readiness"],
                "members": [
                    {
                        "report": "readiness",
                        "item": "review.interfaces.usb_c_receptacle",
                        "subject": "J1",
                        "message": "J1.CC1 and J1.CC2 are floating",
                    }
                ],
            }
        ],
        "tier2": [
            {
                "rank": 1,
                "tier": 2,
                "basis": "measured",
                "code": "review.thermal.exposed_pad_vias",
                "state": "warning",
                "blocks": False,
                "count": 1,
                "subjects": ["U2"],
                "what": "U2 exposed thermal pad has 0 thermal vias to GND plane on layer L2",
                "source": {"text": "Espressif ESP32-S3-WROOM-1 datasheet p.24", "scope": "finding"},
                "risk": "the exposed pad has no path for its heat: thermal shutdown and solder voids",
                "fix": "Place a 3x3 array of 0.3 mm thermal vias under U2 EP connected to GND.",
                "items": ["review.thermal.exposed_pad_vias"],
                "reports": ["layout"],
                "members": [
                    {
                        "report": "layout",
                        "item": "review.thermal.exposed_pad_vias",
                        "subject": "U2",
                        "message": "U2 pad 41 has 0 thermal vias",
                    }
                ],
            }
        ],
        "tier3": [
            {
                "rank": 1,
                "tier": 3,
                "basis": "advisory",
                "code": "dfm.silkscreen_on_pad",
                "state": "warning",
                "blocks": False,
                "count": 2,
                "subjects": ["C81", "R12"],
                "what": "Silkscreen overlaps exposed solder mask on C81 and R12",
                "source": {"text": "Coppr DFM against JLCPCB process window", "scope": "rule"},
                "risk": "silkscreen ink is clipped or contaminates pads",
                "fix": "Move reference designator silkscreen outside pad courtyards.",
                "items": ["dfm.silkscreen"],
                "reports": ["layout"],
                "members": [],
            }
        ],
        "tier4": [
            {
                "cause": "no_requirement_record",
                "noun": "capacitors",
                "why": "no verified Coppr Cloud dielectric/voltage record bound",
                "count": 4,
                "findings": 4,
                "blocking": 0,
                "examples": ["C10", "C11"],
                "resolve": "Bind exact MPNs in Coppr Cloud or run datasheet parse.",
                "items": ["review.power.decoupling"],
            }
        ],
    }


def sample_board_review_bundle_json() -> Dict[str, Any]:
    """Authentic coppr.board_review_bundle/1 JSON matching copper review-kicad."""
    return {
        "schema": "coppr.board_review_bundle/1",
        "generated_at_utc": "2026-12-03T18:10:00Z",
        "board": {
            "name": "sensor_carrier",
            "source_kind": "kicad_project",
            "kicad_version": "9.0.9",
            "format_version": 20241229,
            "width_mm": 50.0,
            "height_mm": 40.0,
            "layers": 4,
            "thickness_mm": 1.6,
            "stackup_preset": "jlc4layer",
            "has_schematic": True,
            "component_count": 18,
            "net_count": 12,
            "inner_cutout_count": 0,
        },
        "verdict": {
            "status": "fix_before_fab",
            "must_fix_count": 1,
            "nice_to_have_count": 2,
            "passed_check_count": 14,
            "not_checked_count": 1,
            "summary": "1 must-fix issue and 2 nice-to-have advisories before fab.",
        },
        "scorecard": [],
        "findings": [
            {
                "id": "F-001",
                "tier": "must_fix",
                "severity": "error",
                "category": "footprint_mechanical",
                "check_code": "footprint.pad_pitch_mismatch",
                "title": "U1 pad pitch differs from verified ICM-42688-P land pattern",
                "summary": "Measured 0.65 mm pitch vs verified 0.50 mm LGA-14 land pattern on U1.",
                "measured": {"pitch_mm": 0.65, "instance_count": 1},
                "limit": {"pitch_mm": 0.50},
                "affected_refs": ["U1"],
                "affected_nets": [],
                "locations": [],
                "citations": [
                    {"source": "Coppr Cloud", "mpn": "ICM-42688-P", "part_revision_id": 2088, "page": 19, "note": "LGA-14 land pattern"}
                ],
                "recommendation": "Replace U1 footprint with verified LGA-14 2.5x3.0mm 0.50mm pitch land pattern.",
                "auto_fixable": False,
            },
            {
                "id": "F-002",
                "tier": "nice_to_have",
                "severity": "warning",
                "category": "protection_esd",
                "check_code": "esd.usb_missing_clamp",
                "title": "USB data lines lack an identified ESD clamp",
                "summary": "Connector J1 USB D+/D- nets have no TVS clamp within 15 mm.",
                "measured": {"instance_count": 1},
                "limit": {},
                "affected_refs": ["J1"],
                "affected_nets": ["USB_DP", "USB_DN"],
                "locations": [],
                "citations": [],
                "recommendation": "Place a low-capacitance USB ESD clamp near J1.",
                "auto_fixable": False,
            },
            {
                "id": "F-003",
                "tier": "nice_to_have",
                "severity": "info",
                "category": "dfm_jlcpcb",
                "check_code": "dfm.silkscreen_height",
                "title": "Silkscreen text below 0.8 mm height on R4",
                "summary": "Reference label R4 uses 0.6 mm text height.",
                "measured": {"instance_count": 1},
                "limit": {},
                "affected_refs": ["R4"],
                "affected_nets": [],
                "locations": [],
                "citations": [],
                "recommendation": "Increase R4 silkscreen text height to >= 0.8 mm.",
                "auto_fixable": False,
            },
        ],
        "bom_reconciliation": [],
        "tables": {},
        "coverage": {
            "not_checked": [
                {
                    "area": "power.wcca.cap_dc_bias",
                    "subject": "C5",
                    "reason": "No verified DC-bias curve for C5",
                    "remedy": "Assign exact capacitor MPN in schematic.",
                }
            ]
        },
        "visuals": {},
    }


def sample_pcb_review_api_result_json() -> Dict[str, Any]:
    """Authentic coppr.pcb_review_api_result/1 payload matching service/reviews.py."""
    return {
        "schema": "coppr.pcb_review_api_result/1",
        "review_id": "rev_a1b2c3d4e5f6789012345678",
        "board_name": "sensor_node_rev_a",
        "verdict": "fix_before_fab",
        "summary": "Two layout problems should be fixed before fabrication.",
        "counts": {
            "board_killers": 1,
            "high_risk": 1,
            "medium": 1,
            "info": 0,
            "rule_errors": 0,
            "total": 3,
        },
        "board": {
            "width_mm": 50.0,
            "height_mm": 40.0,
            "layers": 4,
            "thickness_mm": 1.6,
            "kicad_version": "9.0.9",
            "component_count": 24,
            "net_count": 16,
        },
        "hosted_report": {
            "url": "https://copprlab.com/r/sensor-node-rev-a-8f3c2a1b/?t=tok_demo",
            "share_mode": "private_token",
            "expires_at": "2026-12-11T04:00:00Z",
            "markdown_url": "/v1/reviews/rev_a1b2c3d4e5f6789012345678/report.md",
            "pdf_url": "/v1/reviews/rev_a1b2c3d4e5f6789012345678/report.pdf",
            "bundle_url": "/v1/reviews/rev_a1b2c3d4e5f6789012345678/bundle.zip",
        },
        "overview_visuals": [
            {
                "id": "overview_top",
                "kind": "board_overview_annotated",
                "side": "top",
                "url": "/v1/reviews/rev_a1b2c3d4e5f6789012345678/assets/top_annotated.png",
                "mime_type": "image/png",
                "width": 1200,
                "height": 900,
                "alt": "sensor_node_rev_a annotated top board overview",
            }
        ],
        "findings": [
            {
                "id": "review.power.buck.hot_loop",
                "tier": 1,
                "tier_label": "board_killer",
                "category": "power_wcca",
                "title": "Buck converter input loop area is too large",
                "summary": "Input capacitor C4 sits 6.1 mm from U1 VIN, enclosing 18.4 mm^2 against a 6 mm^2 target.",
                "recommended_fix": "Move C4 within 1 mm of U1 pin 3 on F.Cu with dual GND return vias.",
                "components": ["U1", "C4", "L2"],
                "nets": ["VIN", "SW", "GND"],
                "location_mm": {"x": 8.5, "y": 9.0, "layer": "F.Cu"},
                "evidence": {
                    "source_type": "coppr_cloud",
                    "citation": "Coppr Cloud · SYN-BUCK-2A · part revision 9002 · p. 21 · Layout example",
                    "measured": {"loop_area_mm2": 18.4, "cap_distance_mm": 6.1},
                    "limit": {"max_loop_area_mm2": 6.0, "source": "Datasheet layout guideline"},
                },
                "visuals": [
                    {
                        "id": "fig_review_power_buck_hot_loop_crop",
                        "kind": "pcb_crop_annotated",
                        "url": "/v1/reviews/rev_a1b2c3d4e5f6789012345678/assets/fig_review_power_buck_hot_loop_crop.png",
                        "mime_type": "image/png",
                        "width": 480,
                        "height": 360,
                        "alt": "Annotated PCB crop",
                    }
                ],
            },
            {
                "id": "review.thermal.exposed_pad_vias",
                "tier": 2,
                "tier_label": "high_risk",
                "category": "footprint_mechanical",
                "title": "Exposed pad on U1 lacks thermal vias",
                "summary": "Zero thermal vias under U1 thermal pad.",
                "recommended_fix": "Add a 3x3 grid of 0.3 mm thermal vias under U1.",
                "components": ["U1"],
                "nets": ["GND"],
                "location_mm": {"x": 100.0, "y": 100.0, "layer": "F.Cu"},
                "evidence": {
                    "source_type": "datasheet",
                    "citation": "Datasheet p. 18",
                    "measured": {"via_count": 0},
                    "limit": {"min_via_count": 4},
                },
                "visuals": [],
            },
            {
                "id": "dfm.silkscreen_height",
                "tier": 3,
                "tier_label": "medium",
                "category": "dfm_jlcpcb",
                "title": "Silkscreen text height below 0.8 mm on R4",
                "summary": "Silkscreen text height is 0.6 mm on R4.",
                "recommended_fix": "Increase R4 silkscreen text height to >= 0.8 mm.",
                "components": ["R4"],
                "nets": [],
                "location_mm": None,
                "evidence": {
                    "source_type": "design_rule",
                    "citation": "JLCPCB DFM process window",
                    "measured": {"height_mm": 0.6},
                    "limit": {"min_height_mm": 0.8},
                },
                "visuals": [],
            },
        ],
        "not_checked": [
            {
                "area": "footprint.pad_overlay",
                "subject": "L2 (NRS4018T2R2MDGJ)",
                "reason": "The part has no validated Cloud land pattern yet.",
                "remedy": "Publish the datasheet land pattern in Coppr Cloud and re-run the review.",
            }
        ],
    }
