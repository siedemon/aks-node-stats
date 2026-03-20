# aks-node-stats
just show aks node load and costs

## Prerequisites

- **Python:** 3.8 or higher.
- **Cluster Access:** A properly configured `~/.kube/config` file (for local execution) or appropriate `ServiceAccount` permissions (if running in-cluster).

## Installation

Install the required dependencies using `pip`:

```bash
pip install kubernetes requests

python3 aks_nodes.py --all
