# Module 11 — Locking It Down: Security *(deep-dive spike)*

> **Hands-on rule:** type every command. Your app works, scales, and schedules well — but it's wide open. The container runs as **root**. Any pod can call the Kubernetes **API** with surprising power. This deep-dive closes both holes: **securityContext** hardens the container (non-root, dropped Linux capabilities, read-only filesystem), and **RBAC** controls what a pod is *allowed to ask the cluster to do* (ServiceAccounts, Roles, RoleBindings). These are the two pillars of workload security the last course barely touched, so we go deep and break things on purpose to see each control bite.
>
> **Environment:** macOS + Docker Desktop, single node, namespace `webapp`. Prereq: the clean `deployment.yaml` from the end of Module 10 (preferred anti-affinity, resources, probes, config/secret wiring, no `replicas:`), HPA-managed, plus `redis` and `postgres`.
>
> **The Module 10 baseline we build on** — for zero ambiguity, this is the container/pod spec we start from:
>
> ```yaml
>     spec:
>       affinity:
>         podAntiAffinity:
>           preferredDuringSchedulingIgnoredDuringExecution:
>             - weight: 100
>               podAffinityTerm:
>                 labelSelector: { matchLabels: { app: webapp } }
>                 topologyKey: kubernetes.io/hostname
>       containers:
>         - name: webapp-api
>           image: webapp-api:1.3
>           # envFrom, env(DB_PASSWORD), resources, startup/liveness/readiness probes, volumeMounts
> ```
>
> **New this module:** `securityContext` (pod- and container-level), `runAsNonRoot`, `runAsUser`, `readOnlyRootFilesystem`, `allowPrivilegeEscalation`, dropping capabilities, ServiceAccounts, Roles vs ClusterRoles, RoleBindings, and testing permissions with `kubectl auth can-i`.

---

## Chunk 1 — Two very different security questions

"Securing a workload" splits into two independent questions, and Kubernetes answers them with two separate mechanisms. Keep them distinct:

- **What can the *process inside the container* do to its host?** — Is it root? Can it write anywhere? Can it use dangerous Linux kernel features? This is the **securityContext**, and it's about *container hardening / blast radius*.
- **What can the *pod* ask the *Kubernetes API* to do?** — Can it list secrets? Delete pods? Read across namespaces? This is **RBAC**, and it's about *cluster authorization*.

> **Mental model:** securityContext is the **lock on the container's own door** — it limits what a compromised process can do to the machine it runs on. RBAC is the **keycard system for the building** — it limits which cluster doors a pod's identity can open. A container can be perfectly hardened (non-root, locked down) yet still hold an over-powered keycard (RBAC that lets it read every Secret) — and vice versa. You need both. This module does container hardening first, then cluster authorization.

---

## Chunk 2 — Prove the problem: you're running as root

Check who your app runs as right now:

```bash
kubectl exec deploy/webapp -- id
```

```
uid=0(root) gid=0(root) groups=0(root)
```

**`uid=0` — root.** If an attacker exploits the app, they're root inside the container, and a container escape from root is far more dangerous than from an unprivileged user. Prove the container can also write anywhere in its filesystem — another risk:

```bash
kubectl exec deploy/webapp -- touch /evil.txt
kubectl exec deploy/webapp -- ls -l /evil.txt
```

```
-rw-r--r-- 1 root root 0 ... /evil.txt
```

Root, writing to `/`. Both are things a hardened container should forbid. Let's forbid them.

---

## Chunk 3 — Run as non-root

First the image should *have* a non-root user. Update the `Dockerfile` to create and switch to one — full relevant portion:

```dockerfile
FROM python:3.12-alpine
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
# create a non-root user and own the app dir
RUN adduser -D -u 10001 appuser && chown -R appuser /app
USER appuser
ENV APP_VERSION=1.3
EXPOSE 5000
CMD ["python", "app.py"]
```

```bash
docker build -t webapp-api:1.4 .
```

