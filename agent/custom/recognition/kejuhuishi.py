# -*- coding: utf-8 -*-
"""科举会试：给「科举会试」任务用的自定义识别/动作

- KejuHuishiExamTime  会试时段检查（默认周六 13:00 / 15:00 / 20:00 三场）
- KejuHuishiAICheck   AI 接口自检：进场前确认 apikey / url / model 真的可用
- KejuHuishiFindEntry 在活动面板里找「会试」卡片，返回「参加」按钮的位置
- KejuHuishiWaiting   入口卡片显示「XX:XX开启」时返回命中，任务原地等开场
- KejuHuishiAnswer    读题和选项 -> AI 作答 -> 返回要点的那个选项
- KejuHuishiSnapshot  把当前屏幕留档到 debug/kejuhuishi/，方便事后校准

会试在整点开考，找入口、等开场、答题途中都可能碰上整点活动弹窗。找入口时由本模块点掉它，
开面板和答题时由流水线里的 [JumpBack]关闭整点活动弹窗 处理，认弹窗用的都是上游那个节点。

会试界面没有现成的截图模板，所以题目和选项全部靠 OCR 动态定位，按把握从大到小试三种办法：
带 A/B/C/D 前缀、互相排成行列的文字；面板右半边排成行列、上方紧挨着题干的文字；乡试那四块固定区域。

AI 设置不用在会试任务里再填一遍：留空就沿用同一个实例「科举乡试」保存的那套。
每答一题、考试结束都会留档到 debug/kejuhuishi/，真实界面第一次跑通之前靠它校准。
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import sys
import time
from datetime import datetime
from typing import Any, Optional

import requests

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.library import Library

try:
    from utils import logger
except ImportError:  # 脱离 agent 单独运行（离线测试）
    import logging

    logging.basicConfig(format="%(asctime)s | %(levelname)s | %(message)s", level=logging.INFO)
    logger = logging

# ---------------------------------------------------------------------------
# 可调参数
# ---------------------------------------------------------------------------

LETTERS = "ABCD"
DEFAULT_SESSIONS = ((13, 0), (15, 0), (20, 0))  # 每周六三场
DEFAULT_WEEKDAY = 5  # 周六
OPEN_BEFORE_MIN = 30  # 开场前多少分钟起可以进场等待
OPEN_AFTER_MIN = 20  # 开场后多少分钟内仍进场

# 活动面板：左侧页签、列表区域、翻页手势
PANEL_TABS = (
    ("日常活动", [132, 90, 156, 59]),
    ("即将开启", [132, 308, 156, 59]),
    ("挑战活动", [132, 162, 156, 59]),
    ("竞技休闲", [132, 235, 156, 59]),
)
LIST_ROI = [322, 86, 818, 370]  # 两栏卡片的标题都落在这里
LIST_SWIPE = (730, 435, 730, 105, 500)  # 向上翻一屏
SCROLL_TOP_SWIPE = (731, 129, 732, 444, 400)  # 向下拉回顶部
MAX_PAGES_PER_TAB = 10
TITLE_X = (425, 835)  # 左栏 / 右栏卡片标题的起始 x
BUTTON_ZONE_X = ((597, 122), (1007, 122))  # 左栏 / 右栏「参加 / 开启 / 完成」区域的 x、宽

# 乡试的固定区域：会试界面找不到带字母的选项时兜底
XIANGSHI_QUESTION_ROI = [511, 186, 602, 107]
XIANGSHI_OPTION_ROIS = {
    "A": [509, 306, 269, 91],
    "B": [825, 304, 270, 95],
    "C": [506, 408, 268, 88],
    "D": [831, 404, 265, 96],
}

REANSWER_AFTER_SEC = 8.0  # 同一道题停留这么久还没切题，允许再答一次
STABLE_CHECK_SEC = 0.25  # 新题先隔这么久再截一张，两张一致才作答
SNAPSHOT_KEEP_RUNS = 30  # debug/kejuhuishi 下最多留多少次运行的留档
EXAM_WORDS = ("考官", "会试", "奖池", "殿试", "淘汰", "复活")  # 留档未知画面用：像考场才存
END_WORDS = ("本场会试结束", "总奖池", "闯关成功人数", "殿试资格")  # 画面上有这些字就是考完了
EXAM_MARKS = ("考官", "答题人数", "科举")  # 画面上有这些字才像在考场里
XIANGSHI_ENTRY = "kejuxiangshi"  # 会试任务里没填 AI 接口时，沿用同一实例「科举乡试」保存的设置
DPAPI_MARK = "pi-password:"  # MFA 存密码类输入框时，DPAPI 明文前面的固定标记
QUESTION_MAX_GAP = 140  # 题干最后一行离选项最上沿多远以内算「紧挨着」
HOURLY_POPUP_NODE = "关闭整点活动弹窗"  # 上游自带的节点：认出整点活动弹窗上的关闭按钮，命中时返回按钮的框

_OCR_NODE = "科举会试-内部OCR"
_HIT_BOX = [0, 0, 0, 0]


# ---------------------------------------------------------------------------
# 运行期状态（每个 agent 进程一份，也就是每个实例一次任务一份）
# ---------------------------------------------------------------------------


class _State:
    def __init__(self) -> None:
        self.ready = False
        self.reset()

    def reset(self) -> None:
        self.ready = True
        self.task_id = None
        self.entry: dict[str, Any] = {
            "phase": None,  # None / ready / waiting / done / not_found
            "title_box": None,
            "tab": None,
            "current_tab": None,
            "unknown_polls": 0,  # 等开场时连续几轮没读出按钮区
            "popup_closed": False,  # 这一轮找入口的过程中点掉过整点活动弹窗
        }
        self.ai_checked = False
        self.ai_ok = False
        self.client: Optional[LLMClient] = None
        self.answered = 0
        self.last_sig: Optional[tuple] = None
        self.last_letter: Optional[str] = None
        self.last_time = 0.0
        self.fallback_warned = False
        self.fallback_noted = False
        self.unknown_snaps = 0
        self.last_unknown_snap = 0.0
        self.run_dir: Optional[str] = None

    def remember(self, frame: dict, letter: str) -> None:
        self.last_sig = _frame_sig(frame)
        self.last_letter = letter
        self.last_time = time.time()
        self.answered += 1

    def is_same_question(self, frame: dict) -> bool:
        """还是刚才答过的那道题（游戏在放反馈动画、还没切下一题）"""
        if not self.last_sig or time.time() - self.last_time >= REANSWER_AFTER_SEC:
            return False
        now = _frame_sig(frame)
        same = sum(1 for item in now if item in self.last_sig)
        return same >= max(2, int(0.6 * max(len(now), len(self.last_sig))))


STATE = _State()


def _ensure_task(task_id) -> None:
    """换了一次任务（task_id 变了）就把状态清干净，哪怕是同一个 agent 进程里连着跑"""
    if not STATE.ready or STATE.task_id != task_id:
        STATE.reset()
        STATE.task_id = task_id


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _param(raw: Any) -> dict:
    """节点里的 custom_recognition_param / custom_action_param 进来时是 JSON 字符串"""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return {}
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _cx(box) -> float:
    return box[0] + box[2] / 2.0


def _cy(box) -> float:
    return box[1] + box[3] / 2.0


def _right(box) -> float:
    return box[0] + box[2]


def _bottom(box) -> float:
    return box[1] + box[3]


def _rect(box):
    """识别结果里的框，统一成 [x, y, w, h]：run_recognition 给的 box 是带 x/y/w/h 的 Rect 对象，OCR 结果里的是列表"""
    values = list(box) if isinstance(box, (list, tuple)) else [getattr(box, name, None) for name in ("x", "y", "w", "h")]
    if len(values) != 4 or any(value is None for value in values):
        return None
    return [int(value) for value in values]


def _union(a, b):
    x1, y1 = min(a[0], b[0]), min(a[1], b[1])
    x2, y2 = max(_right(a), _right(b)), max(_bottom(a), _bottom(b))
    return [x1, y1, x2 - x1, y2 - y1]


def _v_overlap(a, b) -> float:
    return max(0.0, min(_bottom(a), _bottom(b)) - max(a[1], b[1]))


def _h_overlap(a, b) -> float:
    return max(0.0, min(_right(a), _right(b)) - max(a[0], b[0]))


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", text or "")


def _brief(text: Any, limit: int = 40) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _red(message: str) -> None:
    logger.error("[color:red]" + message + "[/color]")


def ocr_items(context, image, roi=None):
    """借助 MaaFW 的 OCR 拿到 [(文字, [x, y, w, h]), ...]，坐标是整张截图上的绝对坐标"""
    node = {"recognition": "OCR", "expected": [""]}
    if roi:
        node["roi"] = [int(v) for v in roi]
    try:
        detail = context.run_recognition(_OCR_NODE, image, pipeline_override={_OCR_NODE: node})
    except Exception as exc:  # OCR 本身出错不该把任务带崩
        logger.warning("科举会试：OCR 调用失败（%s）" % type(exc).__name__)
        return []
    items = []
    if detail is not None and detail.all_results:
        for result in detail.all_results:
            text = (getattr(result, "text", "") or "").strip()
            box = getattr(result, "box", None)
            if text and box is not None and len(box) == 4:
                items.append((text, [int(box[0]), int(box[1]), int(box[2]), int(box[3])]))
    return items


def screencap(context):
    return context.tasker.controller.post_screencap().wait().get()


def tap(context, x, y) -> None:
    context.tasker.controller.post_click(int(x), int(y)).wait()


def drag(context, x1, y1, x2, y2, duration) -> None:
    context.tasker.controller.post_swipe(int(x1), int(y1), int(x2), int(y2), int(duration)).wait()


# ---------------------------------------------------------------------------
# 留档
# ---------------------------------------------------------------------------


def _debug_root() -> str:
    return os.environ.get("KEJUHUISHI_DEBUG_DIR") or os.path.join(
        os.getcwd(), "debug", "kejuhuishi"
    )


def _run_dir() -> Optional[str]:
    if STATE.run_dir is None:
        try:
            root = _debug_root()
            os.makedirs(root, exist_ok=True)
            STATE.run_dir = os.path.join(root, datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
            os.makedirs(STATE.run_dir, exist_ok=True)
            runs = sorted(
                name for name in os.listdir(root) if os.path.isdir(os.path.join(root, name))
            )
            for name in runs[:-SNAPSHOT_KEEP_RUNS] if len(runs) > SNAPSHOT_KEEP_RUNS else []:
                shutil.rmtree(os.path.join(root, name), ignore_errors=True)
        except Exception as exc:
            logger.warning("科举会试：留档目录建不出来（%s），这次不留档" % type(exc).__name__)
            STATE.run_dir = ""
    return STATE.run_dir or None


def save_snapshot(image, name: str) -> Optional[str]:
    """把一帧存成 jpg；失败不影响任务"""
    if image is None:
        return None
    run_dir = _run_dir()
    if not run_dir:
        return None
    try:
        import cv2

        ok, buffer = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        if not ok:
            return None
        path = os.path.join(run_dir, name + ".jpg")
        with open(path, "wb") as handle:
            handle.write(buffer.tobytes())
        return path
    except Exception as exc:
        logger.warning("科举会试：留档失败（%s）" % type(exc).__name__)
        return None


def _snapshot_unknown(image, items) -> None:
    """没认出题目时，如果画面像考场（结尾动画、淘汰提示等），偶尔留一张"""
    now = time.time()
    if STATE.unknown_snaps >= 12 or now - STATE.last_unknown_snap < 3.0:
        return
    joined = "".join(text for text, _ in items)
    if not any(word in joined for word in EXAM_WORDS):
        return
    STATE.unknown_snaps += 1
    STATE.last_unknown_snap = now
    save_snapshot(image, "unknown_%02d" % STATE.unknown_snaps)


# ---------------------------------------------------------------------------
# AI 接口（OpenAI 兼容的 chat/completions）
# ---------------------------------------------------------------------------


class LLMClient:
    FATAL_HTTP = (400, 401, 403, 404)

    def __init__(self, cfg: dict) -> None:
        self.url = str(cfg.get("url") or "").strip()
        self.model = str(cfg.get("model") or "").strip()
        self.key = str(cfg.get("apikey") or "").strip()
        self.connect_timeout = float(cfg.get("connect_timeout") or 4)
        self.read_timeout = float(cfg.get("read_timeout") or 6)
        self.session = requests.Session()
        self.broken: Optional[str] = None  # 一旦是密钥/地址这类硬错误，后面不再白等

    def chat(self, messages, max_tokens: int = 8):
        """返回 (回复文本, 错误说明)；成功时错误说明为 None"""
        if self.broken:
            return None, self.broken
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if "deepseek" in self.url:  # DeepSeek 的关闭思考参数，别的服务不发
            payload["thinking"] = {"type": "disabled"}
        try:
            resp = self.session.post(
                self.url,
                json=payload,
                headers={"Authorization": "Bearer " + self.key},
                timeout=(self.connect_timeout, self.read_timeout),
            )
        except requests.exceptions.Timeout:
            return None, "请求超时"
        except requests.exceptions.RequestException as exc:
            return None, "网络错误(%s)" % type(exc).__name__
        code = resp.status_code
        if code in self.FATAL_HTTP:
            reason = {401: "密钥无效", 403: "密钥无权限", 404: "接口地址不对"}.get(code, "请求被拒绝")
            self.broken = "%s(HTTP %d)" % (reason, code)
            return None, self.broken
        if not resp.ok:
            return None, "服务异常(HTTP %d)" % code
        try:
            content = resp.json()["choices"][0]["message"]["content"]
            if isinstance(content, list):  # 少数服务把内容拆成片段返回
                content = "".join(
                    part.get("text", "") for part in content if isinstance(part, dict)
                )
            return str(content or ""), None
        except (ValueError, KeyError, IndexError, TypeError):
            return None, "返回内容无法解析"


def _get_client(cfg: dict) -> Optional[LLMClient]:
    if STATE.client is None:
        STATE.client = LLMClient(cfg)
    return STATE.client


def _dpapi_unprotect(text: str):
    """解开 MFA 给密码类输入框存的值：Windows DPAPI（当前用户）加密，明文前面带一个固定标记。

    只在 Windows 上有效；解不开就返回 None，调用方按「没有可沿用的设置」处理。
    """
    if sys.platform != "win32" or not text:
        return None
    try:
        import base64
        import ctypes
        from ctypes import wintypes

        class _Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        raw = base64.b64decode(text)
        buffer = ctypes.create_string_buffer(raw, len(raw))
        source = _Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
        out = _Blob()
        if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(source), None, None, None, None, 0, ctypes.byref(out)
        ):
            return None
        try:
            plain = ctypes.string_at(out.pbData, out.cbData).decode("utf-8")
        finally:
            ctypes.windll.kernel32.LocalFree(out.pbData)
    except Exception:
        return None
    return plain[len(DPAPI_MARK) :] if plain.startswith(DPAPI_MARK) else plain


def _xiangshi_settings() -> dict:
    """读当前实例里「科举乡试」保存的 AI 设置（MFA 起 agent 时会在参数里带上 instance_id）"""
    token = next((arg for arg in sys.argv if arg.startswith("instance_id=")), None)
    if not token:
        return {}
    path = os.path.join("config", "instances", token.split("=", 1)[1].strip() + ".json")
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            items = json.load(handle).get("TaskItems") or []
    except Exception:
        return {}
    for item in items:
        if item.get("entry") != XIANGSHI_ENTRY:
            continue
        for option in item.get("option") or []:
            for sub in option.get("sub_options") or []:
                data = sub.get("data") or {}
                key = data.get("apikey")
                if isinstance(key, dict):
                    key = _dpapi_unprotect(key.get("encrypted") or "")
                cfg = {
                    "apikey": str(key or "").strip(),
                    "url": str(data.get("url") or "").strip(),
                    "model": str(data.get("model") or "").strip(),
                }
                return cfg if all(cfg.values()) else {}
    return {}


def _resolve_cfg(cfg: dict) -> dict:
    """会试任务里没填的项，用同一实例「科举乡试」里保存的补上：乡试那套本来就得填，会试就不用再填一遍"""
    cfg = {name: str(cfg.get(name) or "").strip() for name in ("apikey", "url", "model")}
    if all(cfg.values()):
        return cfg
    shared = _xiangshi_settings()
    filled = {name: cfg[name] or shared.get(name, "") for name in cfg}
    if filled != cfg and not STATE.fallback_noted:
        STATE.fallback_noted = True
        logger.info("科举会试：会试任务里没单独填 AI 接口，沿用这个实例「科举乡试」保存的设置。")
    return filled


def _mask_key(key: str) -> str:
    return "%s…（%d 位）" % (key[:8], len(key)) if key else "（空）"


def extract_letter(text: Any) -> Optional[str]:
    """从模型回复里取出选项字母"""
    upper = str(text or "").upper()
    match = re.search(r"(?:答案|选项|ANSWER)\s*(?:是|为|:|：)?\s*([A-D])(?![A-Z])", upper)
    if match:
        return match.group(1)
    match = re.search(r"(?<![A-Z0-9])([A-D])(?![A-Z0-9])", upper)
    return match.group(1) if match else None


def build_messages(question: str, options: dict) -> list:
    lines = ["%s. %s" % (letter, options[letter]["text"]) for letter in sorted(options)]
    user = (
        "下面是《梦幻西游》手游科举会试的一道单项选择题，范围包括游戏知识、诗词古文、"
        "历史地理、生活常识等。题目若出自游戏，按游戏里的标准答案选。\n"
        "题目：%s\n选项：\n%s\n"
        "请直接输出正确选项的字母，不要输出任何其他内容。" % (question, "\n".join(lines))
    )
    return [
        {"role": "system", "content": "你是知识渊博的答题助手，只输出选项字母。"},
        {"role": "user", "content": user},
    ]


def run_ai_check(cfg: dict) -> bool:
    cfg = _resolve_cfg(cfg)
    missing = [name for name in ("apikey", "url", "model") if not cfg[name]]
    if missing:
        _red(
            "科举会试：AI 接口没填完整（%s 是空的），已跳过会试。"
            "在会试任务里填，或者在「科举乡试」里填好都行。" % "、".join(missing)
        )
        return False
    started = time.time()
    text, err = _get_client(cfg).chat([{"role": "user", "content": "请只回复一个大写字母 A"}], 4)
    if err:
        _red(
            "科举会试：AI 接口自检失败（%s），已跳过会试。请检查 apikey / url / model"
            "（现在的 apikey 开头是 %s，model=%s）。" % (err, _mask_key(cfg["apikey"]), cfg["model"])
        )
        return False
    if extract_letter(text) is None:
        _red("科举会试：AI 接口有响应但看不懂（%r），已跳过会试。" % _brief(text, 20))
        return False
    logger.info("科举会试：AI 接口自检通过（%s，%.1f 秒）" % (cfg.get("model"), time.time() - started))
    return True


# ---------------------------------------------------------------------------
# 读题：从 OCR 结果里找出选项和题干
# ---------------------------------------------------------------------------

_MARKER_BRACKET = re.compile(r"^[\(（]\s*([A-Da-d])\s*[\)）]\s*")
_MARKER_SEP = re.compile(r"^([A-Da-d])(?=[\s\.．、:：，,])\s*")
_MARKER_CJK = re.compile(r"^([A-Da-d])(?=[㐀-鿿\d])")  # 贴着汉字或数字：'B马面'、'C10'
_MARKER_ONLY = re.compile(r"^[A-Da-d]$")
_NUMBER_ONLY = re.compile(r"^[\d\s:：.．/%％+\-—]+$")
_STAMP_ONLY = re.compile(r"^第[0-9一二三四五六七八九十]+[题关]$")
_BUTTON_WORD = re.compile(r"^(确定|取消|知道了|继续|放弃|使用|退出|关闭|确认|返回|好的|同意|拒绝)$")
_LEADING_STAMP = re.compile(r"^第[0-9一二三四五六七八九十]+题[:：\s]*")


def _strip_marker(text: str):
    """'B 马面' -> ('B', '马面', False)；不是带字母前缀的文本返回 (None, 原文, False)

    第三个值表示字母是不是直接贴着汉字的（'B马面'）。这种也可能是正文本身以 B 开头
    （比如 'B超'），所以只在左边没有单独的字母框时才当选项标记用。
    """
    t = text.strip()
    for pattern in (_MARKER_BRACKET, _MARKER_SEP):
        match = pattern.match(t)
        if match:
            return match.group(1).upper(), t[match.end():].strip(" \t.．、:：，,"), False
    match = _MARKER_CJK.match(t)
    if match:
        return match.group(1).upper(), t[match.end():].strip(), True
    if _MARKER_ONLY.match(t):
        return t.upper(), "", False
    return None, t, False


def _is_noise(text: str, numbers: bool = True) -> bool:
    """不是题目内容的杂字：「第N题」、考官这类短标签；numbers=True 时连纯数字（倒计时）也算。

    补位时不把纯数字当杂字，因为选项本身就可能全是数字（'3'、'7'、'10'）。
    """
    t = text.strip()
    if not t or _STAMP_ONLY.match(t) or (numbers and _NUMBER_ONLY.match(t)):
        return True
    return len(t) <= 8 and ("考官" in t or "答题人数" in t)


def _clean_text(text: str) -> str:
    """去掉 OCR 常带的头尾杂符（'、你遇到了…'、' 10'）"""
    return re.sub(r"^[\s、，,。.．:：；;·…\-—~～]+", "", text or "").strip()


def _same_row(a, b) -> bool:
    return abs(_cy(a) - _cy(b)) <= max(16.0, 0.7 * min(a[3], b[3]))


def _reading_order(boxes) -> list:
    """按「先行后列」的阅读顺序返回下标"""
    order = sorted(range(len(boxes)), key=lambda i: (_cy(boxes[i]), boxes[i][0]))
    rows = []
    for i in order:
        for row in rows:
            if _same_row(boxes[i], boxes[row[0]]):
                row.append(i)
                break
        else:
            rows.append([i])
    out = []
    for row in rows:
        out.extend(sorted(row, key=lambda i: boxes[i][0]))
    return out


def _aligned(a, b) -> bool:
    """两个框同行（上下重叠过半）或同列（左右重叠过半）"""
    if min(a[3], b[3]) > 0 and _v_overlap(a, b) >= 0.5 * min(a[3], b[3]):
        return True
    return min(a[2], b[2]) > 0 and _h_overlap(a, b) >= 0.5 * min(a[2], b[2])


def _make_option(text: str, box, letter=None) -> dict:
    # first：认出这个选项的那一行的框，字高以它为准；box：整个选项的框，点击和排位置都用它；
    # top / last：最上面、最下面一行的框，找折行用
    return {
        "letter": letter,
        "text": text,
        "box": list(box),
        "first": list(box),
        "top": list(box),
        "last": list(box),
    }


def _is_wrapped_line(above, box) -> bool:
    """box 是不是 above 折行后的下一行：上下几乎贴着（实测两行的框还会叠几个像素），左边差不多对齐。

    允许下一行比上一行靠左一个字母牌的宽度：字母被认成别的字符时，那个字符会和下一行连成一个框。
    """
    height = max(above[3], box[3], 1)
    if not -0.6 * height <= box[1] - _bottom(above) <= 0.5 * height:
        return False
    return -26 <= box[0] - above[0] <= 44 and box[0] < _right(above)


def _is_wrapped_above(upper, first) -> bool:
    """upper 是不是 first 折行前的上一行。first 里带着选项字母，所以 upper 可以比它靠右一个字母的宽度"""
    height = max(upper[3], first[3], 1)
    if not -0.6 * height <= first[1] - _bottom(upper) <= 0.5 * height:
        return False
    return -10 <= upper[0] - first[0] <= 44 and upper[0] < _right(first)


def _blocks(texts) -> list:
    """把若干行文字按「折行」归并成段（先按位置排好再并）：src 记着每段来自传入列表的下标"""
    blocks = []
    for index, (_, box) in sorted(enumerate(texts), key=lambda t: (_cy(t[1][1]), t[1][1][0])):
        text, box = texts[index]
        parent = next((b for b in reversed(blocks) if _is_wrapped_line(b["last"], box)), None)
        if parent:
            parent["text"] += _clean_text(text)
            parent["box"] = _union(parent["box"], box)
            parent["last"] = list(box)
            parent["src"].append(index)
        else:
            block = _make_option(_clean_text(text), box)
            block["src"] = [index]
            blocks.append(block)
    return blocks


def _merge_wrapped_lines(options, plain):
    """选项文字折成两行时，把紧挨着的另一行并进来。

    OCR 给出的两行不保证从上到下（实测乡试有一题就是下行排在前面），所以上、下两个方向都找。
    """
    for opt in options:
        changed = True
        while changed:
            changed = False
            for j, (text, box, taken) in enumerate(plain):
                if taken or _is_noise(text):
                    continue
                below = _is_wrapped_line(opt["last"], box)
                if not below and not _is_wrapped_above(box, opt["top"]):
                    continue
                plain[j][2] = True
                if below:
                    opt["text"] += _clean_text(text)
                    opt["last"] = list(box)
                else:
                    opt["text"] = _clean_text(text) + opt["text"]
                    opt["top"] = list(box)
                opt["box"] = _union(opt["box"], box)
                changed = True
    return options


def _drop_loners(opts: list) -> list:
    """选项之间必须同行或同列；孤立的（聊天栏里的杂字等）丢掉"""
    while len(opts) >= 2:
        kept = [o for i, o in enumerate(opts) if any(_neighbor(o["box"], b["box"]) for j, b in enumerate(opts) if j != i)]
        if len(kept) == len(opts):
            break
        opts = kept
    return opts


def _clean_options(opts):
    """去掉字高悬殊的、和谁都不对齐的（聊天栏里的杂字等）"""
    if not opts:
        return opts
    heights = sorted(o["first"][3] for o in opts)
    median = heights[len(heights) // 2]
    kept = [o for o in opts if 0.5 * median <= o["first"][3] <= 2.0 * median] or opts
    if len(kept) > 4:  # 杂字太多时只留字高最接近中位数的四个
        kept = sorted(kept, key=lambda o: abs(o["first"][3] - median))[:4]
    return _drop_loners(kept)


def _split_items(items):
    """把 OCR 结果分成「带字母前缀的」和「普通文字」两类"""
    opts, plain = [], []
    for text, box in items:
        letter, rest, attached = _strip_marker(text)
        if letter is None:
            plain.append([text, list(box), False])
        else:
            opt = _make_option(_clean_text(rest), list(box), letter)
            opt.update(raw=text, attached=attached)
            opts.append(opt)
    return opts, plain


def _merge_bare_markers(opts, plain):
    """字母单独成一个框时，把右边同一行的文字并进来（普通文字，或贴着字母的汉字）"""
    consumed = set()
    for opt in opts:
        if opt["text"]:
            continue
        best = None
        candidates = [(None, j, item[0], item[1]) for j, item in enumerate(plain) if not item[2]]
        candidates += [(k, None, o["raw"], o["first"]) for k, o in enumerate(opts) if o["attached"]]
        for k, j, text, box in candidates:
            if (k is not None and k in consumed) or box is opt["first"]:
                continue
            gap = box[0] - _right(opt["first"])
            if not -4 <= gap <= 70:
                continue
            if _v_overlap(opt["first"], box) < 0.3 * min(opt["first"][3], box[3]):
                continue
            if best is None or gap < best[0]:
                best = (gap, k, j, text, box)
        if best:
            _, k, j, text, box = best
            if j is None:
                consumed.add(k)
            else:
                plain[j][2] = True
            opt["text"] = _clean_text(text)
            opt["box"] = opt["first"] = opt["top"] = opt["last"] = _union(opt["box"], box)
    return [o for k, o in enumerate(opts) if k not in consumed]


def _frame_sig(frame: dict) -> tuple:
    """一道题的指纹：各选项的字母和文字。前后两帧指纹一样才认为画面稳定、是同一道题"""
    return tuple((letter, _norm(frame["options"][letter]["text"])) for letter in sorted(frame["options"]))


def _neighbor(a, b) -> bool:
    """两个选项挨着：同一行，或者同一列上离得不远的（乡试实测上下两行隔着约两个字高；
    中间那行的字母可能没读出来，所以放宽到隔一行也算；再远的就是别处的文字了）"""
    if _same_row(a, b):
        return True
    return min(a[2], b[2]) > 0 and _h_overlap(a, b) >= 0.5 * min(a[2], b[2]) and (
        max(a[1], b[1]) - min(_bottom(a), _bottom(b)) <= 4.0 * max(a[3], b[3])
    )


def _cluster(values, gap):
    out = []
    for value in sorted(values):
        if not out or value - out[-1] > gap:
            out.append(value)
    return out


def _assign_letters(options, plain):
    """定下每个选项的字母，并给空着的格子补位。返回按字母排好的选项（补不齐、字母连不上就返回空）。

    字母以 OCR 读出来的为准；只有读乱了（重复、顺序不对）才改按位置定：先分行、行内从左到右，
    一行几列按实际位置归并，行距按实际间距算。空着的格子多半是那个选项的字母被认成了别的
    （比如 C 认成「、」或 8），就用落在那个格子里的普通文字补上。
    """
    rows = []
    for opt in sorted(options, key=lambda o: (_cy(o["box"]), o["box"][0])):
        for row in rows:
            if _same_row(opt["box"], row[0]["box"]):
                row.append(opt)
                break
        else:
            rows.append([opt])
    heights = sorted(o["first"][3] for row in rows for o in row)
    half = heights[len(heights) // 2] / 2.0
    centers = [min(o["first"][1] for o in row) + half for row in rows]
    gaps = sorted(b - a for a, b in zip(centers, centers[1:]) if b > a)
    pitch = gaps[0] if gaps else half * 3.6

    # 没读出字母的选项文字：和某个选项同行、字高相仿，就先当它是那一行里的一格（才能数出这一行有几列）。
    # 读出字母的选项只占一列时，往左多放宽一格；已经占了两列的，左右只留一点余量——
    # 再往左就是面板左半边的说明了（「乡试地点」之类），不能当成选项。
    index_of = [j for j, item in enumerate(plain) if not item[2] and not _is_noise(item[0], numbers=False)]
    spare = _blocks([(plain[j][0], plain[j][1]) for j in index_of])
    for block in spare:
        block["src"] = [index_of[i] for i in block["src"]]
    left = min(o["box"][0] for o in options)
    right = max(_right(o["box"]) for o in options)
    reach = 380 if len(_cluster([o["box"][0] for o in options], 120)) == 1 else 60
    seated = []
    for block in spare:
        row = next((r for r, items in enumerate(rows) if _same_row(block["box"], items[0]["box"])), None)
        if row is None or not 0.5 * heights[len(heights) // 2] <= block["first"][3] <= 2.0 * heights[len(heights) // 2]:
            continue
        if left - reach <= block["box"][0] <= right + 60:
            seated.append((row, block))
    columns = _cluster([o["box"][0] for o in options] + [b["box"][0] for _, b in seated], 120)
    width = max(1, len(columns))

    def cell(box):
        row = int(round((_cy(box) - centers[0]) / pitch))
        column = min(range(len(columns)), key=lambda c: abs(columns[c] - box[0]))
        return row * width + column

    reading = [options[i] for i in _reading_order([o["box"] for o in options])]
    letters = [o["letter"] for o in reading]
    cells = {}
    if letters == sorted(set(letters)):  # 读出来的字母没乱：以它为准
        for opt in options:
            cells[LETTERS.index(opt["letter"])] = opt
    else:  # 读乱了：按位置重排
        for opt in reading:
            index = min(cell(opt["box"]), len(LETTERS) - 1)
            while index in cells:
                index += 1
            if index < len(LETTERS):
                cells[index] = opt
                opt["letter"] = LETTERS[index]

    # 补位：只补已有行里空着的格子
    for index in range(len(LETTERS)):
        if index in cells:
            continue
        row, column = divmod(index, width)
        if row >= len(rows) or column >= len(columns):
            continue
        anchor = [columns[column], centers[0] + row * pitch - half, 20, 2 * half]
        near = [b for b in spare if -30 <= b["box"][0] - anchor[0] <= 45 and _same_row(b["box"], anchor)]
        if not near:
            continue
        block = min(near, key=lambda b: abs(_cy(b["box"]) - _cy(anchor)))
        block["letter"] = LETTERS[index]
        for j in block["src"]:
            plain[j][2] = True
        _merge_wrapped_lines([block], plain)
        cells[index] = block
    result = [cells[index] for index in sorted(cells)]
    if [o["letter"] for o in result] != list(LETTERS[: len(result)]):
        return []  # 字母连不上（比如只有 B、D）：位置没把握，宁可不当题目
    return result


def _in_exam(items) -> bool:
    """画面上得有「考官 / 科举 / 答题人数」这类字，才认作还在考场里"""
    return any(word in text for text, _ in items for word in EXAM_MARKS)


def _question_lines(plain, options):
    """选项上方紧挨着的那几行文字就是题干：从离选项最近的一行往上收，行距一断就停"""
    top = min(o["first"][1] for o in options)
    left = min(o["first"][0] for o in options)
    # 题干从选项左边缘附近起头（选项很短时题干可以在选项右边，所以不要求和选项左右重叠）；
    # 太靠右的是屏幕边缘的游戏界面文字，不该混进来
    lines = [
        (text, box)
        for text, box, taken in plain
        if not taken and not _is_noise(text) and _bottom(box) <= top - 2 and box[0] <= left + 420 and _right(box) >= left - 40
    ]
    order = _reading_order([box for _, box in lines])
    rows = []
    for i in order:
        box = lines[i][1]
        if rows and abs(_cy(box) - _cy(lines[rows[-1][0]][1])) <= max(10.0, 0.5 * box[3]):
            rows[-1].append(i)
        else:
            rows.append([i])
    if not rows or top - max(_bottom(lines[i][1]) for i in rows[-1]) > QUESTION_MAX_GAP:
        return []

    def row_top(row):
        return min(lines[i][1][1] for i in row)

    def row_bottom(row):
        return max(_bottom(lines[i][1]) for i in row)

    keep = len(rows) - 1
    while keep > 0 and row_top(rows[keep]) - row_bottom(rows[keep - 1]) <= 0.9 * (row_bottom(rows[keep]) - row_top(rows[keep])):
        keep -= 1
    return [lines[i] for row in rows[keep:] for i in row]


def _question_text(plain, options):
    lines = _question_lines(plain, options)
    return _LEADING_STAMP.sub("", "".join(_clean_text(text) for text, _ in lines)).strip()


def parse_frame_items(items):
    """全屏 OCR 结果 -> {"options": {字母: {text, box}}, "question": str}；不像答题画面返回 None"""
    if any(word in text for text, _ in items for word in END_WORDS):
        return None  # 已经是结束画面
    opts, plain = _split_items(items)
    if len(opts) >= 2:
        # 先把折行的另一行并进来：同一行里折行的选项会偏上，按整个选项的框比才齐
        _merge_wrapped_lines(_merge_bare_markers(opts, plain), plain)
    labeled = _clean_options(opts) if len(opts) >= 2 else []
    if len(labeled) < 2:
        return None
    ordered = _assign_letters(labeled, plain)
    if len(ordered) < 2:
        return None  # 字母连不上（比如只读出 B、D，又补不齐）：位置没把握
    question = _question_text(plain, ordered)
    if len(_norm(question)) < 2 and len(ordered) < 3:
        return None  # 选项上面没有题干：多半不是答题画面（三个以上带字母的选项才敢不看题干）
    return {
        "options": {o["letter"]: {"text": o["text"], "box": o["box"]} for o in ordered},
        "question": question,
    }


def parse_frame_rois(context, image, items):
    """兜底：会试界面如果和乡试同一个版式，直接读乡试那四块固定区域。

    2026-11-24 实测乡试：逐块读时 OCR 只认得选项文字、认不出前面的字母牌，所以这里不要求字母；
    但画面得像考场、至少三块有字、上方得有题干。结束画面在读这之前就已经被拦掉了。
    """
    if not _in_exam(items):
        return None
    options = {}
    for letter, roi in XIANGSHI_OPTION_ROIS.items():
        texts = [item for item in ocr_items(context, image, roi) if not _is_noise(item[0], numbers=False)]  # 选项可能全是数字
        text = _clean_text("".join(t for t, _ in texts))
        mark, _, _ = _strip_marker(text)
        if not _norm(text) or _BUTTON_WORD.match(text) or (mark and mark != letter):
            continue  # 空的、是「确定」这类按钮、字母和这块区域对不上
        options[letter] = {"text": text, "box": list(texts[0][1])}
    if len(options) < 3:
        return None
    question = "".join(t for t, _ in ocr_items(context, image, XIANGSHI_QUESTION_ROI))
    if len(_norm(question)) < 4:
        return None
    return {"options": options, "question": _LEADING_STAMP.sub("", question).strip()}


def read_frame(context, image):
    items = ocr_items(context, image)
    frame = parse_frame_items(items)
    if frame is None and not any(word in text for text, _ in items for word in END_WORDS):
        frame = parse_frame_rois(context, image, items)
    if frame is None:
        _snapshot_unknown(image, items)
    return frame


def choose_answer(frame: dict, cfg: dict):
    """返回 (选项字母, 来源, 说明)。来源：ai / random（普通模式）/ fallback（AI 没答上来）"""
    options = frame["options"]
    letters = sorted(options)
    client = _get_client(_resolve_cfg(cfg))
    if not client.key:
        return random.choice(letters), "random", None
    if frame["question"]:
        text, err = client.chat(build_messages(frame["question"], options))
        if err:
            return random.choice(letters), "fallback", err
        letter = extract_letter(text)
        if letter in options:
            return letter, "ai", None
        return random.choice(letters), "fallback", "AI 回复无效(%s)" % _brief(text, 20)
    return random.choice(letters), "fallback", "没读出题干"


# ---------------------------------------------------------------------------
# 找入口：活动面板里的「会试」卡片
# ---------------------------------------------------------------------------


def _button_zone(title_box, wide: bool = False):
    column = 0 if _cx(title_box) < 730 else 1
    x, width = BUTTON_ZONE_X[column]
    pad = 30 if wide else 0
    return [x - pad, title_box[1] - 16 - pad, width + 2 * pad, title_box[3] + 72 + 2 * pad]


def _classify_button(texts) -> str:
    joined = "".join(text for text, _ in texts)
    for key, state in (("参加", "open"), ("完成", "done"), ("开启", "waiting")):
        if key in joined:
            return state
    return "unknown"


def probe_button(context, image, title_box):
    """看标题右侧的按钮区：返回 (状态, 按钮框, 读到的文字)"""
    zone = _button_zone(title_box)
    texts = ocr_items(context, image, zone)
    state = _classify_button(texts)
    if state == "unknown":
        zone = _button_zone(title_box, wide=True)
        texts = ocr_items(context, image, zone)
        state = _classify_button(texts)
    box = [zone[0] + zone[2] // 2 - 10, zone[1] + zone[3] // 2 - 10, 20, 20]
    key = {"open": "参加", "done": "完成", "waiting": "开启"}.get(state)
    if key:
        box = next((b for t, b in texts if key in t), box)
    return state, box, "".join(text for text, _ in texts)


def _list_unchanged(before, after) -> bool:
    """两帧的列表区域几乎一样（滑动后列表没动）"""
    try:
        import numpy

        x, y, w, h = LIST_ROI
        a = numpy.asarray(before)[y : y + h : 4, x : x + w : 4].astype("int16")
        b = numpy.asarray(after)[y : y + h : 4, x : x + w : 4].astype("int16")
        return float(numpy.abs(a - b).mean()) < 1.5
    except Exception:
        return False


def _locate_title(items):
    """列表里标题含「会试」的卡片标题框（只认两栏标题的起始位置，避开说明文字）"""
    for text, box in items:
        if "会试" not in text:
            continue
        for x in TITLE_X:
            if abs(box[0] - x) <= 20 or abs(_cx(box) - (x + 48)) <= 40:
                return box
    return None


def close_hourly_popup(context, image) -> bool:
    """整点活动弹窗正盖着活动面板时点掉它，返回有没有点。

    用的是上游自带的「关闭整点活动弹窗」节点，它只认弹窗上的关闭按钮。会试都在整点开考，
    等开场的时候最容易撞上：盖着的时候读不到按钮，点了也不管用。
    """
    try:
        detail = context.run_recognition(HOURLY_POPUP_NODE, image)
        hit = bool(getattr(detail, "hit", False))
        box = _rect(getattr(detail, "box", None)) if hit else None
    except Exception as exc:  # 节点不在资源里（上游改了名）之类的情况：当作没有弹窗，照旧往下走
        logger.warning("科举会试：认整点活动弹窗出错（%s），这次跳过。" % type(exc).__name__)
        return False
    if not box:
        return False
    tap(context, _cx(box), _cy(box))
    STATE.entry["popup_closed"] = True
    logger.info("科举会试：整点活动弹窗挡着活动面板，已点掉。")
    return True


def search_entry_pass(context, image):
    """从当前页签起把活动面板翻一遍。只管翻、不下结论：找到卡片时记下状态，按钮是「参加」才返回它的框"""
    entry = STATE.entry
    for index in range(len(PANEL_TABS)):
        name, tab_roi = PANEL_TABS[index]
        if entry["current_tab"] != index:
            tap(context, _cx(tab_roi), _cy(tab_roi))
            time.sleep(0.8)
            entry["current_tab"] = index
        for _ in range(2):
            drag(context, *SCROLL_TOP_SWIPE)
            time.sleep(0.4)
        previous = None
        for _ in range(MAX_PAGES_PER_TAB):
            if previous is not None:
                image = screencap(context)
                if _list_unchanged(previous, image):  # 滑了但列表没动：到底了
                    break
            previous = image
            if close_hourly_popup(context, image):  # 弹窗盖着列表：点掉以后这一屏重新截
                image = screencap(context)
                previous = image
            items = ocr_items(context, image, LIST_ROI)
            title = _locate_title(items)
            if title:
                state, box, text = probe_button(context, image, title)
                if state != "unknown":
                    entry["title_box"] = title
                    entry["tab"] = index
                    entry["phase"] = {"open": "ready", "waiting": "waiting", "done": "done"}[state]
                    logger.info("科举会试：在「%s」里找到会试入口，按钮区写着「%s」。" % (name, text))
                    return box if state == "open" else None
            drag(context, *LIST_SWIPE)
            time.sleep(0.7)
    return None


def search_entry(context, image):
    """从当前页签起把活动面板翻一遍。找到可参加的卡片返回「参加」框，否则返回 None"""
    entry = STATE.entry
    box = None
    for attempt in range(2):  # 翻的过程中点掉过整点活动弹窗：被它吃掉的那几下让翻过的位置不算数，从头再翻一遍
        if attempt:
            image = screencap(context)
            entry["current_tab"] = None
            logger.info("科举会试：翻活动面板时关掉过整点活动弹窗，重新找一遍。")
        entry["popup_closed"] = False
        box = search_entry_pass(context, image)
        if box is not None or not entry["popup_closed"]:
            break
    if box is None and entry["phase"] not in ("waiting", "done"):
        entry["phase"] = "not_found"
        _red("科举会试：活动面板里没找到能进的会试入口（不是周六、没拿到资格或已过场次）。")
    return box


def find_entry_analyze(context, argv):
    _ensure_task(argv.task_detail.task_id)
    entry = STATE.entry
    image = argv.image
    if close_hourly_popup(context, image):
        return None  # 刚点掉弹窗，画面还没稳：这一轮先不读按钮，下一轮再读
    if entry["phase"] == "waiting" and entry["title_box"]:
        state, box, text = probe_button(context, image, entry["title_box"])
        if state == "open":
            entry["phase"] = "ready"
            logger.info("科举会试：开场了，进场。")
            return CustomRecognition.AnalyzeResult(box=box, detail={"text": text})
        if state == "unknown":
            entry["unknown_polls"] += 1
            if entry["unknown_polls"] < 3:
                return None  # 偶尔一帧没读出按钮区，先别急着整个重找
            logger.info("科举会试：入口卡片不在原位了，重新找。")
            entry["phase"] = None
        else:
            entry["unknown_polls"] = 0
            if state == "done":
                entry["phase"] = "done"
                logger.info("科举会试：这场已经考完了。")
            return None
    if entry["phase"] in ("done", "not_found"):
        return None
    box = search_entry(context, image)
    if box is None:
        return None
    return CustomRecognition.AnalyzeResult(box=box, detail={})


# ---------------------------------------------------------------------------
# 会试时段
# ---------------------------------------------------------------------------


def exam_window(now: datetime, cfg: dict):
    """返回 (现在是否该进场, 说明)"""
    sessions = cfg.get("sessions") or DEFAULT_SESSIONS
    weekday = int(cfg.get("weekday", DEFAULT_WEEKDAY))
    before = int(cfg.get("open_before_min", OPEN_BEFORE_MIN))
    after = int(cfg.get("open_after_min", OPEN_AFTER_MIN))
    minutes = now.hour * 60 + now.minute
    names = ["%02d:%02d" % (int(hour), int(minute)) for hour, minute in sessions]
    if now.weekday() != weekday:
        return False, "今天不是周六（会试只在周六 %s 开考）" % " / ".join(names)
    for name, (hour, minute) in zip(names, sessions):
        start = int(hour) * 60 + int(minute)
        if start - before <= minutes <= start + after:
            return True, "现在是 %s 场会试的进场时间。" % name
    return False, "现在不在会试时段（周六 %s，各场开场前后才进场）" % " / ".join(names)


# ---------------------------------------------------------------------------
# 注册到 AgentServer
# ---------------------------------------------------------------------------


def _custom_recognition(name: str):
    """MFA 起的 agent 进程里注册到 AgentServer；离线测试用的是完整框架进程，由测试自己注册"""
    if Library.is_agent_server():
        return AgentServer.custom_recognition(name)
    return lambda cls: cls


def _custom_action(name: str):
    if Library.is_agent_server():
        return AgentServer.custom_action(name)
    return lambda cls: cls


@_custom_recognition("KejuHuishiExamTime")
class ExamTimeRecognition(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        _ensure_task(argv.task_detail.task_id)
        ok, message = exam_window(datetime.now(), _param(argv.custom_recognition_param))
        if ok:
            logger.info("科举会试：" + message)
        else:
            logger.info("科举会试：" + message + "，本次跳过。")  # 不是出错，平时天天会走到这里
        if not ok:
            return None
        return CustomRecognition.AnalyzeResult(box=_HIT_BOX, detail={"message": message})


@_custom_recognition("KejuHuishiAICheck")
class AICheckRecognition(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        _ensure_task(argv.task_detail.task_id)
        if not STATE.ai_checked:  # 只测一次；没通过时后面的轮询直接返回，不再反复请求
            STATE.ai_checked = True
            STATE.ai_ok = run_ai_check(_param(argv.custom_recognition_param))
        if not STATE.ai_ok:
            return None
        return CustomRecognition.AnalyzeResult(box=_HIT_BOX, detail={})


@_custom_recognition("KejuHuishiFindEntry")
class FindEntryRecognition(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        try:
            return find_entry_analyze(context, argv)
        except Exception as exc:
            _red("科举会试：找入口时出错（%s: %s），本次跳过。" % (type(exc).__name__, _brief(exc)))
            STATE.entry["phase"] = "not_found"
            return None


@_custom_recognition("KejuHuishiWaiting")
class WaitingRecognition(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        if STATE.entry["phase"] != "waiting":
            return None
        return CustomRecognition.AnalyzeResult(box=_HIT_BOX, detail={})


@_custom_recognition("KejuHuishiAnswer")
class AnswerRecognition(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        try:
            return answer_analyze(context, argv)
        except Exception as exc:
            _red("科举会试：读题/作答出错（%s: %s），这一题先不点。" % (type(exc).__name__, _brief(exc)))
            return None


def answer_analyze(context, argv):
    cfg = _param(argv.custom_recognition_param)
    started = time.time()
    frame = read_frame(context, argv.image)
    if frame is None or STATE.is_same_question(frame):
        return None
    if STATE.answered and time.time() - STATE.last_time < STABLE_CHECK_SEC + 0.3:
        return None  # 刚答完上一题，画面多半还在切换，下一轮再读

    # 新题先隔一小会儿再截一张，两张的选项一致才作答，避免答在动画的半截画面上
    time.sleep(STABLE_CHECK_SEC)
    second = read_frame(context, screencap(context))
    if second is None or _frame_sig(second) != _frame_sig(frame):
        return None

    letter, source, note = choose_answer(second, cfg)
    STATE.remember(second, letter)
    question = _brief(second["question"], 36)
    picked = _brief(second["options"][letter]["text"], 16)
    cost = time.time() - started
    if source == "ai":
        logger.info("科举会试 第%d题：%s → 选 %s. %s（AI，%.1f 秒）" % (STATE.answered, question, letter, picked, cost))
    elif source == "random":
        logger.info("科举会试 第%d题：%s → 随机选 %s. %s" % (STATE.answered, question, letter, picked))
    elif STATE.fallback_warned:
        logger.info("科举会试 第%d题：AI 没答上来（%s），随机选 %s。题目：%s" % (STATE.answered, note, letter, question))
    else:
        STATE.fallback_warned = True
        _red("科举会试 第%d题：AI 没答上来（%s），只能随机选 %s；后面每题都会这样，建议这次别参加了。" % (STATE.answered, note, letter))
    save_snapshot(argv.image, "q%02d_%s_%s" % (STATE.answered, letter, source))
    return CustomRecognition.AnalyzeResult(
        box=second["options"][letter]["box"],
        detail={"letter": letter, "source": source, "question": second["question"], "cost": round(cost, 2)},
    )


@_custom_action("KejuHuishiSnapshot")
class SnapshotAction(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg):
        _ensure_task(argv.task_detail.task_id)
        try:
            name = str(_param(argv.custom_action_param).get("name") or "screen")
            path = save_snapshot(screencap(context), re.sub(r"[^\w\-]+", "_", name))
            if path:
                logger.info("科举会试：已留存当前画面 %s" % path)
        except Exception as exc:
            logger.warning("科举会试：留档失败（%s）" % type(exc).__name__)
        return CustomAction.RunResult(success=True)  # 留档失败不影响任务
