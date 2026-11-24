"""Static addresses of repeated task leaves in a v1 case."""
from collections import Counter


def round_sites(flow):
    """Map absolute static task paths to their protocol round-column names."""
    sites = {}

    def visit(node, path, repeated):
        if isinstance(node, str):
            if repeated:
                sites[path] = node
        elif isinstance(node, list):
            for i, child in enumerate(node):
                visit(child, f"{path}/{i}", repeated)
        elif "repeat" in node:
            visit(node["repeat"]["do"], path + "/repeat/do", True)
        elif "for_each" in node:
            visit(node["for_each"]["do"], path + "/for_each/do", True)
        elif "parallel" in node:
            for name, branch in node["parallel"].items():
                visit(branch["run"], f"{path}/parallel/{name}/run", repeated)
        else:
            for arm in ("then", "else"):
                if arm in node:
                    visit(node[arm], f"{path}/{arm}", repeated)

    visit(flow, "/flow", False)
    counts = Counter(sites.values())
    return {path: name if counts[name] == 1 else path for path, name in sites.items()}