Now enforce non-root at the *Kubernetes* level too — belt and suspenders. Add a `securityContext`. There are two scopes: **pod-level** (`spec.securityContext`, applies to all containers) and **container-level** (`containers[].securityContext`, overrides per container). Add both. Full pod spec:

```yaml
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        fsGroup: 10001
      affinity:
        podAntiAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 100
              podAffinityTerm:
                labelSelector:
                  matchLabels:
                    app: webapp
                topologyKey: kubernetes.io/hostname
      containers:
        - name: webapp-api
          image: webapp-api:1.4
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5000
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          envFrom:
            - configMapRef:
                name: webapp-config
          env:
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: webapp-secret
                  key: DB_PASSWORD
          resources:
            requests:
              cpu: "100m"
              memory: "64Mi"
            limits:
              cpu: "250m"
              memory: "128Mi"
          startupProbe:
            httpGet: { path: /healthz, port: 5000 }
            periodSeconds: 5
            failureThreshold: 30
          livenessProbe:
            httpGet: { path: /healthz, port: 5000 }
            periodSeconds: 10
            timeoutSeconds: 2
            failureThreshold: 3
          readinessProbe:
            httpGet: { path: /ready, port: 5000 }
            periodSeconds: 5
            timeoutSeconds: 2
            failureThreshold: 3
          volumeMounts:
            - name: config-volume
              mountPath: /etc/webapp
      volumes:
        - name: config-volume
          configMap:
            name: webapp-config
```

Each hardening field, decoded:
- **`runAsNonRoot: true`** — refuse to start if the image would run as root (a hard gate).
- **`runAsUser: 10001`** — run as UID 10001 (the `appuser` we baked in).
- **`fsGroup: 10001`** — files in mounted volumes are group-owned by 10001 so the non-root user can read them.
- **`allowPrivilegeEscalation: false`** — the process can't gain more privileges than it started with (blocks setuid escalation).
- **`readOnlyRootFilesystem: true`** — the container's `/` is read-only; it can only write to explicitly-mounted writable volumes.
- **`capabilities: drop: ["ALL"]`** — strip every Linux capability. Most apps need none; dropping all and adding back only what's required is the principle of least privilege.

**Predict:** with `readOnlyRootFilesystem: true`, does the app still start? (It writes nothing to `/` — but Flask might want `/tmp`.) Apply and watch:

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
```

If it comes up `Running`, verify the hardening took:

```bash
kubectl exec deploy/webapp -- id
```

```
uid=10001(appuser) gid=10001(appuser) groups=10001(appuser)
```

**Non-root now.** And the read-only filesystem bites:

```bash
kubectl exec deploy/webapp -- touch /evil.txt
```

```
touch: /evil.txt: Read-only file system
```

Exactly the desired refusal. The container can no longer be scribbled on.

---

## Chunk 4 — Manufactured failure: read-only filesystem breaks a write

`readOnlyRootFilesystem` is powerful but it *will* break apps that write to disk (temp files, caches, logs). Let's trigger and fix that, because it's the most common securityContext headache. Suppose the app needs to write to `/tmp`. With a read-only root, `/tmp` is read-only too:

```bash
kubectl exec deploy/webapp -- sh -c 'echo test > /tmp/x'
```

```
sh: can't create /tmp/x: Read-only file system
```

An app that relied on `/tmp` would crash here. **The fix is not to disable the protection** — it's to mount a small *writable* volume exactly where writes are needed, keeping everything else read-only. Use an `emptyDir` (Module 6) for scratch. Add to the pod:

```yaml
          volumeMounts:
            - name: config-volume
              mountPath: /etc/webapp
            - name: tmp
              mountPath: /tmp        # writable scratch, everything else stays read-only
      volumes:
        - name: config-volume
          configMap:
            name: webapp-config
        - name: tmp
          emptyDir: {}
```

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl exec deploy/webapp -- sh -c 'echo test > /tmp/x && cat /tmp/x'
```

