"""Flask REST API and web dashboard for the Data Redundancy Removal System."""

import csv
import io
from flask import Flask, jsonify, render_template, request

from app.config import SystemConfig
from app.pipeline import RedundancyRemovalPipeline

DEMO_BATCH = [
    {
        "external_id": "USR-101",
        "full_name": "Alice Johnson",
        "email": "alice.johnson@cloudcorp.io",
        "phone": "+1 (555) 234-5678",
        "category": "customer",
        "payload_text": "Enterprise analytics subscription tier A",
        "source": "crm-sync",
    },
    {
        "external_id": "USR-101",
        "full_name": "Alice Johnson",
        "email": "alice.johnson@cloudcorp.io",
        "phone": "+1 (555) 234-5678",
        "category": "customer",
        "payload_text": "Enterprise analytics subscription tier A",
        "source": "crm-retry",
    },
    {
        "full_name": "  alice   johnson ",
        "email": "",
        "phone": "555-234-5678",
        "category": "customer",
        "payload_text": "Enterprise analytics subscription tier A!",
        "source": "partner-import",
    },
    {
        "external_id": "USR-204",
        "full_name": "Alice Johnson",
        "email": "alice.j.west@cloudcorp.io",
        "phone": "+1 (555) 987-6543",
        "category": "customer",
        "payload_text": "Enterprise analytics subscription tier A",
        "source": "web-signup",
    },
    {
        "external_id": "USR-102",
        "full_name": "Marcus Vance",
        "email": "m.vance@fintech.dev",
        "phone": "555-881-2200",
        "category": "vendor",
        "payload_text": "Cloud storage billing webhook integration",
        "source": "api-gateway",
    },
]


def create_app(config: SystemConfig | None = None) -> Flask:
    """Application factory creating the Flask app and pipeline instance."""
    app = Flask(__name__, template_folder="templates")
    pipeline = RedundancyRemovalPipeline(config=config)
    app.config["PIPELINE"] = pipeline

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok", "backend": pipeline.db.backend_name})

    @app.get("/api/state")
    def get_state():
        return jsonify(pipeline.get_dashboard_state())

    @app.post("/api/ingest")
    def ingest_record():
        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify({"error": "Request body must be valid JSON."}), 400
        result = pipeline.ingest_one(payload)
        status_code = 201 if result["accepted"] else 200
        return jsonify(result), status_code

    @app.post("/api/ingest/batch")
    def ingest_batch():
        if request.is_json:
            body = request.get_json(silent=True)
            if isinstance(body, dict) and isinstance(body.get("records"), list):
                items = body["records"]
            elif isinstance(body, list):
                items = body
            else:
                return (
                    jsonify({"error": "Provide a JSON array or {'records': [...]}."}),
                    400,
                )
        elif "file" in request.files:
            uploaded = request.files["file"]
            text = uploaded.read().decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text))
            items = [dict(row) for row in reader]
        else:
            return jsonify({"error": "Unsupported payload; send JSON or CSV file."}), 400

        return jsonify(pipeline.ingest_batch(items)), 200

    @app.post("/api/deduplicate")
    def scrub_redundancies():
        report = pipeline.run_scrub()
        return jsonify(report), 200

    @app.post("/api/demo")
    def run_demo():
        report = pipeline.ingest_batch(DEMO_BATCH)
        return jsonify(report), 200

    @app.post("/api/reset")
    def reset_db():
        pipeline.db.clear_all()
        return jsonify({"status": "reset_complete"}), 200

    return app


def main() -> None:
    cfg = SystemConfig()
    app = create_app(cfg)
    app.run(host=cfg.host, port=cfg.port, debug=False)


if __name__ == "__main__":
    main()
