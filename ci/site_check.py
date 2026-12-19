#!/usr/bin/env python3
"""Fail if anything that runs at 1501 depends on a 1276 address or a name that leads there.

Reads the built manifests, not the source, because most of 1501 comes from bases/ and shared/.
It can't see names inside secrets, container images or chart code.
Run from the repo root: python3 ci/site_check.py
"""
import re
import subprocess
import sys
from pathlib import Path

CLUSTERS = Path("kubernetes/clusters")
# Keep in step with the 1501-prod generator in 1276-core/argocd/apps/values.yaml.
NOT_AT_1501 = {CLUSTERS / "shared/storage/nas-recovery"}

# Known dependencies. Add one only if 1501 keeps serving its sites without it.
ALLOWED = {
    "10.0.60.162": "telemetry goes to the one store, at 1276",
}

ADDRESS = re.compile(r"(?<![\d.])10\.0\.(?!0\.)\d{1,3}\.\d{1,3}(?!\d)")
# Skips wildcards (nothing can call one) and label keys (name/key without a scheme).
NAME = re.compile(
    r"(?:(?<=://)|(?<![\w.*/-]))(?:[a-z0-9-]+\.)+kian\.sh(?![\w-])"
)


def find(text):
    hits = ADDRESS.findall(text)
    for m in NAME.finditer(text):
        is_label = text[m.end():m.end() + 1] == "/" and text[:m.start()][-3:] != "://"
        if not is_label and not f".{m[0]}".endswith(".1501.kian.sh"):
            hits.append(m[0])
    return [h for h in hits if h not in ALLOWED]


def main():
    dirs = sorted(
        k.parent
        for root in ("1501-prod", "shared")
        for k in (CLUSTERS / root).rglob("kustomization.yaml")
        if k.parent not in NOT_AT_1501
    )
    failed = not dirs
    for d in dirs:
        built = subprocess.run(
            ["kustomize", "build", str(d), "--enable-helm"], capture_output=True, text=True
        )
        if built.returncode:
            print(f"::error::{d} did not build\n{built.stderr}")
            failed = True
        for hit in sorted(set(find(built.stdout))):
            print(f"::error::{d} depends on {hit}, which is at 1276")
            failed = True
    print(f"checked {len(dirs)} folders")
    return failed


if __name__ == "__main__":
    sys.exit(main())
