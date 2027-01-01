
import json
import os
import time
import urllib.request
import urllib.parse
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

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


def answer_callback(callback_id, message):
    telegram_api("answerCallbackQuery", {
        "callback_query_id": callback_id,
        "text": message
    })


def remove_buttons(callback):
    message = callback.get("message", {})
    message_id = message.get("message_id")

    if not message_id:
        return

    try:
        telegram_api("editMessageReplyMarkup", {
            "chat_id": CHAT_ID,
            "message_id": message_id,
            "reply_markup": json.dumps({"inline_keyboard": []})
        })
    except Exception as e:
        print(f"移除按钮失败（不影响队列）：{e}")


def process_callbacks(state, queue):
    offset = state.get("_telegram_update_offset", 0)

    updates = telegram_api("getUpdates", {
        "offset": offset + 1,
        "timeout": 0,
        "allowed_updates": json.dumps(["callback_query"])
    })

    for update in updates:
        update_id = update["update_id"]
        callback = update.get("callback_query")

        if callback:
            data = callback.get("data", "")
            parts = data.split("|", 1)

            if len(parts) == 2:
                action, video_id = parts
                video = queue["videos"].get(video_id)

                if not video:
                    answer_callback(
                        callback["id"],
                        "找不到这条视频任务。"
                    )

                elif action == "approve":
                    if video["status"] in ("pending", "deferred"):
                        video["status"] = "approved"
                        video["approved_at"] = now()
                        answer_callback(
                            callback["id"],
                            "已批准！电脑启动后会自动下载。"
                        )
                        remove_buttons(callback)
                        print(f"已批准下载：{video['title']}")
                    else:
                        answer_callback(
                            callback["id"],
                            f"当前任务状态：{video['status']}"
                        )

                elif action == "later":
                    if video["status"] == "pending":
                        video["deferred_at"] = now()
                        answer_callback(
                            callback["id"],
                            "已保留，稍后再决定。"
                        )
                    else:
                        answer_callback(
                            callback["id"],
                            f"当前任务状态：{video['status']}"
                        )

                elif action == "skip":
                    if video["status"] in ("pending", "deferred"):
                        video["status"] = "skipped"
                        video["skipped_at"] = now()
                        answer_callback(
                            callback["id"],
                            "已跳过，不会下载。"
                        )
                        remove_buttons(callback)
                        print(f"已跳过：{video['title']}")
                    else:
                        answer_callback(
                            callback["id"],
                            f"当前任务状态：{video['status']}"
                        )

                else:
                    answer_callback(callback["id"], "无法识别的操作。")

            else:
                answer_callback(callback["id"], "按钮数据格式错误。")

        state["_telegram_update_offset"] = update_id

    return len(updates)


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

    # 先处理手机上的审批按钮
    try:
        count = process_callbacks(state, queue)
        print(f"本次处理 Telegram 操作：{count} 条")
    except Exception as e:
        print(f"处理 Telegram 审批操作失败：{e}")
        raise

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
                        "created_at": now()
                    }

                    print(f"加入待审核队列：{video['title']}")

            # 更新频道历史
            state[channel_id] = list(dict.fromkeys(
                current_ids + list(state[channel_id])
            ))[:100]

        except Exception as e:
            print(f"检查频道失败：{name}，原因：{e}")

    # 发送尚未成功通知的待审核视频
    for video in queue["videos"].values():
        if (
            video.get("status") == "pending"
            and not video.get("notified", False)
        ):
            send_video_notification(video)
            video["notified"] = True
            video["notified_at"] = now()
            print(f"Telegram 通知成功：{video['title']}")

    save_json(STATE_FILE, state)
    save_json(QUEUE_FILE, queue)

    print("本次监控任务结束。")


if __name__ == "__main__":
    main()
