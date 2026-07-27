# Module 4 — Config & Secrets: Externalizing the App

> **Hands-on rule:** type every command. Right now your `webapp-api` image has its version *baked in* (`ENV APP_VERSION=1.0` in the Dockerfile). That's fine for a demo and wrong for real life: every config change means a rebuild, and secrets baked into an image are a security disaster. This module rips configuration *out* of the image and injects it at runtime — non-secret settings via **ConfigMaps**, sensitive values via **Secrets**. This is the exact groundwork we need before wiring in Redis and Postgres in Module 5, because those connections are all config: hostnames, ports, passwords.
>
> **Environment:** macOS + Docker Desktop, namespace `webapp`. Prereq: the `webapp` Deployment (3/3) and `webapp` ClusterIP Service from Module 3. Check: `kubectl get deploy,svc`.
>
> **Reaching the app:** `kubectl port-forward` as always.
>
> **New this module:** ConfigMaps, Secrets, env-var injection, mounting config as files, `envFrom`, and the auto-injection collision that bites everyone once.

---

## Chunk 1 — The problem with baked-in config

Your app reports its version from an environment variable set *inside the image*:

```dockerfile
ENV APP_VERSION=1.0
```

To change that value today, you must edit the Dockerfile, rebuild, re-tag, and roll out — a full deploy cycle just to flip a string. And anything *secret* (a database password) baked into an image is readable by anyone who can `docker pull` it. Both problems have the same fix: **stop baking config into the image; inject it when the pod starts.**

> **Mental model:** The image is a generic template — the same `webapp-api:1.0` should run in dev, staging, and prod *unchanged*. What differs between environments is *configuration*, and configuration belongs *outside* the image, supplied at runtime. ConfigMaps hold non-secret config; Secrets hold sensitive config. Both get injected into pods as environment variables or files.

The two objects are nearly identical in shape and usage. The difference is intent and handling: Secrets are meant for sensitive data, are stored base64-encoded, and can be encrypted at rest and access-controlled separately. **Base64 is not encryption** — we'll prove that plainly — but Secrets are the *right place* to put passwords, and Module 11's RBAC will lock down who can read them.

---

## Chunk 2 — Your first ConfigMap

A ConfigMap is just a named bag of key/value pairs. Create one imperatively first, to see the shape:

```bash
kubectl create configmap webapp-config \
  --from-literal=APP_VERSION=2.0 \
  --from-literal=APP_GREETING="hello from a configmap"
```

```
configmap/webapp-config created
```

Look at it:

```bash
kubectl get configmap webapp-config -o yaml
```

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: webapp-config
  namespace: webapp
data:
  APP_GREETING: hello from a configmap
  APP_VERSION: "2.0"
```

The payload lives under `data:` as plain key/value pairs — readable, no encoding. That imperative command is handy, but per the declarative discipline, everything durable belongs in a file. Delete the imperative one and write `configmap.yaml`:

```bash
kubectl delete configmap webapp-config
```

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: webapp-config
  namespace: webapp
data:
  APP_VERSION: "2.0"
  APP_GREETING: "hello from a configmap"
```

```bash
kubectl apply -f configmap.yaml
kubectl get cm
```

```
NAME               DATA   AGE
kube-root-ca.crt   1      50m
webapp-config      2      5s
```

(`cm` is the shortname; `kube-root-ca.crt` is a system ConfigMap Kubernetes auto-creates in every namespace — ignore it.)

---

## Chunk 3 — Injecting the ConfigMap as environment variables

The ConfigMap exists but nothing uses it yet. We wire it into the Deployment. First, make the app *read* the greeting so the change is visible — update `app.py`'s `home` route:

```python
@app.route("/")
def home():
    return jsonify(
        message="webapp-api is alive",
        version=os.environ.get("APP_VERSION", "1.0"),
        greeting=os.environ.get("APP_GREETING", "no greeting set"),
        pod=socket.gethostname(),
    )
```

Rebuild the image (still `1.0` — the code changed, not the version semantics; but bump the tag so Kubernetes definitely picks it up):

```bash
docker build -t webapp-api:1.1 .
```

Now update `deployment.yaml` to (a) use the new image and (b) pull env vars from the ConfigMap. Here is the **complete** file:

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: webapp
  namespace: webapp
  labels:
    app: webapp
spec:
  replicas: 3
  selector:
    matchLabels:
      app: webapp
  template:
    metadata:
      labels:
        app: webapp
    spec:
      containers:
        - name: webapp-api
          image: webapp-api:1.1
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5000
          env:
            - name: APP_VERSION
              valueFrom:
                configMapKeyRef:
                  name: webapp-config
                  key: APP_VERSION
            - name: APP_GREETING
              valueFrom:
                configMapKeyRef:
                  name: webapp-config
                  key: APP_GREETING
