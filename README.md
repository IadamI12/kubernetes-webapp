# 0. A feladat áttekintése

## 0.1 Rövid összefoglaló

Ez a projekt egy kétszintű webalkalmazás, amely egy helyi kind Kubernetes klaszterben, a wr750f névtérben fut. A megoldás fő komponensei:
  - Nginx frontend: ConfigMap-alapú statikus HTML felületet szolgál ki, és reverse proxyként továbbítja az `/api/` és `/health` kéréseket a backend felé (`NodePort: 32261`)
  - Python backend: JSON végpontokat (`/api/message`, `/api/info`, `/api/compute`, `/health`) biztosít `ClusterIP: 32260` Service mögött, kezdetben 2 replikával, CPU-alapú HPA-val (`2–5` replika, `50%` target)
  - Python load generator: ugyanabból a Docker image-ből indul `APP_MODE=load-generator` módban, és ConfigMapből vezérelt terhelést generál közvetlenül a backend Service felé.
  - Helm chart és `deploy.sh`: az összes Kubernetes erőforrás automatizált telepítését, frissítését és eltávolítását biztosítja.

## 0.2 Architektúra diagram

```text
[ Browser / HTTP Client ]
          │  External access (NodePort: 32261, kind extraPortMappings)
          ▼
┌───────────────────────────────────────────┐
│ Nginx Frontend (Deployment: 1 replica)    │ ◄── ConfigMap (nginx-config)
│ nginx:alpine                              │
└───────────────────────────────────────────┘
          │  HTTP requests via Service DNS (http://python-backend:32260)
          ▼
┌───────────────────────────────────────────┐
│ Python Backend (ClusterIP: 32260)         │
│ Deployment: 2–5 replicas ◄── HPA (50% CPU)│
└───────────────────────────────────────────┘
          ▲  Internal HTTP communication (/api/compute)
          │
┌───────────────────────────────────────────┐
│ Python Load Generator (Deployment: 1 rep) │ ◄── ConfigMap (load-generator-config)
│ python-homework (APP_MODE=load-generator) │
└───────────────────────────────────────────┘
```

# 1. Setup: Helyi Kubernetes klaszter előkészítése

## Kind klaszter használatának oka

Egy évfolyamtársam figyelmeztett, hogy Pending állapotban vannak a podjai, így úgy gondoltam ez a túlterheltség miatt lehet, így hoztam azt a döntést, hogy saját klaszteren fogok dolgozni, hisz ezt megengedi a feladatkiírás. Erre a kind (Kubernetes in Docker) ideális:
* A teljes Kubernetes node egy Docker konténerként fut a gépen.
* Helyi Docker image-eket közvetlenül be lehet tölteni bele (kind load docker-image), így nincs szükség külső Docker Hub pushra.
* A kind konténerben fut, ezért a terminál bezárása után is életben marad, amíg a Docker Desktop fut.

## 1.1. A kind telepítése Windows alatt (Git Bash / UCRT64)

```bash
# 1. Saját bin könyvtár létrehozása
mkdir -p ~/bin

# 2. Windows-os kind.exe letöltése
curl -Lo ~/bin/kind.exe https://kind.sigs.k8s.io/dl/latest/kind-windows-amd64

# 3. A ~/bin hozzáadása a PATH-hoz (aktuális és jövőbeli terminálokhoz is)
echo 'export PATH="$HOME/bin:$PATH"' >> ~/.bashrc
export PATH="$HOME/bin:$PATH"

# 4. Telepítés ellenőrzése
kind version
```

---
Azonban még mielőtt elindítottam a klasztert, pár beállítást megcsináltam, hogy működjönek a feladatok helyesen:

#### Erőforrások 
A .wslconfig fileban 4 CPU magot és 4-6 GB RAM-OT engedélyeztem, mert azt olvastam, az 5 replikás HPA esetén ellenkező esetben a podok versengenének a CPU időért. https://learn.microsoft.com/en-us/windows/wsl/wsl-config#configure-global-options-with-wslconfig

#### NodePort
Alapértelmezésben a kind elszigetelt Docker hálózatban fut, így a Kubernetes NodePort szolgáltatásai nem érhetők el közvetlenül a Windows böngészőből. Ezt  a klaszter létrehozásakor lehet beállítani az extraPortMappings segítségével.

Mivel az Nginx frontend NodePort portjának a 32261-et választottam, így létrehoztam egy `kind-config.yaml` fájlt, az alábbiak szerint:

```bash
cat > kind-config.yaml <<'EOF'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
nodes:
  - role: control-plane
    extraPortMappings:
      - containerPort: 32261
        hostPort: 32261
        protocol: TCP
EOF
```
![alt text](resources/image.png)

Már létezett egy `wr750f-k8s` klaszter port-továbbítás nélkül, szóval ezt először töröltem, majd létrehoztam az újat.
```bash
# Korábbi klaszter törlése (ha létezett)
kind delete cluster --name wr750f-k8s

# Új klaszter indítása a 32261-es port-továbbítással
kind create cluster --name wr750f-k8s --config kind-config.yaml
```
![alt text](resources/image-1.png)
```bash
kubectl get nodes
```
![alt text](resources/image-2.png)
---

## 1.2. Metrics Server telepítése

A kind alapértelmezésben nem tartalmazza a metrics-server komponenst, viszont enélkül sem a kubectl top pods, sem a CPU-alapú HorizontalPodAutoscaler nem működik. Emellett kind alatt a kubelet önaláírt tanúsítványt használ, ezért hozzá kell adni a --kubelet-insecure-tls kapcsolót.

```bash
# 1. Metrics Server komponensek telepítése
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml

# 2. TLS-ellenőrzés igazítása kind környezethez
kubectl patch deployment metrics-server -n kube-system --type='json' \
  -p='[{"op": "add", "path": "/spec/template/spec/containers/0/args/-", "value": "--kubelet-insecure-tls"}]'

# 3. Várakozás, amíg az új Pod elindul
kubectl rollout status deployment/metrics-server -n kube-system
```
![alt text](resources/image-3.png)

