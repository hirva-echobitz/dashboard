from flask import Flask, jsonify, Response, request, g
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
import logging
import json
import time
import os
from datetime import datetime, timezone

app = Flask(__name__)

# Configure application logging
os.makedirs("/app/logs", exist_ok=True)

logger = logging.getLogger("flask-app")
logger.setLevel(logging.INFO)

file_handler = logging.FileHandler("/app/logs/application.json")
file_handler.setFormatter(logging.Formatter("%(message)s"))

logger.addHandler(file_handler)

REQUEST_COUNT = Counter(
    'app_requests_total',
    'Total HTTP requests',
    ['method', 'endpoint', 'status']
)

REQUEST_LATENCY = Histogram(
    'app_request_duration_seconds',
    'HTTP request duration in seconds',
    ['endpoint']
)

@app.before_request
def start_timer():
    g.start_time = time.perf_counter()

@app.route('/')
def home():
    return jsonify({"message": "Monitoring application is running"})

@app.route('/health')
def health():
    return jsonify({"status": "healthy"})

@app.route('/work')
def work():
    time.sleep(0.5)
    return jsonify({"message": "Work completed successfully"})

@app.route('/error')
def error():
    return jsonify({"error": "Simulated application error"}), 500

@app.route('/metrics')
def metrics():
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)

@app.after_request
def record_metrics(response):
    if request.endpoint != 'metrics':
        endpoint = request.endpoint or 'unknown'

        REQUEST_COUNT.labels(
            request.method, endpoint, str(response.status_code)
        ).inc()

        duration = time.perf_counter() - g.start_time

        REQUEST_LATENCY.labels(endpoint).observe(duration)

        log_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "application": "flask-app",
            "method": request.method,
            "endpoint": endpoint,
            "status": response.status_code,
            "level": "ERROR" if response.status_code >= 500 else "INFO",
            "message": f"{endpoint} returned HTTP {response.status_code}",
            "duration_seconds": round(duration, 4)
        }

        logger.info(json.dumps(log_entry))

    return response

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)