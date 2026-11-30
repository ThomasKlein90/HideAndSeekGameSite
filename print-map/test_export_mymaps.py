import io
import json
import math
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from PIL import Image

from export_mymaps import LAYERS, NAMESPACE, POI_ICON_SIZE, STATION_ICON_SIZE, export, zone_points
from poi_map import load_pois
from render_focused_map import focused_bounds, focused_stations
from render_map import RADIUS_METERS, ROOT, load_data, project


NS = {"k": NAMESPACE}


class MyMapsExportTests(unittest.TestCase):
    def test_station_zone_matches_print_radius(self):
        lon, lat = 114.17223305, 22.2971811
        x, y = project(lon, lat)
        ring = zone_points(lon, lat)
        self.assertEqual(len(ring), 73)
        self.assertEqual(ring[0], ring[-1])
        for point in ring:
            px, py = project(*point)
            self.assertAlmostEqual(math.hypot(px - x, py - y), RADIUS_METERS, places=2)

    def test_nine_layers_preserve_poi_numbers_and_embedded_icons(self):
        routes, stations, districts = load_data()
        pois = load_pois(focused_bounds(stations))
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "export"
            export(output)
            self.assertEqual(len(list(output.glob("*.kmz"))), 9)
            numbers = set()
            poi_by_number = {p["number"]: p for p in pois}
            for name, categories in LAYERS:
                with zipfile.ZipFile(output / f"{name}.kmz") as archive:
                    root = ET.fromstring(archive.read("doc.kml"))
                    marks = root.findall(".//k:Placemark", NS)
                    expected = {p["number"] for p in pois if p["category"] in categories}
                    actual = {int(m.findtext("k:name", namespaces=NS).split(".", 1)[0]) for m in marks}
                    self.assertEqual(actual, expected)
                    numbers.update(actual)
                    self.assertEqual(len(marks), len(expected))
                    for mark in marks:
                        number = int(mark.findtext("k:name", namespaces=NS).split(".", 1)[0])
                        point = mark.findtext("k:Point/k:coordinates", namespaces=NS)
                        lon, lat, _ = map(float, point.split(","))
                        px, py = project(lon, lat)
                        reference = poi_by_number[number].get("reference_point", poi_by_number[number]["point"])
                        self.assertLess(math.dist((px, py), reference), 0.001)
                        self.assertIn("openstreetmap.org/copyright",
                                      mark.findtext("k:description", namespaces=NS))
                    for href in root.findall(".//k:Icon/k:href", NS):
                        self.assertIn(href.text, archive.namelist())
                        icon = archive.read(href.text)
                        self.assertEqual(icon, (output / href.text).read_bytes())
                        with Image.open(io.BytesIO(icon)) as image:
                            self.assertEqual(image.size, (POI_ICON_SIZE, POI_ICON_SIZE))
                    self.assertLess(sum(info.file_size for info in archive.infolist()), 5_000_000)
            self.assertEqual(numbers | {148}, set(range(1, 149)))
            with zipfile.ZipFile(output / "01-essential.kmz") as archive:
                root = ET.fromstring(archive.read("doc.kml"))
                marks = root.findall(".//k:Placemark", NS)
                self.assertLessEqual(len(marks), 2000)
                zones = [m for m in marks if m.find("k:Polygon", NS) is not None]
                eligible = focused_stations(stations, focused_bounds(stations))
                self.assertEqual({m.findtext("k:name", namespaces=NS) for m in zones},
                                 {s["properties"]["name"] + " - 500 m hiding zone" for s in eligible})
                self.assertEqual(len(zones), 83)
                station_marks = [m for m in marks if m.findtext("k:styleUrl", namespaces=NS) == "#station"]
                self.assertEqual({m.findtext("k:name", namespaces=NS) for m in station_marks},
                                 {s["properties"]["name"] + " station" for s in stations})
                self.assertEqual(len(station_marks), 96)
                outside = next(m for m in station_marks
                               if m.findtext("k:name", namespaces=NS) == "Tung Chung station")
                self.assertIn("Outside", outside.findtext("k:description", namespaces=NS))
                with (ROOT / "public" / "data" / "hong-kong-high-speed-rail.geojson").open(encoding="utf-8") as file:
                    high_speed = json.load(file)
                self.assertEqual(len(root.findall(".//k:LineString", NS)),
                                 sum(len(r["geometry"]["coordinates"]) for r in routes)
                                 + sum(len(poly) for d in districts for poly in d["geometry"]["coordinates"])
                                 + sum(len(f["geometry"]["coordinates"]) for f in high_speed["features"]))
                names = [m.findtext("k:name", namespaces=NS) for m in marks]
                self.assertIn("148. Hong Kong West Kowloon High Speed Railway Station", names)
                self.assertIn("Hong Kong International Airport", names)
                self.assertTrue(all(name in archive.namelist() for name in
                                    ("icons/airport.png", "icons/station.png", "icons/148-high-speed-station.png")))
                for name, size in (("icons/airport.png", POI_ICON_SIZE),
                                   ("icons/148-high-speed-station.png", POI_ICON_SIZE),
                                   ("icons/station.png", STATION_ICON_SIZE)):
                    with Image.open(io.BytesIO(archive.read(name))) as image:
                        self.assertEqual(image.size, (size, size))
                self.assertFalse(root.findall(".//k:MultiGeometry", NS))
            self.assertEqual(len(list((output / "icons").glob("*.png"))), 150)
            with self.assertRaises(FileExistsError):
                export(output)


if __name__ == "__main__":
    unittest.main()
