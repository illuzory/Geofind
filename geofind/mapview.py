import html
import math
from pathlib import Path

import folium
from branca.element import Element, MacroElement, Template

from .coverage import COLORS, LABELS
from .network import carto_basemap

ROOT = Path(__file__).resolve().parents[1]


def _text(value):
    return html.escape(str(value)).replace("`", "&#96;").replace("$", "&#36;")


def fmt_time(seconds):
    if seconds is None or not math.isfinite(float(seconds)):
        return "Нет расчёта"
    minutes = round(float(seconds) / 60)
    return f"{minutes // 60} ч {minutes % 60:02} мин"


def fmt_distance(metres):
    if metres is None or not math.isfinite(float(metres)):
        return "Нет расчёта"
    return f"{float(metres) / 1000:.1f} км"


class MapSettings(MacroElement):
    """Keep layer selection entirely in Leaflet, with no Streamlit rerun."""

    _template = Template(r"""
    {% macro script(this, kwargs) %}
    {
        const map = {{this._parent.get_name()}};
        map.attributionControl.setPrefix("Leaflet");
        const boundary = {{this.boundary}};
        const standard = {{this.standard}};
        const approval = {{this.approval}};
        const providers = {{this.providers | tojson}};
        const RasterLayer = L.TileLayer.extend({
            createTile(coords, done) {
                const image = document.createElement("img");
                image.alt = "";
                image.setAttribute("role", "presentation");
                const controller = new AbortController();
                image.tileRequest = controller;
                fetch(this.getTileUrl(coords), {
                    signal: controller.signal,
                    redirect: "error",
                    credentials: "omit",
                    referrerPolicy: "no-referrer",
                }).then(response => {
                    if (!response.ok) throw new Error("Tile unavailable");
                    return response.blob();
                }).then(blob => {
                    if (controller.signal.aborted) return;
                    if (!/^image\/(png|jpeg|webp)$/.test(blob.type)) {
                        throw new Error("Unsupported tile format");
                    }
                    const url = URL.createObjectURL(blob);
                    const finish = error => {
                        URL.revokeObjectURL(url);
                        if (!controller.signal.aborted) done(error, image);
                    };
                    image.onload = () => finish(null);
                    image.onerror = () => finish(new Error("Invalid tile image"));
                    image.src = url;
                }).catch(error => {
                    if (!controller.signal.aborted) done(error, image);
                });
                return image;
            },
        });
        const control = L.control({position: "topright"});
        control.onAdd = () => {
            const box = L.DomUtil.create("div", "geofind-map-settings");
            L.DomEvent.disableClickPropagation(box);
            L.DomEvent.disableScrollPropagation(box);
            const select = (title, choices) => {
                const label = document.createElement("label");
                label.append(document.createTextNode(title));
                const field = document.createElement("select");
                for (const choice of choices) field.add(new Option(choice));
                label.append(field);
                box.append(label);
                return field;
            };
            const basemap = select("Подложка", ["Без подложки", ...providers.map(p => p.name)]);
            const sites = select("Площадки на карте", ["Все площадки", "Только стандартные", "Только по согласованию"]);
            sites.addEventListener("change", () => {
                if (sites.selectedIndex !== 2) standard.addTo(map);
                else map.removeLayer(standard);
                if (sites.selectedIndex !== 1) approval.addTo(map);
                else map.removeLayer(approval);
            });
            const status = document.createElement("div");
            status.setAttribute("role", "status");
            box.append(status);
            let layer;
            basemap.addEventListener("change", () => {
                if (layer) map.removeLayer(layer);
                const provider = providers[basemap.selectedIndex - 1];
                status.textContent = "";
                boundary.setStyle({fillOpacity: provider ? 0 : 0.8});
                if (!provider) {
                    layer = null;
                    return;
                }
                layer = new RasterLayer(provider.url, {
                    attribution: provider.attribution,
                    maxNativeZoom: provider.max_zoom,
                    maxZoom: map.getMaxZoom(),
                    keepBuffer: 1,
                });
                layer.on("tileunload", event => event.tile.tileRequest.abort());
                layer.on("tileerror", () => {
                    status.textContent = "Часть тайлов недоступна";
                });
                layer.on("loading", () => { status.textContent = ""; });
                layer.addTo(map);
            });
            if ({{this.start_online | tojson}} && providers.length) {
                basemap.selectedIndex = 1;
                basemap.dispatchEvent(new Event("change"));
            }
            return box;
        };
        control.addTo(map);
    }
    {% endmacro %}
    """)

    def __init__(self, boundary, clients, providers, start_online):
        super().__init__()
        self.boundary = boundary.get_name()
        self.standard = clients["standard"].get_name()
        self.approval = clients["approval_required"].get_name()
        self.providers = [
            {
                "name": provider.name,
                "url": provider.url,
                "attribution": _text(provider.attribution),
                "max_zoom": provider.max_zoom,
            }
            for provider in providers
        ]
        self.start_online = start_online


