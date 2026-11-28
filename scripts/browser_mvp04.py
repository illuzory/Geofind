"""Run the MVP 0.4 acceptance flow using Chromium and loopback service fixtures."""

import argparse
import csv
import io
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit
from urllib.request import urlopen

from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.prepare_mvp04_examples import MVP04_BOOKS

ROOT = Path(__file__).resolve().parents[1]


def fixture_handler(calls):
    image = Image.new("RGB", (256, 256), "#edf2ef")
    ImageDraw.Draw(image).rectangle((0, 0, 255, 255), outline="#ccd9d3")
    stream = io.BytesIO()
    image.save(stream, "PNG")
    tile = stream.getvalue()

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            kind = path.split("/")[1]
            calls[kind] += 1
            if kind == "tiles":
                self.reply(tile, "image/png")
            elif kind == "broken":
                if calls[kind] % 2:
                    self.send_error(503)
                else:
                    self.send_response(302)
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header(
                        "Location", "https://tiles-redirect.example.invalid/fixture.png"
                    )
                    self.end_headers()
            elif kind == "search":
                self.reply(b"[]")
            elif kind in {"table", "route"}:
                pairs = [
                    list(map(float, value.split(",")))
                    for value in path.rsplit("/", 1)[-1].split(";")
                ]
                lon, lat = pairs[0]
                distances = [
                    round(
                        math.hypot((x - lon) * math.cos(math.radians(lat)), y - lat)
                        * 111_000
                    )
                    for x, y in pairs[1:]
                ]
                durations = [distance / 16 for distance in distances]
                if kind == "table":
                    payload = {
                        "code": "Ok",
                        "sources": [{"distance": 0}],
                        "destinations": [{"distance": 0}] * len(distances),
                        "durations": [durations],
                        "distances": [distances],
                    }
                else:
                    payload = {
                        "code": "Ok",
                        "routes": [
                            {
                                "duration": durations[0],
                                "geometry": {"coordinates": pairs},
                            }
                        ],
                    }
                self.reply(json.dumps(payload).encode())
            else:
                self.send_error(404)

        def reply(self, payload, content_type="application/json"):
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return Fixture


