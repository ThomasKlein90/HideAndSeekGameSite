"""Export the printable map's numbered POIs as nine Google My Maps layers."""

import argparse
import io
import json
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.offsetbox import AnnotationBbox
from matplotlib.patches import FancyBboxPatch, Polygon
from PIL import Image
from pyproj import Transformer

from poi_map import annotate_legend_pois, load_pois, symbol
from render_focused_map import HIGH_SPEED_COLOR, focused_bounds, focused_stations
from render_map import RADIUS_METERS, ROOT, load_data, project


NAMESPACE = "http://www.opengis.net/kml/2.2"
ET.register_namespace("", NAMESPACE)
INVERSE = Transformer.from_crs("EPSG:32650", "EPSG:4326", always_xy=True)
LAYERS = [
    ("02-mountains", {"mountain"}),
    ("03-parks", {"park"}),
    ("04-cinemas", {"cinema"}),
    ("05-golf-courses", {"golf"}),
    ("06-museums", {"museum"}),
    ("07-libraries", {"library"}),
    ("08-hospitals", {"hospital"}),
    ("09-others", {"zoo", "amusement park", "aquarium"}),
]
ATTRIBUTION = "Map data © OpenStreetMap contributors, ODbL 1.0: https://www.openstreetmap.org/copyright"
POI_ICON_SIZE = 24
STATION_ICON_SIZE = 12


def element(parent, name, text=None, **attributes):
    child = ET.SubElement(parent, f"{{{NAMESPACE}}}{name}", attributes)
    if text is not None:
        child.text = str(text)
    return child


def document(name):
    root = ET.Element(f"{{{NAMESPACE}}}kml")
    doc = element(root, "Document")
    element(doc, "name", name)
    element(doc, "description", ATTRIBUTION)
    return root, doc


def kml_color(color, alpha="ff"):
    value = color.lstrip("#")
    return alpha + value[4:6] + value[2:4] + value[:2]


def line_style(doc, identifier, color, width=2, fill=None):
    style = element(doc, "Style", id=identifier)
    line = element(style, "LineStyle")
    element(line, "color", kml_color(color))
    element(line, "width", width)
    if fill:
        poly = element(style, "PolyStyle")
        element(poly, "color", kml_color(color, fill))


def icon_style(doc, identifier, path):
    style = element(doc, "Style", id=identifier)
    icon_style_element = element(style, "IconStyle")
    element(element(icon_style_element, "Icon"), "href", path)


def coordinates(points):
    return " ".join(f"{p[0]:.9f},{p[1]:.9f},0" for p in points)


def placemark(doc, name, description, style, geometry, points):
    mark = element(doc, "Placemark")
    element(mark, "name", name)
    element(mark, "description", description)
    element(mark, "styleUrl", "#" + style)
    geom = element(mark, geometry)
    if geometry == "Polygon":
        geom = element(element(geom, "outerBoundaryIs"), "LinearRing")
    element(geom, "coordinates", coordinates(points))
    return mark


def zone_points(lon, lat):
    x, y = project(lon, lat)
    result = []
    for i in range(72):
        angle = 2 * math.pi * i / 72
        result.append(INVERSE.transform(x + RADIUS_METERS * math.cos(angle),
                                        y + RADIUS_METERS * math.sin(angle)))
    return result + [result[0]]


def render_icon(fig, size):
    source = io.BytesIO()
    fig.savefig(source, format="png", dpi=100, transparent=True)
    plt.close(fig)
    source.seek(0)
    with Image.open(source) as image:
        image = image.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
        result = io.BytesIO()
        image.save(result, format="PNG")
    return result.getvalue()


def icon_png(category, number):
    fig = plt.figure(figsize=(2.56, 2.56), dpi=100)
    fig.patch.set_alpha(0)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    ax.add_patch(FancyBboxPatch((0.025, 0.025), 0.95, 0.95,
                                boxstyle="round,pad=0,rounding_size=0.1",
                                facecolor="white", edgecolor="#555555", linewidth=2))
    ax.add_artist(AnnotationBbox(symbol(category, 94), (0.5, 0.68),
                                 xycoords=ax.transAxes, frameon=False))
    ax.text(0.5, 0.255, str(number), ha="center", va="center",
            fontsize=58 if number < 100 else 49, fontweight="bold", color="#202020")
    return render_icon(fig, POI_ICON_SIZE)


