"""Rebuild the three MVP 0.4 books from recorded Nominatim evidence."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

from geofind.addressing import evaluate, full_address, query_key
from geofind.data import REGION, read_workbook, validate, write_workbook

ROOT = Path(__file__).resolve().parents[1]
MVP03_BOOKS = (
    "data/ural_inventory.xlsx",
    "examples/02_ural_changed_addresses.xlsx",
    "examples/03_ural_changed_addresses.xlsx",
)
MVP04_BOOKS = (
    "data/ural_mvp04.xlsx",
    "examples/02_ural_mvp04.xlsx",
    "examples/03_ural_mvp04.xlsx",
)
APPROVAL = {"pyshma", "pervouralsk", "krasnoufimsk", "alapayevsk", "tavda"}


def osm_row(site_id, candidate):
    address = candidate["address"]
    row = {
        "site_id": site_id,
        "name": address.get("city") or address["town"],
        "latitude": float(candidate["lat"]),
        "longitude": float(candidate["lon"]),
        "region": REGION,
        "street": address["road"],
        "house": address["house_number"],
        "postal_code": address.get("postcode", ""),
        "country": "Россия",
        "is_demo": True,
    }
    row["city"] = row["name"]
    row["address"] = full_address(row)
    return row


def build(root=ROOT):
    reference = json.loads((root / "data/address_reference.json").read_text())
    engineers = read_workbook(root / MVP03_BOOKS[0]).services
    for variant, (old, new) in enumerate(zip(MVP03_BOOKS, MVP04_BOOKS)):
        original = read_workbook(root / old)
        additions = []
        for site_id, keys in reference["mvp04_sites"].items():
            key = keys[variant]
            entry = reference["responses"][key]
            row = osm_row(site_id, entry["candidates"][0])
            verification = evaluate(
                row, entry["candidates"], "OSM / Nominatim", entry["checked_at"]
            )
            if query_key(row) != key or verification["status"] != "verified":
                raise ValueError(f"Адрес не подтверждён: {site_id}")
            additions.append(row)
        sites = pd.concat([original.sites, pd.DataFrame(additions)], ignore_index=True)
        special = sites.site_id.isin(APPROVAL)
        sites["service_type"] = special.map(
            {True: "approval_required", False: "standard"}
        )
        sites["approval_note"] = special.map(
            {
                True: "Требуется подтверждение ответственного за допуск на площадку",
                False: "",
            }
        )
        equipment = original.equipment.copy()
        additional_devices = [
            {"Site Name": row["name"], "Site ID": row["site_id"], "Device Type": device}
            for row in additions
            for device in ("Router", "Switch", "UPS")
        ]
        equipment = pd.concat(
            [equipment, pd.DataFrame(additional_devices)], ignore_index=True
        )
        ordinal = equipment.groupby("Site ID", sort=False).cumcount() + 1
        equipment["Device Name"] = (
            "DEMO-" + equipment["Site ID"] + "-" + ordinal.astype(str)
        )
        equipment["Serial Number"] = (
            "GF04-" + equipment["Site ID"] + "-" + ordinal.astype(str)
        )
        equipment["Vendor"] = "Demo"
        equipment["Status"] = "Active"
        equipment["Data Source"] = "Демо"
        validate(equipment, sites, engineers)
        if (
            len(sites) != sites.city.nunique()
            or len(sites) != 25
            or int(special.sum()) != 5
        ):
            raise ValueError(
                "Ожидаются 20 стандартных и 5 согласуемых площадок в 25 населённых пунктах"
            )
        (root / new).write_bytes(
            write_workbook(
                equipment,
                sites,
                engineers,
                [
                    f"GeoFind MVP 0.4, вариант {variant + 1}: 25 площадок, 20 стандартных и 5 по согласованию.",
                    "Адреса и координаты сохранены по OSM / Nominatim. Оборудование полностью демонстрационное.",
                    "Во всех вариантах Site ID постоянны. Адреса площадок и состав оборудования меняются.",
                    "Инженеры во всех трёх вариантах выезжают из Екатеринбурга, переулок Буторина, 6.",
                ],
            )
        )


if __name__ == "__main__":
    build()