def browser_flow(base, services, calls, executable, output):
    expect.set_options(timeout=20000)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=executable,
            args=["--no-sandbox"],
        )
        context = browser.new_context(viewport={"width": 1536, "height": 1500})
        unexpected, errors = [], []

        def request_receiver(request):
            url = urlsplit(request.url)
            if url.scheme in {
                "http",
                "https",
            } and f"{url.scheme}://{url.netloc}" not in {base, services}:
                unexpected.append(request.url)

        context.on("request", request_receiver)
        page = context.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(base, wait_until="networkidle")

        def metric(label):
            return (
                page.get_by_test_id("stMetricLabel")
                .filter(has_text=re.compile("^" + re.escape(label) + "$"))
                .locator("..")
                .get_by_test_id("stMetricValue")
            )

        def pool(size):
            expect(metric("В расчёте общего SLA")).to_have_text(
                str(size), timeout=30000
            )
            expect(metric("Площадки региона")).to_have_text("25")

        def export(size, mode):
            with page.expect_download() as download:
                page.get_by_role(
                    "button", name="Скачать результаты CSV", exact=True
                ).click()
            with open(download.value.path(), encoding="utf-8-sig", newline="") as file:
                entries = list(csv.DictReader(file))
            assert len(entries) == 25
            assert sum(row["sla_eligible"] == "True" for row in entries) == size
            assert {row["sla_mode"] for row in entries} == {mode}
            assert {row["sla_included"] for row in entries} == {str(size)}
            assert {row["sla_excluded"] for row in entries} == {str(25 - size)}
            assert {row["sla_hours"] for row in entries} == {"4.0"}
            assert {row["routing_source"] for row in entries} == {"OSRM"}
            assert all(row["report_created_at"].endswith("+05:00") for row in entries)
            return entries

        page.get_by_role("button", name="Рассчитать дорожный сценарий").click()
        pool(20)
        frame = page.frame_locator('iframe[title="Карта площадок и зон доезда"]')
        labels = frame.locator(".city-label")
        expect(labels).to_have_count(25)

        def view_state():
            return frame.locator(".folium-map").evaluate(
                """node => {
                    const map = window[node.id];
                    return [node.id, map.getZoom(), map.getCenter(), Object.entries(map._layers)
                        .filter(([, layer]) => layer instanceof L.GeoJSON || layer instanceof L.Polyline)
                        .map(([id]) => id)];
                }"""
            )

        frame.get_by_role("button", name="Zoom in").click()
        view = view_state()
        initial_counts = {key: calls[key] for key in ("table", "route")}
        assert initial_counts["table"] > 0 and initial_counts["route"] == 1
        basemap = frame.get_by_label("Подложка")
        basemap.select_option(label="Локальная OpenStreetMap")
        expect(frame.locator(".leaflet-tile-loaded").first).to_be_visible()
        assert calls["tiles"] > 0 and view_state() == view
        basemap.select_option(label="Дополнительная подложка")
        expect(frame.get_by_role("status")).to_have_text("Часть тайлов недоступна")
        assert calls["broken"] > 0 and view_state() == view
        basemap.select_option(label="Без подложки")

        filter_sites = frame.get_by_label("Площадки на карте")
        filter_sites.select_option(label="Только стандартные")
        expect(labels).to_have_count(20)
        pool(20)
        filter_sites.select_option(label="Только по согласованию")
        expect(labels).to_have_count(5)
        pool(20)
        before = export(20, "Стандартный")
        toggle = page.get_by_text(
            "Включить площадки по согласованию в общий SLA", exact=True
        )
        toggle.click()
        pool(25)
        expect(filter_sites).to_have_value("Только по согласованию")
        expect(labels).to_have_count(5)
        assert view_state() == view
        after = export(25, "Расширенный")
        assert {row["approval_sla_percentage"] for row in before} == {
            row["approval_sla_percentage"] for row in after
        }
        assert [row["service_type"] for row in before] == [
            row["service_type"] for row in after
        ]
        assert {key: calls[key] for key in initial_counts} == initial_counts
        print(
            f"Пул 20 → 25; SLA {before[0]['sla_within']}/20 → {after[0]['sla_within']}/25; "
            f"по согласованию {after[0]['approval_within']}/5; вызовы OSRM {initial_counts}"
        )

        with page.expect_download() as html_download:
            page.get_by_role(
                "button", name="Скачать автономную карту HTML", exact=True
            ).click()
        html = Path(html_download.value.path()).read_text()
        assert "Расширенный режим · включено 25 · исключено 0" in html
        assert services not in html
        page.get_by_role("tab", name="По согласованию", exact=True).click()
        expect(metric("Всего по согласованию")).to_have_text("5")
        toggle.click()
        pool(20)
        expect(metric("Всего по согласованию")).to_have_text("5")
        page.get_by_role("tab", name="Карта и доезд", exact=True).click()

        def apply(path):
            page.locator("input[type=file]").set_input_files(str(ROOT / path))
            page.get_by_role("button", name="Применить таблицу", exact=True).click()

        page.get_by_text("Проверка адресов и координат", exact=True).click()
        toggle.click()
        pool(25)
        for path, count in zip((*MVP04_BOOKS[1:], MVP04_BOOKS[0]), (151, 152, 150)):
            apply(path)
            expect(metric("Оборудование в регионе")).to_have_text(
                str(count), timeout=30000
            )
            pool(25)
            page.get_by_role("button", name="Проверить адреса", exact=True).click()
            expect(
                page.get_by_text("Согласованы адрес и координаты: 26 из 26")
            ).to_be_visible()
        assert not calls["search"]
        toggle.click()
        pool(20)
        page.locator("input[type=file]").set_input_files(
            {
                "name": "invalid.xlsx",
                "mimeType": "application/octet-stream",
                "buffer": b"invalid",
            }
        )
        expect(
            page.get_by_role("button", name="Применить таблицу", exact=True)
        ).to_be_disabled()
        expect(metric("Оборудование в регионе")).to_have_text("150")

        page.get_by_text("Версии и восстановление", exact=True).click()
        page.get_by_role("combobox", name="Сохранённая версия").click()
        page.get_by_role("option", name=re.compile(r"03_ural_mvp04\.xlsx")).click()
        page.get_by_role(
            "button", name="Восстановить выбранную версию", exact=True
        ).click()
        expect(metric("Оборудование в регионе")).to_have_text("152", timeout=30000)
        fresh = browser.new_context(viewport={"width": 1536, "height": 1500})
        fresh.on("request", request_receiver)
        observer = fresh.new_page()
        observer.goto(base, wait_until="networkidle")
        observer.get_by_role("button", name="Рассчитать дорожный сценарий").click()
        expect(
            observer.get_by_test_id("stMetric").filter(
                has_text="Оборудование в регионе"
            )
        ).to_contain_text("152")
        assert (
            "Изолированный режим"
            in observer.locator("[data-testid=stSidebar]").inner_text()
        )
        assert not unexpected, unexpected
        assert not errors, errors
        expect(observer.get_by_role("button", name="Stop", exact=True)).to_be_hidden()
        mode_picker = observer.get_by_role("combobox", name="Расчёт времени")
        mode_picker.click()
        observer.get_by_role("option", name="Демо · дорожная модель").click()
        expect(
            observer.get_by_text("Время — модельная оценка", exact=False)
        ).to_be_visible()
        expect(
            observer.get_by_test_id("stMetric").filter(has_text="В SLA").first
        ).to_be_visible()
        main_map = observer.locator('iframe[title="Карта площадок и зон доезда"]')
        expect(main_map.content_frame.locator(".city-label")).to_have_count(25)
        expect(observer.get_by_role("button", name="Stop", exact=True)).to_be_hidden()
        observer.screenshot(path=output / "dashboard.png")
        main_map.screenshot(path=output / "coverage-map.png")
        observer.get_by_text(
            "Включить площадки по согласованию в общий SLA", exact=True
        ).click()
        observer.get_by_role("tab", name="По согласованию", exact=True).click()
        expect(
            observer.get_by_test_id("stMetric").filter(has_text="Всего по согласованию")
        ).to_contain_text("5")
        expect(
            observer.get_by_test_id("stMetric").filter(has_text="В расчёте общего SLA")
        ).to_contain_text("25")
        observer.screenshot(path=output / "approval-expanded.png")
        assert not unexpected, unexpected
        print(
            "Три импорта, 26/26 проверок в каждой книге, отказ от повреждённого XLSX, "
            "восстановление и новая сессия. Внешних HTTP-запросов браузера: 0. Ошибок JS: 0."
        )
        browser.close()


