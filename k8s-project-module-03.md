# Module 3 — Talking to Your App: Services

> **Hands-on rule:** type every command. Right now you have three `webapp` pods, each with its own `10.x` IP that changes every time a pod restarts. That's unusable — you can't hardcode an address that vanishes on the next rollout. This module gives your pods a **single stable address** that load-balances across all of them, survives restarts and rollouts, and lets other pods find them by name. That thing is a **Service**.
>
> **Environment:** macOS + Docker Desktop, namespace `webapp`. Prereq: the `webapp` Deployment from Module 2 running at 3/3. Quick check: `kubectl get deploy webapp`. If it's gone, `kubectl apply -f deployment.yaml` first.
>
> **Reaching the app:** we use `kubectl port-forward` for every browser/curl test — it's the reliable path on Docker Desktop and it works cleanly against Services.
>
> **New this module:** Services (ClusterIP, NodePort), label selectors as the wiring, Endpoints, in-cluster DNS, and the `port` vs `targetPort` distinction that trips up everyone once.

---

## Chunk 1 — The problem, made concrete

Prove the pain before curing it. List your pods with their IPs:

```bash
kubectl get pods -o wide
```

```
NAME                       READY   STATUS    RESTARTS   AGE   IP           NODE
webapp-6d4f8c9b7-4tzlq     1/1     Running   0          20m   10.1.0.21    docker-desktop
webapp-6d4f8c9b7-8xw6r     1/1     Running   0          20m   10.1.0.22    docker-desktop
webapp-6d4f8c9b7-mp2nd     1/1     Running   0          20m   10.1.0.23    docker-desktop
```

Three different IPs. Now delete one and watch its replacement get a *brand new* IP:

```bash
kubectl delete pod -l app=webapp | head -1
kubectl get pods -o wide
```

```
NAME                       READY   STATUS    RESTARTS   AGE   IP           NODE
webapp-6d4f8c9b7-8xw6r     1/1     Running   0          21m   10.1.0.22    docker-desktop
webapp-6d4f8c9b7-mp2nd     1/1     Running   0          21m   10.1.0.23    docker-desktop
webapp-6d4f8c9b7-x9k2p     1/1     Running   0          4s    10.1.0.24    docker-desktop   # NEW ip
```

`10.1.0.21` is gone; `10.1.0.24` took its place. **Pod IPs are ephemeral.** Any client that memorized `10.1.0.21` is now talking to nothing. You need an address that *doesn't* move.

> **Mental model:** A Service is a **stable front door with a fixed IP and a DNS name** that sits in front of a shifting set of pods. It watches which pods match its label selector and load-balances traffic across whichever ones are healthy right now. Pods come and go; the Service's address never changes. It's the receptionist who always has the same phone number, and knows which employees are in the building today.

---

## Chunk 2 — Your first Service: ClusterIP

The default Service type is **ClusterIP** — it gets a virtual IP reachable *only from inside the cluster*. That's the right default: most services (your API talking to Redis, to Postgres) never need to be exposed to the outside world.

Create `service.yaml`:

```yaml
apiVersion: v1
kind: Service
metadata:
  name: webapp
  namespace: webapp
  labels:
    app: webapp
spec:
  type: ClusterIP
  selector:
    app: webapp
  ports:
    - name: http
      port: 80
      targetPort: 5000
```

The three fields that matter, and the one everyone confuses:

- **`selector: app: webapp`** — this is the wiring. The Service sends traffic to *any pod labeled `app: webapp`* — which is exactly the label your Deployment's pod template stamps on. This is why labels were planted so carefully in Modules 1–2. **Nothing physically connects the Service to the Deployment; they're linked only by this shared label.** That loose coupling is deliberate and powerful.
- **`port: 80`** — the port the *Service* listens on. Clients hit `webapp:80`.
- **`targetPort: 5000`** — the port on the *pod* to forward to. Your Flask app listens on 5000.