```

The new `env:` block reads: "set container env var `APP_VERSION` from the ConfigMap `webapp-config`'s key `APP_VERSION`." Each `valueFrom.configMapKeyRef` pulls one key. Apply and watch the rollout — because the image tag changed, the Deployment does a rolling update:

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
```

**Predict:** what will `version` and `greeting` show now? Port-forward and check:

```bash
kubectl port-forward service/webapp 8080:80
# second terminal:
curl -s localhost:8080 ; echo
```

```
{"greeting":"hello from a configmap","message":"webapp-api is alive","pod":"webapp-...","version":"2.0"}
```

`version` is now `2.0` and `greeting` is populated — both injected from the ConfigMap, neither baked into the image. `Ctrl+C` the forward.

---

## Chunk 4 — `envFrom`: inject every key at once

Listing each key with `configMapKeyRef` is verbose. When you want *all* keys from a ConfigMap as env vars (using the keys as the variable names), use `envFrom`. Replace the whole `env:` block in `deployment.yaml` with:

```yaml
          envFrom:
            - configMapRef:
                name: webapp-config
```

Full container spec now:

```yaml
      containers:
        - name: webapp-api
          image: webapp-api:1.1
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5000
          envFrom:
            - configMapRef:
                name: webapp-config
```

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
```

Verify every key landed as an env var by dumping the environment inside a pod:

```bash
kubectl exec deploy/webapp -- env | grep APP_
```

```
APP_VERSION=2.0
APP_GREETING=hello from a configmap
```

Both keys arrived automatically. `envFrom` is the go-to for "inject this whole config bag"; `configMapKeyRef` is for cherry-picking or renaming a single key. Same trade-off as `--env-file` vs single `-e` flags in Docker.

---

## Chunk 5 — Secrets: the same idea, for sensitive data

Now the sensitive half. We'll create a Secret holding a database password — exactly what Module 5's Postgres will need. Create it imperatively first:

```bash
kubectl create secret generic webapp-secret \
  --from-literal=DB_PASSWORD='s3cr3t-p@ss'
```

```
secret/webapp-secret created
```

Look at how it's stored — this is the important lesson:

```bash
kubectl get secret webapp-secret -o yaml
```

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: webapp-secret
  namespace: webapp
type: Opaque
data:
  DB_PASSWORD: czNjcjN0LXBAc3M=
```

The value is `czNjcjN0LXBAc3M=` — not your password, but **base64 of it**. Prove base64 is *not* security by decoding it in one line:

```bash
echo 'czNjcjN0LXBAc3M=' | base64 -d ; echo
```

```
s3cr3t-p@ss
```

**Anyone who can read the Secret can read the password.** Base64 is encoding (for safely storing binary/special chars), not encryption. What actually protects a Secret is (a) RBAC controlling *who can read it* — Module 11 — and (b) encryption-at-rest configured on the cluster. Treat "it's in a Secret" as "it's in the right place to be protected," not "it's protected by default."

Now the declarative version. Writing base64 by hand is error-prone, so use `stringData`, which takes plaintext and encodes it for you. Create `secret.yaml`:

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: webapp-secret
  namespace: webapp
type: Opaque
stringData:
  DB_PASSWORD: "s3cr3t-p@ss"
```

```bash
kubectl delete secret webapp-secret
kubectl apply -f secret.yaml
kubectl get secret webapp-secret
```

```
NAME            TYPE     DATA   AGE
webapp-secret   Opaque   1      3s
```

> **Never commit a real Secret manifest to git.** `stringData` with a plaintext password in a file that lands in version control is the same mistake as baking it into the image. In real life you'd use sealed-secrets, external secret stores, or a secrets manager. For this course the file is fine — just know the seam.

---

## Chunk 6 — Injecting the Secret into the pod

Secrets inject exactly like ConfigMaps — `secretKeyRef` instead of `configMapKeyRef`. Add a `DB_PASSWORD` env var alongside the ConfigMap. Full container spec:

```yaml
      containers:
        - name: webapp-api
          image: webapp-api:1.1
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5000
          envFrom:
            - configMapRef:
                name: webapp-config
          env:
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: webapp-secret
                  key: DB_PASSWORD
```

Note you can combine `envFrom` (bulk, from the ConfigMap) and `env` (single, from the Secret) in the same container. Apply and confirm:

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl exec deploy/webapp -- env | grep -E 'APP_|DB_'
```

```
APP_VERSION=2.0
APP_GREETING=hello from a configmap
DB_PASSWORD=s3cr3t-p@ss
```