def airport_icon():
    fig = plt.figure(figsize=(2.56, 2.56), dpi=100)
    fig.patch.set_alpha(0)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    ax.add_patch(FancyBboxPatch((0.025, 0.025), 0.95, 0.95,
                                boxstyle="round,pad=0,rounding_size=0.1",
                                facecolor="white", edgecolor="#555555", linewidth=2))
    points = [(6, 11), (7, 10), (7, 7), (11, 4), (11, 3), (7, 4),
              (7, 2), (8.5, 1), (8.5, 0.5), (6, 1), (3.5, 0.5),
              (3.5, 1), (5, 2), (5, 4), (1, 3), (1, 4), (5, 7), (5, 10)]
    ax.add_patch(Polygon([(x / 12, y / 12) for x, y in points], facecolor="#174b68"))
    return render_icon(fig, POI_ICON_SIZE)


def station_icon():
    fig = plt.figure(figsize=(0.32, 0.32), dpi=100)
    fig.patch.set_alpha(0)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    ax.add_patch(plt.Circle((0.5, 0.5), 0.3, facecolor="white", edgecolor="#333333", linewidth=1.5))
    return render_icon(fig, STATION_ICON_SIZE)


def write_kmz(path, root, icons):
    xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    if len(xml) + sum(len(data) for data in icons.values()) > 5_000_000:
        raise ValueError(f"{path.name} exceeds Google's 5 MB uncompressed limit.")
    if len(root.findall(f".//{{{NAMESPACE}}}Placemark")) > 2000:
        raise ValueError(f"{path.name} exceeds 2,000 map features.")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("doc.kml", xml)
        for name, data in icons.items():
            archive.writestr(name, data)


def build_essential(routes, stations, districts, train):
    root, doc = document("Essential map information")
    line_style(doc, "district", "#777777", 1)
    line_style(doc, "high-speed", HIGH_SPEED_COLOR, 2)
    for route in routes:
        props = route["properties"]
        line_style(doc, "route-" + props["lineCode"], props["color"], 3)
        line_style(doc, "zone-" + props["lineCode"], props["color"], 2, "33")
    icon_style(doc, "airport", "icons/airport.png")
    icon_style(doc, "train", f"icons/{train['number']:03d}-high-speed-station.png")
    icon_style(doc, "station", "icons/station.png")
    for district in districts:
        name = district["properties"]["name"]
        for polygon in district["geometry"]["coordinates"]:
            for ring in polygon:
                placemark(doc, name, "District boundary. " + ATTRIBUTION,
                          "district", "LineString", ring)
    with (ROOT / "public" / "data" / "hong-kong-high-speed-rail.geojson").open(encoding="utf-8") as file:
        high_speed = json.load(file)
    for feature in high_speed["features"]:
        for line in feature["geometry"]["coordinates"]:
            placemark(doc, feature["properties"]["name"], "Hong Kong section only. " + ATTRIBUTION,
                      "high-speed", "LineString", line)
    for route in routes:
        props = route["properties"]
        for line in route["geometry"]["coordinates"]:
            placemark(doc, props["name"], ATTRIBUTION, "route-" + props["lineCode"], "LineString", line)
    colors = {route["properties"]["lineCode"] for route in routes}
    eligible = {station["properties"]["stationCode"]
                for station in focused_stations(stations, focused_bounds(stations))}
    for station in stations:
        props = station["properties"]
        line = next(code for code in props["lineCodes"] if code in colors)
        lon, lat = station["geometry"]["coordinates"][:2]
        lines = "Station lines: " + ", ".join(props["lineCodes"]) + ". "
        if props["stationCode"] in eligible:
            description = "Approximate 500 m hiding zone. " + lines + ATTRIBUTION
            placemark(doc, props["name"] + " - 500 m hiding zone", description,
                      "zone-" + line, "Polygon", zone_points(lon, lat))
        else:
            description = "Outside the printable map's hiding-zone scope. " + lines + ATTRIBUTION
        placemark(doc, props["name"] + " station", description,
                  "station", "Point", [(lon, lat)])
    with (ROOT / "public" / "data" / "hong-kong-named-places.geojson").open(encoding="utf-8") as file:
        named = json.load(file)
    airports = [feature for feature in named["features"] if feature["properties"]["category"] == "airport"]
    if len(airports) != 1:
        raise ValueError("Expected one airport reference point.")
    placemark(doc, "Hong Kong International Airport", "Approximate OSM site point. " + ATTRIBUTION,
              "airport", "Point", [airports[0]["geometry"]["coordinates"]])
    placemark(doc, f"{train['number']}. {train['name']}", ATTRIBUTION,
              "train", "Point", [INVERSE.transform(*train.get("reference_point", train["point"]))])
    return root


