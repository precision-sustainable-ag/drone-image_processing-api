"""Validate App 1's canonical RGB publication v1 without opening raster data.

This is a readiness check, not authorization or cryptographic verification.
Callers must independently authorize the row and the operation. Files may
change after inspection; the producer's immutable-artifact policy remains
essential. Legacy demo descriptors are intentionally not accepted here.
"""
import math
import re
import stat
from datetime import datetime
from pathlib import Path
from uuid import UUID

SOURCE = "odm/code/odm_orthophoto/odm_orthophoto.tif"
INDICES = {"gli": "odm/veg_indices/gli_image.tif",
           "vari": "odm/veg_indices/vari_image.tif"}
HEX = re.compile(r"[0-9a-f]{64}")
DECIMAL = re.compile(r"[0-9]+")


class PublicationNotReady(ValueError):
    """An absent, unsupported, inconsistent, or changed publication."""


def require(condition, reason):
    if not condition:
        raise PublicationNotReady(reason)


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        return False


def positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def version_one(value):
    return positive_int(value) and value == 1


def digest(value):
    return isinstance(value, str) and HEX.fullmatch(value) is not None


def decimal(value):
    return isinstance(value, str) and DECIMAL.fullmatch(value) is not None


def spatial_valid(spatial):
    bounds = spatial["bounds_wgs84"]
    overviews = spatial["overviews"]
    width, height = spatial["width"], spatial["height"]
    return (
        isinstance(spatial["crs"], str) and bool(spatial["crs"])
        and positive_int(width) and positive_int(height)
        and isinstance(bounds, list) and len(bounds) == 4
        and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(v) for v in bounds)
        and isinstance(overviews, list)
        and all(positive_int(v) for v in overviews)
        and (max(width, height) <= 512 or bool(overviews))
    )


def file_signature(path):
    require(path.resolve(strict=True) == path, "noncanonical artifact path")
    info = path.stat()
    require(stat.S_ISREG(info.st_mode), "artifact is not a regular file")
    return {"size_bytes": info.st_size,
            "mtime_ns": str(info.st_mtime_ns),
            "ctime_ns": str(info.st_ctime_ns)}


def validate_publication(row, root):
    """Return the canonical tiler descriptor or raise PublicationNotReady.

    root is the trusted storage root. row is an already authorized MongoDB
    record, including identity, processing, artifacts, and publication fields.
    No database queries, raster reads, or writes are performed. Reasons are
    intended for internal diagnostics, not unfiltered client responses.
    """
    try:
        org, flight = row["organization_id"], row["flight_id"]
        require(canonical_uuid(org) and canonical_uuid(flight),
                "noncanonical flight identity")
        job = row["processing"]["slurm_job_id"]
        require(decimal(job), "invalid processing job")
        require(row["status"] == "processed"
                and row["stages"]["odm"]["state"] == "succeeded"
                and row["stages"]["ortho_intel"]["state"] == "succeeded",
                "processing incomplete")

        publication = row["publication"]
        require(version_one(publication["schema_version"])
                and publication["state"] == "ready"
                and publication["slurm_job_id"] == job
                and isinstance(publication["ready_at"], datetime),
                "publication envelope not ready for current attempt")

        artifacts = row["artifacts"]
        require(artifacts["orthophoto"] == SOURCE
                and artifacts["vegetation_indices"] == INDICES,
                "noncanonical scientific artifacts")
        product = publication["products"]["orthophoto"]
        source = product["source"]
        require(version_one(product["schema_version"])
                and version_one(product["policy_version"])
                and product["format"] == "cog"
                and digest(product["sha256"]) and digest(source["sha256"])
                and source["relative_path"] == SOURCE
                and positive_int(source["size_bytes"])
                and decimal(source["mtime_ns"])
                and positive_int(product["size_bytes"])
                and isinstance(product["validated_at"], datetime)
                and isinstance(product["published_at"], datetime),
                "invalid orthophoto descriptor")
        require(spatial_valid(product["spatial"]), "invalid spatial metadata")
        path = ("publication/orthophoto/v1/" + source["sha256"]
                + "/odm_orthophoto_cog.tif")
        require(product["relative_path"] == path, "noncanonical COG path")

        paths = {"orthophoto": SOURCE, **INDICES, "cog": path}
        signatures = publication["validation_signatures"]
        require(isinstance(signatures, dict) and signatures.keys() == paths.keys(),
                "incomplete validation signatures")
        for key in paths:
            recorded = signatures[key]
            require(isinstance(recorded, dict)
                    and recorded.keys() == {"size_bytes", "mtime_ns", "ctime_ns"}
                    and positive_int(recorded["size_bytes"])
                    and decimal(recorded["mtime_ns"])
                    and decimal(recorded["ctime_ns"]),
                    "invalid validation signature: " + key)
        require(signatures["orthophoto"]["size_bytes"] == source["size_bytes"]
                and signatures["orthophoto"]["mtime_ns"] == source["mtime_ns"]
                and signatures["cog"]["size_bytes"] == product["size_bytes"],
                "descriptor and signatures disagree")

        root = Path(root).resolve(strict=True)
        flight_root = root / "site-id" / org / "flights" / flight
        for key, relative in paths.items():
            require(file_signature(flight_root / relative) == signatures[key],
                    "artifact signature changed: " + key)
        return {"organization_id": org, "flight_id": flight, "artifact": path}
    except PublicationNotReady:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, OSError,
            RuntimeError, OverflowError) as exc:
        raise PublicationNotReady("missing or invalid publication data or file") from exc
