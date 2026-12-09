"""Announce published releases and verify the destination and saved Discord message."""
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
NEXUS_URL = "https://www.nexusmods.com/thecabingame/mods/4"
CHANNEL = "1534536549642014810"


def request_json(url, label, headers=None, payload=None, method=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, headers=headers or {}, data=data, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"{label}: HTTP{error.code} {error.reason}") from error
    except (urllib.error.URLError, TimeoutError) as error:
        reason = str(getattr(error, "reason", error))
        reason = re.sub(r"https://[^\s'\"]+", "[URL redacted]", reason)
        raise RuntimeError(f"{label}: {reason}; delivery is unconfirmed") from error


def upstream_page(url):
    """Turn an upstream asset download URL into its release page URL."""
    page = re.sub(r"/releases/download/([^/]+)/[^/]+$", r"/releases/tag/\1", url)
    if page == url:
        raise ValueError("upstream asset URL is not a GitHub release download")
    return page


def changelog(manifest, previous):
    """Write the release notes from the selected package and the last published release."""
    version = manifest["version"]
    page = upstream_page(manifest["url"])
    if previous:
        update = f"- Update UE4SS from {previous} to {version}. Upstream notes: [UE4SS {version}]({page})"
    else:
        update = f"- Ship UE4SS {version}. Upstream notes: [UE4SS {version}]({page})"
    lines = ["### Changed", update, "- Original upstream basic package, unmodified."]
    build = (manifest.get("acceptance") or {}).get("gameBuild")
    if build:
        lines += ["", "### Tested", f"- Game build {build} with the Cabin mods, solo and in LAN co-op."]
    return "\n".join(lines)


