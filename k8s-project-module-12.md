# Module 12 — Network Policy *(deep-dive spike)*

> **Hands-on rule:** type every command — but read the enforcement caveat first, because this module is different. By default, **every pod in your cluster can talk to every other pod, in every namespace, with no restriction.** The network is flat and wide open. NetworkPolicies close that down: default-deny, then allow only the specific traffic the app needs. This is the last deep-dive and the one your previous course barely touched.
>
> ### ⚠️ The honest enforcement caveat — read this
> **Docker Desktop's built-in networking does *not* enforce NetworkPolicies.** You can write and apply them, the API server accepts them, they show up in `kubectl get netpol` — and they do **absolutely nothing** to traffic. Enforcement requires a CNI plugin that implements policy (Calico, Cilium, Weave); Docker Desktop's default CNI doesn't. So this module is structured honestly:
> - You'll **write real, production-identical policy YAML** and apply it.
> - You'll **verify it's accepted** and learn to *read* exactly what it would do.
> - We will **not** pretend traffic gets blocked on your machine — because it won't. Every "what would happen" is labeled as the behavior on a *policy-enforcing* cluster.
> - **The silent no-op is itself the most important lesson here:** applying a NetworkPolicy and assuming you're protected — when your CNI ignores it — is a real and dangerous production mistake. You must *know* whether your cluster enforces policy.
>
> **Environment:** macOS + Docker Desktop, namespace `webapp`. Prereq: hardened `webapp` (Module 11), `redis`, `postgres`.
>
> **New this module:** the default-open model, NetworkPolicy structure, `podSelector`, ingress vs egress, default-deny, selective allow rules, namespace selectors, and how to *verify enforcement exists* before trusting it.

---

## Chunk 1 — Prove the network is wide open

