#!/usr/bin/env python3
from kubernetes import client, config
import requests, subprocess, sys
from datetime import datetime
from collections import defaultdict

# --- set colors ---
GREEN  = "\033[92m"
YELLOW = "\033[93m"
RED    = "\033[91m"
CYAN   = "\033[96m"
BLUE   = "\033[94m"
RESET  = "\033[0m"
BOLD   = "\033[1m"
DIM    = "\033[2m"

# --- set your region ---
AZURE_REGION = "westeurope"  # change region : westeurope, eastus, northeurope, etc.

# fallback if API doesnot respond
PRICE_FALLBACK = {
    "standard_d2a_v4":    0.085,
    "standard_d4a_v4":    0.170,
    "standard_d2as_v4":   0.085,
    "standard_d4as_v4":   0.170,
    "standard_d2ads_v5":  0.096,
    "standard_d4ads_v5":  0.192,
    "standard_d2ads_v6":  0.096,
    "standard_d4ads_v6":  0.181,
    "standard_d2s_v3":    0.096,
    "standard_d4s_v3":    0.192,
    "standard_d8s_v3":    0.384,
    "standard_d2s_v5":    0.096,
    "standard_d4s_v5":    0.192,
    "standard_b2s":       0.046,
    "standard_b4ms":      0.166,
    "standard_b2ms":      0.083,
}

NS_COLORS = [CYAN, BLUE, YELLOW, GREEN, "\033[95m", "\033[93m"]


def get_azure_price(vm_size: str, region: str) -> float:
    try:
        url = "https://prices.azure.com/api/retail/prices"
        params = {
            "api-version": "2023-01-01-preview",
            "$filter": (
                f"serviceName eq 'Virtual Machines' "
                f"and armRegionName eq '{region}' "
                f"and armSkuName eq '{vm_size}' "
                f"and priceType eq 'Consumption'"
            )
        }
        r = requests.get(url, params=params, timeout=8)
        r.raise_for_status()
        items = r.json().get("Items", [])
        for item in items:
            product = item.get("productName", "")
            sku     = item.get("skuName", "")
            if "Windows" in product:
                continue
            if "Spot" in sku or "Low Priority" in sku:
                continue
            return item["retailPrice"]
    except Exception as e:
        print(f"{YELLOW}[!] Price API: {vm_size} — {e}{RESET}")
    return PRICE_FALLBACK.get(vm_size.lower(), 0.0)


def get_node_metrics() -> dict:
    try:
        out = subprocess.check_output(
            ["kubectl", "top", "nodes", "--no-headers"],
            stderr=subprocess.DEVNULL
        ).decode()
        metrics = {}
        for line in out.strip().splitlines():
            parts = line.split()
            if len(parts) < 5:
                continue
            metrics[parts[0]] = {
                "cpu": int(parts[2].replace("%", "")),
                "mem": int(parts[4].replace("%", ""))
            }
        return metrics
    except Exception as e:
        print(f"{RED}[!] kubectl top nodes failed: {e}{RESET}")
        return {}


def get_pod_metrics() -> dict:
    """kubectl top pods -> {namespace/pod: {cpu_m, mem_mi}}"""
    try:
        out = subprocess.check_output(
            ["kubectl", "top", "pods", "--all-namespaces", "--no-headers"],
            stderr=subprocess.DEVNULL
        ).decode()
        result = {}
        for line in out.strip().splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            ns, pod = parts[0], parts[1]
            cpu_raw = parts[2]
            mem_raw = parts[3]

            cpu_m = int(cpu_raw.replace("m", "")) if "m" in cpu_raw else int(float(cpu_raw) * 1000)

            if "Ki" in mem_raw:
                mem_mi = int(mem_raw.replace("Ki", "")) // 1024
            elif "Gi" in mem_raw:
                mem_mi = int(float(mem_raw.replace("Gi", "")) * 1024)
            else:
                mem_mi = int(mem_raw.replace("Mi", ""))

            result[f"{ns}/{pod}"] = {"cpu_m": cpu_m, "mem_mi": mem_mi}
        return result
    except:
        return {}


