"""Announce published releases and verify the destination and saved Discord message."""
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
NEXUS_URL = "https://www.nexusmods.com/site/mods/2439"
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


def changelog(version):
    """Return the CHANGELOG.md section of one version."""
    lines = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
    heading = re.compile(r"^## \[" + re.escape(version) + r"\](?:\s.*)?$")
    matches = [i for i, line in enumerate(lines) if heading.fullmatch(line)]
    if len(matches) != 1:
        raise ValueError(f"CHANGELOG.md has {len(matches)} sections for {version}; expected exactly one")
    start = matches[0] + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    section = "\n".join(lines[start:end]).strip()
    if not section:
        raise ValueError(f"CHANGELOG.md section for {version} is empty")
    return section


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
        description = changelog(tag.removeprefix("v"))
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