Ellenőrzés:

```bash
kubectl get pods -n kube-system -l k8s-app=metrics-server
kubectl top nodes
```
![alt text](resources/image-4.png)

---

## 1.3. Helm ellenőrzése

A 9. feladatrészhez szükség lesz a Helm csomagkezelőre is. Még nem volt telepítve, ezért telepítettem Windowsra:

Úgyanúgy mint eddig, binárisba letöltjük, és kicsomagoljuk (oda ahol a kind.exe van):
```bash
curl -Lo ~/helm.tar.gz https://get.helm.sh/helm-v3.16.3-windows-amd64.tar.gz
mkdir -p ~/bin
tar -zxf ~/helm.tar.gz -C ~/bin --strip-components=1 windows-amd64/helm.exe
rm -f ~/helm.tar.gz
export PATH="$HOME/bin:$PATH"

```
Ellenőrzéss:
```bash
helm version
```
![alt text](resources/image-5.png)

## 1.4. Projekt mappaszerkezet és a névtér létrehozása

Létrehoztam a mappastruktúrát + az elvárt névteret:

```bash
# Elvárt könyvtárstruktúra létrehozása
mkdir -p kubernetes-homework/python-app
mkdir -p kubernetes-homework/nginx
mkdir -p kubernetes-homework/helm/webapp/templates
cd kubernetes-homework

# Namespace létrehozása
kubectl create namespace wr750f
kubectl get ns wr750f
```
![alt text](resources/image-6.png)

---

# 2. Python alkalmazás + Docker image

## 2.1 requirements.txt
```bash
cat > python-app/requirements.txt <<'EOF'
flask==3.0.3
requests==2.32.3
EOF
```

## 2.2 az app.py létrehozása
```bash
cat > python-app/app.py <<'EOF'
import logging
import os
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests
from flask import Flask, jsonify, request

VERSION = "1.0"
MESSAGE = "Hello from Python!"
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
EOF
```
## 2.3 Dockerfile létrehozása

```bash
cat > python-app/Dockerfile <<'EOF'
FROM python:3.11-slim

#Azonnali naplozas Pyzhonban
ENV PYTHONUNBUFFERED=1
ENV APP_MODE=server

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .

EXPOSE 5000

CMD ["python", "app.py"]
EOF
```
Ezután az imaget megépitettem , és betöltöttem a kind-ba:
(érdemes megemliteni, hogy azért nem kell a felhasznalonevemmel játszadozni, mert kindben helyileg tudom használni)
```bash
docker build -t python-homework:1.0 python-app/
kind load docker-image python-homework:1.0 --name wr750f-k8s
```
Ezek sikeresen lefutottak, szóval leteszteltem, hogy ideálisan mukodik-e:
```bash
docker run -d --name test-backend -p 5000:5000 -e APP_MODE=server python-homework:1.0

curl http://localhost:5000/api/message
curl http://localhost:5000/api/info
curl "http://localhost:5000/api/compute?seconds=2"
curl http://localhost:5000/health

#Leállitom
docker rm -f test-backend
```
![alt text](resources/image-7.png)

## 2.4 Frontend létrehozása

Először is az index.html létrehozását csináltam meg, az elvárt alapfunkciókkal:
```bash
cat > nginx/index.html <<'EOF'
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Kubernetes Web Application</title>
  <style>
    body { font-family: Arial, sans-serif; max-width: 760px; margin: 40px auto; padding: 0 16px; }
    button { margin: 6px 0 6px 0; padding: 8px 14px; cursor: pointer; }
    pre { background: #3131ab; padding: 14px; border-radius: 6px; overflow-x: auto; }
  </style>
</head>
<body>
  <h1>Kubernetes Web Application</h1>
  <div>
    <button onclick="callEndpoint('/api/message')">Get /api/message</button>
    <button onclick="callEndpoint('/api/info')">Get /api/info</button>
    <button onclick="callEndpoint('/api/compute?seconds=3')">Run /api/compute (3s)</button>
  </div>
  <h2>Output:</h2>
  <pre id="out">Click a button :)</pre>
  <script>
    async function callEndpoint(path) {
      const out = document.getElementById("out");
      out.textContent = "Loading " + path + "...";
      try {
        const res = await fetch(path);
        const text = await res.text();
        out.textContent = "HTTP " + res.status + "\n" + text;
      } catch (err) {
        out.textContent = "Error: " + err;
      }
    }
  </script>
</body>
</html>
EOF
```

Ezután az nginx.conf létrehozása (32260-as portot válaszottam):

```bash
cat > nginx/nginx.conf <<'EOF'
server {
    listen 80;
    server_name _;

    location / {
        root /usr/share/nginx/html;
        index index.html;
        try_files $uri $uri/ /index.html;
    }

    location /api/ {
        proxy_pass http://python-backend:32260/api/;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }

    location /health {
        proxy_pass http://python-backend:32260/health;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
EOF
```
# 3. Deploymentek és Servicek létrehozása

## 3.1 és 3.2 - Python backend Deployment + Service

Először és létrehoztam a könyvtárat:
```bash
mkdir -p k8s
```

Ezután jöhetett a Deployment létrehozása:

```bash
cat > k8s/python-deployment.yaml <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: python-backend
  namespace: wr750f
spec:
  replicas: 2
  selector:
    matchLabels:
      app: python-backend
  template:
    metadata:
      labels:
        app: python-backend
    spec:
      containers:
        - name: python-backend
          image: python-homework:1.0
          imagePullPolicy: IfNotPresent
          env:
            - name: APP_MODE
              value: "server"
            - name: APP_VERSION
              value: "1.0"
          ports:
            - containerPort: 5000
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          readinessProbe:
            httpGet:
              path: /health
              port: 5000
            initialDelaySeconds: 3
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /health
              port: 5000
            initialDelaySeconds: 10
            periodSeconds: 10
EOF
```

És végül a service létrehozása:

