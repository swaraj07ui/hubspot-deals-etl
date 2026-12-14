import logging
import os
from flask import Flask, jsonify

from api.routes import create_api, create_v1_blueprint
from config import get_config
from loki_logger import configure_app_logging
from models.database import initialize_database


def create_app(config_name: str = None) -> Flask:
    """Application factory function."""
    app = Flask(__name__)

    resolved_env = config_name or os.environ.get('FLASK_ENV', 'development')
    config = get_config(resolved_env)
    app.config.from_object(config)

    from flask_cors import CORS
    CORS(app, resources={
        r"/api/*": {
            "origins": ["http://localhost:3000", "http://localhost:8080", "http://localhost:3001"],
            "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
            "allow_headers": ["Content-Type", "Authorization"],
        },
        r"/docs/*": {
            "origins": ["http://localhost:3000", "http://localhost:8080", "http://localhost:3001"],
            "methods": ["GET"],
            "allow_headers": ["Content-Type"],
        },
    })

    setup_logging(app, config)
    initialize_database(resolved_env)

    api, handlers = create_api(config)
    api.init_app(app)
    app.register_blueprint(create_v1_blueprint(handlers))
    app.extensions['extraction_service'] = handlers.extraction_service

    @app.route('/')
    def index():
        return {
            "service": config.APP_TITLE,
            "version": config.APP_VERSION,
            "documentation": config.API_DOCS_PATH,
            "health": "/health",
            "api_health": "/api/health",
            "v1_health": "/api/v1/health",
            "endpoints": {
                "start_scan": "POST /api/scan/start",
                "scan_status": "GET /api/scan/{scan_id}/status",
                "cancel_scan": "POST /api/scan/{scan_id}/cancel",
                "pause_scan": "POST /api/scan/{scan_id}/pause",
                "resume_scan": "POST /api/scan/{scan_id}/resume",
                "list_scans": "GET /api/scan/list",
                "scan_results": "GET /api/results/{scan_id}/result",
                "pipeline_info": "GET /api/pipeline/info",
                "cleanup": "POST /api/maintenance/cleanup",
            },
        }

    @app.route('/health')
    def root_health():
        body, status = handlers.get_health()
        return jsonify(body), status

    @app.route('/docs/')
    def swagger_docs_slash():
        return api.render_doc()

    return app


def setup_logging(app: Flask, config):
    """Setup application logging."""
    os.makedirs(os.path.dirname(config.LOG_FILE_PATH) or 'logs', exist_ok=True)
    logging.basicConfig(
        level=getattr(logging, config.LOG_LEVEL, logging.INFO),
        format=config.LOG_FORMAT,
    )

    if config.LOKI_ENABLED and not hasattr(app, '_loki_configured'):
        try:
            configure_app_logging(app)
            app._loki_configured = True
            app.logger.info("Loki logging enabled")
        except Exception as exc:
            app.logger.warning(f"Failed to setup Loki logging: {exc}")


if __name__ == '__main__':
    application = create_app()
    port = int(os.environ.get('PORT', 5200))
    host = os.environ.get('HOST', '0.0.0.0')
    debug = os.environ.get('FLASK_DEBUG', 'False').lower() == 'true'
    application.run(host=host, port=port, debug=debug)


def __getattr__(name: str):
    """Lazily create Flask app instance when imported as `from app import app`."""
    if name == 'app':
        return create_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
