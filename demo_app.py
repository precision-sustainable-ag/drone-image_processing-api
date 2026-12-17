"""Read-only Atlas OOD demo and bounded sandbox catalog (not production API)."""
import hashlib
import json
import hmac
import os
import re
import secrets
import time
from collections import OrderedDict
from threading import Lock
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import (HTTPRedirectHandler, ProxyHandler, Request,
                            build_opener)
from uuid import UUID

import certifi
from flask import Flask, Response, jsonify, redirect, request, send_file
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from frontend import register_frontend_routes
from mission_discovery import matches_discovery, parse_discovery
from plot_analysis import (MAX_BODY, InvalidGrid, UnavailableRaster,
                           analyze_plots, parse_grid, parse_plot_features, resolve_analysis_paths)
from plot_export import export_plot_images
from publication_readiness import PublicationNotReady, validate_publication
from rasterio.errors import RasterioError

FIELD = "publication.products.orthophoto"
TILE_RENDER_VERSION = "rgb-png-256-webmercator-bilinear-v1"
MAX_TILE_VALIDATORS = 4096
MAX_SANDBOX_FLIGHTS = 16
SOURCE = "odm/code/odm_orthophoto/odm_orthophoto.tif"
HEX = re.compile(r"[0-9a-f]{64}")
TEXT_FIELDS = ("research_station", "camera_make", "camera_model",
               "file_type", "comments", "pilot_name", "cloudiness",
               "display_name")


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def digest(value):
    return isinstance(value, str) and HEX.fullmatch(value) is not None


def resolve_product(row, root):
    """Fail closed on unsupported or inconsistent publication descriptors."""
    try:
        product = row["publication"]["products"]["orthophoto"]
        source = product["source"]
        org, flight = row["organization_id"], row["flight_id"]
        if not canonical_uuid(org) or not canonical_uuid(flight):
            return None
        if (type(product["schema_version"]) is not int or
                product["schema_version"] != 1 or
                type(product["policy_version"]) is not int or
                product["policy_version"] != 1 or product["format"] != "cog" or
                not digest(source["sha256"]) or not digest(product["sha256"]) or
                source["relative_path"] != SOURCE or
                row["artifacts"]["orthophoto"] != SOURCE or
                not isinstance(product["size_bytes"], int) or
                isinstance(product["size_bytes"], bool) or
                product["size_bytes"] <= 0 or
                not isinstance(product["validated_at"], datetime) or
                not isinstance(product["published_at"], datetime)):
            return None
        path = ("publication/orthophoto/v1/" + source["sha256"] +
                "/odm_orthophoto_cog.tif")
        if product["relative_path"] != path:
            return None
        file = root / "site-id" / org / "flights" / flight / path
        if (file.resolve(strict=True) != file or not file.is_file() or
                file.stat().st_size != product["size_bytes"]):
            return None
        return {"organization_id": org, "flight_id": flight, "artifact": path}
    except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError):
        return None