```
test
```

`/tmp` writes now succeed, while `/` stays locked. **This is the pattern:** read-only root filesystem + targeted writable `emptyDir` mounts for the few paths that genuinely need writing. You get the security of read-only with none of the breakage.

---

## Chunk 5 — Switching to RBAC: the second pillar

Now the other question: what can the pod ask the *cluster* to do? Every pod authenticates to the Kubernetes API as a **ServiceAccount**. You've never set one, so your pods use the namespace's `default` ServiceAccount. See it:

```bash
kubectl get serviceaccounts
```

```
NAME      SECRETS   AGE
default   0         70d
```

```bash
kubectl get pod -l app=webapp -o jsonpath='{.items[0].spec.serviceAccountName}{"\n"}'
```

```
default
```

Your app runs as `default`. What can `default` do? Test with the invaluable `kubectl auth can-i`, which answers permission questions directly. Ask whether the app's ServiceAccount can list secrets:

```bash
kubectl auth can-i list secrets --as=system:serviceaccount:webapp:default -n webapp
```

```
no
```

Good — `default` has almost no permissions (modern clusters lock it down). But relying on `default` is bad practice: you can't reason about or restrict a shared identity. **Best practice: give each workload its own ServiceAccount** with exactly the permissions it needs — least privilege at the cluster-authorization layer.

> **The RBAC vocabulary (four objects):**
> - **ServiceAccount** — the *identity* a pod authenticates as.
> - **Role** — a set of *permissions* (verbs on resources) within *one namespace*.
> - **ClusterRole** — same, but cluster-wide (or for cluster-scoped resources like nodes).
> - **RoleBinding** — *grants* a Role to a ServiceAccount (a ClusterRoleBinding does it cluster-wide).
>
> The chain is always: **ServiceAccount ← RoleBinding → Role.** Identity, binding, permissions. Nothing is granted until a binding connects an identity to a role.

---

## Chunk 6 — A dedicated ServiceAccount with least privilege

Give the app its own identity and a *minimal* permission set. Say the app legitimately needs to read ConfigMaps (to reload its own config) — nothing more. Create `rbac.yaml` with all three objects:

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: webapp-sa
  namespace: webapp
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: configmap-reader
  namespace: webapp
rules:
  - apiGroups: [""]                       # "" = core API group
    resources: ["configmaps"]
    verbs: ["get", "list", "watch"]       # read-only: NO create/update/delete
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: webapp-configmap-reader
  namespace: webapp
subjects:
  - kind: ServiceAccount
    name: webapp-sa
    namespace: webapp
roleRef:
  kind: Role
  name: configmap-reader
  apiGroup: rbac.authorization.k8s.io
```

Read the three objects as identity / permissions / grant:
- **ServiceAccount `webapp-sa`** — the app's new identity.
- **Role `configmap-reader`** — may `get`/`list`/`watch` ConfigMaps in `webapp`, nothing else. Note the *verbs* are the granularity: read-only means no write verbs.
- **RoleBinding** — connects `webapp-sa` (subject) to `configmap-reader` (roleRef). Without this binding, the Role grants nothing.

```bash
kubectl apply -f rbac.yaml
kubectl get sa,role,rolebinding
```

```
NAME                        SECRETS   AGE
serviceaccount/webapp-sa    0         5s

NAME                                            CREATED AT
role.rbac.../configmap-reader                   ...

NAME                                            ROLE                    AGE
rolebinding.rbac.../webapp-configmap-reader     Role/configmap-reader   5s
```

Now attach the ServiceAccount to the app. Add one line to the pod spec:

```yaml
    spec:
      serviceAccountName: webapp-sa
      securityContext:
        runAsNonRoot: true
        # ...rest as before...
