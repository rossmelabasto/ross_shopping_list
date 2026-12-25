from prometheus_client import Counter, Gauge, Histogram

REQUESTS = Counter("http_requests", "Requests answered", ["method", "route", "status"])
DURATION = Histogram(
    "http_request_duration_seconds",
    "Time to answer a request",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
IN_PROGRESS = Gauge("http_requests_in_progress", "Requests being handled now")
SYNC_OPERATIONS = Counter("sync_operations", "Changes sent by offline devices", ["result"])
RATE_LIMITED = Counter("rate_limited", "Requests refused by a rate limit", ["scope"])