def flight_scope():
    """Read only trusted operator configuration; never derive scope from HTTP.

    The legacy demo remains unchanged by default. The opt-in sandbox mode
    requires distinct credentials, including any optional invitations.
    """
    raw = os.environ.get("VIEWER_SANDBOX_FLIGHT_JOBS")
    if raw is None:
        if any(os.environ.get(key) for key in (
                "VIEWER_SANDBOX_INVITE_TOKEN", "VIEWER_SANDBOX_INVITE_EXPIRY")):
            raise ValueError("Invalid or mixed demo configuration")
        return False, {os.environ["VIEWER_DEMO_FLIGHT_ID"]:
                       os.environ["VIEWER_DEMO_SLURM_JOB_ID"]}

    def unique_mapping(pairs):
        mapping = {}
        for key, value in pairs:
            if key in mapping:
                raise ValueError("Duplicate sandbox flight ID")
            mapping[key] = value
        return mapping

    if len(raw) > 4096 or any(os.environ.get(key) for key in (
            "VIEWER_DEMO_FLIGHT_ID", "VIEWER_DEMO_SLURM_JOB_ID",
            "VIEWER_DEMO_PASSWORD", "VIEWER_DEMO_INVITE_TOKEN",
            "VIEWER_DEMO_INVITE_EXPIRY")):
        raise ValueError("Invalid or mixed sandbox configuration")
    scope = json.loads(raw, object_pairs_hook=unique_mapping)
    if not isinstance(scope, dict) or not 1 <= len(scope) <= MAX_SANDBOX_FLIGHTS:
        raise ValueError("Expected a bounded sandbox flight mapping")
    return True, scope


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def create_app():
    from config import config

    org = os.environ["VIEWER_DEMO_ORGANIZATION_ID"]
    strict, scope = flight_scope()
    token = os.environ["TILER_SERVICE_TOKEN"]
    password = os.environ["VIEWER_SANDBOX_PASSWORD" if strict else "VIEWER_DEMO_PASSWORD"]
    if not re.fullmatch(r"[0-9a-f]{32,64}", password):
        raise ValueError("Invalid demo access password")
    invite_prefix = "VIEWER_SANDBOX" if strict else "VIEWER_DEMO"
    invite = os.environ.get(f"{invite_prefix}_INVITE_TOKEN", "")
    invite_expiry_raw = os.environ.get(f"{invite_prefix}_INVITE_EXPIRY", "")
    if invite or invite_expiry_raw:
        if not digest(invite) or not re.fullmatch(r"[0-9]{1,12}", invite_expiry_raw):
            raise ValueError("Invalid demo invitation configuration")
    invite_expiry = int(invite_expiry_raw or "0")
    tiler = os.environ["TILER_INTERNAL_URL"].rstrip("/")
    root = Path(config["storage_path"]).resolve(strict=True)
    db = config["database_details"]
    parsed = urlsplit(tiler)
    if (not canonical_uuid(org) or not digest(token) or
            any(not canonical_uuid(flight) or not isinstance(job, str) or
                not re.fullmatch(r"[0-9]+", job) for flight, job in scope.items()) or
            parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or
            parsed.netloc != f"127.0.0.1:{parsed.port}" or
            not parsed.port or parsed.path or parsed.query or parsed.fragment or
            db["database"] != "drone-pilot-atlas-sandbox" or
            db["collection"] != "flight-information" or
            not (root / "site-id").is_dir()):
        raise ValueError("Invalid Atlas demonstration configuration")

    app = Flask(__name__, static_folder=None)
    client = MongoClient(db["connection_string"], tls=True,
                         tlsCAFile=certifi.where(), serverSelectionTimeoutMS=5000,
                         connectTimeoutMS=5000, socketTimeoutMS=5000)
    collection = client[db["database"]][db["collection"]]
    opener = build_opener(ProxyHandler({}), NoRedirect())
    # Keep validators, not PNGs. One worker, shared by its request threads.
    tile_validators = OrderedDict()
    validator_lock = Lock()
    analysis_lock = Lock()
    def in_scope(flight_id):
        return isinstance(flight_id, str) and flight_id in scope

    def lookup(flight_id):
        if not in_scope(flight_id):
            return None, None
        job = scope[flight_id]
        identity = {"organization_id": org, "flight_id": flight_id}
        if not strict:
            # Preserve the v5 demonstration query and legacy descriptor.
            identity.update({"status": "processed", "processing.slurm_job_id": job,
                             "stages.odm.state": "succeeded",
                             "stages.ortho_intel.state": "succeeded"})
        # In strict mode reject ambiguous records even if only one is ready.
        rows = list(collection.find(identity, {"_id": 0}).limit(2))
        if len(rows) != 1:
            return None, None
        row = rows[0]
        if not strict:
            return row, resolve_product(row, root)
        if (row.get("organization_id") != org or row.get("flight_id") != flight_id
                or not isinstance(row.get("processing"), dict)
                or row["processing"].get("slurm_job_id") != job):
            return None, None
        try:
            return row, validate_publication(row, root)
        except PublicationNotReady:
            return None, None

    # One worker serves this restricted demo. A new worker/allocation
    # invalidates previous browser sessions; never reuse the tiler token.
    browser_token = secrets.token_hex(32)
    invite_browser_token = secrets.token_hex(32)
    cookie_name = "ddv_atlas_demo"

    def login_form(failed=False):
        message = "<p role='alert'>Invalid username or password.</p>" if failed else ""
        html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Drone Data Viewer — Atlas demo</title></head>