```bash
cat > k8s/python-service.yaml <<'EOF'
apiVersion: v1
kind: Service
metadata:
  name: python-backend
  namespace: wr750f
spec:
  type: ClusterIP
  selector:
    app: python-backend
  ports:
    - port: 32260
      targetPort: 5000
EOF
```
Egy gyors vizsgálat, hogy minden felállt rendesen, ahogy azt szerettük volna:
![alt text](resources/image-8.png)

## 3.3 és 3.4 - Nginx Deployment és Service

Először hozzuk létre a Deploymentet:

```bash
cat > k8s/nginx-deployment.yaml <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: nginx-frontend
  namespace: wr750f
  labels:
    app: nginx-frontend
spec:
  replicas: 1
  selector:
    matchLabels:
      app: nginx-frontend
  template:
    metadata:
      labels:
        app: nginx-frontend
    spec:
      containers:
        - name: nginx
          image: nginx:alpine
          ports:
            - containerPort: 80
          volumeMounts:
            - name: nginx-files
              mountPath: /etc/nginx/conf.d/default.conf
              subPath: default.conf
            - name: nginx-files
              mountPath: /usr/share/nginx/html/index.html
              subPath: index.html
          resources:
            requests:
              cpu: 50m
              memory: 64Mi
            limits:
              cpu: 250m
              memory: 128Mi
      volumes:
        - name: nginx-files
          configMap:
            name: nginx-config
EOF
```
Ezután hozzuk létre a Servicet:

```bash
cat > k8s/nginx-service.yaml <<'EOF'
apiVersion: v1
kind: Service
metadata:
  name: nginx-frontend
  namespace: wr750f
spec:
  type: NodePort
  selector:
    app: nginx-frontend
  ports:
    - port: 80
      targetPort: 80
      nodePort: 32261
EOF
```
## 3.5 - ConfigMap létrehozása

A ConfigMap-et a conf és az index.html alapján hozzuk létre, ennek az előnye az lesz, hogy úgymondva "single source of truth" van, vagyis nem kell kétszer átírni ugyanazt a szöveget:
```bash
kubectl create configmap nginx-config -n wr750f \
  --from-file=default.conf=nginx/nginx.conf \
  --from-file=index.html=nginx/index.html \
  --dry-run=client -o yaml > k8s/nginx-configmap.yaml
```

Tesztelés:
applyoltam az összeset, amiket eddig nem:
```bash
kubectl apply -f k8s/nginx-configmap.yaml -f k8s/nginx-deployment.yaml -f k8s/nginx-service.yaml
```
![alt text](resources/image-9.png)

A reverse proxy http://python-backend:32260 névre irányít, a NodePort Service pedig a 32261-es porton teszi elérhetővé a frontendet a kind extraPortMappings beállításán keresztül.
A subPath használatával a default.conf és az index.html helyére csatoltam be a két kulcsot, hogy ne írja felül a teljes /etc/nginx/conf.d vagy /usr/share/nginx/html könyvtárat.
+ még teszteltem azt is, hogy nem kell újraépíteni az imaget az oldal és a reverse proxy módosításához, elég csak a configmap-ot bütykölni.


És ezután teszteltem a működést:

![alt text](resources/image-10.png)

A funkciók tesztje.
Itt ami érdekes, hogy láthatjuk, hogy az /api/info-t többszörösen hívva, a Podok hostnameje váltakozik, terheléselosztás érdekében ugye:
![alt text](resources/image-11.png)

# 4. Load Generator feladat

Először is a feladatkiírásnak megfelelően létrehoztam a ConfigMapet:

```bash
cat > k8s/loadgen-configmap.yaml <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: load-generator-config
  namespace: wr750f
data:
  BACKEND_URL: "http://python-backend:32260"
  REQUEST_INTERVAL: "1"
  COMPUTE_DURATION: "5"
  CONCURRENT_REQUESTS: "3"
EOF
```

Aztán elkészítettem a load-gen Deploymentjét:

```bash
cat > k8s/load-generator-deployment.yaml <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: python-load-generator
  namespace: wr750f
spec:
  replicas: 1
  selector:
    matchLabels:
      app: python-load-generator
  template:
    metadata:
      labels:
        app: python-load-generator
    spec:
      containers:
        - name: load-generator
          image: python-homework:1.0
          imagePullPolicy: IfNotPresent
          env:
            - name: APP_MODE
              value: "load-generator"
          envFrom:
            - configMapRef:
                name: load-generator-config
          resources:
            requests:
              cpu: 50m
              memory: 64Mi
            limits:
              cpu: 200m
              memory: 128Mi
EOF
```
Itt ugye elértük azt, hogy egy imageből tudunk kiszolgálni két funkciót, csak a környezeti változó változtatásával. Még azt is megoldottuk, hogy a terhelés paramétereit egyszerűen lehessen változtatni a ConfigMap segítségével. (nem kell változtatni az imaget)
Illetve még a pozitívum, hogy ugye a load megosztodik a belső erőforrásokban, replikákban.



Megnéztem a kezdőértékekkel a működést:

```bash
kubectl apply -f k8s/loadgen-configmap.yaml -f k8s/load-generator-deployment.yaml
kubectl get pods -n wr750f
kubectl logs -n wr750f -l app=python-load-generator --tail=20
```
![alt text](resources/image-12.png)
Itt szuperül látszódik ugye, a backend-ben a különböző pod nevek, hisz így osztják meg a terhelést.

### 4.4 Loadgen kísérletek:

A load-generator-config ConfigMap paramétereinek (REQUEST_INTERVAL, COMPUTE_DURATION, CONCURRENT_REQUESTS) módosításával jól elkülöníthetők a terhelési szintek, a kód és image módosítása nélkül.
Mivel a konténer indításakor kapja meg a környezeti változókat a ConfigMap-ből, minden ConfigMap-frissítés (kubectl apply) után kubectl rollout restart deployment/python-load-generator -n wr750f parancsot futtattam, ahogy a feladatkiírás kérte ugye.
(Itt érdemes megemlíteni, hogy a változtatások után kell egy 1-2 percet várni, hogy látszódjon a különbség)

