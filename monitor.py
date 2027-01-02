import json
import os
import time
import urllib.request
import urllib.parse
import urllib.error
import xml.etree.ElementTree as ET
import smtplib
from datetime import datetime, timezone
from pathlib import Path
from email.message import EmailMessage
from email.header import Header
from email.utils import formataddr

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

# QQ 邮箱 SMTP 配置（通过 GitHub Actions Secrets 注入）
QQ_EMAIL_USER = os.getenv("QQ_EMAIL_USER", "").strip()
QQ_EMAIL_PASSWORD = os.getenv("QQ_EMAIL_PASSWORD", "").strip()
QQ_EMAIL_TO = os.getenv("QQ_EMAIL_TO", "").strip()

ATOM = "{http://www.w3.org/2005/Atom}"
YT = "{http://www.youtube.com/xml/schemas/2015}"

STATE_FILE = Path("state.json")
CHANNEL_FILE = Path("channels.json")
QUEUE_FILE = Path("queue.json")

RETRY_DELAYS = [2, 5, 10]


def now():
    return datetime.now(timezone.utc).isoformat()


def telegram_api(method, params):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    data = urllib.parse.urlencode(params).encode("utf-8")
    request = urllib.request.Request(url, data=data)

    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))

    if not result.get("ok"):
        raise RuntimeError(f"Telegram API 失败：{result}")

    return result.get("result")


def send_video_notification(video):
    message = (
        "📢 发现 YouTube 新视频\n\n"
        f"频道：{video['channel_name']}\n"
        f"标题：{video['title']}\n"
        f"链接：{video['url']}\n\n"
        "请决定是否下载："
    )

    keyboard = {
        "inline_keyboard": [
            [
                {
                    "text": "✅ 批准下载",
                    "callback_data": f"approve|{video['id']}"
                }
            ],
            [
                {
                    "text": "🕒 稍后决定",
                    "callback_data": f"later|{video['id']}"
                },
                {
                    "text": "❌ 跳过",
                    "callback_data": f"skip|{video['id']}"
                }
            ]
        ]
    }

    telegram_api("sendMessage", {
        "chat_id": CHAT_ID,
        "text": message,
        "reply_markup": json.dumps(keyboard, ensure_ascii=False)
    })


def send_email_notification(video):
    """通过 QQ 邮箱 SMTP 发送新视频提醒。"""
    if not all((QQ_EMAIL_USER, QQ_EMAIL_PASSWORD, QQ_EMAIL_TO)):
        raise RuntimeError(
            "QQ 邮箱配置不完整，请检查 QQ_EMAIL_USER、"
            "QQ_EMAIL_PASSWORD、QQ_EMAIL_TO 三个 GitHub Secrets。"
        )

    message = EmailMessage()
    message["From"] = formataddr(
        (str(Header("YouTube 新视频提醒", "utf-8")), QQ_EMAIL_USER)
    )
    message["To"] = QQ_EMAIL_TO
    message["Subject"] = str(
        Header(f"YouTube 新视频提醒：{video['channel_name']}", "utf-8")
    )

    body = (
        "发现 YouTube 新视频\n\n"
        f"频道：{video['channel_name']}\n"
        f"标题：{video['title']}\n"
        f"发布时间：{video.get('published_at') or '未知'}\n"
        f"视频链接：{video['url']}\n\n"
        "这是一封自动提醒邮件。审批和下载仍请通过 Telegram 操作。"
    )
    message.set_content(body)

    # QQ 邮箱 SMTP SSL：smtp.qq.com:465
    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=30) as smtp:
        smtp.login(QQ_EMAIL_USER, QQ_EMAIL_PASSWORD)
        smtp.send_message(message)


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
                published = entry.findtext(f"{ATOM}published")
                link = entry.find(f"{ATOM}link")

                if video_id and title:
                    videos.append({
                        "id": video_id,
                        "title": title,
                        "url": (
                            link.attrib.get("href")
                            if link is not None
                            else f"https://www.youtube.com/watch?v={video_id}"
                        ),
                        "published_at": published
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
            print(f"RSS 请求失败：{error}，{delay} 秒后重试")
            time.sleep(delay)
        else:
            raise RuntimeError(f"RSS 重试失败：{error}")


def load_json(path, default):
    if not path.exists():
        return default

    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def main():
    channels = load_json(CHANNEL_FILE, [])
    state = load_json(STATE_FILE, {})
    queue = load_json(QUEUE_FILE, {"videos": {}})

    queue.setdefault("videos", {})

    # 检查 YouTube 新视频
    for channel in channels:
        name = channel["name"]
        channel_id = channel["channel_id"]

        print(f"正在检查：{name}")

        try:
            videos = get_feed(channel_id)
            current_ids = [v["id"] for v in videos]

            # 新频道首次运行：只初始化，不通知历史视频
            if channel_id not in state:
                state[channel_id] = current_ids[:100]
                print(f"首次初始化，不发送历史视频：{name}")
                continue

            old_ids = set(state[channel_id])

            for video in reversed(videos):
                video_id = video["id"]

                if video_id in old_ids:
                    continue

                if video_id not in queue["videos"]:
                    queue["videos"][video_id] = {
                        **video,
                        "channel_name": name,
                        "channel_id": channel_id,
                        "status": "pending",
                        "notified": False,
                        "email_notified": False,
                        "created_at": now()
                    }
                    print(f"加入待审核队列：{video['title']}")

            # 更新频道历史
            state[channel_id] = list(dict.fromkeys(
                current_ids + list(state[channel_id])
            ))[:100]

        except Exception as e:
            print(f"检查频道失败：{name}，原因：{e}")

    # Telegram 和 QQ 邮箱分别发送；一个渠道失败不影响另一个渠道
    for video in queue["videos"].values():
        if video.get("status") != "pending":
            continue

        # Telegram 新视频通知（带审批按钮）
        if not video.get("notified", False):
            try:
                send_video_notification(video)
                video["notified"] = True
                video["notified_at"] = now()
                print(f"Telegram 通知成功：{video['title']}")
            except Exception as e:
                print(f"Telegram 通知失败：{video['title']}，原因：{e}")

        # QQ 邮箱新视频通知（不包含审批按钮）
        if not video.get("email_notified", False):
            try:
                send_email_notification(video)
                video["email_notified"] = True
                video["email_notified_at"] = now()
                print(f"QQ 邮箱通知成功：{video['title']}")
            except Exception as e:
                print(f"QQ 邮箱通知失败：{video['title']}，原因：{e}")

    save_json(STATE_FILE, state)
    save_json(QUEUE_FILE, queue)

    print("本次监控任务结束。")


if __name__ == "__main__":
    main()
