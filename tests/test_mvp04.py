from itertools import combinations
from pathlib import Path

import pandas as pd
import pytest
import requests
from streamlit.testing.v1 import AppTest

from geofind.addressing import AddressChecker
from geofind.coverage import Grid, analyze, sla_summary
from geofind.data import read_workbook
from geofind.imports import ImportStore
from geofind.network import ServiceSession, configured_basemaps, endpoint_origin
from geofind.routing import Travel
from scripts.prepare_mvp04_examples import MVP04_BOOKS

ROOT = Path(__file__).resolve().parents[1]


def test_demo_workbooks_match_saved_addresses(tmp_path, monkeypatch):
    def unexpected_request(*args, **kwargs):
        pytest.fail("Проверка примеров инициировала HTTP-запрос")

    monkeypatch.setattr(ServiceSession, "get", unexpected_request)
    checker = AddressChecker(
        tmp_path / "addresses.sqlite",
        ROOT / "data/address_reference.json",
        "http://127.0.0.1",
        confined=True,
    )
    books = [read_workbook(ROOT / path) for path in MVP04_BOOKS]
    original = read_workbook(ROOT / "data/ural_inventory.xlsx")
    for book in books:
        assert len(book.sites) == book.sites.city.nunique() == 25
        assert book.sites.service_type.value_counts().to_dict() == {
            "standard": 20,
            "approval_required": 5,
        }
        assert set(original.sites.site_id) < set(book.sites.site_id)
        pd.testing.assert_frame_equal(book.services, original.services)
        assert book.equipment["Serial Number"].str.startswith("GF04-").all()
        assert book.equipment["Data Source"].eq("Демо").all()
        rows = book.sites.to_dict("records") + book.services.to_dict("records")
        assert len(rows) == 26
        assert {checker.check(row)["status"] for row in rows} == {"verified"}
    assert [len(book.equipment) for book in books] == [150, 151, 152]
    for first, second in combinations(books, 2):
        assert first.sites.site_id.tolist() == second.sites.site_id.tolist()
        assert first.sites.address.ne(second.sites.address).all()
        assert (
            first.sites.latitude.ne(second.sites.latitude)
            | first.sites.longitude.ne(second.sites.longitude)
        ).all()


def test_sla_modes_preserve_data_and_account_for_missing_routes():
    class Router:
        def table(self, origin, destinations):
            return [
                Travel(0, distance_m=0),
                Travel(18000, distance_m=20_000),
                Travel(600, distance_m=500),
                Travel(None, "off_network"),
            ]

    sites = pd.DataFrame(
        {
            "latitude": [57, 58, 59, 60],
            "longitude": [60] * 4,
            "service_type": [
                "standard",
                "standard",
                "approval_required",
                "approval_required",
            ],
        }
    )
    services = pd.DataFrame(
        {"site_id": ["base"], "name": ["Service"], "latitude": [57], "longitude": [60]}
    )
    results, _ = analyze(Router(), services, sites, Grid([], [], 20))
    snapshot = results.copy(deep=True)
    standard = sla_summary(results)
    expanded = sla_summary(results, True)
    special = sla_summary(results, approval_only=True)
    assert (standard["eligible"], standard["percentage"], standard["excluded"]) == (
        2,
        0.5,
        2,
    )
    assert (expanded["eligible"], expanded["percentage"], expanded["excluded"]) == (
        4,
        0.5,
        0,
    )
    assert expanded["within_sla"] == 2 and expanded["over_sla"] == 1
    assert (
        special["within_sla"] == 1
        and special["unrouted"] == 1
        and special["over_sla"] == 0
    )
    assert (
        special["min_drive_seconds"]
        == special["mean_drive_seconds"]
        == special["max_drive_seconds"]
        == 600
    )
    assert results.distance_m.iloc[2] == 500
    assert (
        sla_summary(
            results.loc[results.service_type.eq("standard")], approval_only=True
        )["percentage"]
        is None
    )
    assert sla_summary(results) == standard
    pd.testing.assert_frame_equal(results, snapshot)


