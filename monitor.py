
import json
import os
import time
import html
import hmac
import hashlib
import base64
import urllib.request
import urllib.parse
import urllib.error
import smtplib

from datetime import datetime, timezone, timedelta
from pathlib import Path
from email.message import EmailMessage
from email.header import Header
from email.utils import formataddr


# ==============================
# 基础配置
# ==============================

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

# YouTube Data API v3
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()
YOUTUBE_API_BASE = "https://youtube.googleapis.com/youtube/v3"

# QQ 邮箱 SMTP 配置
QQ_EMAIL_USER = os.getenv("QQ_EMAIL_USER", "").strip()
QQ_EMAIL_PASSWORD = os.getenv("QQ_EMAIL_PASSWORD", "").strip()
QQ_EMAIL_TO = os.getenv("QQ_EMAIL_TO", "").strip()

# 邮件审批配置
MAIL_APPROVAL_SECRET = os.getenv(
    "MAIL_APPROVAL_SECRET", ""
).strip()

MAIL_APPROVAL_WORKER_URL = (
    "https://youtube-telegram-approval.zhangdefa140.workers.dev"
)

# 邮件审批链接有效期：7 天
MAIL_APPROVAL_EXPIRE_DAYS = 7

STATE_FILE = Path("state.json")
CHANNEL_FILE = Path("channels.json")
QUEUE_FILE = Path("queue.json")

RETRY_DELAYS = [2, 5, 10]


def now():
    return datetime.now(timezone.utc).isoformat()


# ==============================
# 邮件审批签名
# ==============================