```

```bash
kubectl apply -f deployment.yaml
kubectl rollout status deployment/webapp
kubectl get pod -l app=webapp -o jsonpath='{.items[0].spec.serviceAccountName}{"\n"}'
```

```
webapp-sa
```

The app now runs under its own identity.

---

## Chunk 7 — Test the permissions, both directions

Verify least privilege actually holds — the app can do what it needs and *nothing more*. `kubectl auth can-i` with the new ServiceAccount:

```bash
# should be YES — the Role grants configmap read
kubectl auth can-i list configmaps --as=system:serviceaccount:webapp:webapp-sa -n webapp
```

```
yes
```

```bash
# should be NO — the Role grants no secret access
kubectl auth can-i list secrets --as=system:serviceaccount:webapp:webapp-sa -n webapp
```

```
no
```

```bash
# should be NO — read-only role, no delete verb
kubectl auth can-i delete configmaps --as=system:serviceaccount:webapp:webapp-sa -n webapp
```

```
no
```

**`yes` to the one thing it needs, `no` to everything else** — least privilege proven. This `can-i --as=` pattern is how you audit any identity's permissions without deploying anything. Test *from inside the pod* too, to see RBAC enforced on a real API call. The pod has a mounted token; use it to hit the API:

```bash
kubectl exec deploy/webapp -- sh -c '
  TOKEN=$(cat /var/run/secrets/kubernetes.io/serviceaccount/token)
  wget -qO- --no-check-certificate --header="Authorization: Bearer $TOKEN" \
    https://kubernetes.default.svc/api/v1/namespaces/webapp/secrets | head -c 200
'
```

```
{"kind":"Status","apiVersion":"v1","status":"Failure","message":"secrets is forbidden: User \"system:serviceaccount:webapp:webapp-sa\" cannot list resource \"secrets\"...","code":403}
```

**A real `403 Forbidden`** — the API server rejected the app's attempt to read Secrets, exactly as the Role dictates. RBAC isn't advisory; it's enforced at the API. Contrast: the same call against `configmaps` would return the actual list.

---

## Chunk 8 — Manufactured failure: the over-broad grant (and why ClusterRole is dangerous)

The most common RBAC mistake is granting too much — reaching for a `ClusterRole` like `cluster-admin` or `edit` because it's easier than writing a tight Role. Let's see how sweeping that is, *without* actually inflicting it on the app. Check what the built-in `cluster-admin` allows:

```bash
kubectl auth can-i '*' '*' --as=system:serviceaccount:webapp:webapp-sa
```

```
no
```

Your SA correctly can't do everything. Now imagine someone "fixed" a permission error by binding `cluster-admin`. **Predict** what that would permit. You can preview the danger by inspecting the ClusterRole:

```bash
kubectl describe clusterrole cluster-admin
```

```
Name:         cluster-admin
PolicyRule:
  Resources  Non-Resource URLs  Resource Names  Verbs
  ---------  -----------------  --------------  -----
  *.*        [*]                []              [*]
```

`*.*` / `[*]` — **every verb on every resource in every namespace.** A pod bound to that is, if compromised, a full cluster takeover: read all Secrets everywhere, delete anything, create privileged pods. This is why the rule is: **never bind `cluster-admin` (or broad `ClusterRole`s) to a workload ServiceAccount.** Grant a narrow `Role` scoped to one namespace with only the verbs needed — which is exactly what `configmap-reader` does.

> **Role vs ClusterRole — when each is right:** use a **Role** (namespaced) for workload permissions — it can't reach beyond its namespace, containing the blast radius. Use a **ClusterRole** only for genuinely cluster-scoped needs (reading nodes, managing CRDs) or to define a reusable permission set bound per-namespace. **The default choice for an app is always a namespaced Role.** If you're reaching for ClusterRole to grant an app permissions, stop and ask whether a Role would do — it almost always would.

---

## Chunk 9 — The full hardened picture

Confirm both pillars are in place:

```bash
# securityContext: non-root + read-only root
kubectl exec deploy/webapp -- id
kubectl exec deploy/webapp -- touch /nope 2>&1 | head -1

