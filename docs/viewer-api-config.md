# Viewer API configuration contract

The processing API uses a base YAML configuration, an optional
environment-specific YAML overlay, and runtime environment variables.
Later layers override earlier layers, including nested database settings.
The configuration is loaded at startup; restart the service after changes.

| Variable | Meaning |
| --- | --- |
| `ENVIRONMENT` | Overlay name (default `dev`); e.g. `sandbox` |
| `APP_CONFIG_DIR` | Directory containing required `config.yml` and optional `<environment>.config.yml`; defaults to the repository's config directory |
| `APP_FRONTEND_DIR` | Trusted compiled Vite build directory; defaults to the sibling frontend checkout's build directory |
| `APP_STORAGE_DIR` | Flight storage root; overrides the YAML path directly |
| `APP_LOG_DIR` | Writable directory for the configured log filename |
| `MONGODB_URI` | MongoDB connection string (overrides database_details.connection_string) |
| `MONGODB_DATABASE` | Database name |
| `MONGODB_COLLECTION` | Collection name |
| `TILER_INTERNAL_URL` | Existing internal proxy target; unchanged in this PR |

Paths are expanded relative to the API source directory, not the process
working directory; absolute paths and home-directory paths are supported.
The base YAML provides local home-directory storage and logging defaults.
Explicitly configure the authorized sandbox data root before integration.
The storage root is not itself a raster access control mechanism.

App 1 uses DPU-prefixed settings. App 2 intentionally does not inherit
them: select its database, collection and storage root explicitly to
avoid unintended cross-environment access. The current database client
still requires a connection string and uses its existing TLS behavior.
This change does not redesign the database client, health endpoint or
authentication. A private environment-specific YAML overlay may supply
the connection string instead of the environment variable. Do not commit
credentials or print them in diagnostics. A formerly tracked development
password field has been removed; review its history and rotate/revoke it
if it was ever a real credential.

The Flask service exposes the compiled frontend at the application root
and serves real files (including Vite assets) from the trusted build
directory. Hash routing keeps application page navigation in the browser,
so unknown HTTP paths and missing assets return 404, not SPA HTML.
Use the canonical trailing-slash entry URL required by the frontend.
The backend's existing API routes retain their original paths.

## Tests

From the processing API repository, in a Python environment with Flask
and PyYAML installed:

```bash
python -m unittest discover -s tests -v
```

The unit tests do not need a compiled frontend, MongoDB, flight data or
the tiler.

### Application smoke test

Install the full `requirements.txt` and build the sibling frontend
(or set `APP_FRONTEND_DIR` to its compiled Vite output). From the API
repository, run the smoke test separately in a fresh Python process:

```bash
python -m unittest discover -s tests -p smoke_app.py -v
```

This imports the real Flask application and its geospatial dependencies,
uses a temporary log directory, checks the entry page and a real compiled
JavaScript asset, verifies that a missing asset returns 404, and prints
the registered routes. It does not start a listening service, call
database-backed endpoints or contact the tiler. The smoke test is
intentionally excluded from default unit-test discovery.

The existing Gunicorn WSGI entry point remains `app:app`; container
packaging and service startup will be addressed separately.

Do not expose the existing tiler proxy or use this branch in production
until proxy correctness, authorization, raster-path confinement and
integrated scientific behavior have been validated.
