from flask import Flask, jsonify
import os, socket

app = Flask(__name__)

@app.route("/")
def home():
    return jsonify(
        message="webapp-api is alive",
        version=os.environ.get("APP_VERSION", "1.0"),
        pod=socket.gethostname(),
    )

@app.route("/healthz")
def healthz():
    return jsonify(status="ok"), 200

@app.route("/deps")
def deps():
    result = {}
    # Redis
    try:
        import redis
        r = redis.Redis(host=os.environ.get("REDIS_HOST", "redis"), port=6379, socket_connect_timeout=2)
        r.ping()
        result["redis"] = "connected"
    except Exception as e:
        result["redis"] = f"error: {e}"
    # Postgres
    try:
        import psycopg
        conn = psycopg.connect(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            dbname=os.environ.get("POSTGRES_DB", "webappdb"),
            user=os.environ.get("POSTGRES_USER", "webappuser"),
            password=os.environ.get("DB_PASSWORD", ""),
            connect_timeout=2,
        )
        conn.close()
        result["postgres"] = "connected"
    except Exception as e:
        result["postgres"] = f"error: {e}"
    return jsonify(result)
@app.route("/ready")
def ready():
    # readiness: only "ready" if we can reach Postgres
    try:
        import psycopg
        conn = psycopg.connect(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            dbname=os.environ.get("POSTGRES_DB", "webappdb"),
            user=os.environ.get("POSTGRES_USER", "webappuser"),
            password=os.environ.get("DB_PASSWORD", ""),
            connect_timeout=2,
        )
        conn.close()
        return jsonify(ready=True), 200
    except Exception as e:
        return jsonify(ready=False, reason=str(e)), 503

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)