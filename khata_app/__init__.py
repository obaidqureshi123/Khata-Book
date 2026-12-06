from flask import Flask, jsonify, render_template, send_from_directory
from werkzeug.middleware.proxy_fix import ProxyFix

from khata_app.backup_manager import start_daily_backup_scheduler
from khata_app.config import Config
from khata_app.db import close_db, init_db
from khata_app.routes import (
    admin_bp,
    analytics_bp,
    auth_bp,
    entries_bp,
    messages_bp,
    parties_bp,
    products_bp,
    voice_bp,
)
from khata_app.security import get_or_create_csrf_token, sync_supreme_admin_account


def create_app(test_config: dict | None = None) -> Flask:
    """Application factory for Khata Book."""
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)

    if app.config.get("TRUST_PROXY", False):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)

    init_db(app)
    sync_supreme_admin_account(app)
    start_daily_backup_scheduler(app)
    app.teardown_appcontext(close_db)

    app.register_blueprint(auth_bp)
    app.register_blueprint(parties_bp)
    app.register_blueprint(entries_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(voice_bp)
    app.register_blueprint(analytics_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(messages_bp)

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @app.get("/")
    def index():
        csrf_token = get_or_create_csrf_token()
        return render_template("index.html", csrf_token=csrf_token)

    @app.get("/manifest.json")
    def manifest():
        return send_from_directory(app.static_folder, "manifest.json", mimetype="application/manifest+json")

    @app.get("/sw.js")
    def service_worker():
        resp = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/.well-known/assetlinks.json")
    def asset_links():
        pkg = app.config.get("ANDROID_PACKAGE_NAME", "")
        fp = app.config.get("ANDROID_SHA256_FINGERPRINT", "")
        if not pkg or not fp:
            return jsonify([])
        fingerprints = [x.strip() for x in fp.split(",") if x.strip()]
        return jsonify(
            [
                {
                    "relation": ["delegate_permission/common.handle_all_urls"],
                    "target": {
                        "namespace": "android_app",
                        "package_name": pkg,
                        "sha256_cert_fingerprints": fingerprints,
                    },
                }
            ]
        )

    @app.get("/health")
    def health():
        return {"status": "ok"}

    return app