def get_pods_detail() -> dict:
    """Return {node_name: [pod_info, ...]}"""
    try:
        v1 = client.CoreV1Api()
        pods = v1.list_pod_for_all_namespaces(watch=False).items
        pod_metrics = get_pod_metrics()

        node_pods = defaultdict(list)
        for pod in pods:
            node = pod.spec.node_name
            if not node:
                continue

            ns    = pod.metadata.namespace
            name  = pod.metadata.name
            phase = pod.status.phase or "Unknown"

            cpu_req_m  = 0
            mem_req_mi = 0
            for c in (pod.spec.containers or []):
                if c.resources and c.resources.requests:
                    r = c.resources.requests
                    if "cpu" in r:
                        v = r["cpu"]
                        cpu_req_m += int(v[:-1]) if v.endswith("m") else int(float(v) * 1000)
                    if "memory" in r:
                        v = r["memory"]
                        if v.endswith("Ki"):
                            mem_req_mi += int(v[:-2]) // 1024
                        elif v.endswith("Mi"):
                            mem_req_mi += int(v[:-2])
                        elif v.endswith("Gi"):
                            mem_req_mi += int(float(v[:-2]) * 1024)

            pm = pod_metrics.get(f"{ns}/{name}", {})
            node_pods[node].append({
                "namespace":  ns,
                "name":       name,
                "status":     phase,
                "cpu_req_m":  cpu_req_m,
                "mem_req_mi": mem_req_mi,
                "cpu_m":      pm.get("cpu_m", 0),
                "mem_mi":     pm.get("mem_mi", 0),
            })
        return node_pods
    except Exception as e:
        print(f"{RED}[!] get_pods_detail: {e}{RESET}")
        return {}


def get_namespace_summary(node_pods: dict) -> dict:
    result = {}
    for node, pods in node_pods.items():
        ns_map = defaultdict(lambda: {"pods": 0, "cpu_req_m": 0, "mem_req_mi": 0, "cpu_m": 0, "mem_mi": 0})
        for p in pods:
            ns = p["namespace"]
            ns_map[ns]["pods"]       += 1
            ns_map[ns]["cpu_req_m"]  += p["cpu_req_m"]
            ns_map[ns]["mem_req_mi"] += p["mem_req_mi"]
            ns_map[ns]["cpu_m"]      += p["cpu_m"]
            ns_map[ns]["mem_mi"]     += p["mem_mi"]
        result[node] = dict(ns_map)
    return result


def bar(pct: int, width: int = 16) -> str:
    filled = max(0, min(width, int(width * pct / 100)))
    color  = RED if pct >= 85 else (YELLOW if pct >= 70 else GREEN)
    return f"{color}{'█' * filled}{'░' * (width - filled)}{RESET}"


def pct_color(pct) -> str:
    return RED if pct >= 85 else (YELLOW if pct >= 70 else GREEN)


def status_icon(status: str) -> str:
    return {
        "Running":   f"{GREEN}●{RESET}",
        "Pending":   f"{YELLOW}◌{RESET}",
        "Failed":    f"{RED}✕{RESET}",
        "Succeeded": f"{DIM}✓{RESET}",
    }.get(status, f"{DIM}?{RESET}")


def parse_vcpu(alloc: dict) -> int:
    raw = alloc.get("cpu", "0")
    if raw.endswith("m"):
        return max(1, round(int(raw[:-1]) / 1000))
    return int(raw)


def parse_mem_gb(alloc: dict) -> float:
    raw = alloc.get("memory", "0Ki")
    if raw.endswith("Ki"):  return int(raw[:-2]) / 1024 / 1024
    if raw.endswith("Mi"):  return int(raw[:-2]) / 1024
    if raw.endswith("Gi"):  return float(raw[:-2])
    return 0.0


def fmt_cpu(m: int) -> str:
    return f"{m/1000:.2f}c" if m >= 1000 else f"{m}m"


def fmt_mem(mi: int) -> str:
    return f"{mi/1024:.1f}G" if mi >= 1024 else f"{mi}M"


def ns_color(ns: str, ns_index: dict) -> str:
    if ns not in ns_index:
        ns_index[ns] = NS_COLORS[len(ns_index) % len(NS_COLORS)]
    return ns_index[ns]


