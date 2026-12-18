import logging
import os
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests
from flask import Flask, jsonify, request

VERSION = "2.0"
MESSAGE = "Hello from Python v2!"
APPLICATION = "Kubernetes homework"
DEFAULT_SECONDS = 5.0
MAX_SECONDS = 15.0

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("app")

app = Flask(__name__)


def hostname():
    # A hostname dinamikusan, a futó konténerből jön (Kubernetesben a Pod neve)
    return socket.gethostname()

#Primszam check
def is_prime(n):
    if n < 2:
        return False
    if n % 2 == 0:
        return n == 2
    i = 3
    while i * i <= n:
        if n % i == 0:
            return False
        i += 2
    return True

#Primszamok keresese
def count_primes_for(seconds):
    end = time.monotonic() + seconds
    n, found = 2, 0
    while time.monotonic() < end:
        if is_prime(n):
            found += 1
        n += 1
    return found


@app.route("/api/message")
def api_message():
    return jsonify({"message": MESSAGE, "application": APPLICATION})


@app.route("/api/info")
def api_info():
    return jsonify({"hostname": hostname(), "version": VERSION})


@app.route("/api/compute")
def api_compute():
    seconds = request.args.get("seconds", default=DEFAULT_SECONDS, type=float)
    seconds = max(0.0, min(seconds, MAX_SECONDS))
    started = time.monotonic()
    result = count_primes_for(seconds)
    elapsed = time.monotonic() - started
    return jsonify(
        {
            "hostname": hostname(),
            "execution_time": round(elapsed, 2),
            "calculation": "prime numbers",
            "result": result,
        }
    )


@app.route("/health")
def health():
    return jsonify({"status": "ok"}), 200


#Loadgen mode

def get_env(name):
    value = os.environ.get(name)
    if value is None or value == "":
        log.error("Missing required environment variable: %s", name)
        sys.exit(1)
    return value


def send_request(idx, backend_url, duration):
    started = time.monotonic()
    try:
        resp = requests.get(
            f"{backend_url}/api/compute",
            params={"seconds": duration},
            timeout=duration + 30,
        )
        data = resp.json()
        log.info(
            "request=%s status=%s backend=%s server_time=%ss total=%.2fs",
            idx,
            resp.status_code,
            data.get("hostname"),
            data.get("execution_time"),
            time.monotonic() - started,
        )
        return resp.status_code == 200
    except Exception as exc:  # kapcsolati hiba, timeout, stb.
        log.error("request=%s FAILED after %.2fs: %s", idx, time.monotonic() - started, exc)
        return False


def run_load_generator():
    backend_url = get_env("BACKEND_URL").rstrip("/")
    interval = float(get_env("REQUEST_INTERVAL"))
    duration = float(get_env("COMPUTE_DURATION"))
    concurrency = int(get_env("CONCURRENT_REQUESTS"))

    log.info(
        "Load generator started: BACKEND_URL=%s REQUEST_INTERVAL=%s "
        "COMPUTE_DURATION=%s CONCURRENT_REQUESTS=%s",
        backend_url, interval, duration, concurrency,
    )

    batch = 0
    while True:
        batch += 1
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            results = list(
                pool.map(
                    lambda i: send_request(f"{batch}.{i}", backend_url, duration),
                    range(1, concurrency + 1),
                )
            )
        log.info("batch=%s done: ok=%s failed=%s", batch, results.count(True), results.count(False))
        time.sleep(interval)


if __name__ == "__main__":
    mode = os.environ.get("APP_MODE", "server").lower()
    log.info("Starting in APP_MODE=%s (version %s)", mode, VERSION)
    if mode == "server":
        app.run(host="0.0.0.0", port=5000, threaded=True)
    elif mode == "load-generator":
        run_load_generator()
    else:
        sys.exit(1)
