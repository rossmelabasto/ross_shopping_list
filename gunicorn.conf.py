import os

from config import env

# Only while serving: migrations may need longer.
os.environ.setdefault("DB_STATEMENT_TIMEOUT_MS", "10000")

wsgi_app = "config.wsgi"
bind = "0.0.0.0:8000"
workers = 1
threads = env.integer("WEB_THREADS", 8)
worker_class = "gthread"
worker_tmp_dir = "/dev/shm"  # noqa: S108
timeout = 30
graceful_timeout = 25
keepalive = 75
loglevel = "warning"
# Its socket lives in the home folder, which is read-only here.
control_socket_disable = True
logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "ops.logs.JsonFormatter"}},
    "handlers": {
        "stdout": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "formatter": "json",
        }
    },
    "root": {"handlers": ["stdout"], "level": "WARNING"},
    "loggers": {
        "gunicorn.error": {"handlers": ["stdout"], "level": "WARNING", "propagate": False},
        "gunicorn.access": {"handlers": [], "propagate": False},
    },
}