1. Alacsony terheltség:

```bash
cat > k8s/loadgen-configmap.yaml <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: load-generator-config
  namespace: wr750f
data:
  BACKEND_URL: "http://python-backend:32260"
  REQUEST_INTERVAL: "5"
  COMPUTE_DURATION: "1"
  CONCURRENT_REQUESTS: "1"
EOF

kubectl apply -f k8s/loadgen-configmap.yaml
kubectl rollout restart deployment/python-load-generator -n wr750f
```
![alt text](resources/image-13.png)

2. Közepes terheltség:

```bash
cat > k8s/loadgen-configmap.yaml <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: load-generator-config
  namespace: wr750f
data:
  BACKEND_URL: "http://python-backend:32260"
  REQUEST_INTERVAL: "2"
  COMPUTE_DURATION: "4"
  CONCURRENT_REQUESTS: "3"
EOF

kubectl apply -f k8s/loadgen-configmap.yaml
kubectl rollout restart deployment/python-load-generator -n wr750f
```
![alt text](resources/image-14.png)

3. Magas terheltség:
```bash
cat > k8s/loadgen-configmap.yaml <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: load-generator-config
  namespace: wr750f
data:
  BACKEND_URL: "http://python-backend:32260"
  REQUEST_INTERVAL: "1"
  COMPUTE_DURATION: "10"
  CONCURRENT_REQUESTS: "10"
EOF

kubectl apply -f k8s/loadgen-configmap.yaml
kubectl rollout restart deployment/python-load-generator -n wr750f
```
![alt text](resources/image-15.png)

A terhelés nagyságát a load generator batch-logjaiból és a kubectl top pods -n wr750f CPU-értékeiből követtem nyomon:

-Alacsony terhelés: Körönként 1 kérés fut ~1.0s számítási idővel  és ~5s-os időközökkel. Ennek megfelelően a backend Podok CPU-ja alacsony maradt: az egyik 86m, a másik mindössze 1m.

-Közepes terhelés: Egy körben 3 párhuzamos kérés megy ki ~4.0s számítási idővel és ~2s-os időközökkel. A két backend Pod CPU-ja már észrevehetően megemelkedett (294m és 231m).

-Magas terhelés: Batch-enként 10 párhuzamos kérés fut ~10.0s számítási idővel és ~1s-os időközökkel. Ez erősen megterheli a backendet: a két Pod CPU-ja 434m és 442m értékre ugrott, közelítve az 500m CPU limithez.

# 5. Erőforrás monitorozás + limitek

```bash
kubectl top pods -n wr750f
kubectl get deploy -n wr750f -o custom-columns=NAME:.metadata.name,CPU_REQ:.spec.template.spec.containers[0].resources.requests.cpu,CPU_LIM:.spec.template.spec.containers[0].resources.limits.cpu,MEM_REQ:.spec.template.spec.containers[0].resources.requests.memory,MEM_LIM:.spec.template.spec.containers[0].resources.limits.memory
```

![alt text](resources/image-16.png)
A feladatkiírásnak megfelelő értékeket láthatjuk, így biztosak lehetünk abban, hogy jól állítottuk be az értékeket. A terhelést is láthatjuk, még a high load-ot hagytam rajta az előző feladatból, ezért ilyen magas ugye.

### 5 kérdésre a válaszok:
9. **What is the difference between CPU requests and CPU limits?**
  request: az amit a Scheduler a Pod elhelyezésekor garantáltan lefoglal a node-on, amihez a HPA a kihasználtságot viszonyítja ; limit: a felső korlát, amit a konténer futás közben nem léphet túl
10.	**What happens when a container tries to consume more CPU than its limit?**
  CPU throttling -> lassabb végrehajtása lesz a mműveleteknek, de a Pod életben marad attól még
11.	**What happens when a container exceeds its memory limit?**
  mivel ezt nem lehet visszavogni -> ezért a kernel kilövi a konténert, a Pod újraindul
12.	**Why are CPU requests important for HPA?**
  mivel a kihasználtság számítása: használat/request, ezért nélküle nem lenne mihez viszonyítani, nem lehetne skálázni
13.	**Which component should consume most of the CPU during the high-load experiment?**
  hát a python-backendnek a Podjai, hiszen ott megy a számítás végbe (/api/compute)

# 6. - HPA
Már a tárgy iMSc feladatán belül találkoztam ezzel, így röviden leírom a tudásomat:
A HPA a target Deployment Podjainak tényleges CPU-használatát a konténerek beállított CPU requests értékéhez (100m) viszonyítva számolja ki százalékban. Ha például a Pod átlagosan 250m CPU-t használ a 100m request mellett, az 250% kihasználtságot jelent az 50%-os cél (averageUtilization: 50) helyett, ezért a HPA új replikákat indít, hogy elossza a terhelést és lejjebb vigye az átlagos kihasználtságot; amint a terhelés csökken és az átlag a küszöb alá esik, az ablak lejártával visszaskáláz minReplicas: 2-re.

Ezen tudás fényében, létre is hozom a manifest file-t a megfelelő paraméterekkel:
```bash
cat > k8s/python-hpa.yaml <<'EOF'
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: python-hpa
  namespace: wr750f
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: python-backend
  minReplicas: 2
  maxReplicas: 5
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 50
EOF

#Vizsgáljuk meg az alapállapotot
kubectl apply -f k8s/python-hpa.yaml
kubectl get hpa -n wr750f
kubectl describe hpa python-hpa -n wr750f
```
![alt text](resources/image-17.png)
A kezdeti állapot ez, hisz nagy terhelésen hagytam az előző feladatból, így látható a "4 desired", már is skálázódik.

### Skálázós feladat