# RBAC: own SA, least privilege
kubectl get pod -l app=webapp -o jsonpath='{.items[0].spec.serviceAccountName}{"\n"}'
kubectl auth can-i list configmaps --as=system:serviceaccount:webapp:webapp-sa -n webapp
kubectl auth can-i list secrets   --as=system:serviceaccount:webapp:webapp-sa -n webapp
```

```
uid=10001(appuser) gid=10001(appuser) groups=10001(appuser)
touch: /nope: Read-only file system
webapp-sa
yes
no
```

Non-root, read-only root filesystem with targeted writable `/tmp`, dropped capabilities, no privilege escalation — *and* a dedicated ServiceAccount that can read ConfigMaps and nothing else. That's a genuinely hardened workload: minimal blast radius inside the container, minimal authority in the cluster.

---

## Chunk 10 — Command cheat sheet

| Goal | Command |
|---|---|
| Who does the container run as? | `kubectl exec deploy/<n> -- id` |
| Test read-only filesystem | `kubectl exec deploy/<n> -- touch /x` |
| List service accounts | `kubectl get serviceaccounts` |
| A pod's ServiceAccount | `kubectl get pod <n> -o jsonpath='{.spec.serviceAccountName}'` |
| **Audit any identity's permission** | `kubectl auth can-i <verb> <resource> --as=system:serviceaccount:<ns>:<sa> -n <ns>` |
| Check your own permission | `kubectl auth can-i <verb> <resource>` |
| Apply SA + Role + RoleBinding | `kubectl apply -f rbac.yaml` |
| Inspect a (cluster)role's power | `kubectl describe clusterrole <n>` / `kubectl describe role <n>` |
| List roles & bindings | `kubectl get role,rolebinding` |

**securityContext essentials:** `runAsNonRoot`, `runAsUser`, `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`. **RBAC chain:** ServiceAccount ← RoleBinding → Role. **Default to a namespaced Role; never bind cluster-admin to a workload.**

---

## Chunk 11 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — container hardening**
1. Show the current user of the app container. Then harden it to run as UID 10001, non-root, with a read-only root filesystem, no privilege escalation, and all capabilities dropped.
2. Prove non-root and prove the read-only filesystem rejects a write.
3. The app needs to write to `/tmp`. Without disabling `readOnlyRootFilesystem`, make `/tmp` writable. Name the volume type you'd use and explain the pattern.

**Challenge B — the RBAC chain**
1. Name the four RBAC objects and, in one sentence, what each does. State the chain that connects an identity to permissions.
2. Create a dedicated ServiceAccount for the app plus a Role granting *read-only* access to ConfigMaps, bound correctly, and attach it to the Deployment. Name the field on the Role that makes it read-only.
3. Using `kubectl auth can-i --as=`, prove the SA can list ConfigMaps, cannot list Secrets, and cannot delete ConfigMaps.

**Challenge C — least privilege**
1. From inside a pod, make an authenticated API call to list Secrets and show the exact HTTP status you get back. Explain what enforced it.
2. Inspect `cluster-admin` and state precisely what it permits. Give the one-sentence rule about binding it to workloads.
3. State when to use a Role vs a ClusterRole, and the default choice for an application.

**Bonus question (mental model):** A container is perfectly hardened — non-root, read-only filesystem, all capabilities dropped — but its pod uses a ServiceAccount bound to `cluster-admin`. An attacker exploits the app. Explain why the securityContext hardening does *not* save you here, exactly what the attacker can now do, and which of the two security pillars was the real failure. Then explain the reverse: a root container with a `default` ServiceAccount that can do nothing — what's the risk there, and which pillar failed?

---

*End of Module 11. Next: Module 12 — Network Policy *(deep-dive spike)*, where we discover that by default *every pod can talk to every other pod* — a flat, open network — and lock it down: default-deny ingress, then selectively allow only the traffic the app actually needs (client → app → Redis/Postgres), proving each rule by watching connections succeed and fail.*
