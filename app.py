from flask import Flask, jsonify
import os, socket

app = Flask(__name__)

@app.route("/")
def home():
    return jsonify(
        message="webapp-api is alive",
        version=os.environ.get("APP_VERSION", "1.0"),
        greeting=os.environ.get("APP_GREETING", "no greeting set"),
        pod=socket.gethostname(),
    )

@app.route("/healthz")
def healthz():
    return jsonify(status="ok"), 200

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)