# ─────────────────────────────────────────────────────────────
def print_nodes_table(nodes_data: list):
    W = 182
    print("─" * W)
    print(
        f"{'Node Name':<48} "
        f"{'VM Size':<22} "
        f"{'Pool':<14} "
        f"{'$/hr':>7}  "
        f"{'vCPU':>4}  "
        f"{'RAM':>7}  "
        f"{'CPU Utilization':<26} "
        f"{'Mem Utilization':<26} "
        f"{'Pods':>4}"
    )
    print("─" * W)
    for n in nodes_data:
        price_str = f"${n['price']:.4f}" if n['price'] > 0 else f"{RED}N/A   {RESET}"
        print(
            f"{DIM}{n['name']:<48}{RESET} "
            f"{n['vm']:<22} "
            f"{n['pool']:<14} "
            f"{price_str:>7}  "
            f"{n['vcpu']:>4}  "
            f"{n['mem_gb']:>6.1f}G  "
            f"[{bar(n['cpu_pct'])}] {pct_color(n['cpu_pct'])}{n['cpu_pct']:>3}%{RESET}  "
            f"[{bar(n['mem_pct'])}] {pct_color(n['mem_pct'])}{n['mem_pct']:>3}%{RESET}  "
            f"{n['pods_total']:>4}"
        )
    print("─" * W)


def print_totals(nodes_data: list):
    total_cost = sum(n["price"]      for n in nodes_data)
    total_vcpu = sum(n["vcpu"]       for n in nodes_data)
    total_ram  = sum(n["mem_gb"]     for n in nodes_data)
    total_pods = sum(n["pods_total"] for n in nodes_data)
    avg_cpu    = sum(n["cpu_pct"]    for n in nodes_data) / len(nodes_data)
    avg_mem    = sum(n["mem_pct"]    for n in nodes_data) / len(nodes_data)

    print(f"{BOLD}Average CPU Utilization : {pct_color(avg_cpu)}{avg_cpu:.1f}%{RESET}")
    print(f"{BOLD}Average Mem Utilization : {pct_color(avg_mem)}{avg_mem:.1f}%{RESET}")
    print(f"{BOLD}Total Nodes             : {RESET}{len(nodes_data)}")
    print(f"{BOLD}Total vCPU              : {RESET}{total_vcpu}")
    print(f"{BOLD}Total RAM               : {RESET}{total_ram:.1f} GiB")
    print(f"{BOLD}Cost/hour               : {RESET}${total_cost:.4f}")
    print(f"{BOLD}Cost/month (est.)       : {RESET}${total_cost * 730:.2f}")
    print(f"{BOLD}Total Running Pods      : {RESET}{total_pods}\n")


def print_namespace_summary(nodes_data: list, ns_summary: dict, ns_index: dict):
    print(f"\n{BOLD}── Namespace Summary per Node ──────────────────────────────────────────────────────{RESET}\n")
    for n in nodes_data:
        node  = n["name"]
        nsmap = ns_summary.get(node, {})
        if not nsmap:
            continue
        print(f"  {BOLD}{node}{RESET}  {DIM}{n['vm']}  ${n['price']:.4f}/hr{RESET}")
        print(f"  {'Namespace':<30} {'Pods':>5}  {'CPU req':>8}  {'Mem req':>8}  {'CPU use':>8}  {'Mem use':>8}")
        print(f"  {'─'*30}  {'─'*5}  {'─'*8}  {'─'*8}  {'─'*8}  {'─'*8}")
        for ns, s in sorted(nsmap.items(), key=lambda x: -x[1]["pods"]):
            c = ns_color(ns, ns_index)
            print(
                f"  {c}{ns:<30}{RESET} "
                f"{s['pods']:>5}  "
                f"{fmt_cpu(s['cpu_req_m']):>8}  "
                f"{fmt_mem(s['mem_req_mi']):>8}  "
                f"{fmt_cpu(s['cpu_m']):>8}  "
                f"{fmt_mem(s['mem_mi']):>8}"
            )
        print()


