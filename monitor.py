
import json
import os
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"

STATE_FILE = Path("state.json")
CHANNEL_FILE = Path("channels.json")


def send_telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode("utf-8")

    request = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))

    if not result.get("ok"):
        raise RuntimeError("Telegram 消息发送失败")


def get_feed(channel_id):
    url = (
        "https://www.youtube.com/feeds/videos.xml"
        f"?channel_id={urllib.parse.quote(channel_id)}"
    )

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(request, timeout=30) as response:
        xml_data = response.read()

    root = ET.fromstring(xml_data)
    videos = []

    for entry in root.findall(f"{ATOM}entry"):
        video_id = entry.findtext(f"{YT}videoId")
        title = entry.findtext(f"{ATOM}title")
        link = entry.find(f"{ATOM}link")

        if video_id and title:
            videos.append({
                "id": video_id,
                "title": title,
                "url": (
                    link.attrib.get("href")
                    if link is not None
                    else f"https://www.youtube.com/watch?v={video_id}"
                )
            })

    return videos


def main():
    channels = json.loads(CHANNEL_FILE.read_text(encoding="utf-8"))

    if STATE_FILE.exists():
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        first_run = False
    else:
        state = {}
        first_run = True

    for channel in channels:
        name = channel["name"]
        channel_id = channel["channel_id"]

        print(f"正在检查：{name}")
        videos = get_feed(channel_id)

        if not videos:
            print(f"频道暂时没有读取到视频：{name}")
            continue

        old_ids = set(state.get(channel_id, []))
        current_ids = [video["id"] for video in videos]

        if first_run:
            state[channel_id] = current_ids
            print(f"首次初始化，不发送历史视频：{name}")
            continue

        new_videos = [
            video for video in videos
            if video["id"] not in old_ids
        ]

        state[channel_id] = list(dict.fromkeys(
            current_ids + list(old_ids)
        ))[:100]

        for video in reversed(new_videos):
            message = (
                f"📢 频道：{name}\n"
                f"🎬 {video['title']}\n"
                f"🔗 {video['url']}"
            )
            send_telegram(message)
            print(f"已通知：{video['title']}")

    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


if __name__ == "__main__":
    main()