def previous_version(current):
    """Return the version distribution.json selected before the tagged release commit, if it differs."""
    shown = subprocess.run(["git", "show", f"{current}^:distribution.json"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if shown.returncode:
        print(f"warn: previous distribution.json unreadable; announcing without the old version: {shown.stderr.strip()}")
        return None
    previous = json.loads(shown.stdout).get("version")
    if previous == current:
        print(f"info: release commit does not change the version {current}; announcing without the old version")
        return None
    return previous


def build_payload(release, name, description, support, thumbnail, nexus, repository):
    if release["draft"] or not release.get("published_at"):
        raise ValueError("release is not published")
    if urllib.parse.urlparse(thumbnail).scheme != "https":
        raise ValueError("product thumbnail requires an HTTPS image URL")
    if not re.fullmatch(r"https://www\.nexusmods\.com/(?:thecabingame|site)/mods/[1-9][0-9]*", nexus):
        raise ValueError("Nexus link requires a canonical Nexus product URL")
    title = name + " " + release["tag_name"].removeprefix("v")
    if release["prerelease"]:
        title += " (pre-release)"
    if len(description) > 1400:
        description = description[:1400] + "\n..."
    links = f"[Nexus]({nexus}) · [GitHub]({release['html_url']})"
    short = repository.rsplit("/", 1)[-1]
    return {"allowed_mentions": {"parse": []}, "embeds": [{
        "title": title, "url": release["html_url"], "description": description,
        "color": 8256434, "thumbnail": {"url": thumbnail},
        "fields": [{"name": "Get it", "value": links}],
        "footer": {"text": "The Cabin Game · " + short},
    }]}


def write_record(record):
    Path("discord-result.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def announce(webhook, expected_channel, payload, send, record, edit_id=""):
    parsed = urllib.parse.urlparse(webhook)
    if parsed.scheme != "https" or parsed.hostname not in {"discord.com", "discordapp.com"} or not re.fullmatch(r"/api(?:/v[0-9]+)?/webhooks/[0-9]+/[A-Za-z0-9._-]+(?:/github)?", parsed.path):
        raise ValueError("invalid Discord webhook address")
    webhook = urllib.parse.urlunparse(parsed._replace(path=parsed.path.removesuffix("/github"), query="", fragment=""))
    headers = {"User-Agent": "DooDesch-Release-Announcement", "Content-Type": "application/json"}
    target = request_json(webhook, "read Discord destination", headers)
    if target.get("channel_id") != expected_channel:
        raise ValueError(f"Discord destination mismatch: measured {target.get('channel_id')}, required {expected_channel}")
    record.update(channel_id=expected_channel, status="checked", payload=payload)
    write_record(record)
    if not send:
        print(f"info: Discord channel {expected_channel} confirmed; announcement deliberately not sent")
        return record
    record["status"] = "attempted"
    write_record(record)
    if edit_id:
        if not re.fullmatch(r"[0-9]{15,25}", edit_id):
            raise ValueError(f"invalid Discord message id: {edit_id!r}")
        print(f"info: replacing Discord message {edit_id} in channel {expected_channel}")
        message = request_json(webhook + "/messages/" + edit_id, "edit Discord announcement", headers, payload, "PATCH")
        if message.get("id") != edit_id:
            raise ValueError("Discord returned a different message for the edit; inspect the channel")
    else:
        print(f"info: sending release announcement to Discord channel {expected_channel}")
        message = request_json(webhook + "?wait=true", "send Discord announcement", headers, payload)
    message_id = message.get("id", "")
    if not message_id or message.get("channel_id") != expected_channel:
        raise ValueError("Discord returned no matching message acknowledgement; inspect the channel before retry")
    record.update(status="acknowledged", message_id=message_id, edited=bool(edit_id))
    write_record(record)
    print(f"info: Discord acknowledged message {message_id}")
    saved = request_json(webhook + "/messages/" + message_id, "read saved Discord announcement", headers)
    if saved.get("id") != message_id or saved.get("channel_id") != expected_channel:
        raise ValueError("saved Discord message does not match its acknowledgement")
    record.update(status="confirmed", message_url=f"https://discord.com/channels/{target['guild_id']}/{expected_channel}/{message_id}")
    write_record(record)
    print(f"confirmed: Discord message {message_id} is saved in channel {expected_channel}")
    return record


def run():
    tag = os.environ.get("RELEASE_TAG", "")
    send = os.environ.get("SEND_ANNOUNCEMENT") == "true"
    edit_id = os.environ.get("EDIT_MESSAGE_ID", "").strip()
    if send and not tag:
        raise ValueError("sending requires a published release tag")
    if os.environ.get("DISCORD_CHANNEL_ID") != CHANNEL:
        raise ValueError("release channel differs from pinned github channel")
    repo = os.environ["GITHUB_REPOSITORY"]
    record = {"release_tag": tag or None, "repository": repo}
    payload = {}
    if tag:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", tag):
            raise ValueError(f"invalid release tag: {tag!r}")
        github = {"Authorization": "Bearer " + os.environ["GH_TOKEN"], "Accept": "application/vnd.github+json"}
        release = request_json(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", "read published GitHub release", github)
        if release["tag_name"] != tag:
            raise ValueError("GitHub release tag differs from requested tag")
        if send and release.get("prerelease"):
            raise ValueError("automatic announcement requires a published full release")
        manifest = json.loads((ROOT / "distribution.json").read_text(encoding="utf-8"))
        if manifest["version"] != tag:
            raise ValueError(f"distribution.json selects {manifest['version']}, not the announced {tag}")
        description = changelog(manifest, previous_version(tag))
        record["release_id"] = release["id"]
        payload = build_payload(release, os.environ["PRODUCT_NAME"], description, os.environ["PRODUCT_SUPPORT"], os.environ["PRODUCT_THUMBNAIL"], NEXUS_URL, repo)
    webhook = os.environ.get("DISCORD_RELEASE_WEBHOOK", "")
    if not webhook:
        raise ValueError("DISCORD_RELEASE_WEBHOOK is missing; release announcement cannot run")
    result = announce(webhook, CHANNEL, payload, send, record, edit_id)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"Discord: {result['status']}. Channel: {result['channel_id']}.\n\n" + result.get("message_url", "No message sent.") + "\n")


if __name__ == "__main__":
    try:
        run()
    except Exception as error:
        raise SystemExit(f"error: release announcement failed: {error}") from None