def base64url_encode(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def generate_approval_signature(video_id, action, expires):
    """
    使用 HMAC-SHA256 生成邮件审批链接签名。

    签名内容必须与 Cloudflare Worker 中的验证规则一致。
    """

    if not MAIL_APPROVAL_SECRET:
        raise RuntimeError(
            "缺少 MAIL_APPROVAL_SECRET 环境变量。"
        )

    message = f"{video_id}\n{action}\n{expires}"

    signature = hmac.new(
        MAIL_APPROVAL_SECRET.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256
    ).digest()

    return base64url_encode(signature)


def generate_approval_url(video_id, action):
    """生成带签名和过期时间的审批链接。"""

    allowed_actions = {
        "approve",
        "later",
        "skip"
    }

    if action not in allowed_actions:
        raise ValueError(f"不支持的审批操作：{action}")

    expires = int(
        (
            datetime.now(timezone.utc)
            + timedelta(days=MAIL_APPROVAL_EXPIRE_DAYS)
        ).timestamp()
    )

    signature = generate_approval_signature(
        video_id,
        action,
        expires
    )

    params = {
        "id": video_id,
        "action": action,
        "exp": str(expires),
        "sig": signature
    }

    return (
        MAIL_APPROVAL_WORKER_URL
        + "/approve?"
        + urllib.parse.urlencode(params)
    )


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
    """发送包含三个审批入口和完整视频链接的 QQ 邮件。"""

    if not all((
        QQ_EMAIL_USER,
        QQ_EMAIL_PASSWORD,
        QQ_EMAIL_TO
    )):
        raise RuntimeError(
            "QQ 邮箱配置不完整，请检查三个 GitHub Secrets。"
        )

    if not MAIL_APPROVAL_SECRET:
        raise RuntimeError(
            "缺少 MAIL_APPROVAL_SECRET，请检查 GitHub Actions Secrets。"
        )

    video_id = video["id"]
    title = video["title"]
    channel_name = video["channel_name"]
    video_url = video["url"]

    # 生成三个审批链接
    approve_url = generate_approval_url(
        video_id,
        "approve"
    )

    later_url = generate_approval_url(
        video_id,
        "later"
    )

    skip_url = generate_approval_url(
        video_id,
        "skip"
    )

    expires_text = (
        datetime.now(timezone.utc)
        + timedelta(days=MAIL_APPROVAL_EXPIRE_DAYS)
    ).strftime("%Y-%m-%d %H:%M UTC")

    message = EmailMessage()

    message["From"] = formataddr(
        (str(Header("YouTube 新视频提醒", "utf-8")), QQ_EMAIL_USER)
    )

    # 支持多个收件人，GitHub Secret QQ_EMAIL_TO 中用英文逗号分隔
    message["To"] = QQ_EMAIL_TO

    message["Subject"] = str(
        Header(
            f"YouTube 新视频提醒：{channel_name}",
            "utf-8"
        )
    )

    # 纯文本备用内容：保留可直接复制的完整视频 URL
    text_body = (
        "发现 YouTube 新视频\\n\\n"
        f"频道：{channel_name}\\n"
        f"标题：{title}\\n"
        f"发布时间：{video.get('published_at') or '未知'}\\n\\n"
        "视频链接（可直接复制）：\\n"
        f"{video_url}\\n\\n"
        "审批操作：\\n\\n"
        f"批准下载：{approve_url}\\n\\n"
        f"稍后决定：{later_url}\\n\\n"
        f"跳过视频：{skip_url}\\n\\n"
        f"审批链接有效期至：{expires_text}\\n"
    )

    message.set_content(text_body)

    # HTML 邮件内容
    safe_title = html.escape(title)
    safe_channel = html.escape(channel_name)
    safe_published = html.escape(
        str(video.get("published_at") or "未知")
    )
    safe_video_url = html.escape(
        video_url,
        quote=True
    )
    safe_approve_url = html.escape(
        approve_url,
        quote=True
    )
    safe_later_url = html.escape(
        later_url,
        quote=True
    )
    safe_skip_url = html.escape(
        skip_url,
        quote=True
    )
    safe_expires_text = html.escape(expires_text)

    html_body = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="UTF-8">
    </head>
    <body style="
      margin:0;
      padding:24px;
      background:#f5f6fa;
      font-family:Arial,'Microsoft YaHei',sans-serif;
      color:#222;
    ">
      <div style="
        max-width:560px;
        margin:0 auto;
        padding:26px;
        background:#ffffff;
        border-radius:12px;
      ">
        <h2 style="margin-top:0;">
          📢 发现 YouTube 新视频
        </h2>

        <p><strong>频道：</strong>{safe_channel}</p>

        <p>
          <strong>标题：</strong><br>
          {safe_title}
        </p>

        <p>
          <strong>发布时间：</strong><br>
          {safe_published}
        </p>

        <hr style="
          border:none;
          border-top:1px solid #eeeeee;
          margin:20px 0;
        ">

        <h3>📺 视频链接</h3>

        <p>
          <a href="{safe_video_url}"
             style="
               color:#2563eb;
               text-decoration:none;
               font-weight:bold;
             ">
            ▶ 点击打开 YouTube 视频
          </a>
        </p>

        <p style="
          padding:12px;
          background:#f1f5f9;
          border-radius:7px;
          font-size:14px;
          line-height:1.7;
          word-break:break-all;
          overflow-wrap:anywhere;
        ">
          <strong>完整视频链接（可直接复制）：</strong><br>
          <span style="color:#2563eb;">
            {safe_video_url}
          </span>
        </p>

        <hr style="
          border:none;
          border-top:1px solid #eeeeee;
          margin:24px 0;
        ">

        <h3>请选择审批操作</h3>

        <p style="margin:20px 0;">
          <a href="{safe_approve_url}"
             style="
               display:inline-block;
               padding:13px 24px;
               background:#16a34a;
               color:white;
               text-decoration:none;
               border-radius:7px;
               font-weight:bold;
             ">
            ✅ 批准下载
          </a>
        </p>

        <p style="margin:20px 0;">
          <a href="{safe_later_url}"
             style="
               display:inline-block;
               padding:13px 24px;
               background:#e5a000;
               color:white;
               text-decoration:none;
               border-radius:7px;
               font-weight:bold;
             ">
            🕒 稍后决定
          </a>
        </p>

        <p style="margin:20px 0;">
          <a href="{safe_skip_url}"
             style="
               display:inline-block;
               padding:13px 24px;
               background:#dc2626;
               color:white;
               text-decoration:none;
               border-radius:7px;
               font-weight:bold;
             ">
            ❌ 跳过视频
          </a>
        </p>

        <hr style="
          border:none;
          border-top:1px solid #eeeeee;
          margin:24px 0;
        ">

        <p style="font-size:12px;color:#888;">
          此邮件由 YouTube 自动监控系统发送。<br>
          审批链接有效期至：{safe_expires_text}
        </p>
      </div>
    </body>
    </html>
    """

    message.add_alternative(
        html_body,
        subtype="html"
    )

    with smtplib.SMTP_SSL(
        "smtp.qq.com",
        465,
        timeout=30
    ) as smtp:

        smtp.login(
            QQ_EMAIL_USER,
            QQ_EMAIL_PASSWORD
        )

        smtp.send_message(message)

    print(
        f"QQ 邮件通知发送成功：{channel_name} - {title}"
    )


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
        raise RuntimeError(
            "缺少 YOUTUBE_API_KEY 环境变量。"
        )

    params = dict(params)
    params["key"] = YOUTUBE_API_KEY

    url = (
        f"{YOUTUBE_API_BASE}/{endpoint}?"
        + urllib.parse.urlencode(params)
    )

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "YouTube-Video-Monitor/1.0"
        }
    )

    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            with urllib.request.urlopen(
                request,
                timeout=30
            ) as response:

                return json.loads(
                    response.read().decode("utf-8")
                )

        except urllib.error.HTTPError as e:
            error_body = e.read().decode(
                "utf-8",
                errors="replace"
            )

            try:
                error_data = json.loads(error_body)

                error_message = (
                    error_data.get("error", {}).get("message")
                    or error_body[:500]
                )

                errors = error_data.get(
                    "error", {}
                ).get("errors", [])

                reason = (
                    errors[0].get("reason")
                    if errors else "unknown"
                )

            except (
                json.JSONDecodeError,
                AttributeError
            ):
                error_message = error_body[:500]
                reason = "unknown"

            if e.code not in (
                429, 500, 502, 503, 504
            ):
                raise RuntimeError(
                    f"YouTube API 请求失败：HTTP {e.code}，"
                    f"原因：{reason}，信息：{error_message}"
                )

            error = (
                f"HTTP {e.code}，原因：{reason}，"
                f"信息：{error_message}"
            )

        except (
            urllib.error.URLError,
            TimeoutError
        ) as e:

            error = repr(e)

        if attempt < len(RETRY_DELAYS):
            delay = RETRY_DELAYS[attempt]

            print(
                f"YouTube API 请求失败：{error}，"
                f"{delay} 秒后重试"
            )

            time.sleep(delay)

        else:
            raise RuntimeError(
                f"YouTube API 重试失败：{error}"
            )


def get_uploads_playlist_id(channel_id, playlist_cache):
    """
    获取频道上传播放列表 ID。

    如果已经缓存，直接使用缓存，不再请求 channels.list。
    如果没有缓存，调用 API 获取并保存。
    """

    if channel_id in playlist_cache:
        print(
            f"使用已缓存的 uploads playlist ID：{channel_id}"
        )

        return playlist_cache[channel_id]

    print(
        f"首次获取 uploads playlist ID：{channel_id}"
    )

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

    playlist_id = (
        items[0]
        .get("contentDetails", {})
        .get("relatedPlaylists", {})
        .get("uploads")
    )

    if not playlist_id:
        raise RuntimeError(
            f"无法获取频道上传播放列表：{channel_id}"
        )

    playlist_cache[channel_id] = playlist_id

    print(
        f"成功缓存 uploads playlist ID：{channel_id}"
    )

    return playlist_id


def get_latest_videos(channel_id, playlist_cache):
    """通过上传播放列表获取频道最新视频。"""

    playlist_id = get_uploads_playlist_id(
        channel_id,
        playlist_cache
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
        content_details = item.get(
            "contentDetails", {}
        )

        video_id = (
            content_details.get("videoId")
            or snippet.get(
                "resourceId", {}
            ).get("videoId")
        )

        title = snippet.get("title")

        published = (
            content_details.get("videoPublishedAt")
            or snippet.get("publishedAt")
        )

        if not video_id or not title:
            continue

        if title in (
            "Deleted video",
            "Private video"
        ):
            continue

        videos.append({
            "id": video_id,
            "title": title,
            "url": (
                f"https://www.youtube.com/watch?v={video_id}"
            ),
            "published_at": published
        })

    return videos


# ==============================
# JSON 文件读写
# ==============================

def load_json(path, default):
    if not path.exists():
        return default

    return json.loads(
        path.read_text(encoding="utf-8")
    )


def save_json(path, data):
    path.write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2
        ),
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

    if not MAIL_APPROVAL_SECRET:
        raise RuntimeError(
            "没有检测到 MAIL_APPROVAL_SECRET，请检查 GitHub Actions Secrets。"
        )

    channels = load_json(CHANNEL_FILE, [])
    state = load_json(STATE_FILE, {})
    queue = load_json(
        QUEUE_FILE,
        {"videos": {}}
    )

    queue.setdefault("videos", {})

    # ==============================
    # uploads playlist ID 持久化缓存
    # ==============================

    playlist_cache = state.setdefault(
        "_uploads_playlist_ids",
        {}
    )

    print(
        f"已加载频道缓存数量：{len(playlist_cache)}"
    )

    # ==============================
    # 检查 YouTube 新视频
    # ==============================

    for channel in channels:

        name = channel["name"]
        channel_id = channel["channel_id"]

        print(f"正在检查：{name}")

        try:
            videos = get_latest_videos(
                channel_id,
                playlist_cache
            )

            current_ids = [
                v["id"] for v in videos
            ]

            print(
                f"成功获取 {len(videos)} 个最新视频：{name}"
            )

            # 新频道首次运行：只初始化，不通知历史视频
            if channel_id not in state:

                state[channel_id] = current_ids[:100]

                print(
                    f"首次初始化，不发送历史视频：{name}"
                )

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

                    print(
                        f"加入待审核队列：{video['title']}"
                    )

            # 更新频道历史
            state[channel_id] = list(
                dict.fromkeys(
                    current_ids + list(state[channel_id])
                )
            )[:100]

        except Exception as e:

            print(
                f"检查频道失败：{name}，原因：{e}"
            )

    # ==============================
    # Telegram 和 QQ 邮箱独立通知
    # ==============================

    for video in queue["videos"].values():

        # 跳过虚拟测试视频
        if video.get("test", False):
            continue

        # 只通知待审批视频
        if video.get("status") != "pending":
            continue

        # ------------------------------
        # Telegram 通知
        # ------------------------------

        if not video.get("notified", False):

            try:
                send_video_notification(video)

                video["notified"] = True
                video["notified_at"] = now()

                print(
                    f"Telegram 通知成功：{video['title']}"
                )

            except Exception as e:

                print(
                    f"Telegram 通知失败：{video['title']}，"
                    f"原因：{e}"
                )

        # ------------------------------
        # QQ 邮箱通知
        # ------------------------------

        if not video.get("email_notified", False):

            try:
                send_email_notification(video)

                video["email_notified"] = True
                video["email_notified_at"] = now()

                print(
                    f"QQ 邮箱通知成功：{video['title']}"
                )

            except Exception as e:

                print(
                    f"QQ 邮箱通知失败：{video['title']}，"
                    f"原因：{e}"
                )

    # ==============================
    # 保存视频历史和下载队列
    # ==============================

    save_json(STATE_FILE, state)
    save_json(QUEUE_FILE, queue)

    print(
        f"频道 uploads playlist 缓存数量：{len(playlist_cache)}"
    )

    print("本次监控任务结束。")


if __name__ == "__main__":
    main()