#### A
Még mielőtt elkezdeném a fel-le skálázást, visszaviszem kicsi loadra, hogy elég legyen 2 replika:
```bash
cat > k8s/loadgen-configmap.yaml <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: load-generator-config
  namespace: wr750f
data:
  BACKEND_URL: "http://python-backend:32260"
  REQUEST_INTERVAL: "5"
  COMPUTE_DURATION: "1"
  CONCURRENT_REQUESTS: "1"
EOF

kubectl apply -f k8s/loadgen-configmap.yaml
kubectl rollout restart deployment/python-load-generator -n wr750f

#Egy kis idő után:
kubectl get hpa,pods -n wr750f
```
A skálázás felfelé gyors, lefelé alapból kb. 5 perces stabilizációs ablakkal történik (hogy a rövid ingadozások ne okozzanak ide-oda skálázást a replikákkal)

Kezdeti állapot, 2 replika, ahogy a feladat várja:

![alt text](resources/image-18.png)

Ahogy az imsc feladatban is, itt is úgy fogom csinálni, hogy nyitok mégegy terminált, csak nézni a változásokat (scale up/down),
a másikba meg végzem a feladatot.
#### B
1. terminál - figyelő
```bash
kubectl get hpa -o wide -w -n wr750f
```

Ezután elindítottam a scale upot:
2. terminál - scaler

```bash
cat > k8s/loadgen-configmap.yaml <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: load-generator-config
  namespace: wr750f
data:
  BACKEND_URL: "http://python-backend:32260"
  REQUEST_INTERVAL: "1"
  COMPUTE_DURATION: "10"
  CONCURRENT_REQUESTS: "10"
EOF

kubectl apply -f k8s/loadgen-configmap.yaml
kubectl rollout restart deployment/python-load-generator -n wr750f
```

![alt text](resources/image-19.png)
Itt látszik a terhelés, és a replikák folyamatos növekedése, és a describe-ba, hogy ott a SuccessfulRescale.
Itt láthatjuk azt is, hogy 5-nél nem lesz több a replikák száma.
#### C
Ezután vegyük le a load-ot, majd figyeljük meg, ekkor mi történik:

```bash
cat > k8s/loadgen-configmap.yaml <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: load-generator-config
  namespace: wr750f
data:
  BACKEND_URL: "http://python-backend:32260"
  REQUEST_INTERVAL: "5"
  COMPUTE_DURATION: "1"
  CONCURRENT_REQUESTS: "1"
EOF

kubectl apply -f k8s/loadgen-configmap.yaml
kubectl rollout restart deployment/python-load-generator -n wr750f
```

![alt text](resources/image-20.png)

Leállítottam a terhelést, hogy teljesen lemenjen 2-re:

```bash
kubectl scale deployment/python-load-generator --replicas=0 -n wr750f
```
![alt text](resources/image-21.png)
Mint látjuk teljesen lescalelődött 2-re.

Jól elkülöníthető volt a kiinduló 2 replikás állapot, a magas CPU-kihasználtság miatti fel-skálázás (5-ös korlát is), valamint a terhelés visszavétele utáni le-skálázás vissza 2 replikára.

# 7. Hibatűrés

### 7.1 - Python backend Pod törlése
Megint 2 ablakban fogok dolgozni, az elsőn megfigyelek, másikon törlök.

1. terminál:
```bash
kubectl get pods -n wr750f -w
```

2. terminál:
```bash
kubectl delete pod python-backend-6dbb65648b-jc82s -n wr750f
curl -s http://localhost:32261/api/info
```
![alt text](resources/image-23.png)
Mint láthatjuk, a delete hatására a kiválasztot (jc82s) Podunk Terminating állapotba került, és azonnal indult is egy új (8dh9k), ahogyan azt elvártuk, és az alatta lévő terminálba, pedig lehet látni, hogy még mindig biztosított az elérhetőség.

### 7.2 - Nginx Pod törlése
1. terminál:
```bash
kubectl get pods -n wr750f -w
```

2. terminál:
```bash
kubectl delete pod nginx-frontend-68b9b8bbb5-jnvz4 -n wr750f

curl -I http://localhost:32261
```

![alt text](resources/image-24.png)
Mint ahogy láthatjuk, mint az előző feladatban a Pod törlődött, és helyette indult új, illetve azt is látjuk, hogy elérhetőség sem romlott, (kis kiesés lehet, hisz egy replika van, de én ezt nem tapasztaltam, hisz addigra már felállt az új).

### 7.3 - Magyarázat

  - Deployment szerepe: leírja a kivánt állapotot (pl. image, env, resources stratégiát) illetve felügyeli a hozzárendelt ReplicaSet-et (ugye ennek pl. a rolling updatenél volt szerepe)
  - ReplicaSet szerepe: biztosítja, hogy annyi Pod fusson, amennyit a Deplyoment előír (= repliszkaszámmal), mint láthattuk, ha leáll egy Pod, akkor indít újat
  - Service szerepe: stabil DNS-név és virtuális IP-t ad a Podok elé, és terheléselosztást végez a "Ready" állapotú Podok között
  - "Miért nem breakeli a Pod törlése az alkalmazást": ReplicaSet ugye felismeri a a hiányzó Podot, így újat indít + Service eközben a megmaradt Podokra irányít 
  - "Mi történik a HPA replica countjával a Python Pod törlésekor": HPA nem változtat rajta, a törlés után a ReplicaSet azonnal pótolja a Podot, a HPA pedig a következő ciklusban a fennmaradó/új Podok átlagos terhelése alapján dönt

# 8. Alkalmazásfrissítás + config

### 8.1 - Nginx config módosítása

Először is nano-val átírtam a webpaget, raktam bele egy header3-ak közötti szöveget, hogy jól lehessen látni a különbséget.
Ezek után updateltem a ConfigMapot és rolloutoltam, és megörökítettem a különbséget (felső oldal régi -> alsó oldal változtatott)

