#!/usr/bin/env python3
"""icloud_inspect.py — READ-ONLY. Lists what Apple's iCloud Drive service holds for one Apple ID,
below what Finder shows: every root item with its type (folder / app_library / file), zone, share id,
and, for folders, two levels of children. Uses a saved session (no password).
usage: icloud_inspect.py <apple_id> <cookie_dir>
"""
import json, sys
import requests
from pyicloud import PyiCloudService

apple_id, cookie_dir = sys.argv[1], sys.argv[2]
api = PyiCloudService(apple_id, None, cookie_directory=cookie_dir, authenticate=False)
part = requests.post("https://setup.icloud.com/setup/ws/1/validate", json={}, timeout=10).headers.get("x-apple-user-partition")
if part:
    api._setup_endpoint = f"https://p{part}-setup.icloud.com/setup/ws/1"
api.authenticate()
print("ACCOUNT", apple_id, "requires_2fa", api.requires_2fa)

def show(node, depth, maxdepth):
    d = node.data
    print("%s%s | type=%s | zone=%s | shareID=%s | size=%s | items=%s | id=%s" % (
        "  " * depth, node.name, d.get("type"), d.get("zone"), json.dumps(d.get("shareID")) if d.get("shareID") else "-",
        d.get("size", "-"), d.get("numberOfItems", d.get("directChildrenCount", "-")), d.get("drivewsid")))
    if depth < maxdepth and d.get("type") in ("FOLDER", "APP_LIBRARY", "folder", "app_library"):
        try:
            for c in node.get_children():
                show(c, depth + 1, maxdepth)
        except Exception as e:
            print("%s  (children not readable: %s)" % ("  " * depth, e))

root = api.drive.root
print("ROOT children:")
for c in root.get_children():
    show(c, 1, 2)
try:
    trash = api.drive.trash
    print("TRASH items:", len(trash.get_children()))
except Exception as e:
    print("TRASH not readable:", e)
