"""Freely licensed photos of people with phones, from Wikimedia Commons, for the hosted comparison.  photos.py FOLDER"""
import json, os, sys, time, urllib.parse, urllib.request
from pathlib import Path
if os.environ.get("GITHUB_ACTIONS") != "true":
    sys.exit("only on GitHub's machines")
out = Path(sys.argv[1]); out.mkdir(exist_ok=True)
def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "picture-test/1.0 (hosted test run)"}), timeout=60).read()
for category in ("People with smartphones", "Women with mobile phones", "Men with mobile phones", "Smartphones"):
    query = urllib.parse.urlencode(dict(action="query", format="json", generator="categorymembers", gcmtitle="Category:" + category, gcmtype="file", gcmlimit=40, prop="imageinfo", iiprop="url|mime", iiurlwidth=1280))
    pages = json.loads(get("https://commons.wikimedia.org/w/api.php?" + query)).get("query", {}).get("pages", {})
    for page in pages.values():
        info = page["imageinfo"][0]
        if info["mime"] != "image/jpeg": continue
        try: (out / f"{page['pageid']}.jpg").write_bytes(get(info.get("thumburl") or info["url"]))
        except OSError as exc: print("not fetched:", exc)
        time.sleep(0.3)
found = len(list(out.iterdir())); print(found, "pictures from Commons"); sys.exit(found < 60)
