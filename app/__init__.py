from flask import Flask, render_template
from flask_wtf import CSRFProtect
from flask_caching import Cache
import logging
import os
from datetime import datetime, timedelta
from dotenv import load_dotenv

cache = Cache()
csrf = CSRFProtect()

_project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(_project_dir, ".env"))

def create_app():
    # ── 0. CONFIGURE LOGGING ──────────────────────────────────────────────────
    log_level = os.getenv("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, log_level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logger = logging.getLogger(__name__)
    logger.info("Starting NetKPI Monitor...")

    app = Flask(
        __name__,
        template_folder=os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates"),
        static_folder=os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
    )

    # Trust headers from the reverse proxy to get the real client IP address
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    # ── Configure Cache (Supports REDIS or Local fallback) ────────────────────
    # FileSystemCache keeps expensive KPI results on disk, so a page that is
    # revisited (or served by another worker / after a restart) does not re-run
    # the aggregation. SimpleCache was per-process and lost on restart.
    app.config['CACHE_TYPE'] = os.getenv("CACHE_TYPE", "FileSystemCache")
    if app.config['CACHE_TYPE'] == 'RedisCache':
        app.config['CACHE_REDIS_URL'] = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    else:
        app.config['CACHE_DIR'] = os.getenv("CACHE_DIR", os.path.join(_project_dir, 'var', 'cache'))
        if not os.path.exists(app.config['CACHE_DIR']):
            os.makedirs(app.config['CACHE_DIR'])
        app.config['CACHE_THRESHOLD'] = int(os.getenv("CACHE_THRESHOLD", "2000"))

    app.config['CACHE_DEFAULT_TIMEOUT'] = 21600  # 6 hours
    cache.init_app(app)

    # ── 1. SECRET KEY ─────────────────────────────────────────────────────────
    secret_key = os.getenv("FLASK_SECRET_KEY")
    if not secret_key:
        raise RuntimeError(
            "FLASK_SECRET_KEY environment variable is not set. "
            "Set it to a strong random value before starting the server."
        )
    app.secret_key = secret_key

    app.config['JSON_SORT_KEYS'] = False

    # ── 2. SECURE SESSION COOKIES ───────────────────────────────────────────────
    # NOTE: SECURE=False because app runs on HTTP (no SSL behind reverse proxy)
    app.config['SESSION_COOKIE_SECURE']  = False
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE']  = 'Lax'
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=3)

    # ── 3. CSRF PROTECTION via Flask-WTF ───────────────────────────────────────
    app.config['WTF_CSRF_ENABLED']    = True
    app.config['WTF_CSRF_TIME_LIMIT']  = 3600
    csrf.init_app(app)

    # ── 4. CUSTOM JINJA2 FILTERS ────────────────────────────────────────────────
    def _date_modify(value, modifier):
        try:
            dt = datetime.strptime(str(value), '%Y-%m-%d') if value != "now" else datetime.now()
        except (ValueError, TypeError):
            dt = datetime.now()
        parts = modifier.strip().split()
        if len(parts) == 2:
            delta = timedelta(**{parts[1]: int(parts[0])})
            return (dt + delta).strftime('%Y-%m-%d')
        return value

    def _fmt_date(value, fmt='%Y-%m-%d'):
        if value == "now":
            return datetime.now().strftime(fmt)
        if isinstance(value, datetime):
            return value.strftime(fmt)
        try:
            return datetime.strptime(str(value), '%Y-%m-%d').strftime(fmt)
        except (ValueError, TypeError):
            return value

    app.jinja_env.filters['date_modify'] = _date_modify
    app.jinja_env.filters['date'] = _fmt_date

    # ── 5. REGISTER BLUEPRINTS ─────────────────────────────────────────────────
    from .routes import (
        auth, prod, admin_bp,
        kpi2g_monitoring, wpc_2g_monitoring, wpc_4g_monitoring, wpc_5g_monitoring,
        live_monitoring, kpi4g_monitoring,
        kpi5g_monitoring,
        pl_monitoring, ta4g_new, ta5g, dashboard_2g, dashboard_4g, dashboard_5g, coverage, okumura_hata, nettilt3d,
        optim_4g,
        unbalance_prb,
        sites_db_bp,
        query_db_bp,
        sow,
        cei,
        rhi,
        redcov,
        ran_capacity,
        fb_pptx,
        dashboard_pptx,
        healthy_site
    )
    app.register_blueprint(auth)
    app.register_blueprint(admin_bp)
    app.register_blueprint(prod)
    app.register_blueprint(kpi2g_monitoring)
    app.register_blueprint(wpc_2g_monitoring)
    app.register_blueprint(wpc_4g_monitoring)
    app.register_blueprint(wpc_5g_monitoring)
    app.register_blueprint(live_monitoring)
    app.register_blueprint(kpi4g_monitoring)
    app.register_blueprint(optim_4g)
    app.register_blueprint(unbalance_prb)
    app.register_blueprint(sites_db_bp)
    app.register_blueprint(query_db_bp)
    app.register_blueprint(sow)
    app.register_blueprint(cei)
    app.register_blueprint(rhi)
    app.register_blueprint(redcov)
    app.register_blueprint(ran_capacity)
    app.register_blueprint(healthy_site)
    app.register_blueprint(fb_pptx)
    app.register_blueprint(dashboard_pptx)
    app.register_blueprint(kpi5g_monitoring)
    app.register_blueprint(pl_monitoring)
    app.register_blueprint(ta4g_new)
    app.register_blueprint(ta5g)
    app.register_blueprint(dashboard_2g)
    app.register_blueprint(dashboard_4g)
    app.register_blueprint(dashboard_5g)
    app.register_blueprint(coverage)
    app.register_blueprint(okumura_hata)
    app.register_blueprint(nettilt3d)

    # ── 5b. ROLE-BASED ACCESS GUARD (guest allowlist) ──────────────────────────
    from .routes._utils import enforce_guest_access
    app.before_request(enforce_guest_access)

    # ── 6. RESPONSE HEADERS (cache busting + security) ─────────────────────────
    @app.after_request
    def add_header(response):
        if 'text/html' in response.content_type or 'application/json' in response.content_type:
            response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            response.headers['Pragma'] = 'no-cache'
            response.headers['Expires'] = '0'
        # Security headers
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        return response

    # ── 7. CUSTOM ERROR HANDLERS ───────────────────────────────────────────────
    @app.errorhandler(404)
    def handle_404(e):
        return render_template("error.html", code=404,
                               message="Page not found."), 404

    @app.errorhandler(500)
    def handle_500(e):
        logger.error("Unhandled 500 error: %s", str(e), exc_info=True)
        return render_template("error.html", code=500,
                               message="An internal error occurred. Please try again later."), 500

    from werkzeug.exceptions import HTTPException

    @app.errorhandler(Exception)
    def handle_unexpected(e):
        if isinstance(e, HTTPException):
            return e
        logger.error("Unhandled exception: %s", str(e), exc_info=True)
        return render_template("error.html", code=500,
                               message="An unexpected error occurred. Please try again later."), 500

    return app