The password is now an env var inside the pod, sourced from the Secret — never baked into the image. That's precisely how Module 5 hands Postgres its password.

---

## Chunk 7 — ConfigMaps as mounted files (not just env vars)

Env vars are great for simple key/values. But some config is a *whole file* — an nginx config, an `app.conf`, a JSON settings blob. For that, mount the ConfigMap as files in the container's filesystem: each key becomes a filename, each value the file's contents.

Add a config file to the ConfigMap. Full `configmap.yaml`:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: webapp-config
  namespace: webapp
data:
  APP_VERSION: "2.0"
  APP_GREETING: "hello from a configmap"
  app.conf: |
    # webapp-api settings
    log_level = info
    max_connections = 100
```

The `app.conf: |` key holds a multi-line file (the `|` preserves newlines). Now mount it. Add a `volumes` entry and a `volumeMounts` entry to the Deployment — full pod spec:

```yaml
    spec:
      containers:
        - name: webapp-api
          image: webapp-api:1.1
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5000
          envFrom:
            - configMapRef:
                name: webapp-config
          env:
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: webapp-secret
                  key: DB_PASSWORD
          volumeMounts:
            - name: config-volume
              mountPath: /etc/webapp
      volumes:
        - name: config-volume
          configMap:
            name: webapp-config
```

Two linked pieces: `volumes` declares a volume named `config-volume` backed by the ConfigMap; `volumeMounts` mounts it at `/etc/webapp` inside the container. Apply and look inside:

```bash
kubectl apply -f configmap.yaml
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl exec deploy/webapp -- ls /etc/webapp
```

```
APP_GREETING
APP_VERSION
app.conf
```

**Every key became a file** — including the simple ones. Read the config file:

```bash
kubectl exec deploy/webapp -- cat /etc/webapp/app.conf
```

```
# webapp-api settings
log_level = info
max_connections = 100
```

> **Env var vs mounted file — when to use which:** env vars for simple scalar settings your app reads from the environment; mounted files for whole config files, certificates, or anything an app expects to read from a path. A subtle bonus: **mounted ConfigMaps update live** — edit the ConfigMap and the mounted file changes within ~a minute *without a pod restart*. Env vars do **not** — they're fixed at container start, so a ConfigMap change needs a rollout to take effect. That difference matters and we'll lean on it.

---

## Chunk 8 — Manufactured failure: the missing key

The classic config bug: a Deployment references a ConfigMap or Secret key that doesn't exist. Let's cause it. Add a bogus env var to the container's `env:` block:

```yaml
          env:
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: webapp-secret
                  key: DB_PASSWORD
            - name: MISSING_VALUE
              valueFrom:
                configMapKeyRef:
                  name: webapp-config
                  key: DOES_NOT_EXIST
```

**Predict:** does the pod start, crash, or refuse to schedule?

```bash
kubectl apply -f deployment.yaml
kubectl get pods
```

```
NAME                       READY   STATUS                       RESTARTS   AGE
webapp-7f8d...-aaaa        1/1     Running                      0          3m    # old pod, still up
webapp-6c9b...-bbbb        0/1     CreateContainerConfigError   0          10s   # new pod, stuck
```

`CreateContainerConfigError` — a new failure state. The pod was scheduled but Kubernetes can't build its container config because a referenced key is missing. Diagnose with the reflex you know:

```bash
kubectl describe pod -l app=webapp | grep -A5 Events | tail -6
```

```
Events:
  Warning  Failed  8s (x3 over 20s)  kubelet  Error: couldn't find key DOES_NOT_EXIST in ConfigMap webapp/webapp-config
```

Plain English: `couldn't find key DOES_NOT_EXIST`. Note the **rolling update saved you** — the old pods kept serving because the new ones never became ready, so there was no outage. That's the Deployment's `maxUnavailable` protection doing its job (a ring we'll tune in Module 13). Fix by removing the bogus block, re-apply:

```bash
# delete the MISSING_VALUE env entry from deployment.yaml, then:
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl get pods
```

All pods `Running` again.

> **The `optional` escape hatch:** if a key *might* legitimately be absent, mark the reference `optional: true` and the pod starts without it. Default is required — a missing required key stops the pod, which is usually what you want (fail loudly, not silently).

---

## Chunk 9 — Updating config and rolling it out

Change a ConfigMap value and observe the env-var-vs-mount difference from Chunk 7 firsthand. Edit `configmap.yaml`, set `APP_VERSION: "3.0"`, apply:

```bash
kubectl apply -f configmap.yaml
```

Check the running app — **predict** whether it changed:

```bash
kubectl exec deploy/webapp -- env | grep APP_VERSION
```

