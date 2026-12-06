from khata_app.routes.admin import admin_bp
from khata_app.routes.analytics import analytics_bp
from khata_app.routes.auth import auth_bp
from khata_app.routes.entries import entries_bp
from khata_app.routes.messages import messages_bp
from khata_app.routes.parties import parties_bp
from khata_app.routes.products import products_bp
from khata_app.routes.voice import voice_bp

__all__ = [
    "admin_bp",
    "analytics_bp",
    "auth_bp",
    "entries_bp",
    "messages_bp",
    "parties_bp",
    "products_bp",
    "voice_bp",
]