```bash
kubectl create configmap nginx-config \
  --from-file=index.html=nginx/index.html \
  --from-file=default.conf=nginx/nginx.conf \
  -n wr750f --dry-run=client -o yaml | kubectl apply -f -

kubectl rollout restart deployment/nginx-frontend -n wr750f
#Check hogy rolloutolt esetleg:
kubectl rollout status deployment/nginx-frontend -n wr750f
```
(az ujraindítás a subPath-es mount miatt kellett, hisz magától nem látja a Pod a ConfigMap változását)


És ezután megnézhetjük az eredményt:
![alt text](resources/image-25.png)

### 8.2 - Python app módosítása

A file módosítása ismételten nano-val történt(nano python-app/app.py), átírtam a VERSION változómat 2.0-ra (1.0)-ról, illetve a MESSAGE-t "Hello from Python v2"-re, így elérhető lesz a messageből.

Ezután felépítettem újra az imaget, és betöltöttem a nodeokba:
```bash
docker build -t python-homework:2.0 ./python-app
kind load docker-image python-homework:2.0 --name wr750f-k8s
```
Közben másik terminálon figyelem majd a podok cseréjét:
```bash
kubectl get pods -n wr750f -w
```
Átírtam, hogy a load-generator deployment image és a python deployment image is a python-homework:2.0-át használja, ezt is nanoval.

Majd alkalmazzuk a változtatásokat, és nézzük meg az eredményt:
```bash
kubectl apply -f k8s/python-deployment.yaml -f k8s/load-generator-deployment.yaml
kubectl rollout status deployment/python-backend -n wr750f
curl -s http://localhost:32261/api/info
curl -s http://localhost:32261/api/message
```
Mint láthatjuk, a verziő magától átíródott 2-re:
![alt text](resources/image-26.png)

És a message is a rollout befejezettjével megváltozott, ahogy a feladat kérte:
![alt text](resources/image-28.png)

A megfigyelő ablakban ezt láthatjuk:
![alt text](resources/image-27.png)

A rolling update során a Deployment új ReplicaSetet hoz létre a 2.0 taggel, a régit fokozatosan leskálázza. Az alapértelmezett stratégia szerint  két replikánál egy extra Pod indulhat, és egyszerre legfeljebb 0 Pod lehet elérhetetlen, így a szolgáltatás nem áll le.

### 8.3 - Load generator módosítása
Ez kb ugyanaz, mint amit HPA résznél csináltam, de a lépések - a régi adatok:

```bash
kubectl logs -n wr750f -l app=python-load-generator --tail=15
kubectl top pods -n wr750f
kubectl get hpa -n wr750f
```
![alt text](resources/image-29.png)

Ezután módosítottam a k8s/loadgen-configmap.yaml fájlt (pl. REQUEST_INTERVAL = 5, COMPUTE_DURATION = 1-> 3, CONCURRENT_REQUESTS = 1-> 3), érvényesítettem, majd újraindítottam a load-generatort:
```bash
nano k8s/loadgen-configmap.yaml
kubectl apply -f k8s/loadgen-configmap.yaml -n wr750f
kubectl rollout restart deployment/python-load-generator -n wr750f
kubectl rollout status deployment/python-load-generator -n wr750f
```

Ezután megnézhetjük a CPU és HPA-ra mért hatását a változtatásainknak:

```bash
kubectl logs -n wr750f -l app=python-load-generator --tail=15
kubectl top pods -n wr750f
kubectl get hpa -n wr750f
```
![alt text](resources/image-30.png)
A módosítás után a logokban már az új terhelési paraméterek látszanak, a "kubectl top pods" értékek követték a változást, a hpa pedig a cél viszonylatában reagált (felskálázott ugye, hisz nagyobb terhelés).



# 9. Helm chart és deploy.sh elkészítése

Egy gyors setup emiatt a mondat miatt: 
"The namespace should be created through Helm's --create-namespace option rather than as an ordinary resource managed by the chart."
```bash
kubectl delete namespace wr750f
#check hogy eltunt-e
kubectl get ns | grep wr750f         
```

Ezután hozzuk létre a chartot, illetve a yaml-eket:

```bash
mkdir -p helm/wr750fHW/templates

cd helm/wr750fHW

#Chart.yaml létrehozása:
cat > Chart.yaml <<EOF
apiVersion: v2
name: wr750fHW
description: Kubernetes webapp
type: application
version: 0.1.0
appVersion: "1.0"
EOF

#values.yaml létrehozása

cat > values.yaml <<EOF
python:
  image:
    repository: python-homework
    tag: "1.0"
    pullPolicy: IfNotPresent
  replicas: 2
  port: 5000
  service:
    type: ClusterIP
    port: 32260
  resources:
    requests:
      cpu: "100m"
      memory: "128Mi"
    limits:
      cpu: "500m"
      memory: "256Mi"
  hpa:
    enabled: true
    minReplicas: 2
    maxReplicas: 5
    targetCPUUtilizationPercentage: 50

nginx:
  image:
    repository: nginx
    tag: alpine
    pullPolicy: IfNotPresent
  replicas: 1
  port: 80
  service:
    type: NodePort
    port: 80
    nodePort: 32261
  resources:
    requests:
      cpu: "50m"
      memory: "64Mi"
    limits:
      cpu: "250m"
      memory: "128Mi"

loadGenerator:
  replicas: 1
  resources:
    requests:
      cpu: "50m"
      memory: "64Mi"
    limits:
      cpu: "200m"
      memory: "128Mi"
  config:
    backendUrl: "http://python-backend:32260"
    requestInterval: "1"
    computeDuration: "5"
    concurrentRequests: "3"
EOF
```

