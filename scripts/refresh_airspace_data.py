#!/usr/bin/env python3
"""
Refresh airspace datasets used by GGcode.html and DAHminimap.html.

Pipelines:
1) OpenAir -> DAH Gold
    input:  data/airspace/_sources/canadian_airspace.air
   output: data/airspace/dah_gold_airspace.geojson

2) OpenAIP GeoJSON -> Canadian mission lookup
    input:  data/airspace/_sources/ca_asp.geojson
   output: data/canadian_airspace.geojson

Optional URL downloads can refresh source files before build.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen


DEFAULT_SOURCE_DIR = "data/airspace/_sources"
DEFAULT_OPENAIR_URL = "https://airspace.canadarasp.com/OpenAirFiles/canadian_airspace.air"
DEFAULT_AIRPORTS_CSV_URL = "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv"
DEFAULT_BORDER_APPROXIMATIONS = "data/airspace/_sources/dah_border_approximations.geojson"

# ca_asp/ca_apt sources are intentionally provider-agnostic.
# Supply your authoritative provider URLs at runtime via --ca-asp-url / --ca-apt-url.


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Refresh airspace data files")

    p.add_argument("--skip-dah", action="store_true", help="Skip OpenAir -> DAH gold build")
    p.add_argument("--skip-canadian", action="store_true", help="Skip OpenAIP -> canadian_airspace build")

    p.add_argument(
        "--openair-url",
        default=DEFAULT_OPENAIR_URL,
        help="Source URL for canadian_airspace.air",
    )
    p.add_argument(
        "--source-dir",
        default=DEFAULT_SOURCE_DIR,
        help="Canonical source folder for downloaded/managed inputs.",
    )
    p.add_argument(
        "--openair-input",
        default="",
        help="Local .air input path for parse_dah_openair.py",
    )
    p.add_argument(
        "--download-openair",
        action="store_true",
        help="Download canadian_airspace.air from --openair-url before parsing",
    )
    p.add_argument(
        "--require-web-openair",
        action="store_true",
        help="Fail unless --download-openair is used so OpenAir source is freshly pulled.",
    )

    p.add_argument(
        "--dah-output",
        default="data/airspace/dah_gold_airspace.geojson",
        help="Output path for DAH Gold GeoJSON",
    )
    p.add_argument(
        "--dah-metadata-output",
        default="data/airspace/_derived/dah_gold_airspace.metadata.json",
        help="Output path for DAH metadata JSON",
    )
    p.add_argument(
        "--discover-latest-dah-url",
        action="store_true",
        help="Pass through to parse_dah_openair.py for metadata source_url/publication_date discovery",
    )
    p.add_argument(
        "--download-dah-pdf",
        action="store_true",
        help="Download the current DAH PDF into canonical _sources from discovered metadata source_url.",
    )
    p.add_argument(
        "--dah-pdf-url",
        default="",
        help="Optional DAH PDF URL override (used instead of discovered metadata source_url).",
    )
    p.add_argument(
        "--dah-pdf-input",
        default="",
        help="Optional local DAH PDF path for special zone extraction.",
    )
    p.add_argument(
        "--extract-dah-special-zones",
        action="store_true",
        help="Extract ADIZ/MOA zones from DAH PDF and merge into dah_gold_airspace.geojson.",
    )
    p.add_argument(
        "--update-dah-references",
        action="store_true",
        help="Update the study PDF, reference metadata and area index from the verified DAH.",
    )
    p.add_argument(
        "--dah-special-output",
        default="data/airspace/_derived/dah_special_zones.geojson",
        help="Output path for extracted DAH special zones GeoJSON.",
    )

    p.add_argument(
        "--airports-csv-url",
        default=DEFAULT_AIRPORTS_CSV_URL,
        help="Source URL for airports.csv (stored in canonical _sources directory).",
    )
    p.add_argument(
        "--download-airports-csv",
        action="store_true",
        help="Download airports.csv into canonical _sources before DAHminimap runtime use.",
    )

    p.add_argument(
        "--ca-asp-url",
        default="",
        help="Optional URL for ca_asp.geojson download from your chosen provider.",
    )
    p.add_argument(
        "--ca-apt-url",
        default="",
        help="Optional URL for ca_apt.geojson download from your chosen provider.",
    )
    p.add_argument(
        "--download-ca-sources",
        action="store_true",
        help="Download ca_asp.geojson and optional ca_apt.geojson from provided URLs before build.",
    )
    p.add_argument(
        "--require-web-ca-asp",
        action="store_true",
        help="Fail unless ca_asp.geojson is downloaded from --ca-asp-url in this run.",
    )
    p.add_argument(
        "--ca-asp-input",
        default="",
        help="Input path for build_canadian_airspace_geojson.py",
    )
    p.add_argument(
        "--ca-apt-output",
        default="",
        help="Local output path when --ca-apt-url is used",
    )
    p.add_argument(
        "--canadian-output",
        default="data/canadian_airspace.geojson",
        help="Output path for canadian_airspace.geojson",
    )
    p.add_argument(
        "--classes",
        default="B,C,D,E,F",
        help="Class allowlist for canadian_airspace build",
    )
    p.add_argument(
        "--max-lower-agl-ft",
        type=float,
        default=400.0,
        help="Lower AGL filter for canadian_airspace build",
    )
    p.add_argument(
        "--include-airways",
        action="store_true",
        help="Include airways in canadian_airspace build",
    )

    p.add_argument(
        "--sync-canadian-to-airspace-folder",
        action="store_true",
        help="Copy canadian output to data/airspace/canadian_airspace.geojson as a mirror",
    )

    return p.parse_args()


def download_to(url: str, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    req = Request(url, headers={"User-Agent": "Drone-SOP-Airspace-Refresh"})
    with urlopen(req, timeout=180) as resp:  # nosec: B310
        data = resp.read()
        last_modified = resp.headers.get("Last-Modified", "not supplied")
    out_path.write_bytes(data)
    parts = urlsplit(url)
    safe_url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    print(f"Downloaded {safe_url} -> {out_path} (Last-Modified: {last_modified})")


def run_cmd(args: list[str]) -> None:
    print("Running:", " ".join(args))
    subprocess.run(args, check=True)


def border_source_fingerprint(feature: dict[str, Any]) -> str:
    props = feature["properties"]
    source = {
        "geometry": feature["geometry"],
        "name": props["name"],
        "section": props["section"],
        "class": props["class"],
        "lower": props["lower"],
        "upper": props["upper"],
    }
    data = json.dumps(source, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def apply_border_approximations(main_geojson: Path, approximations_path: Path) -> int:
    main: dict[str, Any] = json.loads(main_geojson.read_text(encoding="utf-8"))
    approximations: dict[str, Any] = json.loads(approximations_path.read_text(encoding="utf-8"))
    if main.get("type") != "FeatureCollection" or approximations.get("type") != "FeatureCollection":
        raise ValueError("Airspace and border approximations must be GeoJSON feature collections.")
    features: list[dict[str, Any]] = main["features"]
    overrides: list[dict[str, Any]] = approximations["features"]
    expected_names: object = approximations["metadata"]["expected_names"]
    if not isinstance(expected_names, list):
        raise ValueError("Border approximations must list their expected feature names.")
    names = cast(list[object], expected_names)
    if not names or any(not isinstance(name, str) or not name for name in names) or len(names) != len(set(names)):
        raise ValueError("Border approximations must list their expected feature names.")
    if not overrides:
        raise ValueError("The reviewed border approximation collection is empty.")
    replacements: list[tuple[dict[str, Any], dict[str, Any]]] = []
    seen: set[str] = set()
    for override in overrides:
        properties = override["properties"]
        name: str = properties["name"]
        if name in seen:
            raise ValueError(f"Duplicate border approximation: {name}")
        seen.add(name)
        matches = [f for f in features if f["properties"].get("name") == name]
        if len(matches) != 1:
            raise ValueError(f"Expected one OpenAir feature for {name}; found {len(matches)}.")
        if border_source_fingerprint(matches[0]) != properties["openair_sha256"]:
            raise ValueError(f"OpenAir boundary or limits changed for {name}; review its approximation.")
        geometry = override["geometry"]
        if geometry.get("type") not in ("Polygon", "MultiPolygon") or not geometry.get("coordinates"):
            raise ValueError(f"Invalid reviewed border approximation for {name}.")
        replacements.append((matches[0], geometry))

    if seen != set(names):
        raise ValueError("Border approximation features do not match the expected names.")
    for feature, geometry in replacements:
        feature["geometry"] = geometry
        feature["properties"]["boundary_approximation"] = True
        feature["properties"]["geometry_source"] = (
            "OpenAir and OpenAIP union; approximate and not authoritative."
        )
    main["metadata"]["border_approximation_count"] = len(replacements)
    main["metadata"]["border_approximation_note"] = (
        "Three reviewed approximations combine OpenAir with 2023 OpenAIP geometry; "
        "they may overstate or omit actual airspace."
    )
    main_geojson.write_text(json.dumps(main, indent=2), encoding="utf-8")
    return len(replacements)


def build_dah_output(
    root: Path, openair_input: Path, dah_output: Path, dah_meta: Path, discover: bool
) -> None:
    with tempfile.TemporaryDirectory(prefix="drone-sop-airspace-") as directory:
        staged_output = Path(directory) / "dah_gold_airspace.geojson"
        staged_meta = Path(directory) / "dah_gold_airspace.metadata.json"
        cmd = [
            sys.executable,
            str(root / "scripts" / "parse_dah_openair.py"),
            "--input", str(openair_input),
            "--output", str(staged_output),
            "--metadata-output", str(staged_meta),
        ]
        if discover:
            cmd.append("--discover-latest-dah-url")
        run_cmd(cmd)
        count = apply_border_approximations(staged_output, root / DEFAULT_BORDER_APPROXIMATIONS)
        metadata = json.loads(staged_output.read_text(encoding="utf-8"))["metadata"]
        staged_meta.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        dah_output.parent.mkdir(parents=True, exist_ok=True)
        dah_meta.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(staged_output, dah_output)
        shutil.copyfile(staged_meta, dah_meta)
        print(f"Applied {count} reviewed border approximations.")


def merge_special_zones(main_geojson: Path, special_geojson: Path) -> int:
    if not main_geojson.exists() or not special_geojson.exists():
        raise FileNotFoundError("Cannot merge missing airspace or special-zone GeoJSON.")

    main: dict[str, Any] = json.loads(main_geojson.read_text(encoding="utf-8"))
    special: dict[str, Any] = json.loads(special_geojson.read_text(encoding="utf-8"))

    main_features: list[dict[str, Any]] = list(main.get("features", []))
    special_features: list[dict[str, Any]] = list(special.get("features", []))

    existing_ids: set[str] = set()
    for ft in main_features:
        props: dict[str, Any] = ft.get("properties", {})
        fid = str(props.get("id") or "").strip()
        if fid:
            existing_ids.add(fid)

    added = 0
    for ft in special_features:
        props = ft.get("properties", {})
        fid = str(props.get("id") or "").strip()
        if fid and fid in existing_ids:
            continue
        main_features.append(ft)
        if fid:
            existing_ids.add(fid)
        added += 1

    main["features"] = main_features
    meta: dict[str, Any] = main["metadata"]
    meta["feature_count"] = len(main_features)
    meta["special_zone_feature_count"] = len(special_features)
    main["metadata"] = meta

    main_geojson.write_text(json.dumps(main, indent=2), encoding="utf-8")
    return added


def validate_dah_pdf(pdf_path: Path, publication_date: str, issue: str) -> None:
    from pypdf import PdfReader

    text = PdfReader(pdf_path).pages[0].extract_text() or ""
    effective = datetime.strptime(publication_date, "%Y%m%d").strftime("%d %B %Y").upper()
    if not re.search(rf"EFFECTIVE\s+0901Z\s+{re.escape(effective)}\b", text, re.IGNORECASE):
        raise ValueError(f"DAH PDF cover does not match effective date {effective}: {pdf_path}")
    if not issue or not re.search(rf"ISSUE\s+NO\s+{re.escape(issue)}\b", text, re.IGNORECASE):
        raise ValueError(f"DAH PDF issue does not match OpenAir issue {issue!r}: {pdf_path}")


def update_dah_references(root: Path, pdf_path: Path, url: str, publication_date: str) -> None:
    docs = root / "Advanced_RPAS_Study" / "docs"
    local_pdf = docs / "NAVCANADA_DAH_current.pdf"
    shutil.copyfile(pdf_path, local_pdf)
    effective = datetime.strptime(publication_date, "%Y%m%d").date().isoformat()
    run_cmd([
        sys.executable, str(docs / "extract_dah_index.py"),
        "--pdf", str(local_pdf),
        "--output", str(docs / "DAH_area_index.json"),
        "--source-url", url,
        "--effective-date", effective,
    ])
    references_path = root / "Advanced_RPAS_Study" / "data" / "references.json"
    references = json.loads(references_path.read_text(encoding="utf-8"))
    matches = [ref for ref in references if ref.get("id") == "ref-navcanada-dah"]
    if len(matches) != 1:
        raise ValueError(f"Expected one DAH study reference, found {len(matches)}.")
    reference = matches[0]
    reference["pdfUrl"] = url
    reference["localCopy"] = f"docs/{local_pdf.name}"
    reference["notes"] = f"Local copy and area index are from the issue effective {effective}."
    reference["lastVerified"] = datetime.now(UTC).date().isoformat()
    references_path.write_text(json.dumps(references, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Updated DAH study references for {effective}.")


def main() -> None:
    args = parse_args()
    if args.skip_dah and args.update_dah_references:
        raise SystemExit("--update-dah-references cannot be combined with --skip-dah.")
    root = Path(__file__).resolve().parents[1]
    source_dir = root / args.source_dir
    source_dir.mkdir(parents=True, exist_ok=True)

    openair_input = root / args.openair_input if args.openair_input else source_dir / "canadian_airspace.air"
    dah_output = root / args.dah_output
    dah_meta = root / args.dah_metadata_output
    dah_special_output = root / args.dah_special_output

    ca_asp_input = root / args.ca_asp_input if args.ca_asp_input else source_dir / "ca_asp.geojson"
    canadian_output = root / args.canadian_output
    ca_apt_output = root / args.ca_apt_output if args.ca_apt_output else source_dir / "ca_apt.geojson"
    airports_csv_output = source_dir / "airports.csv"
    dah_pdf_path: Path | None = None
    dah_pdf_url = ""
    publication_date = ""

    if args.require_web_openair and not args.download_openair and not args.skip_dah:
        raise SystemExit("--require-web-openair requires --download-openair.")

    if args.require_web_ca_asp and not args.download_ca_sources and not args.skip_canadian:
        raise SystemExit("--require-web-ca-asp requires --download-ca-sources.")

    if args.download_openair and not args.skip_dah:
        download_to(args.openair_url, openair_input)

    downloaded_ca_asp = False
    if args.download_ca_sources and not args.skip_canadian:
        if not args.ca_asp_url:
            raise SystemExit("--download-ca-sources requires --ca-asp-url.")
        download_to(args.ca_asp_url, ca_asp_input)
        downloaded_ca_asp = True

    if args.download_ca_sources and args.ca_apt_url:
        download_to(args.ca_apt_url, ca_apt_output)

    if args.download_airports_csv:
        download_to(args.airports_csv_url, airports_csv_output)

    if not args.skip_dah:
        if not openair_input.exists():
            raise SystemExit(f"Missing OpenAir input: {openair_input}")

        build_dah_output(root, openair_input, dah_output, dah_meta, args.discover_latest_dah_url)

        dah_pdf_path = root / args.dah_pdf_input if args.dah_pdf_input else None
        dah_pdf_url = args.dah_pdf_url.strip()

        meta_obj = json.loads(dah_meta.read_text(encoding="utf-8"))
        publication_date = str(meta_obj.get("publication_date") or "").strip()
        discovered_url = str(meta_obj.get("source_url") or "").strip()
        if not dah_pdf_url:
            dah_pdf_url = discovered_url
        if args.update_dah_references and (not discovered_url or dah_pdf_url != discovered_url):
            raise SystemExit("Updating references requires the discovered current DAH URL.")

        if args.download_dah_pdf:
            if not dah_pdf_url:
                raise SystemExit("--download-dah-pdf requested but no DAH PDF URL is available.")
            pdf_name = f"dah{publication_date}.pdf" if publication_date else "dah_latest.pdf"
            download_path: Path = source_dir / pdf_name
            download_to(dah_pdf_url, download_path)
            dah_pdf_path = download_path

        if args.extract_dah_special_zones or args.update_dah_references:
            if dah_pdf_path is None:
                if publication_date:
                    candidate = source_dir / f"dah{publication_date}.pdf"
                    if candidate.exists():
                        dah_pdf_path = candidate
            if dah_pdf_path is None or not dah_pdf_path.exists():
                raise SystemExit(
                    "DAH special zone extraction requested but no DAH PDF is available. "
                    "Use --download-dah-pdf or provide --dah-pdf-input."
                )

            if not publication_date:
                raise SystemExit("DAH PDF validation requires a discovered effective date.")
            validate_dah_pdf(dah_pdf_path, publication_date, str(meta_obj.get("issue") or ""))

        if args.extract_dah_special_zones:
            extract_cmd = [
                sys.executable,
                str(root / "scripts" / "extract_dah_special_zones.py"),
                "--pdf",
                str(dah_pdf_path),
                "--output",
                str(dah_special_output),
            ]
            run_cmd(extract_cmd)

            added = merge_special_zones(dah_output, dah_special_output)
            print(f"Merged {added} DAH special zone feature(s) into {dah_output}")
            merged = json.loads(dah_output.read_text(encoding="utf-8"))
            dah_meta.write_text(json.dumps(merged["metadata"], indent=2) + "\n", encoding="utf-8")

    if not args.skip_canadian:
        if args.require_web_ca_asp and not downloaded_ca_asp:
            raise SystemExit("Web ca_asp download was required but not completed.")

        if not ca_asp_input.exists():
            raise SystemExit(
                "Missing canonical source input: "
                f"{ca_asp_input}. Download/update this file (use --ca-asp-url) and rerun."
            )

        canadian_cmd: list[str] = [
            sys.executable,
            str(root / "scripts" / "build_canadian_airspace_geojson.py"),
            "--input",
            str(ca_asp_input),
            "--output",
            str(canadian_output),
            "--classes",
            args.classes,
            "--max-lower-agl-ft",
            str(args.max_lower_agl_ft),
        ]
        if args.include_airways:
            canadian_cmd.append("--include-airways")
        run_cmd(canadian_cmd)

        if args.sync_canadian_to_airspace_folder:
            mirror = root / "data" / "airspace" / "canadian_airspace.geojson"
            mirror.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(canadian_output, mirror)
            print(f"Mirrored {canadian_output} -> {mirror}")

    if not args.skip_dah and args.update_dah_references:
        if dah_pdf_path is None:
            raise SystemExit("Cannot update references without a DAH PDF.")
        update_dah_references(root, dah_pdf_path, dah_pdf_url, publication_date)

    print("Refresh complete.")


if __name__ == "__main__":
    main()