> **The distinction to burn in:** `port` = the front door (what clients dial on the Service). `targetPort` = the back door (what the pod actually listens on). Traffic enters on `port`, gets forwarded to `targetPort`. Mix them up and you get "connection refused" — which we'll cause on purpose in Chunk 8.

Apply it and look:

```bash
kubectl apply -f service.yaml
kubectl get svc
```

```
NAME     TYPE        CLUSTER-IP      EXTERNAL-IP   PORT(S)   AGE
webapp   ClusterIP   10.104.12.55    <none>        80/TCP    6s
```

That `CLUSTER-IP` (`10.104.12.55`) is stable — it will *not* change when pods restart. Note it's from a different range than pod IPs (`10.104.x` service range vs `10.1.x` pod range); Kubernetes carves out separate spaces.

---

## Chunk 3 — Endpoints: proof the selector found the pods

How do you know the Service actually connected to your pods? The Service doesn't track pods directly — it maintains an **Endpoints** (or **EndpointSlice**) list: the real pod IPs that currently match its selector. This is the single best debugging tool for "my Service isn't routing."

```bash
kubectl get endpoints webapp
```

```
NAME     ENDPOINTS                                      AGE
webapp   10.1.0.22:5000,10.1.0.23:5000,10.1.0.24:5000   2m
```

**Three IPs, all on port 5000 — one per running pod.** This is your confirmation the selector matched. The newer, richer form:

```bash
kubectl get endpointslices -l kubernetes.io/service-name=webapp
```

**Predict:** if you scale the Deployment, what happens to this list?

```bash
kubectl scale deployment webapp --replicas=5
kubectl get endpoints webapp
```

```
NAME     ENDPOINTS                                                              AGE
webapp   10.1.0.22:5000,10.1.0.23:5000,10.1.0.24:5000 + 2 more...               3m
```

The Endpoints list grew to 5 automatically — the Service tracks pods live via the selector. Scale back down:

```bash
kubectl scale deployment webapp --replicas=3
```

> **The #1 Service failure in real life:** empty Endpoints. If `kubectl get endpoints <svc>` shows `<none>`, the Service's selector matches *no pods* — a label typo. The Service exists, has an IP, and routes traffic into the void. Always check Endpoints first. We'll manufacture this exact failure in Chunk 8.

---

## Chunk 4 — Reaching the Service from your Mac (port-forward)

A ClusterIP is internal-only, so you can't curl it directly from macOS. `port-forward` tunnels a local port straight to the Service:

```bash
kubectl port-forward service/webapp 8080:80
```

```
Forwarding from 127.0.0.1:8080 -> 5000
Forwarding from [::1]:8080 -> 5000
```

Leave that running. In a **second terminal**, hit it repeatedly and watch the `pod` field change — that's the load-balancing:

```bash
curl -s localhost:8080 ; echo
curl -s localhost:8080 ; echo
curl -s localhost:8080 ; echo
```

```
{"message":"webapp-api is alive","pod":"webapp-6d4f8c9b7-8xw6r","version":"1.0"}
{"message":"webapp-api is alive","pod":"webapp-6d4f8c9b7-mp2nd","version":"1.0"}
{"message":"webapp-api is alive","pod":"webapp-6d4f8c9b7-x9k2p","version":"1.0"}
```

**Different `pod` values across requests** — the Service is spreading traffic across all three pods. That's the whole point: one address, many backends, automatic distribution. (Note the forward maps `localhost:8080 → Service port 80 → pod targetPort 5000`. The `8080:80` is `local:service-port`.)

`Ctrl+C` the port-forward when done. It's a foreground tunnel — closing it stops forwarding but touches nothing in the cluster.

