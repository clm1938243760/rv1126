#!/usr/bin/env python3
"""Follow the GC8613 CIF-to-ISP graph and publish private camera links."""
from pathlib import Path
import re
import subprocess


def run(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT, timeout=10)


def find_routes(graphs):
    sensor_models = set()
    for graph in graphs.values():
        model = re.search(r"^model\s+(rkcif-mipi-lvds\d*)\s*$", graph, re.MULTILINE)
        if model and re.search(r"entity \d+: .*gc8613\b", graph, re.IGNORECASE):
            sensor_models.add(model.group(1))
    if not sensor_models: raise RuntimeError("GC8613 CIF sensor graph missing")
    candidates = []
    for media, graph in graphs.items():
        driver = re.search(r"^driver\s+(rkisp-vir\d+)\s*$", graph, re.MULTILINE)
        if not driver: continue
        inputs = re.findall(r'<- "(rkcif-mipi-lvds\d*)":\d+ \[ENABLED[^\]]*\]', graph)
        if any(source in sensor_models for source in inputs):
            candidates.append((media, driver.group(1)))
    if len(candidates) != 1:
        raise RuntimeError("expected one connected GC8613 ISP; found %d" % len(candidates))
    return candidates[0]


def main():
    graphs = {str(media): run("media-ctl", "-d", str(media), "-p")
              for media in sorted(Path("/dev").glob("media*"))}
    media, driver = find_routes(graphs)
    devices = {}
    for role in ("mainpath", "selfpath"):
        device = run("media-ctl", "-d", media, "-e", "rkisp_" + role).strip()
        if not re.fullmatch(r"/dev/video\d+", device): raise RuntimeError("invalid camera node")
        info = run("v4l2-ctl", "-d", device, "--all")
        if driver not in info: raise RuntimeError("camera ISP capabilities mismatch")
        formats = run("v4l2-ctl", "-d", device, "--list-formats-ext")
        if "'NV12'" not in formats: raise RuntimeError("camera path must support NV12")
        devices[role] = device
    for role, name in (("mainpath", "main"), ("selfpath", "preview")):
        link = Path("/dev/rv1126b-camera-" + name)
        if link.is_symlink(): link.unlink()
        if link.exists(): raise RuntimeError("refusing to replace real device")
        link.symlink_to(devices[role])
    print("GC8613 validated on %s: main=%s preview=%s" % (driver, devices["mainpath"], devices["selfpath"]))


if __name__ == "__main__": main()
