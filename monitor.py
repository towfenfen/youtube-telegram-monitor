
import json
import os
import time
import urllib.request
import urllib.parse
import urllib.error
import smtplib

from datetime import datetime, timezone
from pathlib import Path
from email.message import EmailMessage
from email.header import Header
from email.utils import formataddr


BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

# YouTube Data API v3
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()
YOUTUBE_API_BASE = "https://youtube.googleapis.com/youtube/v3"

# QQ 邮箱 SMTP 配置
QQ_EMAIL_USER = os.getenv("QQ_EMAIL_USER", "").strip()
QQ_EMAIL_PASSWORD = os.getenv("QQ_EMAIL_PASSWORD", "").strip()
QQ_EMAIL_TO = os.getenv("QQ_EMAIL_TO", "").strip()

STATE_FILE = Path("state.json")
CHANNEL_FILE = Path("channels.json")
QUEUE_FILE = Path("queue.json")

RETRY_DELAYS = [2, 5, 10]


def now():
    return datetime.now(timezone.utc).isoformat()


# ==============================
# Telegram 通知
# ==============================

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


# ==============================
# QQ 邮箱通知
# ==============================

def send_email_notification(video):
    """通过 QQ 邮箱 SMTP 发送新视频提醒。"""

    if not all((QQ_EMAIL_USER, QQ_EMAIL_PASSWORD, QQ_EMAIL_TO)):
        raise RuntimeError(
            "QQ 邮箱配置不完整，请检查三个 GitHub Secrets。"
        )

    message = EmailMessage()

    message["From"] = formataddr(
        (str(Header("YouTube 新视频提醒", "utf-8")), QQ_EMAIL_USER)
    )

    message["To"] = QQ_EMAIL_TO

    message["Subject"] = str(
        Header(
            f"YouTube 新视频提醒：{video['channel_name']}",
            "utf-8"
        )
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

    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=30) as smtp:
        smtp.login(QQ_EMAIL_USER, QQ_EMAIL_PASSWORD)
        smtp.send_message(message)


# ==============================
# YouTube Data API v3
# ==============================

def youtube_api_request(endpoint, params):
    """
    调用 YouTube Data API v3。
    对临时网络错误和服务端错误进行重试。
    不重试 API Key 错误和配额错误。
    """

    if not YOUTUBE_API_KEY:
        raise RuntimeError("缺少 YOUTUBE_API_KEY 环境变量。")

    params = dict(params)
    params["key"] = YOUTUBE_API_KEY

    url = (
        f"{YOUTUBE_API_BASE}/{endpoint}?"
        + urllib.parse.urlencode(params)
    )

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "YouTube-Video-Monitor/1.0"}
    )

    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(
                    response.read().decode("utf-8")
                )

        except urllib.error.HTTPError as e:
            error_body = e.read().decode("utf-8", errors="replace")

            try:
                error_data = json.loads(error_body)
                error_message = (
                    error_data.get("error", {}).get("message")
                    or error_body[:500]
                )
                errors = error_data.get("error", {}).get("errors", [])
                reason = (
                    errors[0].get("reason")
                    if errors else "unknown"
                )
            except (json.JSONDecodeError, AttributeError):
                error_message = error_body[:500]
                reason = "unknown"

            if e.code not in (429, 500, 502, 503, 504):
                raise RuntimeError(
                    f"YouTube API 请求失败：HTTP {e.code}，"
                    f"原因：{reason}，信息：{error_message}"
                )

            error = (
                f"HTTP {e.code}，原因：{reason}，"
                f"信息：{error_message}"
            )

        except (urllib.error.URLError, TimeoutError) as e:
            error = repr(e)

        if attempt < len(RETRY_DELAYS):
            delay = RETRY_DELAYS[attempt]
            print(f"YouTube API 请求失败：{error}，{delay} 秒后重试")
            time.sleep(delay)
        else:
            raise RuntimeError(
                f"YouTube API 重试失败：{error}"
            )


def get_uploads_playlist_id(channel_id):
    """获取频道的上传视频播放列表 ID。"""

    data = youtube_api_request(
        "channels",
        {
            "part": "contentDetails",
            "id": channel_id
        }
    )

    items = data.get("items", [])

    if not items:
        raise RuntimeError(
            f"没有找到频道，频道 ID：{channel_id}"
        )

    return (
        items[0]
        .get("contentDetails", {})
        .get("relatedPlaylists", {})
        .get("uploads")
    )


def get_latest_videos(channel_id):
    """通过上传播放列表获取频道最新视频。"""

    playlist_id = get_uploads_playlist_id(channel_id)

    if not playlist_id:
        raise RuntimeError(
            f"无法获取频道上传播放列表：{channel_id}"
        )

    data = youtube_api_request(
        "playlistItems",
        {
            "part": "snippet,contentDetails",
            "playlistId": playlist_id,
            "maxResults": 10
        }
    )

    videos = []

    for item in data.get("items", []):
        snippet = item.get("snippet", {})
        content_details = item.get("contentDetails", {})

        video_id = (
            content_details.get("videoId")
            or snippet.get("resourceId", {}).get("videoId")
        )

        title = snippet.get("title")
        published = (
            content_details.get("videoPublishedAt")
            or snippet.get("publishedAt")
        )

        if not video_id or not title:
            continue

        # 排除 YouTube 播放列表中的占位内容
        if title in ("Deleted video", "Private video"):
            continue

        videos.append({
            "id": video_id,
            "title": title,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "published_at": published
        })

    return videos


# ==============================
# JSON 文件读写
# ==============================

def load_json(path, default):
    if not path.exists():
        return default

    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


# ==============================
# 主监控程序
# ==============================

def main():
    if not YOUTUBE_API_KEY:
        raise RuntimeError(
            "没有检测到 YOUTUBE_API_KEY，请检查 GitHub Actions Secrets 和环境变量。"
        )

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
            videos = get_latest_videos(channel_id)
            current_ids = [v["id"] for v in videos]

            print(f"成功获取 {len(videos)} 个最新视频：{name}")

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

    # ==============================
    # Telegram 和 QQ 邮箱独立通知
    # ==============================

    for video in queue["videos"].values():

        # 跳过虚拟测试视频
        if video.get("test", False):
            continue

        # Telegram：只给待审批视频发送通知
        if (
            video.get("status") == "pending"
            and not video.get("notified", False)
        ):
            try:
                send_video_notification(video)

                video["notified"] = True
                video["notified_at"] = now()

                print(f"Telegram 通知成功：{video['title']}")

            except Exception as e:
                print(
                    f"Telegram 通知失败：{video['title']}，原因：{e}"
                )

        # QQ 邮箱：独立发送，不受审批状态影响
        if not video.get("email_notified", False):
            try:
                send_email_notification(video)

                video["email_notified"] = True
                video["email_notified_at"] = now()

                print(f"QQ 邮箱通知成功：{video['title']}")

            except Exception as e:
                print(
                    f"QQ 邮箱通知失败：{video['title']}，原因：{e}"
                )

    # 保存视频历史和下载队列
    save_json(STATE_FILE, state)
    save_json(QUEUE_FILE, queue)

    print("本次监控任务结束。")


if __name__ == "__main__":
    main()
