#!/usr/bin/env python3
"""
Build an error-focused Kibana dashboard from the real Flask application logs.

Target: Kibana 8.17.x
Kibana:       http://localhost:5601
Elasticsearch:http://localhost:9200
Index:        flask-logs-*

Dashboard panels:
  1. Total HTTP errors (4xx + 5xx)
  2. Errors over time
  3. Error status-code breakdown
  4. Errors by endpoint
  5. Most common error messages
  6. Average duration of failed requests by endpoint

The script does not generate demo data. It uses the existing Flask logs.
Run inside your activated Python virtual environment:
  python -m pip install requests
  python create_kibana_error_dashboard.py
"""

import json
import sys
import requests

KIBANA_URL = "http://localhost:5601"
ELASTICSEARCH_URL = "http://localhost:9200"
INDEX_PATTERN = "flask-logs-*"
TIME_FIELD = "@timestamp"

DATA_VIEW_ID = "flask-logs-error-dashboard-view"
DASHBOARD_ID = "flask-error-monitoring-dashboard"

SESSION = requests.Session()
SESSION.headers.update({
    "kbn-xsrf": "true",
    "Content-Type": "application/json",
})


def request(method, url, **kwargs):
    try:
        response = SESSION.request(method, url, timeout=30, **kwargs)
    except requests.RequestException as exc:
        raise RuntimeError(f"Cannot connect to {url}: {exc}") from exc

    if not response.ok:
        raise RuntimeError(
            f"{method} {url} failed ({response.status_code}):\n"
            f"{response.text[:3000]}"
        )
    return response.json() if response.text.strip() else {}


def check_services():
    print("Checking Elasticsearch...")
    es = request("GET", f"{ELASTICSEARCH_URL}/")
    print("  Elasticsearch:", es.get("version", {}).get("number", "unknown"))

    print("Checking Kibana...")
    kb = request("GET", f"{KIBANA_URL}/api/status")
    version = kb.get("version", {}).get("number", "unknown")
    print("  Kibana:", version)
    if not version.startswith("8.17."):
        print("  WARNING: Script was designed for Kibana 8.17.x.")

    print("Checking existing Flask log documents...")
    result = request("GET", f"{ELASTICSEARCH_URL}/{INDEX_PATTERN}/_count")
    total = result.get("count", 0)
    errors = request(
        "GET",
        f"{ELASTICSEARCH_URL}/{INDEX_PATTERN}/_count",
        params={"q": "status:[400 TO 599]"},
    ).get("count", 0)
    print(f"  Total indexed documents: {total}")
    print(f"  HTTP error documents (4xx/5xx): {errors}")

    if total == 0:
        raise RuntimeError(
            "No Flask logs found. Generate requests against http://localhost:5000 "
            "and confirm Logstash indexed them."
        )
    if errors == 0:
        print("  WARNING: No 4xx/5xx events exist yet. The dashboard will be created, "
              "but error panels will remain empty until an error is logged.")


def ensure_data_view():
    existing = request("GET", f"{KIBANA_URL}/api/data_views")
    for view in existing.get("data_view", []):
        if view.get("id") == DATA_VIEW_ID:
            print("Using existing data view:", DATA_VIEW_ID)
            return DATA_VIEW_ID

    print("Creating error-dashboard data view...")
    body = {
        "data_view": {
            "id": DATA_VIEW_ID,
            "name": "Flask Error Logs",
            "title": INDEX_PATTERN,
            "timeFieldName": TIME_FIELD,
        }
    }
    result = request("POST", f"{KIBANA_URL}/api/data_views/data_view", json=body)
    view_id = result.get("data_view", {}).get("id", DATA_VIEW_ID)
    print("  Created data view:", view_id)
    return view_id


def base_url(body, data_path):
    return {
        "url": {
            "%context%": True,
            "%timefield%": TIME_FIELD,
            "index": INDEX_PATTERN,
            "body": body,
        },
        "format": {"property": data_path},
    }


def common_config():
    return {"view": {"stroke": None}}