```
APP_VERSION=2.0
```

Still `2.0`. **Env vars are frozen at container start** — changing the ConfigMap does nothing to already-running pods. The mounted file, however, *did* update:

```bash
kubectl exec deploy/webapp -- cat /etc/webapp/APP_VERSION
```

```
3.0
```

To push the new env var into the running pods, force a rollout — this recreates them, so they read the current ConfigMap at start:

```bash
kubectl rollout restart deployment/webapp
kubectl rollout status deployment/webapp
kubectl exec deploy/webapp -- env | grep APP_VERSION
```

```
APP_VERSION=3.0
```

`rollout restart` is the standard "re-read config" move — it triggers a normal rolling update without changing the image. Burn it in: **change a ConfigMap that feeds env vars → `kubectl rollout restart` to apply it.**

---

## Chunk 10 — Clean end state

Leave everything wired for Module 5, which adds Redis and Postgres. Confirm:

```bash
kubectl get cm,secret,deploy,svc
```

```
NAME                          DATA   AGE
configmap/webapp-config       3      20m

NAME                   TYPE     DATA   AGE
secret/webapp-secret   Opaque   1      18m

NAME                     READY   UP-TO-DATE   AVAILABLE   AGE
deployment.apps/webapp   3/3     3            3           1h

NAME             TYPE        CLUSTER-IP     EXTERNAL-IP   PORT(S)   AGE
service/webapp   ClusterIP   10.104.12.55   <none>        80/TCP    40m
```

A running app whose version, greeting, and DB password all come from *outside* the image, plus a config file mounted at `/etc/webapp`. The image is now genuinely generic. That's the foundation Module 5 builds the multi-component app on.

---

## Chunk 11 — Command cheat sheet

| Goal | Command |
|---|---|
| Create ConfigMap (literals) | `kubectl create configmap <n> --from-literal=K=V` |
| Create ConfigMap from a file | `kubectl create configmap <n> --from-file=app.conf` |
| View a ConfigMap | `kubectl get cm <n> -o yaml` |
| Create a Secret (generic) | `kubectl create secret generic <n> --from-literal=K=V` |
| Decode a Secret value | `kubectl get secret <n> -o jsonpath='{.data.K}' \| base64 -d` |
| Inject one key as env | `env: valueFrom: configMapKeyRef/secretKeyRef` |
| Inject all keys as env | `envFrom: configMapRef/secretRef` |
| Mount config as files | `volumes: configMap:` + `volumeMounts: mountPath:` |
| See a pod's env vars | `kubectl exec deploy/<n> -- env` |
| Re-read config into running pods | `kubectl rollout restart deployment/<n>` |
| Diagnose a missing key | `kubectl describe pod -l app=<l>` → read Events |

---

## Chunk 12 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — externalize a value**
1. Create a ConfigMap `webapp-config` with `APP_VERSION` and `APP_GREETING` from a YAML file.
2. Wire *all* its keys into the Deployment's pods as env vars using a single directive (not one-key-at-a-time). Name that directive.
3. Port-forward and prove the values are being served by the app.
4. Change `APP_VERSION` in the ConfigMap and apply. Is the running app updated? Explain why, and give the one command that makes it take effect.

**Challenge B — secrets**
1. Create a Secret `webapp-secret` with `DB_PASSWORD` using the field that lets you write plaintext (not hand-rolled base64). Name that field.
2. Show how the value is stored in the Secret, then decode it in one command. State in one sentence what base64 does and does *not* provide.
3. Inject `DB_PASSWORD` into the pod as an env var and confirm it's present.

**Challenge C — mounted files & the failure**
1. Add a multi-line `app.conf` key to the ConfigMap and mount the whole ConfigMap at `/etc/webapp`. List the files that appear and explain why the scalar keys also became files.
2. Reference a nonexistent ConfigMap key in an env var and apply. What STATUS does the new pod show? Why do the *old* pods keep serving? Which command names the missing key?
3. Fix it and restore a clean 3/3.

**Bonus question (mental model):** You mount a ConfigMap as a file *and* also inject the same ConfigMap as env vars. You edit one value and `kubectl apply` the ConfigMap — no rollout. A minute later, the mounted file shows the new value but `env` still shows the old one. Explain the asymmetry in terms of *when each is bound*, and state which of the two is the reason `kubectl rollout restart` exists.

---

*End of Module 4. Next: Module 5 — Adding Redis + Postgres: the Multi-Component App, where the app stops being alone — we deploy Redis and Postgres as their own Deployments and Services, wire `webapp-api` to reach them by DNS name using the ConfigMaps and Secrets we just built, and meet init containers for startup ordering.*