> **port-forward vs the real world:** `port-forward` is a *developer/debug* tool — a private tunnel from your laptop. It is **not** how real users reach an app (that's Ingress/LoadBalancer, Module 13). But on Docker Desktop it's the cleanest, most reliable way to test, so it's our standard throughout.

---

## Chunk 5 — The real magic: in-cluster DNS

The stable IP is nice, but you'd never hardcode `10.104.12.55` either. Kubernetes runs an internal DNS server (CoreDNS, in `kube-system`) that gives every Service a **name**. Any pod can reach the Service by name. Prove it — exec into one pod and call the Service by name:

```bash
kubectl exec deploy/webapp -- wget -qO- webapp
```

```
{"message":"webapp-api is alive","pod":"webapp-...","version":"1.0"}
```

It resolved `webapp` to the Service IP and routed to a pod. (No `:5000` needed — the Service listens on port 80, its default, so bare `webapp` works.) The DNS name has a full form:

```
<service-name>.<namespace>.svc.cluster.local
```

So the fully-qualified name is `webapp.webapp.svc.cluster.local`. Within the *same* namespace, the short name `webapp` suffices. From *another* namespace, you'd use `webapp.webapp`. See it resolve:

```bash
kubectl exec deploy/webapp -- nslookup webapp
```

```
Name:      webapp.webapp.svc.cluster.local
Address 1: 10.104.12.55 webapp.webapp.svc.cluster.local
```

> **This is how the whole app will wire together.** In Module 5, your `webapp-api` pods will reach Redis at `redis:6379` and Postgres at `postgres:5432` — just service names, no IPs, no config. DNS + Services is the backbone of service-to-service communication. Every "how does my app find the database?" question ends here.

---

## Chunk 6 — NodePort: reaching a Service without port-forward

`ClusterIP` is internal. **NodePort** opens a port on the node itself, so the Service is reachable from outside the cluster — on Docker Desktop, that means straight from your Mac's `localhost`, no tunnel.

Rather than change your main Service, create a *second* one pointing at the same pods. Create `service-nodeport.yaml`:

```yaml
apiVersion: v1
kind: Service
metadata:
  name: webapp-nodeport
  namespace: webapp
  labels:
    app: webapp
spec:
  type: NodePort
  selector:
    app: webapp
  ports:
    - name: http
      port: 80
      targetPort: 5000
      nodePort: 30080
```

New field **`nodePort: 30080`** — the port opened on the node. It must be in the range **30000–32767** (Kubernetes reserves that band for NodePorts). Omit it and Kubernetes picks a random one in that range.

```bash
kubectl apply -f service-nodeport.yaml
kubectl get svc
```

```
NAME              TYPE        CLUSTER-IP      EXTERNAL-IP   PORT(S)        AGE
webapp            ClusterIP   10.104.12.55    <none>        80/TCP         15m
webapp-nodeport   NodePort    10.108.44.90    <none>        80:30080/TCP   5s
```

The `80:30080/TCP` shows the mapping: Service port 80, exposed on node port 30080. Because Docker Desktop's node *is* your Mac, hit it directly — no port-forward:

```bash
curl -s localhost:30080 ; echo
curl -s localhost:30080 ; echo
```

```
{"message":"webapp-api is alive","pod":"webapp-...","version":"1.0"}
{"message":"webapp-api is alive","pod":"webapp-...","version":"1.0"}
```

Works from the browser too: <http://localhost:30080>.

> **When to use which:** `ClusterIP` for internal service-to-service (the default, most of your app). `NodePort` for quick external access in dev/on-Docker-Desktop. `LoadBalancer`/`Ingress` for real production external traffic (Module 13). NodePort is a bit of a blunt instrument — a raw port number per service — which is exactly why Ingress exists. We'll keep the ClusterIP `webapp` as the app's real internal address and treat this NodePort as a dev convenience.

---

## Chunk 7 — The three port numbers, untangled once and for all

You've now met three "port" concepts. Everyone conflates them once; here they are side by side, tracing a single request through the NodePort Service:

```
your Mac                node (docker-desktop)         Service            pod
curl localhost:30080  →  nodePort: 30080          →   port: 80       →   targetPort: 5000
                         (opens on node)              (Service's VIP)     (Flask listens here)
```

- **`nodePort` (30080)** — the door on the *node*, reachable from outside. NodePort Services only.
- **`port` (80)** — the door on the *Service's* cluster IP. What in-cluster clients and DNS names use.
- **`targetPort` (5000)** — the door on the *pod*, where your app actually listens.

Read it as a relay: outside traffic lands on `nodePort`, gets handed to the Service's `port`, which forwards to the pod's `targetPort`. For a plain ClusterIP there's no `nodePort` — traffic enters at `port` and exits at `targetPort`. Keep this diagram; it dissolves 90% of Service confusion.

---

## Chunk 8 — Manufactured failure: the Service that routes to nothing

The most common Service bug: a selector that matches no pods. Let's build it deliberately and diagnose it the professional way.

Create `service-broken.yaml` — identical to your working Service, but with a typo'd selector:

```yaml
apiVersion: v1
kind: Service
metadata:
  name: webapp-broken
  namespace: webapp
spec:
  type: ClusterIP
  selector:
    app: webbapp        # <-- typo: 'webbapp', not 'webapp'
  ports:
    - name: http
      port: 80
      targetPort: 5000
```

**Predict:** will `kubectl apply` reject this (like Module 2's label mismatch), or accept it and fail silently?

```bash
kubectl apply -f service-broken.yaml
kubectl get svc webapp-broken
```

```
service/webapp-broken created
NAME            TYPE        CLUSTER-IP     EXTERNAL-IP   PORT(S)   AGE
webapp-broken   ClusterIP   10.109.7.33    <none>        80/TCP    3s
```

**It applied cleanly.** A Service with a bad selector is perfectly valid YAML — Kubernetes has no way to know `webbapp` is a typo. This is far nastier than an admission-time rejection, because everything *looks* fine. The only way to catch it is Endpoints:

```bash
kubectl get endpoints webapp-broken
```

```
NAME            ENDPOINTS   AGE
webapp-broken   <none>      30s
```

**`<none>`** — the smoking gun. The selector matched zero pods, so the Service has no backends. Any request to it hangs or refuses. Confirm the failure end-to-end with port-forward:

```bash
kubectl port-forward service/webapp-broken 8081:80
# in another terminal:
curl -s --max-time 5 localhost:8081 ; echo "exit: $?"
```

```
exit: 28        # curl timed out — nothing behind the Service
```

**The diagnostic reflex to lock in:** Service not working → `kubectl get endpoints <svc>` → if `<none>`, your selector doesn't match your pods' labels. Cross-check the labels:

```bash
kubectl get pods --show-labels | head -2      # what labels do the pods actually have?
kubectl describe svc webapp-broken | grep -i selector   # what is the Service looking for?
```

```
NAME                     ...  LABELS
webapp-6d4f8c9b7-8xw6r   ...  app=webapp,pod-template-hash=6d4f8c9b7
...
Selector:  app=webbapp
```

Pods say `app=webapp`; Service seeks `app=webbapp`. Mismatch found. Clean up:

```bash
kubectl delete -f service-broken.yaml
```

> This "valid YAML, silently broken" failure is why Endpoints is the first thing to check for any routing problem — and it recurs identically for network policies (Module 12) that accidentally cut off traffic to healthy pods.

---

## Chunk 9 — Inspecting Services

The full picture, human-readable:

```bash
kubectl describe svc webapp
```

```
Name:              webapp
Namespace:         webapp
Selector:          app=webapp
Type:              ClusterIP
IP:                10.104.12.55
Port:              http  80/TCP
TargetPort:        5000/TCP
Endpoints:         10.1.0.22:5000,10.1.0.23:5000,10.1.0.24:5000
```

That single view shows selector, type, IP, the port mapping, *and* the resolved Endpoints — often all you need. Pull one field with `-o jsonpath` (the ring from earlier, respun):

```bash
kubectl get svc webapp -o jsonpath='{.spec.clusterIP}{"\n"}'
kubectl get svc webapp -o jsonpath='{.spec.ports[0].targetPort}{"\n"}'
```

And a fast imperative way to create a Service without YAML — Kubernetes writes the selector and ports for you by reading the Deployment (great for throwaways; use YAML for anything durable):

```bash
kubectl expose deployment webapp --name=webapp-quick --port=80 --target-port=5000
kubectl get svc webapp-quick
kubectl delete svc webapp-quick
```

---

## Chunk 10 — Clean end state

Leave the app reachable for Module 4. Keep the `webapp` Deployment and the `webapp` ClusterIP Service; remove the NodePort and any experiments:

```bash
kubectl delete svc webapp-nodeport --ignore-not-found
kubectl delete svc webapp-broken --ignore-not-found
kubectl get deploy,svc,endpoints
```

```
NAME                     READY   UP-TO-DATE   AVAILABLE   AGE
deployment.apps/webapp   3/3     3            3           45m

NAME             TYPE        CLUSTER-IP     EXTERNAL-IP   PORT(S)   AGE
service/webapp   ClusterIP   10.104.12.55   <none>        80/TCP    20m

NAME                ENDPOINTS                                      AGE
endpoints/webapp    10.1.0.22:5000,10.1.0.23:5000,10.1.0.24:5000   20m
```

Deployment at 3/3, one ClusterIP Service with three healthy Endpoints. That's a clean, routable app.

---

## Chunk 11 — Command cheat sheet

| Goal | Command |
|---|---|
| List services | `kubectl get svc` |
| Apply a Service manifest | `kubectl apply -f service.yaml` |
| **Check a Service's backends** | `kubectl get endpoints <svc>` |
| EndpointSlices (newer form) | `kubectl get endpointslices -l kubernetes.io/service-name=<svc>` |
| Service full detail | `kubectl describe svc <svc>` |
| Reach a Service from your Mac | `kubectl port-forward service/<svc> 8080:80` |
| Reach a NodePort directly | `curl localhost:<30000-32767>` |
| Resolve a Service by DNS (in-cluster) | `kubectl exec deploy/<n> -- nslookup <svc>` |
| Call a Service by name (in-cluster) | `kubectl exec deploy/<n> -- wget -qO- <svc>` |
| Create a Service imperatively | `kubectl expose deployment <n> --port=80 --target-port=5000` |
| Show pod labels | `kubectl get pods --show-labels` |
| One field from a Service | `kubectl get svc <svc> -o jsonpath='{.spec.clusterIP}'` |

---

## Chunk 12 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — stable address & load-balancing**
1. Confirm the `webapp` ClusterIP Service exists and note its cluster IP.
2. Show its Endpoints. How many, and why that number?
3. Port-forward to it and curl three times — what field in the JSON proves load-balancing, and why does it change?
4. Delete one backing pod, then re-check Endpoints. Explain what updated the list and how fast.

**Challenge B — DNS & the port trio**
1. From inside a `webapp` pod, reach the Service by its short DNS name. Write out its fully-qualified name.
2. In one sentence each, define `port`, `targetPort`, and `nodePort`, and trace a request from `curl localhost:30080` through all three.
3. Create a NodePort Service on `30090`, curl it from your Mac without port-forward, then delete it.

**Challenge C — the silent failure**
1. Create a Service whose selector is `app: nope`. Does it apply? What does `get endpoints` show?
2. State the one-command diagnostic reflex for "my Service isn't routing," and the two things you'd cross-check to find the mismatch.
3. Clean up so only the `webapp` Deployment and `webapp` ClusterIP Service remain.

**Bonus question (mental model):** Nothing in `service.yaml` names `deployment.yaml`, yet traffic to the Service reaches the Deployment's pods. Explain the *only* thing linking them, and describe what would happen to routing if you changed the Deployment's pod-template label from `app: webapp` to `app: webapp-v2` but left the Service's selector as `app: webapp`. Which command would reveal the breakage instantly?

---

*End of Module 3. Next: Module 4 — Config & Secrets: Externalizing the App, where we rip hardcoded configuration out of the image and inject it at runtime with ConfigMaps and Secrets — the groundwork for wiring in Redis and Postgres in Module 5.*