def make_specs():
    # Every aggregation is scoped to failed HTTP requests (status >= 400).
    error_filter = {"range": {"status": {"gte": 400}}}

    total_errors = {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "data": {
            "url": {
                "%context%": True,
                "%timefield%": TIME_FIELD,
                "index": INDEX_PATTERN,
                "body": {
                    "size": 0,
                    "aggs": {"http_errors": {"filter": error_filter}},
                },
            },
            "format": {"property": "aggregations.http_errors"},
        },
        "mark": {"type": "text", "fontSize": 48, "fontWeight": "bold"},
        "encoding": {
            "text": {"field": "doc_count", "type": "quantitative",
                     "title": "Failed HTTP requests"}
        },
        "config": common_config(),
    }

    errors_over_time = {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "data": base_url(
            {
                "size": 0,
                "aggs": {
                    "http_errors": {
                        "filter": error_filter,
                        "aggs": {
                            "over_time": {
                                "date_histogram": {
                                    "field": TIME_FIELD,
                                    "fixed_interval": "1m",
                                    "min_doc_count": 0,
                                }
                            }
                        },
                    }
                },
            },
            "aggregations.http_errors.over_time.buckets",
        ),
        "mark": {"type": "line", "point": True},
        "encoding": {
            "x": {"field": "key", "type": "temporal", "title": "Time"},
            "y": {"field": "doc_count", "type": "quantitative",
                  "title": "Failed requests"},
            "tooltip": [
                {"field": "key_as_string", "type": "temporal", "title": "Time"},
                {"field": "doc_count", "type": "quantitative", "title": "Errors"},
            ],
        },
        "config": common_config(),
    }

    status_breakdown = {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "data": base_url(
            {
                "size": 0,
                "aggs": {
                    "http_errors": {
                        "filter": error_filter,
                        "aggs": {
                            "status_codes": {
                                "terms": {"field": "status", "size": 20}
                            }
                        },
                    }
                },
            },
            "aggregations.http_errors.status_codes.buckets",
        ),
        "mark": {"type": "arc", "innerRadius": 65},
        "encoding": {
            "theta": {"field": "doc_count", "type": "quantitative"},
            "color": {"field": "key", "type": "nominal", "title": "HTTP status"},
            "tooltip": [
                {"field": "key", "type": "nominal", "title": "Status"},
                {"field": "doc_count", "type": "quantitative", "title": "Errors"},
            ],
        },
        "config": common_config(),
    }

    errors_by_endpoint = {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "data": base_url(
            {
                "size": 0,
                "aggs": {
                    "http_errors": {
                        "filter": error_filter,
                        "aggs": {
                            "endpoints": {
                                "terms": {"field": "endpoint.keyword", "size": 15}
                            }
                        },
                    }
                },
            },
            "aggregations.http_errors.endpoints.buckets",
        ),
        "mark": "bar",
        "encoding": {
            "y": {"field": "key", "type": "nominal", "sort": "-x",
                  "title": "Endpoint"},
            "x": {"field": "doc_count", "type": "quantitative",
                  "title": "Failed requests"},
            "tooltip": [
                {"field": "key", "type": "nominal", "title": "Endpoint"},
                {"field": "doc_count", "type": "quantitative", "title": "Errors"},
            ],
        },
        "config": common_config(),
    }

    top_error_messages = {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "data": base_url(
            {
                "size": 0,
                "aggs": {
                    "http_errors": {
                        "filter": error_filter,
                        "aggs": {
                            "messages": {
                                "terms": {"field": "message.keyword", "size": 10}
                            }
                        },
                    }
                },
            },
            "aggregations.http_errors.messages.buckets",
        ),
        "mark": "bar",
        "encoding": {
            "y": {"field": "key", "type": "nominal", "sort": "-x",
                  "title": "Error message"},
            "x": {"field": "doc_count", "type": "quantitative",
                  "title": "Occurrences"},
            "tooltip": [
                {"field": "key", "type": "nominal", "title": "Message"},
                {"field": "doc_count", "type": "quantitative",
                 "title": "Occurrences"},
            ],
        },
        "config": common_config(),
    }

    failed_request_duration = {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "data": base_url(
            {
                "size": 0,
                "aggs": {
                    "http_errors": {
                        "filter": error_filter,
                        "aggs": {
                            "endpoints": {
                                "terms": {"field": "endpoint.keyword", "size": 15},
                                "aggs": {
                                    "average_duration": {
                                        "avg": {"field": "duration_seconds"}
                                    }
                                },
                            }
                        },
                    }
                },
            },
            "aggregations.http_errors.endpoints.buckets",
        ),
        "mark": "bar",
        "encoding": {
            "y": {"field": "key", "type": "nominal", "sort": "-x",
                  "title": "Endpoint"},
            "x": {"field": "average_duration.value", "type": "quantitative",
                  "title": "Average failed-request duration (seconds)"},
            "tooltip": [
                {"field": "key", "type": "nominal", "title": "Endpoint"},
                {"field": "average_duration.value", "type": "quantitative",
                 "title": "Average seconds", "format": ".4f"},
            ],
        },
        "config": common_config(),
    }

    return [
        ("flask-error-total", "Total HTTP Errors (4xx + 5xx)", total_errors),
        ("flask-errors-over-time", "HTTP Errors Over Time", errors_over_time),
        ("flask-error-status-breakdown", "Error Status-Code Breakdown",
         status_breakdown),
        ("flask-errors-by-endpoint", "Errors by Endpoint", errors_by_endpoint),
        ("flask-top-error-messages", "Most Common Error Messages",
         top_error_messages),
        ("flask-failed-request-duration", "Average Duration of Failed Requests",
         failed_request_duration),
    ]


