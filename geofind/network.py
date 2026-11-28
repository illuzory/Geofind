"""Endpoint policy for the deployed application and its Leaflet tile selector."""

import ipaddress
import os
import re
from dataclasses import dataclass
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path
from urllib.parse import urlsplit

import requests

PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "127.0.0.0/8",
        "::1/128",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "fc00::/7",
    )
)


def is_internal(host):
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip in network for network in PRIVATE_NETWORKS)


def isolated_mode():
    return os.getenv("GEOFIND_NETWORK_MODE", "").strip().lower() != "connected"


def endpoint_origin(value, *, internal_only, tiles=False):
    """Validate a fixed origin. Isolated mode never resolves configured names."""
    if not value or any(c.isspace() or c in "\\<>'\";" for c in value):
        raise ValueError("Некорректный URL сервиса")
    parsed = urlsplit(value)
    port = parsed.port
    host = parsed.hostname or ""
    if (
        parsed.scheme not in {"http", "https"}
        or not re.fullmatch(r"[a-zA-Z0-9.:-]+", host)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or (parsed.query and not tiles)
    ):
        raise ValueError("Некорректный URL сервиса")
    internal = is_internal(host)
    if internal_only and not internal:
        raise ValueError("Укажите внутренний IP-адрес сервиса")
    if parsed.scheme == "http" and not internal:
        raise ValueError("Для внешнего сервиса требуется HTTPS")
    host = f"[{host}]" if ":" in host else host
    return f"{parsed.scheme}://{host}" + (f":{port}" if port is not None else "")


class ServiceSession(requests.Session):
    """Ignore ambient proxies and reject redirects before any second request."""

    def __init__(self):
        super().__init__()
        self.trust_env = False
        self.cookies.set_policy(DefaultCookiePolicy(allowed_domains=()))
        bundle = os.getenv("GEOFIND_CA_BUNDLE")
        if bundle and not Path(bundle).exists():
            raise ValueError("Недоступно локальное хранилище CA в GEOFIND_CA_BUNDLE")
        self.verify = bundle or True

    def get(self, url, **kwargs):
        response = super().get(url, allow_redirects=False, **kwargs)
        if 300 <= response.status_code < 400:
            response.close()
            raise requests.HTTPError("Перенаправление сервиса запрещено")
        return response


@dataclass(frozen=True)
class Basemap:
    name: str
    url: str
    origin: str
    attribution: str
    max_zoom: int = 19
    tile_format: str = "png"
    crs: str = "EPSG:3857"

    @classmethod
    def xyz(
        cls,
        name,
        url,
        attribution,
        *,
        internal_only,
        max_zoom=19,
        tile_format="png",
        crs="EPSG:3857",
    ):
        origin = endpoint_origin(url, internal_only=internal_only, tiles=True)
        parts = urlsplit(url)
        fields = set(re.findall(r"\{([^{}]+)\}", parts.path + "?" + parts.query))
        if not {"z", "x", "y"} <= fields or fields - {"z", "x", "y", "format"}:
            raise ValueError(
                "URL тайлов должен содержать {z}, {x}, {y}; доступен {format}"
            )
        if (
            crs != "EPSG:3857"
            or not 1 <= max_zoom <= 22
            or tile_format not in {"png", "jpg", "jpeg", "webp"}
        ):
            raise ValueError(
                "Требуются XYZ в EPSG:3857, масштаб 1–22 и формат png/jpg/jpeg/webp"
            )
        return cls(
            name,
            url.replace("{format}", tile_format),
            origin,
            attribution,
            max_zoom,
            tile_format,
            crs,
        )


def carto_basemap():
    return Basemap.xyz(
        "CartoDB Positron",
        "https://basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png",
        "© OpenStreetMap contributors · © CARTO",
        internal_only=False,
        max_zoom=20,
    )


def configured_basemaps(isolated):
    providers, notices = [], []
    for prefix, name, attribution in (
        (
            "GEOFIND_LOCAL_TILES",
            "Локальная OpenStreetMap",
            "© OpenStreetMap contributors",
        ),
        ("GEOFIND_CUSTOM_TILES", "Дополнительная подложка", ""),
    ):
        url = os.getenv(prefix + "_URL")
        if not url:
            if prefix == "GEOFIND_LOCAL_TILES":
                notices.append(
                    "Локальная подложка не настроена. Доступна карта без тайлов."
                )
            continue
        try:
            credit = os.getenv(prefix + "_ATTRIBUTION", attribution).strip()
            if not credit:
                raise ValueError("Укажите атрибуцию источника")
            providers.append(
                Basemap.xyz(
                    name,
                    url,
                    credit,
                    internal_only=isolated or prefix == "GEOFIND_LOCAL_TILES",
                    max_zoom=int(os.getenv(prefix + "_MAX_ZOOM", "19")),
                    tile_format=os.getenv(prefix + "_FORMAT", "png"),
                    crs=os.getenv(prefix + "_CRS", "EPSG:3857"),
                )
            )
        except ValueError as exc:
            notices.append(f"{name}: {exc}")
    if not isolated:
        providers.append(carto_basemap())
    return providers, notices
