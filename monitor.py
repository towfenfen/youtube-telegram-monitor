
import json
import os
import time
import urllib.request
import urllib.parse
import urllib.error
import xml.etree.ElementTree as ET
from pathlib import Path

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"

STATE_FILE = Path("state.json")
CHANNEL_FILE = Path("channels.json")

RETRY_DELAYS = [2, 5, 10]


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
        raise RuntimeError(f"Telegram 发送失败：{result}")


def get_feed(channel_id):
    url = (
        "https://www.youtube.com/feeds/videos.xml"
        f"?channel_id={urllib.parse.quote(channel_id)}"
    )

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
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

        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504):
                raise

            error = e

        except (urllib.error.URLError, TimeoutError) as e:
            error = e

        if attempt < len(RETRY_DELAYS):
            delay = RETRY_DELAYS[attempt]
            print(
                f"RSS 请求失败：{error}，"
                f"{delay} 秒后进行第 {attempt + 2} 次尝试"
            )
            time.sleep(delay)
        else:
            raise RuntimeError(
                f"RSS 请求重试 {len(RETRY_DELAYS) + 1} 次仍然失败：{error}"
            )


def main():
    channels = json.loads(
        CHANNEL_FILE.read_text(encoding="utf-8")
    )

    state = {}

    if STATE_FILE.exists():
        state = json.loads(
            STATE_FILE.read_text(encoding="utf-8")
        )

    for channel in channels:
        name = channel["name"]
        channel_id = channel["channel_id"]

        print(f"正在检查：{name}")

        try:
            videos = get_feed(channel_id)

            print(f"获取成功：{name}，当前 RSS 视频数：{len(videos)}")

            current_ids = [
                video["id"] for video in videos
            ]

            # 新频道：只初始化历史记录，不发送旧视频
            if channel_id not in state:
                state[channel_id] = current_ids[:100]
                print(f"首次初始化，不发送历史视频：{name}")
                continue

            old_ids = set(state[channel_id])

            new_videos = [
                video for video in videos
                if video["id"] not in old_ids
            ]

            # 按发布时间从旧到新发送通知
            for video in reversed(new_videos):
                message = (
                    f"📢 频道：{name}\n"
                    f"🎬 {video['title']}\n"
                    f"🔗 {video['url']}"
                )

                send_telegram(message)
                print(f"已通知：{video['title']}")

            # 只有全部通知成功后，才更新历史记录
            state[channel_id] = list(dict.fromkeys(
                current_ids + list(state[channel_id])
            ))[:100]

            if not new_videos:
                print(f"没有发现新视频：{name}")

        except Exception as e:
            print(f"检查频道失败：{name}，原因：{e}")
            continue

    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    print("本次监控任务结束。")


if __name__ == "__main__":
    main()