def build_poi_layer(name, records):
    root, doc = document(name)
    for poi in records:
        icon = f"icons/{poi['number']:03d}-{poi['category'].replace(' ', '-')}.png"
        style = f"poi-{poi['number']}"
        icon_style(doc, style, icon)
        clean_name = re.sub(r"\s*\(approximate[^)]*\)", "", poi["name"], flags=re.IGNORECASE)
        location_kind = "District" if poi["legend_color"] == "#202020" else "Closest station within 500 m"
        description = (f"PDF number: {poi['number']}. {location_kind}: {poi['legend_location']}. "
                       f"Reference: {poi['name']}; OSM {poi['identity']}. Locations are approximate. {ATTRIBUTION}")
        lonlat = INVERSE.transform(*poi.get("reference_point", poi["point"]))
        placemark(doc, f"{poi['number']}. {clean_name}", description, style, "Point", [lonlat])
    return root


def export(output):
    output = Path(output)
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    output.mkdir(parents=True)
    routes, stations, districts = load_data()
    pois = annotate_legend_pois(load_pois(focused_bounds(stations)), routes, stations, districts)
    if len(pois) != 148 or len({poi["number"] for poi in pois}) != 148:
        raise ValueError("Printable map numbering changed; review export before proceeding.")
    icon_dir = output / "icons"
    icon_dir.mkdir()
    icon_bytes = {}
    for poi in pois:
        name = f"{poi['number']:03d}-{poi['category'].replace(' ', '-')}.png"
        data = icon_png(poi["category"], poi["number"])
        icon_bytes["icons/" + name] = data
        (icon_dir / name).write_bytes(data)
    icon_bytes["icons/airport.png"] = airport_icon()
    (icon_dir / "airport.png").write_bytes(icon_bytes["icons/airport.png"])
    icon_bytes["icons/station.png"] = station_icon()
    (icon_dir / "station.png").write_bytes(icon_bytes["icons/station.png"])
    train = next(poi for poi in pois if poi["category"] == "high-speed station")
    train_icon = f"icons/{train['number']:03d}-high-speed-station.png"
    write_kmz(output / "01-essential.kmz", build_essential(routes, stations, districts, train),
              {key: icon_bytes[key] for key in ("icons/airport.png", "icons/station.png", train_icon)})
    for name, categories in LAYERS:
        records = [poi for poi in pois if poi["category"] in categories]
        entries = {f"icons/{p['number']:03d}-{p['category'].replace(' ', '-')}.png":
                   icon_bytes[f"icons/{p['number']:03d}-{p['category'].replace(' ', '-')}.png"]
                   for p in records}
        write_kmz(output / f"{name}.kmz", build_poi_layer(name, records), entries)
    print(f"Generated 9 KMZ layers and {len(icon_bytes)} standalone icons in {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", help="New directory for KMZ layers and fallback icons")
    args = parser.parse_args()
    export(args.output)