def test_isolated_rejects_public_backends_and_reuses_scenario(monkeypatch):
    from geofind.routing import DemoRoadRouter

    monkeypatch.setenv("GEOFIND_WORKBOOK", str(ROOT / MVP04_BOOKS[0]))
    monkeypatch.setenv("OSRM_URL", "https://router.project-osrm.org")
    monkeypatch.setenv("OSRM_DATA_VERSION", "test")
    monkeypatch.setenv("GEOCODER_URL", "https://nominatim.openstreetmap.org")
    monkeypatch.setenv("GEOFIND_ALLOW_PUBLIC_DEMO_SERVICES", "1")
    monkeypatch.setenv(
        "GEOFIND_LOCAL_TILES_URL", "https://tiles.example.com/{z}/{x}/{y}.png"
    )
    calls = []
    for name in ("table", "route"):
        original = getattr(DemoRoadRouter, name)

        def record(*args, method=original, kind=name, **kwargs):
            calls.append(kind)
            return method(*args, **kwargs)

        monkeypatch.setattr(DemoRoadRouter, name, record)

    def no_network(*args, **kwargs):
        pytest.fail("Изолированное приложение инициировало HTTP-запрос")

    monkeypatch.setattr(ServiceSession, "get", no_network)
    app = AppTest.from_file(ROOT / "app.py", default_timeout=30).run()
    mode = app.toggle(key="include_approval")
    assert not mode.value
    original_map = app.session_state.map_render
    initial_calls = calls.copy()
    assert initial_calls == ["table", "route"]
    for switch, total in ((None, "20"), (True, "25"), (False, "20")):
        if switch is not None:
            mode.set_value(switch).run()
        metrics = {item.label: item.value for item in app.metric}
        assert not app.exception
        assert metrics["Площадки региона"] == "25"
        assert metrics["В расчёте общего SLA"] == total
        assert metrics["Всего по согласованию"] == "5"
        assert metrics["SLA по согласованию"] != "Не применяется"
        assert calls == initial_calls
        assert app.session_state.map_render == original_map
        assert "tiles.example.com" not in original_map[1]
    next(
        button for button in app.button if button.label == "Проверить адреса"
    ).click().run()
    assert all(row["status"] == "verified" for row in app.session_state.address_report)
    assert len(app.session_state.address_report) == 26


@pytest.mark.parametrize(
    "url",
    [
        "https://localhost/",
        "https://172.32.1.1/",
        "http://192.168.0.1:80@8.8.8.8/",
        "http://127.0.0.1\\@example.com",
        "https://169.254.169.254/",
        "http://2130706433/",
    ],
)
def test_isolated_endpoint_only_accepts_explicit_intranet_literals(url):
    with pytest.raises(ValueError):
        endpoint_origin(url, internal_only=True)


def test_basemap_configuration_checks_projection_attribution_and_tile_format(
    monkeypatch,
):
    prefix = "GEOFIND_LOCAL_TILES"
    monkeypatch.setenv(prefix + "_URL", "http://192.168.1.50:8010/{z}/{x}/{y}.{format}")
    monkeypatch.setenv(prefix + "_FORMAT", "webp")
    monkeypatch.setenv(prefix + "_CRS", "EPSG:3395")
    assert not configured_basemaps(True)[0]
    monkeypatch.setenv(prefix + "_CRS", "EPSG:3857")
    (local,), warnings = configured_basemaps(True)
    assert not warnings
    assert local.url.endswith("/{z}/{x}/{y}.webp")
    assert local.origin == "http://192.168.1.50:8010"
    assert "OpenStreetMap" in local.attribution
    assert len(configured_basemaps(False)[0]) == 2


def test_backend_does_not_follow_redirects(monkeypatch, tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    paths = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/unexpected")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        session = ServiceSession()
        assert not session.trust_env
        with pytest.raises(
            requests.HTTPError, match="Перенаправление сервиса запрещено"
        ):
            session.get(f"http://127.0.0.1:{server.server_port}/service", timeout=3)
        assert paths == ["/service"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_store_rejects_stale_restore_and_never_reinitializes(tmp_path):
    store = ImportStore(tmp_path / "imports.sqlite")
    first, second = [(ROOT / path).read_bytes() for path in MVP04_BOOKS[:2]]
    initial = store.apply(first, "first.xlsx", initialize=True)
    update = store.apply(second, "second.xlsx", expected_current=initial)
    assert store.apply(first, "first.xlsx", initialize=True) == update
    with pytest.raises(ValueError, match="другой сессии"):
        store.activate(initial, expected_current=initial)
    assert store.active() == second
    assert store.activate(initial, expected_current=update) == first