Ezután a template mappát fogom elkészíteni, a benne lévő fileokkal, a feladat által megadott mappastruktúra alapján:
```bash
#python-deployment.yaml
cat > templates/python-deployment.yaml <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: python-backend
  namespace: {{ .Release.Namespace }}
  labels:
    app: python-backend
spec:
  replicas: {{ .Values.python.replicas }}
  selector:
    matchLabels:
      app: python-backend
  template:
    metadata:
      labels:
        app: python-backend
    spec:
      containers:
        - name: python-backend
          image: "{{ .Values.python.image.repository }}:{{ .Values.python.image.tag }}"
          imagePullPolicy: {{ .Values.python.image.pullPolicy | default "IfNotPresent" }}
          ports:
            - containerPort: {{ .Values.python.port | default 5000 }}
          env:
            - name: APP_MODE
              value: "server"
          readinessProbe:
            httpGet:
              path: /health
              port: {{ .Values.python.port | default 5000 }}
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /health
              port: {{ .Values.python.port | default 5000 }}
            initialDelaySeconds: 10
            periodSeconds: 15
          resources:
            requests:
              cpu: {{ .Values.python.resources.requests.cpu | quote }}
              memory: {{ .Values.python.resources.requests.memory | quote }}
            limits:
              cpu: {{ .Values.python.resources.limits.cpu | quote }}
              memory: {{ .Values.python.resources.limits.memory | quote }}
EOF
# python-service.yaml
cat > templates/python-service.yaml <<'EOF'
apiVersion: v1
kind: Service
metadata:
  name: python-backend
  namespace: {{ .Release.Namespace }}
  labels:
    app: python-backend
spec:
  type: {{ .Values.python.service.type | default "ClusterIP" }}
  selector:
    app: python-backend
  ports:
    - name: http
      port: {{ .Values.python.service.port }}
      targetPort: {{ .Values.python.port | default 5000 }}
EOF

#python-hpa.yaml
cat > templates/python-hpa.yaml <<'EOF'
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: python-hpa
  namespace: {{ .Release.Namespace }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: python-backend
  minReplicas: {{ .Values.python.hpa.minReplicas }}
  maxReplicas: {{ .Values.python.hpa.maxReplicas }}
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: {{ .Values.python.hpa.targetCPUUtilizationPercentage }}
EOF

# nginx-configmap.yaml
cat > templates/nginx-configmap.yaml <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: nginx-config
  namespace: {{ .Release.Namespace }}
  labels:
    app: nginx-frontend
data:
  index.html: |-
{{ .Files.Get "files/index.html" | indent 4 }}
  default.conf: |-
{{ .Files.Get "files/nginx.conf" | indent 4 }}
EOF

# nginx-deployment.yaml
cat > templates/nginx-deployment.yaml <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: nginx-frontend
  namespace: {{ .Release.Namespace }}
  labels:
    app: nginx-frontend
spec:
  replicas: {{ .Values.nginx.replicas }}
  selector:
    matchLabels:
      app: nginx-frontend
  template:
    metadata:
      labels:
        app: nginx-frontend
      annotations:
        checksum/config: {{ include (print $.Template.BasePath "/nginx-configmap.yaml") . | sha256sum }}
    spec:
      containers:
        - name: nginx-frontend
          image: "{{ .Values.nginx.image.repository }}:{{ .Values.nginx.image.tag }}"
          imagePullPolicy: {{ .Values.nginx.image.pullPolicy | default "IfNotPresent" }}
          ports:
            - containerPort: {{ .Values.nginx.port | default 80 }}
          volumeMounts:
            - name: nginx-files
              mountPath: /usr/share/nginx/html/index.html
              subPath: index.html
            - name: nginx-files
              mountPath: /etc/nginx/conf.d/default.conf
              subPath: default.conf
          resources:
            requests:
              cpu: {{ .Values.nginx.resources.requests.cpu | quote }}
              memory: {{ .Values.nginx.resources.requests.memory | quote }}
            limits:
              cpu: {{ .Values.nginx.resources.limits.cpu | quote }}
              memory: {{ .Values.nginx.resources.limits.memory | quote }}
      volumes:
        - name: nginx-files
          configMap:
            name: nginx-config
            items:
              - key: index.html
                path: index.html
              - key: default.conf
                path: default.conf
EOF

# nginx-service.yaml
cat > templates/nginx-service.yaml <<'EOF'
apiVersion: v1
kind: Service
metadata:
  name: nginx-frontend
  namespace: {{ .Release.Namespace }}
  labels:
    app: nginx-frontend
spec:
  type: {{ .Values.nginx.service.type | default "NodePort" }}
  selector:
    app: nginx-frontend
  ports:
    - name: http
      port: {{ .Values.nginx.service.port | default 80 }}
      targetPort: {{ .Values.nginx.port | default 80 }}
      nodePort: {{ .Values.nginx.service.nodePort }}
EOF

#load-generator-configmap.yaml
cat > templates/load-generator-configmap.yaml <<'EOF'
apiVersion: v1
kind: ConfigMap
metadata:
  name: load-generator-config
  namespace: {{ .Release.Namespace }}
  labels:
    app: python-load-generator
data:
  BACKEND_URL: {{ .Values.loadGenerator.config.backendUrl | quote }}
  REQUEST_INTERVAL: {{ .Values.loadGenerator.config.requestInterval | quote }}
  COMPUTE_DURATION: {{ .Values.loadGenerator.config.computeDuration | quote }}
  CONCURRENT_REQUESTS: {{ .Values.loadGenerator.config.concurrentRequests | quote }}
EOF

#load-generator-deployment.yaml
cat > templates/load-generator-deployment.yaml <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: python-load-generator
  namespace: {{ .Release.Namespace }}
  labels:
    app: python-load-generator
spec:
  replicas: {{ .Values.loadGenerator.replicas }}
  selector:
    matchLabels:
      app: python-load-generator
  template:
    metadata:
      labels:
        app: python-load-generator
      annotations:
        checksum/config: {{ include (print $.Template.BasePath "/load-generator-configmap.yaml") . | sha256sum }}
    spec:
      containers:
        - name: python-load-generator
          image: "{{ .Values.python.image.repository }}:{{ .Values.python.image.tag }}"
          imagePullPolicy: {{ .Values.python.image.pullPolicy | default "IfNotPresent" }}
          env:
            - name: APP_MODE
              value: "load-generator"
          envFrom:
            - configMapRef:
                name: load-generator-config
          resources:
            requests:
              cpu: {{ .Values.loadGenerator.resources.requests.cpu | quote }}
              memory: {{ .Values.loadGenerator.resources.requests.memory | quote }}
            limits:
              cpu: {{ .Values.loadGenerator.resources.limits.cpu | quote }}
              memory: {{ .Values.loadGenerator.resources.limits.memory | quote }}
EOF
```
Ezekben láthatjuk a lényegeket:
  - a feladatkiírásnak megfelelően a namespace nem beleégetve lesz, hanem dinamikusan létrehozható majd a deploy.sh-ban
  - az annotició kielégíti majd a 9.5-ös pontot, hisz a ConfigMap tartalmának változásakor a Pod template is változik, tehát a helm upgrade magától újraindítja az Nginxet és a load generatort, külön rollout restart nélkül