Before policy, feel the default. Every pod can reach every other pod. Prove it — from the app pod, connect to Redis and Postgres (expected, they're dependencies) *and* to something it has no business reaching. First the legitimate ones:

```bash
kubectl exec deploy/webapp -- sh -c 'nc -zv redis 6379 2>&1; nc -zv postgres 5432 2>&1'
```

```
redis (10.104.30.11:6379) open
postgres (10.104.55.7:5432) open
```

Now spin up an unrelated pod that should have *no* relationship with your database, and let it hit Postgres directly:

```bash
kubectl run intruder --image=busybox --restart=Never -- sleep 3600
kubectl exec intruder -- nc -zv postgres 5432 2>&1
```

```
postgres (10.104.55.7:5432) open
```

**An unrelated pod reached your database.** Nothing stopped it — no policy exists, so the network is a free-for-all. On a real cluster this is exactly the lateral-movement path an attacker uses: compromise any pod, then reach everything else. That's the hole NetworkPolicies close.

> **Mental model:** Kubernetes networking is **default-allow** — the opposite of a firewall's default-deny. Every pod is on one flat network and can dial any other pod's IP and port. A NetworkPolicy is a **firewall rule for pod-to-pod traffic**, selected by labels. But here's the twist that makes them unlike every other Kubernetes object: **the *absence* of a policy means "allow all," and the moment *any* policy selects a pod, that pod flips to "deny all except what's explicitly allowed."** Policies are additive allow-lists layered on top of a default that changes from open to closed the instant the first policy touches a pod.

---

## Chunk 2 — Confirm whether your cluster even enforces policy

**This is the single most important operational step in the module**, and one most tutorials skip. Before trusting *any* NetworkPolicy, you must know if your CNI enforces it. The quick tell — check which CNI is running:

```bash
kubectl get pods -n kube-system | grep -iE 'calico|cilium|weave|flannel'
```

On Docker Desktop this typically returns **nothing** matching an enforcing CNI (Docker Desktop uses a simple bridge/host networking setup without policy enforcement). Compare: a cluster with `calico-node-...` or `cilium-...` pods here *does* enforce.

The definitive test is empirical: apply a default-deny policy (next chunk), then try a connection that the policy *should* block. **If it still connects, your cluster is not enforcing** — which is precisely what we'll observe on Docker Desktop. Knowing this about your environment is not optional; deploying policies to a non-enforcing cluster gives you a false sense of security that's worse than knowing you have none.

Clean up the intruder for now (we'll bring the concept back):

```bash
kubectl delete pod intruder
```

---

## Chunk 3 — The anatomy of a NetworkPolicy

A NetworkPolicy has four parts. Learn the shape once; every policy is a variation of it:

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: example
  namespace: webapp
spec:
  podSelector:            # 1. WHICH pods does this policy apply to?
    matchLabels:
      app: webapp
  policyTypes:            # 2. Ingress, Egress, or both?
    - Ingress
    - Egress
  ingress:               # 3. allowed INBOUND sources
    - from:
        - podSelector:
            matchLabels:
              role: client
  egress:                # 4. allowed OUTBOUND destinations
    - to:
        - podSelector:
            matchLabels:
              app: postgres
```

The four parts:
- **`podSelector`** — the pods this policy governs. An *empty* `podSelector: {}` means *all pods in the namespace* — the key to default-deny.
- **`policyTypes`** — does this policy restrict inbound (`Ingress`), outbound (`Egress`), or both? Critically, **naming a type with no rules for it = deny all of that type.**
- **`ingress.from`** — allowed sources (by pod label, namespace, or IP block).
- **`egress.to`** — allowed destinations.

> **The rule that trips everyone:** a NetworkPolicy is an *allow-list*, and it's *additive*. Listing `Ingress` in `policyTypes` but providing an empty `ingress:` list means "allow no inbound at all." Multiple policies selecting the same pod are *unioned* — if any policy allows a connection, it's allowed. There is no "deny" rule; you achieve deny by *not allowing*. This inversion — you can only allow, never deny — is the mental shift NetworkPolicies demand.

---

## Chunk 4 — Default-deny: the foundation

Good policy design starts by **denying everything**, then allowing back only what's needed. Create a policy that selects *all* pods and permits *no* ingress. `netpol-default-deny.yaml`:

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-ingress
  namespace: webapp
spec:
  podSelector: {}          # empty = ALL pods in namespace
  policyTypes:
    - Ingress              # Ingress named, but no ingress rules below → deny all inbound
```

```bash
kubectl apply -f netpol-default-deny.yaml
kubectl get networkpolicy
```

```
NAME                   POD-SELECTOR   AGE
default-deny-ingress   <none>         5s
```

(`netpol` is the shortname.) It's accepted and selects all pods (`POD-SELECTOR: <none>` means empty selector = everything). **On an enforcing cluster, all inbound pod traffic in `webapp` is now blocked** — the app would stop receiving requests until we add allow rules. Verify what it *would* do by reading it:

```bash
kubectl describe networkpolicy default-deny-ingress
```

```
Name:         default-deny-ingress
PodSelector:  <none> (Allowing the specific traffic to all pods in this namespace)
  Allowing ingress traffic:
    <none> (Selected pods are isolated for ingress connectivity)
Not affecting egress traffic
Policy Types: Ingress
```

`Selected pods are isolated for ingress connectivity` — the description confirms the intent: nothing inbound is allowed. **Now the honest test on Docker Desktop** — try to reach the app, which an enforcing cluster would block:

```bash
kubectl run tester --image=busybox --restart=Never -- sleep 3600
kubectl exec tester -- nc -zv webapp 80 2>&1
```

```
webapp (10.104.12.55:80) open
```

**It still connects** — because Docker Desktop doesn't enforce. On Calico/Cilium this would time out and fail. This is the silent no-op made visible: the policy is *there*, correctly written, describing a deny — and traffic sails through anyway. **File this feeling away: "applied" ≠ "enforced."**

---

## Chunk 5 — Selective allow: let the client reach the app

With default-deny as the base (on an enforcing cluster), you add narrow allow rules. The app needs to receive traffic — but only from legitimate clients, not from *any* pod. Model a client with a label and allow only that. `netpol-allow-client-to-app.yaml`:

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-client-to-webapp
  namespace: webapp
spec:
  podSelector:
    matchLabels:
      app: webapp            # applies to the app pods
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              role: client   # ONLY pods labeled role=client may connect
      ports:
        - protocol: TCP
          port: 5000
```

Read it: "pods labeled `app: webapp` accept inbound TCP:5000 *only* from pods labeled `role: client`." Everything else inbound stays denied by the default-deny base. Apply:

```bash
kubectl apply -f netpol-allow-client-to-app.yaml
kubectl get netpol
```

```
NAME                     POD-SELECTOR   AGE
allow-client-to-webapp   app=webapp     2m
default-deny-ingress     <none>         5m
```

Two policies now, unioned. **On an enforcing cluster:** a pod labeled `role: client` reaches the app on 5000; an unlabeled pod is refused. Demonstrate the *labeling* that would matter — create both a client and a non-client and note that on Docker Desktop *both* connect (no enforcement), but you can see which one the policy *would* permit:

```bash
kubectl run good-client --image=busybox --labels="role=client" --restart=Never -- sleep 3600
kubectl run bad-client  --image=busybox --restart=Never -- sleep 3600

# On an ENFORCING cluster: good-client → open, bad-client → timeout.
# On Docker Desktop: both show "open" (policy not enforced).
kubectl exec good-client -- nc -zv webapp 5000 2>&1
kubectl exec bad-client  -- nc -zv webapp 5000 2>&1
```

```
webapp (10.104.12.55:5000) open      # good-client — would be allowed anywhere
webapp (10.104.12.55:5000) open      # bad-client — would be BLOCKED on an enforcing cluster
```

The second `open` is the teaching moment: the policy clearly says `bad-client` shouldn't connect, yet it does — because enforcement is absent. On Calico, that second line reads `nc: timed out`.

---

## Chunk 6 — Egress: control what the app can reach *out* to

Ingress guards who comes *in*; egress guards where a pod can go *out*. Locking egress is powerful — if the app is compromised, egress rules stop it from phoning home or scanning the cluster. Allow the app to reach *only* Redis, Postgres, and DNS — nothing else. `netpol-app-egress.yaml`:

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: webapp-egress
  namespace: webapp
spec:
  podSelector:
    matchLabels:
      app: webapp
  policyTypes:
    - Egress
  egress:
    # allow DNS (or nothing resolves) — kube-dns runs in kube-system on UDP/TCP 53
    - to:
        - namespaceSelector: {}
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
    # allow Redis
    - to:
        - podSelector:
            matchLabels:
              app: redis
      ports:
        - protocol: TCP
          port: 6379
    # allow Postgres
    - to:
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 5432
```

Three allow-blocks, and note the **DNS gotcha** called out in the comment: if you lock egress and *forget to allow DNS (port 53)*, the app can't resolve `redis` or `postgres` as names and everything breaks with confusing "unknown host" errors — even though your Redis/Postgres rules look correct. **Allowing DNS egress is the single most-forgotten NetworkPolicy rule.** Apply and read it:

```bash
kubectl apply -f netpol-app-egress.yaml
kubectl describe netpol webapp-egress | grep -A15 "Allowing egress"
```

**On an enforcing cluster:** the app reaches Redis:6379, Postgres:5432, and DNS:53 — and *nothing else*. An attempt by the app to reach, say, an external IP or another pod would be dropped. On Docker Desktop it's advisory only, but the YAML is exactly what you'd ship.

> **The egress DNS trap, stated plainly:** the moment you apply *any* egress policy to a pod, that pod can only egress to what you explicitly allow — and DNS resolution is egress. Forget port 53 and your app can still be "allowed" to reach Postgres by IP but unable to *find* it by name. Always include the DNS allow rule in any egress policy.

---

## Chunk 7 — Cross-namespace rules (the concept)

So far everything's in `webapp`. Real clusters restrict *cross-namespace* traffic too — e.g. "only pods in the `frontend` namespace may reach my app." That uses `namespaceSelector`, which matches on *namespace labels*. The shape:

```yaml
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: frontend   # only the 'frontend' namespace
          podSelector:
            matchLabels:
              role: client                              # AND pods labeled role=client there
```

The subtlety worth knowing: `namespaceSelector` + `podSelector` **in the same `from` entry** means "pods matching *both*" (client pods *in* frontend). As **separate list entries** it means "*either*" (any pod in frontend, OR client pods anywhere). That AND-vs-OR distinction based on list structure is the most common cross-namespace policy bug. We won't apply this (single-namespace project), but recognize the pattern — it's how multi-team clusters wall tenants off from each other.

---

## Chunk 8 — Clean up and the takeaway

Remove the policies (they're inert here anyway) and the test pods:

```bash
kubectl delete netpol --all -n webapp
kubectl delete pod tester good-client bad-client --ignore-not-found
kubectl get netpol
```

```
No resources found in webapp namespace.
```

What you've learned is fully portable even though you couldn't watch it enforce: the **policy YAML is identical** on any cluster; only *your CNI* decides whether it bites. When you deploy to EKS/GKE/AKS or anything running Calico or Cilium, these exact files will actually block traffic.

> **The three takeaways to keep:**
> 1. **Kubernetes networking is default-allow.** Any pod reaches any pod until a policy says otherwise.
> 2. **A policy selecting a pod flips it to default-deny** for the named `policyTypes`; you then allow back specifics. You can only *allow*, never *deny*.
> 3. **"Applied" ≠ "enforced."** Always confirm your CNI supports NetworkPolicy before trusting it — the silent no-op you saw on Docker Desktop is a real production trap.

---

## Chunk 9 — Command cheat sheet

| Goal | Command |
|---|---|
| List network policies | `kubectl get networkpolicy` (`netpol`) |
| Read what a policy does | `kubectl describe netpol <n>` |
| Check for an enforcing CNI | `kubectl get pods -n kube-system \| grep -iE 'calico\|cilium\|weave'` |
| Test pod→pod reachability | `kubectl exec <pod> -- nc -zv <svc> <port>` |
| Apply a policy | `kubectl apply -f <netpol>.yaml` |
| Delete all policies in ns | `kubectl delete netpol --all -n <ns>` |

**Structure:** `podSelector` (who it governs; `{}` = all) · `policyTypes` (Ingress/Egress) · `ingress.from` / `egress.to` (allow-lists). **Empty rule list for a named type = deny all of that type.** **Always allow DNS (port 53) in egress policies.**

---

## Chunk 10 — Checkpoint challenges

Do these from memory — no scrolling up.

**Challenge A — the open network & the caveat**
1. From an unrelated pod, connect to Postgres and show it succeeds. Explain in one sentence why, in terms of Kubernetes' default networking model.
2. State how you'd determine whether *your specific cluster* actually enforces NetworkPolicy, and why applying policies to a non-enforcing cluster is dangerous.
3. What does it mean that Kubernetes networking is "default-allow," and what flips a given pod to "default-deny"?

**Challenge B — default-deny then allow**
1. Write a policy that denies all ingress to every pod in the namespace. Name the two fields that combine to mean "deny all inbound," and explain the empty `podSelector: {}`.
2. Add a policy allowing only pods labeled `role: client` to reach the app on port 5000. On an *enforcing* cluster, what happens to a client pod vs a non-client pod?
3. Explain why NetworkPolicies are described as additive allow-lists with no deny rule.

**Challenge C — egress & the DNS trap**
1. Write an egress policy letting the app reach only Redis, Postgres, and DNS. Which rule is the one people forget, and what confusing symptom results from omitting it?
2. Explain the AND-vs-OR distinction between putting `namespaceSelector` and `podSelector` in the same `from` entry vs separate entries.
3. State the three portable takeaways about NetworkPolicy that hold regardless of whether your cluster enforces them.

**Bonus question (mental model):** You apply a perfect default-deny + selective-allow policy set to your production namespace and confirm `kubectl get netpol` lists them all. A week later you discover any pod can still reach your database. The YAML is flawless. Explain the most likely cause, the one command you should have run *before* trusting the policies, and why this failure mode is more dangerous than having written no policies at all.

---

*End of Module 12. Next: Module 13 — Production Resilience, the capstone: PodDisruptionBudgets to survive node maintenance, a tuned rolling-update strategy, graceful shutdown with preStop hooks and termination grace periods, and finally Ingress to give the whole app a real front door — pulling every thread of the course into a production-shaped whole.*