def print_pods_detail(nodes_data: list, node_pods: dict, ns_index: dict):
    print(f"\n{BOLD}── Pod Details per Node ────────────────────────────────────────────────────────────{RESET}\n")
    for n in nodes_data:
        node = n["name"]
        pods = node_pods.get(node, [])
        if not pods:
            continue
        print(
            f"  {BOLD}{node}{RESET}  "
            f"{DIM}{n['vm']}  {n['pool']}  ${n['price']:.4f}/hr  "
            f"CPU {pct_color(n['cpu_pct'])}{n['cpu_pct']}%{RESET}"
            f"{DIM}  Mem {pct_color(n['mem_pct'])}{n['mem_pct']}%{RESET}"
            f"{DIM}  {len(pods)} pods{RESET}"
        )
        print(
            f"  {'St':<2}  {'Namespace':<24}  {'Pod Name':<52}  "
            f"{'CPU req':>8}  {'Mem req':>8}  {'CPU use':>8}  {'Mem use':>8}"
        )
        print(f"  {'─'*2}  {'─'*24}  {'─'*52}  {'─'*8}  {'─'*8}  {'─'*8}  {'─'*8}")

        sorted_pods = sorted(pods, key=lambda p: (-p["cpu_m"], p["namespace"], p["name"]))
        for p in sorted_pods:
            c        = ns_color(p["namespace"], ns_index)
            pod_name = p["name"] if len(p["name"]) <= 52 else p["name"][:49] + "..."
            print(
                f"  {status_icon(p['status'])}  "
                f"{c}{p['namespace']:<24}{RESET}  "
                f"{DIM}{pod_name:<52}{RESET}  "
                f"{fmt_cpu(p['cpu_req_m']):>8}  "
                f"{fmt_mem(p['mem_req_mi']):>8}  "
                f"{fmt_cpu(p['cpu_m']):>8}  "
                f"{fmt_mem(p['mem_mi']):>8}"
            )
        print()


# ─────────────────────────────────────────────────────────────
def main():
    import argparse
    parser = argparse.ArgumentParser(
        description="AKS Node Utilization",
        formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--pods",       action="store_true", help="pod details")
    parser.add_argument("--namespaces", action="store_true", help="namespace")
    parser.add_argument("--all",        action="store_true", help="all: nodes + namespace + pods")
    parser.add_argument("--region",     default=AZURE_REGION,
                        help=f"Azure region (default: {AZURE_REGION})")
    args = parser.parse_args()

    try:
        config.load_kube_config()
    except Exception as e:
        print(f"{RED}[!] Cant load kubeconfig: {e}{RESET}")
        print(f"    Check: az aks get-credentials --resource-group RG --name CLUSTER")
        sys.exit(1)

    v1 = client.CoreV1Api()

    print(f"\n{BOLD}AKS Node Utilization{RESET}  {DIM}{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}{RESET}")
    print(f"{DIM}Region: {args.region}  |  Loading data...{RESET}\n")

    k8s_nodes    = v1.list_node().items
    node_metrics = get_node_metrics()
    node_pods    = get_pods_detail()

    # caching price
    price_cache: dict = {}
    unique_vms = set()
    for node in k8s_nodes:
        labels = node.metadata.labels or {}
        vm = labels.get("node.kubernetes.io/instance-type",
                        labels.get("beta.kubernetes.io/instance-type", ""))
        if vm:
            unique_vms.add(vm)

    print(f"{DIM}Get price for: {', '.join(sorted(unique_vms))}...{RESET}\n")
    for vm in unique_vms:
        price_cache[vm] = get_azure_price(vm, args.region)

    # collect nodes data 
    nodes_data = []
    for node in k8s_nodes:
        name   = node.metadata.name
        labels = node.metadata.labels or {}
        alloc  = node.status.allocatable or {}

        vm   = labels.get("node.kubernetes.io/instance-type",
                          labels.get("beta.kubernetes.io/instance-type", "unknown"))
        pool = labels.get("agentpool", "—")
        m    = node_metrics.get(name, {"cpu": 0, "mem": 0})
        pods = node_pods.get(name, [])

        nodes_data.append({
            "name":       name,
            "vm":         vm,
            "pool":       pool,
            "vcpu":       parse_vcpu(alloc),
            "mem_gb":     parse_mem_gb(alloc),
            "price":      price_cache.get(vm, 0.0),
            "cpu_pct":    m["cpu"],
            "mem_pct":    m["mem"],
            "pods_total": len(pods),
        })

    ns_summary = get_namespace_summary(node_pods)
    ns_index: dict = {}

    # ── output ──
    print_nodes_table(nodes_data)
    print()
    print_totals(nodes_data)

    if args.all or args.namespaces:
        print_namespace_summary(nodes_data, ns_summary, ns_index)

    if args.all or args.pods:
        print_pods_detail(nodes_data, node_pods, ns_index)


if __name__ == "__main__":
    main()