Ezután jöhet a deploy.sh elkészítése a feladatkiírásnak megfelelően:
```bash
#Visszalépünk a gyökérmappába
cd ../..

cat > deploy.sh <<'EOF'
#!/usr/bin/env bash
# Deployolja/upgradeli az alkalmazást
# hasznalat: ./deploy.sh
set -euo pipefail

RELEASE_NAME="wr750f-webapp"
NAMESPACE="wr750f"
CHART_PATH="./helm/wr750fHW"

#1 - check hogy van-e helm
if ! command -v helm >/dev/null 2>&1; then
  echo "Hiba: a helm nincs telepítve." >&2
  exit 1
fi
#install ha nem létezik a release / upgrade egyébként
if helm status "${RELEASE_NAME}" --namespace "${NAMESPACE}" >/dev/null 2>&1; then
  echo ">>> Release '${RELEASE_NAME}' létezik a '${NAMESPACE} névtérben' - upgrading"
else
  echo ">>> Release '${RELEASE_NAME}' nem létezik a '${NAMESPACE} névtérben' - installing"
fi

#Namespace létrehozása 
helm upgrade --install "${RELEASE_NAME}" "${CHART_PATH}" \
  --namespace "${NAMESPACE}" \
  --create-namespace

#Release mutatása
helm status "${RELEASE_NAME}" -n "${NAMESPACE}"
EOF
```

Az nginx/index.html és nginx/nginx.conf fájlokat azért másoltam át a helm/wr750fHW/files/ könyvtárba, hogy a Helm chart a .Files.Get segítségével a saját csomagján belülről tudja beolvasni őket. Így a helm lint, a helm template és a csomagolás nem függ a repó gyökeréhez képesti relatív elérési utaktól:
```bash
mkdir -p helm/wr750fHW/files
cp nginx/index.html helm/wr750fHW/files/
cp nginx/nginx.conf helm/wr750fHW/files/nginx.conf

chmod +x deploy.sh
```

### A-F tesztelési feladatok
A - 
```bash
helm lint ./helm/wr750fHW
```
![alt text](resources/image-31.png)

B - 
```bash
helm template wr750f-webapp ./helm/wr750fHW --namespace wr750f
```
![alt text](resources/image-32.png)

C - 
```bash
./deploy.sh
```
![alt text](resources/image-33.png)

D - 
```bash
helm list -n wr750f
helm status wr750f-webapp -n wr750f
helm get values wr750f-webapp -n wr750f
```
![alt text](resources/image-34.png)
(Mivel a ./deploy.sh a chart saját values.yaml fájlját használta további felülírás nélkül, null jelenik meg.)

E - 
a values.yaml-be átirtam az értékeket:
```bash
nano helm/wr750fHW/values.yaml
```
(a requestInterval-t 2 -> 3 -ra)
majd ezután futtatom a frissítést, és nézzük meg mi változott:

```bash
./deploy.sh
helm history wr750f-webapp -n wr750f
helm get values wr750f-webapp -n wr750f
kubectl get pods -n wr750f
kubectl logs -n wr750f -l app=python-load-generator --tail=5
```
![alt text](resources/image-38.png)

Itt láthatjuk, hogy a revision megváltozott 1 -> 2 -re, ahogy azt vártuk, hisz ez egy következő verzió.
Illetve azt is láthatjuk, hogy a ./deploy.sh parancs "upgrading"-et hajtott végre, ahogy azt elvártuk.
+ a pods és logs-al látható, hogy eljutott az alkalmazáshoz 

F - 
Ezután megtörténik az uninstall/reinstall:

```bash
helm uninstall wr750f-webapp -n wr750f
kubectl get all,cm,hpa -n wr750f
kubectl get ns wr750f
```
![alt text](resources/image-36.png)
A "helm uninstall" törli a release által kezelt Kubernetes erőforrásokat (Deploymentek, Service-ek, ConfigMapek, HPA) de a wr750f namespace megmarad, mert azt a --create-namespace kapcsoló hozta létre a charton kívül; emiatt a ./deploy.sh ugyanazzal a paranccsal gond nélkül újratelepíti az alkalmazást. - ezt fogom most csinálni:
```bash
./deploy.sh
helm list -n wr750f
```
![alt text](resources/image-37.png)

Mint ahogyan látjuk, az elvártnak megfelelően telepedett, a REVISION = 1 lett (hisz új).

# 10. Ellenőrzés

## Teszt	-> Melyik feladatrész
Az adott funkciókat mind kipipálja a programom, ezeket lehet ellenőrizni az adott fejezetekben:

| Teszt | Tartalom | Melyik feladatrész |
| :--- | :--- | :--- |
| 1–4 | frontend, `/api/message`, `/api/info`, `/api/compute` | 3.5 |
| 5 | ≥ 2 backend Pod | 3.1–3.2 |
| 6 | erőforrás-metrikák | 5 |
| 7–9 | terhelés, felskálázás (max 5), vissza 2-re | 4.4, 6 |
| 10–11 | Python / Nginx Pod törlése | 7.1, 7.2 |
| 12 | ConfigMap módosítása | 8.1, 8.3 |
| 13 | image upgrade, rolling update | 8.2 |
| 14–16 | Helm lint / template / install / upgrade / uninstall | 9 A–F (C, E, F) |