def run(executable, output):
    output.mkdir(parents=True, exist_ok=True)
    calls = Counter()
    server = ThreadingHTTPServer(("127.0.0.1", 0), fixture_handler(calls))
    services = f"http://127.0.0.1:{server.server_port}"
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        with (
            TemporaryDirectory(prefix="geofind-mvp04-") as state,
            (output / "streamlit.log").open("w") as log,
        ):
            env = dict(os.environ)
            for key in (
                "GEOFIND_WORKBOOK",
                "GEOFIND_LOCAL_TILES_CRS",
                "GEOFIND_CUSTOM_TILES_CRS",
                "GEOFIND_LOCAL_TILES_FORMAT",
                "GEOFIND_CUSTOM_TILES_FORMAT",
            ):
                env.pop(key, None)
            env.update(
                GEOFIND_STATE_DIR=state,
                GEOFIND_NETWORK_MODE="isolated",
                OSRM_URL=services,
                OSRM_DATA_VERSION="browser-fixture-v1",
                GEOCODER_URL=services,
                GEOFIND_LOCAL_TILES_URL=services + "/tiles/{z}/{x}/{y}.png",
                GEOFIND_CUSTOM_TILES_URL=services + "/broken/{z}/{x}/{y}.png",
                GEOFIND_CUSTOM_TILES_ATTRIBUTION="Проверочная подложка",
            )
            process = subprocess.Popen(
                [
                    sys.executable,
                    "scripts/serve.py",
                    "--server.address",
                    "127.0.0.1",
                    "--server.port",
                    str(port),
                ],
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:
                for _ in range(80):
                    try:
                        with urlopen(base + "/_stcore/health", timeout=0.5) as response:
                            assert response.status == 200
                        break
                    except OSError:
                        time.sleep(0.25)
                else:
                    raise RuntimeError("Streamlit не запустился; см. streamlit.log")
                browser_flow(base, services, calls, executable, output)
            finally:
                process.terminate()
                process.wait(timeout=15)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--chromium", default="/usr/bin/chromium")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/mvp04")
    args = parser.parse_args()
    run(args.chromium, args.output.resolve())
