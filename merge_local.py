"""
Joins several of David's PC rounds into the one file collect.py reads (14 Dec 2026).

Since the GitHub and PC relays run separately, two PC rounds can finish between two GitHub updates (e.g. a deep
catch-up and the regular round right after it). Taking only the newest file lost the deep catch-up's articles,
and the PC doesn't send them again (it remembers what it sent). So update.yml downloads the PC's successful rounds
of the last few hours into local_in/<run id>/ and this script joins them into local_in/local_articles.json:
  - the newest round as it is (status, notes, articles, link checks, fetched_at),
  - plus, from the older rounds, only the articles marked "catchup" that the newest round doesn't have, and photos.
Only "catchup" articles are taken from older rounds: collect.py only ADDS those, never treats them as renamed
versions, so an older headline can never look like a headline change. Repeats are harmless (known links are skipped).
Usage: python merge_local.py local_in
"""

import json
import os
import sys


def main(folder):
    batches = []
    for name in os.listdir(folder):
        path = os.path.join(folder, name, "local_articles.json")
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    batches.append(json.load(f))
            except (OSError, json.JSONDecodeError):
                pass
    if not batches:
        print("No articles from the PC.")
        return
    batches.sort(key=lambda b: b.get("fetched_at", ""))
    newest = batches[-1]
    added = {}
    for old in batches[:-1]:
        for name, entry in old.get("outlets", {}).items():
            target = newest["outlets"].setdefault(name, {"status": entry.get("status", "ok"), "note": "", "articles": []})
            have = {a.get("link") for a in target["articles"]}
            for a in entry.get("articles", []):
                if a.get("catchup") and a.get("link") not in have:
                    target["articles"].append(a)
                    have.add(a.get("link"))
                    added[name] = added.get(name, 0) + 1
        for link, photo in old.get("photos", {}).items():
            newest.setdefault("photos", {}).setdefault(link, photo)
    for name, n in added.items():
        entry = newest["outlets"][name]
        entry["note"] = "; ".join(x for x in (entry.get("note", ""), f"{n} more from an earlier PC round") if x)
    with open(os.path.join(folder, "local_articles.json"), "w", encoding="utf-8") as f:
        json.dump(newest, f, ensure_ascii=False)
    print(f"Joined {len(batches)} PC rounds (newest {newest.get('fetched_at', '?')[:16]}); "
          f"from earlier rounds: {sum(added.values())} catch-up articles.")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "local_in")