def create_visualizations(data_view_id):
    refs = []
    for object_id, title, spec in make_specs():
        attributes = {
            "title": title,
            "description": (
                "Error-focused visualization using real Flask HTTP 4xx/5xx logs. "
                "Dashboard time range and filters apply."
            ),
            "visState": json.dumps({
                "title": title,
                "type": "vega",
                "params": {"spec": json.dumps(spec)},
                "aggs": [],
            }),
            "uiStateJSON": "{}",
            "kibanaSavedObjectMeta": {
                "searchSourceJSON": json.dumps({
                    "query": {"language": "kuery", "query": 'application: "flask-app"'},
                    "filter": [],
                    "index": data_view_id,
                })
            },
        }
        request(
            "POST",
            f"{KIBANA_URL}/api/saved_objects/visualization/{object_id}",
            params={"overwrite": "true"},
            json={"attributes": attributes},
        )
        panel_name = f"error_panel_{len(refs) + 1}"
        refs.append({
            "id": object_id,
            "type": "visualization",
            "name": panel_name,
        })
        print("Created/updated:", title)
    return refs


def create_dashboard(refs):
    positions = [
        (0, 0, 12, 8),
        (12, 0, 12, 8),
        (0, 8, 12, 12),
        (12, 8, 12, 12),
        (0, 20, 12, 12),
        (12, 20, 12, 12),
    ]
    panels = []
    for index, ref in enumerate(refs):
        x, y, width, height = positions[index]
        panel_id = str(index + 1)
        panels.append({
            "panelIndex": panel_id,
            "gridData": {
                "x": x, "y": y, "w": width, "h": height, "i": panel_id
            },
            "type": "visualization",
            "panelRefName": ref["name"],
            "embeddableConfig": {},
        })

    references = [
        {"name": ref["name"], "type": ref["type"], "id": ref["id"]}
        for ref in refs
    ]
    attributes = {
        "title": "Flask Error Monitoring & Troubleshooting",
        "description": (
            "Operational dashboard focused on failed Flask requests: HTTP errors, "
            "error trends, affected endpoints, recurring messages, and failed-request latency."
        ),
        "panelsJSON": json.dumps(panels),
        "optionsJSON": json.dumps({
            "useMargins": True,
            "syncColors": False,
            "hidePanelTitles": False,
        }),
        "timeRestore": True,
        "timeFrom": "now-24h",
        "timeTo": "now",
        "refreshInterval": {"pause": False, "value": 60000},
        "kibanaSavedObjectMeta": {
            "searchSourceJSON": json.dumps({
                "query": {"language": "kuery", "query": 'application: "flask-app"'},
                "filter": [],
            })
        },
    }
    request(
        "POST",
        f"{KIBANA_URL}/api/saved_objects/dashboard/{DASHBOARD_ID}",
        params={"overwrite": "true"},
        json={"attributes": attributes, "references": references},
    )
    print("\nDashboard created/updated.")
    print(f"Open: {KIBANA_URL}/app/dashboards#/view/{DASHBOARD_ID}")


def main():
    print("\n=== Flask Error Monitoring Dashboard Builder ===\n")
    check_services()
    data_view_id = ensure_data_view()
    refs = create_visualizations(data_view_id)
    create_dashboard(refs)
    print("\nFinished. Dashboard defaults to Last 24 hours and refreshes every minute.")
    print("It does not generate sample data; panels use your existing flask-logs-* index.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        sys.exit(1)
