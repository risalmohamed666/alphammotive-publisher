"""
alphammotive auto-publisher.

Reads schedule.csv and, on each run, publishes the oldest approved post whose
time has come (one per run, so missed posts queue up instead of being lost)
to Instagram via the official
Instagram Graph API (system-user token from the Alphammotive business
portfolio), then records it in posted.json.

Env vars:
  IG_ACCESS_TOKEN   system-user access token (GitHub secret)
  IG_USER_ID        Instagram account ID (default: @alphammotive)
  GITHUB_REPOSITORY owner/repo (set automatically by GitHub Actions)
  GITHUB_REF_NAME   branch (set automatically)
  DRY_RUN=1         show what would be posted, call nothing
  CHECK=1           only verify the token and print the account name
  NOW               ISO time override, for testing only
"""
import csv, json, os, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

API = "https://graph.facebook.com/v21.0"
IG_USER_ID = os.environ.get("IG_USER_ID", "17841453286180522")  # @alphammotive
HERE = os.path.dirname(os.path.abspath(__file__))
SCHEDULE = os.path.join(HERE, "schedule.csv")
POSTED = os.path.join(HERE, "posted.json")
DRY = os.environ.get("DRY_RUN") == "1"


def call(method, path, params):
    token = os.environ.get("IG_ACCESS_TOKEN")
    if not token:
        sys.exit("IG_ACCESS_TOKEN is not set.")
    q = urllib.parse.urlencode(dict(params, access_token=token))
    if method == "GET":
        req = urllib.request.Request(f"{API}/{path}?{q}")
    else:
        req = urllib.request.Request(f"{API}/{path}", data=q.encode(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:  # never print the URL: it holds the token
        body = e.read().decode()[:600]
        hint = ""
        if "API access blocked" in body or "5258005" in body:
            hint = ("\nMeta has blocked this developer account/app. Log in at developers.facebook.com and "
                    "complete any 'Account confirmation' it asks for. Posts wait in the queue meanwhile.")
        elif '"code":190' in body:
            hint = "\nToken invalid or revoked: generate a new system-user token and update the secret."
        sys.exit(f"Instagram API error {e.code} on {method} /{path}: {body}{hint}")


def now_utc():
    if os.environ.get("NOW"):
        return datetime.fromisoformat(os.environ["NOW"]).astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def image_url(file):
    repo = os.environ.get("GITHUB_REPOSITORY", "OWNER/REPO")
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    return f"https://raw.githubusercontent.com/{repo}/{branch}/posts/{urllib.parse.quote(file)}"


def load_posted():
    if os.path.exists(POSTED):
        with open(POSTED, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_posted(data):
    with open(POSTED, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def cleanup(posted):
    """Delete image + caption files of posts already live on Instagram (it keeps its own copy)."""
    removed = 0
    for n in posted:
        for f in (f"post{int(n):02d}.jpg", f"post{int(n):02d}_caption.txt"):
            p = os.path.join(HERE, "posts", f)
            if os.path.exists(p):
                os.remove(p)
                removed += 1
    if removed:
        print(f"Cleaned up {removed} file(s) of already-published posts.")


def publish(ig_id, row):
    with open(os.path.join(HERE, "posts", row["caption_file"]), encoding="utf-8") as f:
        caption = f.read().strip()
    url = image_url(row["file"])
    c = call("POST", f"{ig_id}/media", {"image_url": url, "caption": caption})
    cid = c["id"]
    for _ in range(20):  # wait until Instagram has fetched the image
        st = call("GET", cid, {"fields": "status_code"}).get("status_code")
        if st == "FINISHED":
            break
        if st in ("ERROR", "EXPIRED"):
            sys.exit(f"Container for post {row['post_no']} failed with status {st}.")
        time.sleep(5)
    else:
        sys.exit(f"Container for post {row['post_no']} not ready after 100 s.")
    return call("POST", f"{ig_id}/media_publish", {"creation_id": cid})["id"]


def main():
    if os.environ.get("CHECK") == "1":
        me = call("GET", IG_USER_ID, {"fields": "username,media_count"})
        lim = call("GET", f"{IG_USER_ID}/content_publishing_limit", {"fields": "quota_usage,config"})
        print(f"Token OK for @{me.get('username')} ({me.get('media_count')} posts). Publishing quota: {lim}")
        return

    posted = load_posted()
    if not DRY:
        cleanup(posted)
    now = now_utc()
    queue = []
    with open(SCHEDULE, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            if row["approved"].lower() != "yes" or row["post_no"] in posted:
                continue
            at = datetime.fromisoformat(row["publish_at"]).astimezone(timezone.utc)
            if at <= now:
                queue.append((at, int(row["post_no"]), row))
    if not queue:
        print(f"Nothing due at {now.isoformat(timespec='minutes')}.")
        return

    # Queue mode: publish the single oldest overdue post per run. If runs fail
    # (e.g. Meta blocks the app), posts are delayed, never skipped or bunched.
    queue.sort(key=lambda q: (q[0], q[1]))
    at, _, row = queue[0]
    late = now - at
    if len(queue) > 1 or late > timedelta(hours=1):
        print(f"Catching up: {len(queue)} post(s) overdue; publishing post {row['post_no']} "
              f"(scheduled {row['publish_at']}).")
    if DRY:
        print(f"DRY RUN: would publish post {row['post_no']} ({row['file']}) from {image_url(row['file'])}")
        return
    media_id = publish(IG_USER_ID, row)
    posted[row["post_no"]] = {"media_id": media_id, "published_at": now.isoformat(timespec="seconds")}
    save_posted(posted)
    cleanup(posted)
    print(f"Published post {row['post_no']} as media {media_id}")

if __name__ == "__main__":
    main()