<body style="font-family:system-ui,sans-serif;max-width:28rem;margin:4rem auto;padding:1rem">
<h1>Drone Data Viewer</h1><p>Atlas read-only demonstration</p>""" + message + """
<form method="post" action="./login">
<p><label>Username<br><input name="username" autocomplete="username" value="viewer" required></label></p>
<p><label>Password<br><input name="password" type="password" autocomplete="current-password" required></label></p>
<button type="submit">Sign in</button></form></body></html>"""
        response = Response(html, status=401 if failed else 200, mimetype="text/html")
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        return response

    @app.before_request
    def require_demo_access():
        if request.endpoint in ("demo_login", "demo_invite"):
            return None
        supplied = request.cookies.get(cookie_name, "")
        if hmac.compare_digest(supplied.encode(), browser_token.encode()):
            return None
        if (invite and time.time() < invite_expiry and
                hmac.compare_digest(supplied.encode(), invite_browser_token.encode())):
            return None
        if request.path == "/" and request.method == "GET":
            return login_form()
        return jsonify(error="Demo authentication required"), 401

    @app.post("/login")
    def demo_login():
        if request.content_length is None or request.content_length > 4096:
            return jsonify(error="Invalid login request"), 400
        if (request.form.get("username") != "viewer" or
                not hmac.compare_digest(request.form.get("password", "").encode(), password.encode())):
            return login_form(failed=True)
        return signed_in(browser_token, 8 * 3600)

    def signed_in(session_token, max_age):
        response = redirect("./", code=303)
        # Omit Path deliberately. The browser derives the cookie path from
        # the external /rnode/<host>/<port>/login URL, not the stripped
        # Flask route. Never set a domain-wide cookie or send it over HTTP.
        response.set_cookie(cookie_name, session_token, max_age=max_age,
                            secure=True, httponly=True, samesite="Strict",
                            path=None)
        return response

    @app.route("/invite", methods=["GET", "POST"])
    def demo_invite():
        if not invite or time.time() >= invite_expiry or request.args:
            return jsonify(error="Invitation unavailable"), 404
        if request.method == "POST":
            if request.content_length is None or request.content_length > 4096:
                return jsonify(error="Invalid invitation request"), 400
            supplied = request.form.get("token", "")
            if not digest(supplied) or not hmac.compare_digest(supplied, invite):
                return jsonify(error="Invalid invitation"), 401
            remaining = int(invite_expiry - time.time())
            if remaining <= 0:
                return jsonify(error="Invitation unavailable"), 404
            return signed_in(invite_browser_token, remaining)

        # A URL fragment is not transmitted in the HTTP request. Remove it
        # before posting the credential in a same-origin form; no external
        # resources or URL query parameters are needed.
        nonce = secrets.token_hex(16)
        html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Drone Data Viewer invitation</title></head>
<body><p id="message">Opening Drone Data Viewer...</p>
<form id="invite" method="post" action="./invite">
<input type="hidden" name="token" id="token"></form>
<noscript>JavaScript is required to open this invitation.</noscript>
<script nonce="INVITE_NONCE">
const token = location.hash.slice(1);
history.replaceState(null, "", location.pathname);
if (/^[0-9a-f]{64}$/.test(token)) {
    document.getElementById("token").value = token;
    document.getElementById("invite").submit();
} else {
    document.getElementById("message").textContent =
        "Invitation missing. Sign in to SCINet first, then reopen the original link.";
}
</script></body></html>""".replace("INVITE_NONCE", nonce)
        response = Response(html, mimetype="text/html")
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'nonce-" + nonce +
            "'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.errorhandler(PyMongoError)
    def database_error(_exc):
        return jsonify(error="Flight catalog unavailable"), 503

    @app.after_request
    def no_cache(response):
        if request.endpoint == "demo_invite":
            response.headers["Referrer-Policy"] = "no-referrer"
        if (request.endpoint == "tile" and response.status_code in (200, 304)
                and response.get_etag()[0] is not None):
            response.headers["Cache-Control"] = "private, max-age=0, must-revalidate"
            response.vary.add("Cookie")
        else:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/ping")
    def ping():
        return jsonify(status="healthy", mode="atlas-sandbox" if strict else "atlas-demo")

    @app.route("/flight-list", methods=["GET", "POST"])
    def flight_list():
        selection = None
        if request.method == "POST":
            if (request.args or request.content_length is None or
                    request.content_length > 4096 or not request.is_json):
                return jsonify(error="Invalid discovery request"), 400
            try:
                selection = parse_discovery(request.get_json(silent=True))
            except ValueError:
                return jsonify(error="Invalid discovery request"), 400
        flights = {}
        for flight_id in scope:
            row, reference = lookup(flight_id)
            if not reference or (selection is not None and
                                 not matches_discovery(row, selection)):
                continue
            if not isinstance(row.get("mission_start_time"), datetime):
                continue
            flights[flight_id] = flight_details(row)
        return jsonify(flights=flights)

    def flight_details(row):
        timestamp = row.get("mission_start_time")
        details = {key: row.get(key) if isinstance(row.get(key), str) else ""
                   for key in TEXT_FIELDS}
        details["comments"] = details["comments"][:256]
        details.update(flight_id=row["flight_id"], mission_start_time=str(timestamp),
                       view_only=True)
        return details

    @app.post("/set-grid")
    def set_grid():
        if (request.args or request.content_length is None or
                request.content_length > MAX_BODY or not request.is_json):
            return jsonify(error="Invalid grid request"), 400
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Invalid grid request"), 400
        flight_id = body.get("flight_id")
        if not in_scope(flight_id):
            return jsonify(error="Not available"), 404
        try:
            features, study = parse_grid(body)
        except InvalidGrid as exc:
            return jsonify(error=str(exc)), 400
        row, reference = lookup(flight_id)
        if not reference or not isinstance(row.get("mission_start_time"), datetime):
            return jsonify(error="Not available"), 404
        if not analysis_lock.acquire(blocking=False):
            return jsonify(error="Analysis busy; retry shortly"), 429
        try:
            paths = resolve_analysis_paths(row, root)
            result, provenance = analyze_plots(paths, features,
                row["publication"]["products"]["orthophoto"]["source"]["sha256"])
            return jsonify(status="success", flight_details=flight_details(row),
                           features=result, field_features=study,
                           grid_id="feature not added", analysis=provenance)
        except InvalidGrid as exc:
            return jsonify(error=str(exc)), 400
        except (UnavailableRaster, RasterioError, OSError):
            return jsonify(error="Analysis rasters unavailable or incompatible"), 422
        finally:
            analysis_lock.release()

    @app.post("/export-images")
    def export_images():
        if (request.args or request.content_length is None or
                request.content_length > MAX_BODY or not request.is_json):
            return jsonify(error="Invalid export request"), 400
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or set(body) != {"flight_id", "features"}:
            return jsonify(error="Invalid export request"), 400
        flight_id = body["flight_id"]
        if not in_scope(flight_id):
            return jsonify(error="Not available"), 404
        try:
            features = parse_plot_features({"type": "FeatureCollection",
                                            "features": body["features"]})
        except InvalidGrid as exc:
            return jsonify(error=str(exc)), 400
        row, reference = lookup(flight_id)
        if not reference:
            return jsonify(error="Not available"), 404
        if not analysis_lock.acquire(blocking=False):
            return jsonify(error="Analysis or export busy; retry shortly"), 429
        archive = None
        try:
            path = (root / "site-id" / reference["organization_id"] /
                    "flights" / reference["flight_id"] / reference["artifact"])
            archive = export_plot_images(path, features)
            response = send_file(archive, mimetype="application/zip",
                                 as_attachment=True, download_name="plot_images.zip",
                                 conditional=False, max_age=0)
            return response
        except InvalidGrid as exc:
            if archive is not None:
                archive.close()
            return jsonify(error=str(exc)), 400
        except (UnavailableRaster, RasterioError, OSError):
            if archive is not None:
                archive.close()
            return jsonify(error="Plot image export unavailable"), 422
        finally:
            analysis_lock.release()

    def proxy(flight_id, endpoint, mime, limit):
        if not in_scope(flight_id) or request.args:
            return jsonify(error="Not available"), 404
        row, reference = lookup(flight_id)
        if not reference:
            return jsonify(error="Not available"), 404

        cache_key = None
        if mime == "image/png":
            product = row["publication"]["products"]["orthophoto"]
            cache_key = (
                TILE_RENDER_VERSION, reference["organization_id"],
                reference["flight_id"], reference["artifact"],
                product["sha256"], product["policy_version"], endpoint,
            )
            # The publication contract requires immutable artifacts. Scope
            # validators to a previously successful render, so an unknown
            # or out-of-coverage tile cannot produce a speculative 304.
            with validator_lock:
                known = tile_validators.get(cache_key)
                if known is not None:
                    tile_validators.move_to_end(cache_key)
            if known is not None and request.if_none_match.contains_weak(known):
                response = Response(status=304)
                response.set_etag(known, weak=True)
                return response

        req = Request(tiler + endpoint + "?" + urlencode(reference),
                      headers={"Authorization": "Bearer " + token})
        try:
            with opener.open(req, timeout=15) as upstream:
                if upstream.status != 200 or upstream.headers.get_content_type() != mime:
                    return jsonify(error="Raster service unavailable"), 502
                body = upstream.read(limit + 1)
                if len(body) > limit:
                    return jsonify(error="Raster response too large"), 502
                if mime == "application/json":
                    meta = json.loads(body)
                    keys = ("geographic_bounds", "minzoom", "maxzoom",
                            "crs", "width", "height", "band_count")
                    return jsonify({key: meta[key] for key in keys})
                if not body.startswith(b"\x89PNG\r\n\x1a\n"):
                    return jsonify(error="Invalid raster response"), 502
                # Include the actual rendered bytes and publication/render
                # identity. A changed representation gets a new validator.
                etag = hashlib.sha256(
                    json.dumps(cache_key, separators=(",", ":")).encode("utf-8")
                    + b"\x00" + body
                ).hexdigest()
                with validator_lock:
                    tile_validators[cache_key] = etag
                    tile_validators.move_to_end(cache_key)
                    while len(tile_validators) > MAX_TILE_VALIDATORS:
                        tile_validators.popitem(last=False)
                if request.if_none_match.contains_weak(etag):
                    response = Response(status=304)
                else:
                    response = Response(body, mimetype=mime)
                response.set_etag(etag, weak=True)
                return response
        except HTTPError as exc:
            code = exc.code
            exc.close()
            return jsonify(error="Raster unavailable"), code if code in (400, 404, 422) else 502
        except (URLError, OSError, ValueError, KeyError, TypeError):
            return jsonify(error="Raster service unavailable"), 502

    @app.get("/tiler/flights/<flight_id>/orthophoto/metadata")
    def metadata(flight_id):
        return proxy(flight_id, "/metadata", "application/json", 65536)

    @app.get("/tiler/flights/<flight_id>/orthophoto/tiles/<int:z>/<int:x>/<int:y>.png")
    def tile(flight_id, z, x, y):
        if not 0 <= z <= 30 or not (0 <= x < 2**z and 0 <= y < 2**z):
            return jsonify(error="Invalid tile coordinates"), 400
        return proxy(flight_id, f"/tiles/{z}/{x}/{y}.png", "image/png", 1048576)

    register_frontend_routes(app, config["frontend_dir"])
    return app
