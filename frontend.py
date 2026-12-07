"""Serve the trusted, compiled Vite frontend at the application mount."""

from flask import send_from_directory


def register_frontend_routes(app, build_dir):
    @app.get("/")
    def index():
        return send_from_directory(build_dir, "index.html")

    @app.get("/<path:path>")
    def serve_frontend(path):
        # Hash routing keeps client-side routes out of HTTP requests.
        # Missing files must return 404 rather than index.html.
        return send_from_directory(build_dir, path)