def build_map(
    sites,
    services,
    equipment,
    zones,
    boundary,
    roads,
    route=None,
    selected=None,
    online_tiles=False,
    *,
    basemaps=(),
    report=None,
    routing_source=None,
):
    basemaps = [carto_basemap()] if online_tiles else basemaps
    m = folium.Map(
        location=[58.0, 60.7],
        zoom_start=7,
        tiles=None,
        control_scale=True,
        prefer_canvas=True,
        max_zoom=22,
    )
    # Embed the exact vendored assets: map works without external CDN access.
    m.default_js = []
    m.default_css = []
    origins = " ".join(sorted({p.origin for p in basemaps})) or "'none'"
    m.get_root().header.add_child(
        Element(
            '<meta name="referrer" content="no-referrer">'
            '<meta http-equiv="Content-Security-Policy" content="'
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            f'img-src data: blob:; connect-src {html.escape(origins, quote=True)}">'
        )
    )
    m.get_root().header.add_child(
        Element(
            "<style>"
            + ROOT.joinpath("assets/leaflet.css").read_text()
            + '\n.leaflet-container{background:#e9f0f4;font-family:Arial,sans-serif}.leaflet-control-layers-toggle{background-image:none!important}.leaflet-control-layers-toggle:after{content:"☷";font-size:26px;margin-left:8px}.service-dot{background:#173e63;color:white;border:3px solid white;border-radius:50%;box-shadow:0 1px 5px #40556c;text-align:center;font:bold 14px Arial;line-height:27px}.leaflet-popup-content{line-height:1.6}.city-label{background:rgba(255,255,255,.94);border:0;border-radius:5px;box-shadow:0 1px 5px #70809055;color:#17324d;font-weight:600;font-size:12px;padding:4px 7px;white-space:nowrap}.city-label:before{border-right-color:rgba(255,255,255,.94)!important}.geofind-map-settings{padding:6px 9px;background:white;border-radius:6px;box-shadow:0 1px 5px #70809088}.geofind-map-settings label{display:block;font-weight:bold}.geofind-map-settings select{display:block;width:100%;margin-bottom:4px}.geofind-map-settings [role=status]{color:#8c4d1d}</style>'
        )
    )
    for name in ["leaflet.js", "jquery.js"]:
        m.get_root().header.add_child(
            Element(
                "<script>" + ROOT.joinpath("assets", name).read_text() + "</script>"
            )
        )
    region_layer = folium.GeoJson(
        boundary.__geo_interface__,
        name="Граница региона",
        style_function=lambda _: {
            "color": "#637e98",
            "weight": 1.5,
            "fillColor": "#f8fafb",
            "fillOpacity": 0.8,
        },
    ).add_to(m)
    display_zones = {
        **zones,
        "features": [
            {
                **f,
                "properties": {
                    **f["properties"],
                    "service": _text(f["properties"]["service"]),
                },
            }
            for f in zones["features"]
        ],
    }
    folium.GeoJson(
        display_zones,
        name="Зоны доезда · общая сетка",
        style_function=lambda f: {
            "color": f["properties"]["color"],
            "weight": 0.4,
            "fillColor": f["properties"]["color"],
            "fillOpacity": 0.23,
        },
        tooltip=folium.GeoJsonTooltip(
            fields=["service", "label", "step_km"],
            aliases=["Сервис", "Категория", "Шаг, км"],
            sticky=False,
        ),
    ).add_to(m)
    folium.GeoJson(
        roads,
        name="Обобщённые дороги Natural Earth",
        style_function=lambda _: {"color": "#748fa0", "weight": 1.2, "opacity": 0.6},
    ).add_to(m)
    service_layer = folium.FeatureGroup(name="Инженеры", show=True)
    for i, row in enumerate(services.to_dict("records"), 1):
        popup = f"<b>{_text(row['name'])}</b><br>{_text(row['address'])}<br><small>Условная точка выезда</small>"
        folium.Marker(
            [row["latitude"], row["longitude"]],
            icon=folium.DivIcon(
                html=f'<div class="service-dot">{i}</div>',
                icon_size=(32, 32),
                icon_anchor=(16, 16),
            ),
            popup=folium.Popup(popup, max_width=320),
            tooltip=_text(row["name"]),
            z_index_offset=1000,
            auto_pan_on_focus=False,
        ).add_to(service_layer)
    service_layer.add_to(m)
    clients = {
        "standard": folium.FeatureGroup(
            name="Стандартные площадки", show=True, control=False
        ),
        "approval_required": folium.FeatureGroup(
            name="Выезд по согласованию", show=True, control=False
        ),
    }
    for row in sites.to_dict("records"):
        records = equipment[equipment["Site Name"] == row["name"]]
        types = records["Device Type"].value_counts()
        details = ", ".join(f"{_text(str(k))}: {v}" for k, v in types.items())
        service = row.get("service") or "Не назначен"
        special = row.get("service_type") == "approval_required"
        road_status = LABELS[row.get("routing_status", row["status"])]
        popup = (
            f"<b>{_text(row['name'])}</b><br>{_text(row.get('address', ''))}<br>"
            f"{'Выезд по согласованию' if special else 'Стандартная'} · {_text(road_status)}<br>"
            f"Дорога: {fmt_time(row.get('drive_seconds'))}<br>"
            f"До прибытия: {fmt_time(row.get('total_seconds'))}<br>"
            f"Расстояние: {fmt_distance(row.get('distance_m'))}<br>"
            f"Сервис: {_text(service)}<br>Оборудование: {len(records)}<br><small>{details}</small>"
        )
        if special:
            popup += "<br>" + _text(row.get("approval_note", ""))
        folium.CircleMarker(
            [row["latitude"], row["longitude"]],
            radius=10 if row["site_id"] == selected else 7,
            color="white",
            weight=2,
            fill=True,
            fill_color=COLORS[row["status"]],
            fill_opacity=1,
            dash_array="3,3"
            if row.get("service_type") == "approval_required"
            else None,
            tooltip=folium.Tooltip(
                _text(row["name"]),
                permanent=True,
                direction="right",
                offset=(11, 0),
                class_name="city-label",
                sticky=False,
            ),
            popup=folium.Popup(popup, max_width=340),
        ).add_to(clients[row.get("service_type", "standard")])
    for layer in clients.values():
        layer.add_to(m)
    if route:
        folium.PolyLine(
            [[lat, lon] for lon, lat in route.coordinates],
            color="#224f9c",
            weight=4,
            opacity=0.9,
            tooltip=f"Маршрут выезда · {fmt_time(route.seconds)}",
        ).add_to(m)
    points = list(
        sites[["latitude", "longitude"]].itertuples(index=False, name=None)
    ) + list(services[["latitude", "longitude"]].itertuples(index=False, name=None))
    if points:
        m.fit_bounds(
            [
                [min(p[0] for p in points) - 0.2, min(p[1] for p in points) - 0.25],
                [max(p[0] for p in points) + 0.2, max(p[1] for p in points) + 0.25],
            ]
        )
    folium.LayerControl(collapsed=True, position="bottomright").add_to(m)
    MapSettings(region_layer, clients, basemaps, online_tiles).add_to(m)
    method = (
        "OSRM · © OpenStreetMap contributors, без пробок"
        if routing_source == "osrm"
        or (routing_source is None and route and route.note.startswith("OSRM"))
        else "Модель Natural Earth"
    )
    m.get_root().html.add_child(
        Element(
            f'<div style="position:fixed;bottom:46px;left:8px;background:white;padding:5px 8px;border-radius:4px;z-index:999;font:11px Arial">{method} · условные площадки · фон: Natural Earth</div>'
        )
    )
    if report:
        summary = "<br>".join(_text(line) for line in report)
        m.get_root().html.add_child(
            Element(
                '<details style="position:fixed;top:80px;left:10px;background:white;'
                'padding:8px;z-index:999;font:13px Arial">'
                f"<summary>Параметры отчёта SLA</summary>{summary}</details>"
            )
        )
    return m
