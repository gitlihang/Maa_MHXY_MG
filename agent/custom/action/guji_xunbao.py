import os
import re
import time
from dataclasses import replace

import cv2
import numpy as np
from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction

from utils import logger
from utils.guji_core import (
    CARDS, WILD, Battle, Enemy, Planner, chain, find_card, make_card, next_round, parse_effect, pick_card,
    pick_socket, score_card, score_gem,
)

SHOT_DIR = os.path.join("debug", "guji_xunbao")
COST_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "resource", "base", "image", "guji")


class Stop(Exception):
    """需要停下来：手动停止，或遇到不认识的情况。"""


class Text:
    __slots__ = ("text", "x", "y", "w", "h")

    def __init__(self, text, box):
        self.text = text
        self.x, self.y, self.w, self.h = box

    @property
    def cx(self):
        return self.x + self.w // 2

    @property
    def cy(self):
        return self.y + self.h // 2


class Page:
    """一张截图和上面的文字。"""

    def __init__(self, image, texts):
        self.image, self.texts = image, texts

    def find(self, pattern, roi=None):
        for t in self.texts:
            if roi and not (roi[0] <= t.cx < roi[0] + roi[2] and roi[1] <= t.cy < roi[1] + roi[3]):
                continue
            if re.search(pattern, t.text):
                return t
        return None

    def has(self, *patterns):
        return all(self.find(p) for p in patterns)


# ---------- 看图（只用 numpy） ----------

def _near(image, bgr, tolerance):
    return (np.abs(image.astype(np.int16) - np.array(bgr, np.int16)) <= tolerance).all(axis=-1)


def _runs(mask, length, axis):
    """mask 上从每个点起、沿 axis 方向连续 length 格里有多少格为真。"""
    total = np.cumsum(mask.astype(np.int32), axis=axis)
    zero = np.zeros_like(np.take(total, [0], axis=axis))
    total = np.concatenate([zero, total], axis=axis)
    if axis == 0:
        return total[length:] - total[:-length]
    return total[:, length:] - total[:, :-length]


def find_bars(image):
    """找战场上敌人的血条，返回 [(中心 x, 顶边 y, 剩余比例)]。

    血条外框 64×14（首领 84×17），上下边颜色固定，不透明，比认红色可靠：血快空时几乎没有红色。
    """
    x0, y0, x1, y1 = 260, 90, 900, 480
    area = image[y0:y1, x0:x1]
    # 敌人站位不是整数像素时，边框颜色会变淡、上下距离会差 1 像素
    top = _runs(_near(area, (43, 93, 131), 30), 50, 1) >= 45
    bottom = _runs(_near(area, (26, 73, 121), 30), 50, 1) >= 45
    ok = np.zeros_like(top)
    for gap in (12, 13, 14, 15, 16, 17):
        ok[:-gap] |= top[:-gap] & bottom[gap:]
    bars = []
    for y, x in zip(*np.nonzero(ok)):
        if any(abs(x + x0 - b[0]) < 60 and abs(y + y0 - b[1]) < 12 for b in bars):
            continue
        bars.append((int(x + x0), int(y + y0)))
    out = []
    for x, y in bars:
        xs = [bx for by, bx in zip(*np.nonzero(ok)) if abs(by + y0 - y) < 3 and abs(bx + x0 - x) < 60]
        center = int(min(xs) + max(xs) + 50) // 2 + x0
        half = 38 if max(xs) - min(xs) > 25 else 29
        row = image[y + 5:y + 11, center - half:center + half].astype(np.int16).mean(axis=0)
        filled = row[:, 2] > 130
        out.append((center, y, float(filled.mean())))
    return sorted(out)


def has_name(image, x, y):
    """血条下面有没有青色的怪名。刚打倒的敌人血条还在、名字没了；活着的名字有时识别不出来。"""
    area = image[y + 138:y + 168, max(0, x - 45):x + 45].astype(np.int16)
    blue, green, red = area[..., 0], area[..., 1], area[..., 2]
    return int(((blue > 170) & (green > 130) & (red < 130) & (blue - red > 90)).sum()) >= 60


# 地图格子边框的颜色范围：H（-10-170）、S、V 的下限和上限
TILES = {
    "怪物": ((8, 120, 200), (18, 200, 256)),
    "事件": ((92, 80, 180), (108, 180, 256)),
    "奖励": ((20, 85, 200), (32, 220, 256)),
    "休息": ((35, 60, 170), (75, 220, 256)),
    "首领": ((-6, 130, 235), (7.5, 220, 256)),
}
# 边框离格子中心多远；首领格大一圈，还会一胀一缩
EDGES = {"首领": range(33, 40)}


def to_hsv(image):
    bgr = image.astype(np.float32)
    high, low = bgr.max(axis=-1), bgr.min(axis=-1)
    span = np.maximum(high - low, 1e-3)
    b, g, r = bgr[..., 0], bgr[..., 1], bgr[..., 2]
    hue = np.where(high == r, (g - b) / span % 6, np.where(high == g, (b - r) / span + 2, (r - g) / span + 4))
    return np.stack([hue * 30, np.where(high > 0, span / np.maximum(high, 1) * 255, 0), high], axis=-1)


TILE_GAP = 128      # 相邻格子中心的距离


def find_folded(image):
    """手牌收起时缩在右下角。返回最右边那张牌的横坐标，没收起返回 None。

    牌一多就叠着，牌名被挡掉一半，认字靠不住，只看颜色：牌面亮，牌的上方是暗的背景。
    """
    card = np.median(image[553:563, 640:1185], axis=(0, 2)) > 125
    above = np.median(image[530:542, 640:1185], axis=(0, 2)) < 115
    edges = np.flatnonzero(np.diff(np.concatenate(([0], (card & above).astype(np.int8), [0]))))
    wide = [(a, b) for a, b in zip(edges[::2], edges[1::2]) if b - a >= 60]
    return int(640 + wide[-1][1] - 45) if wide else None


def find_items(image, top, left, right):
    """找一排古董格子，top 是格子上边框的 y。返回 [(中心 x, 件数)]，一格最多叠 2 件。"""
    line = (image[top, left:right].min(axis=1) > 110).astype(np.int8)
    edges = np.flatnonzero(np.diff(np.concatenate(([0], line, [0]))))
    items = []
    for a, b in zip(edges[::2], edges[1::2]):
        if b - a < 45:
            continue
        end, bottom = left + b, top + b - a
        corner = image[bottom - 8:bottom - 1, end - 10:end - 6].astype(np.int16)    # 「2」左下角有笔画，「1」没有
        brown = (abs(corner[..., 2] - 150) < 40) & (abs(corner[..., 1] - 95) < 35) & (corner[..., 0] < 75)
        items.append(((left + a + end) // 2, 2 if brown.sum() >= 2 else 1))
    return items


def find_covered(image):
    """人物正站在格子上、挡住大半时用：只看左边框，位置要和别的格子对得齐。"""
    known = find_tiles(image)
    if not known:
        return []

    def aligned(a, b):
        return abs((a - b + TILE_GAP / 2) % TILE_GAP - TILE_GAP / 2) < 12

    return [t for t in find_tiles(image, loose=True)
            if not t[3] and not any(abs(t[1] - k[1]) < 60 and abs(t[2] - k[2]) < 60 for k in known)
            and any(aligned(t[1], k[1]) and aligned(t[2], k[2]) for k in known)]


def find_tiles(image, loose=False):
    """找地图上的格子，返回 [(类型, x, y, 是否已走过)]。loose 时有左边框就算。"""
    x0, y0, x1, y1 = 90, 140, 1190, 590
    hsv = to_hsv(image[y0:y1, x0:x1])
    hsv[..., 0] = np.where(hsv[..., 0] > 170, hsv[..., 0] - 180, hsv[..., 0])
    check = ((hsv >= (18, 110, 235)) & (hsv <= (30, 255, 256))).all(axis=-1)
    found = []
    for kind, (low, high) in TILES.items():
        mask = ((hsv >= low) & (hsv <= high)).all(axis=-1)
        vert, hori = _runs(mask, 40, 0), _runs(mask, 40, 1)
        height, width = mask.shape
        # 从方框中心往四边找够长的边线；人物会挡住一边，所以有三边就算
        cy, cx = np.mgrid[42:height - 42, 42:width - 42]
        sides = []
        for sign in (-1, 1):
            edges = EDGES.get(kind, range(32, 35))
            sides.append(np.maximum.reduce([vert[cy - 20, cx + sign * d] for d in edges]) >= 32)
            sides.append(np.maximum.reduce([hori[cy + sign * d, cx - 20] for d in edges]) >= 32)
        hit = sides[0] if loose else sum(s.astype(np.int8) for s in sides) >= 3
        groups = []
        for y, x in zip(*np.nonzero(hit)):
            group = next((g for g in groups if abs(g[0][0] - x) < 40 and abs(g[0][1] - y) < 40), None)
            if group:
                group.append((x, y))
            else:
                groups.append([(x, y)])
        for group in groups:
            px, py = (int(v) + 42 for v in np.mean(group, axis=0))
            if kind == "首领":
                done = False
            elif kind == "奖励":       # 宝箱图案本身就是黄的，走过后会变暗
                done = float((hsv[py - 18:py + 18, px - 18:px + 18, 2] > 225).mean()) < 0.6
            else:
                done = int(check[py - 18:py + 18, px - 18:px + 18].sum()) > 60
            found.append((kind, px + x0, py + y0, done))
    return found


def count_stars(image, x, y):
    """关卡卡片上亮着几颗星；x 是「第几关」的中心，y 是星星那一行。"""
    lit = 0
    for d in (-43, 0, 45):
        area = image[y - 8:y + 8, max(0, x + d - 8):x + d + 8]
        lit += bool(area.size and area[..., 2].mean() > 215 and area[..., 1].mean() > 170)
    return lit


# ---------- 主流程 ----------

def load_costs():
    """费用数字的样子：25×25 的黑白图。"""
    found = {}
    for cost, name in ((0, "0"), (1, "1"), (2, "2"), (3, "3"), (4, "4"), (WILD, "wan")):
        path = os.path.join(COST_DIR, f"fei_{name}.png")
        if os.path.exists(path):
            found[cost] = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_GRAYSCALE) > 127
    return found


COSTS = load_costs()
_grid = np.mgrid[-12:13, -12:13]
DISC = (_grid ** 2).sum(0) <= 110


def cost_glyph(image, x, y, scale=1.0):
    """取出牌左上角圆圈里的黄字。x、y 是牌名中心，scale 是牌比手牌大几倍。"""
    x, y, r = int(round(x - 57 * scale)), int(round(y - 9 * scale)), int(round(13 * scale))
    if x < r or y < r:
        return None
    crop = image[y - r:y + r + 1, x - r:x + r + 1]
    crop = cv2.resize(crop, (25, 25), interpolation=cv2.INTER_AREA).astype(np.int16)
    blue, green, red = crop[..., 0], crop[..., 1], crop[..., 2]
    return (red > 205) & (green > 178) & (red - blue > 45) & DISC


def read_cost(image, x, y, scale=1.0):
    """读牌面费用，没把握返回 None。宝石能改费用，不能只查牌表。"""
    glyph = cost_glyph(image, x, y, scale)
    if glyph is None:
        return None
    # 有字但都不像（5 费以上没存样子）：按 4 费算，等于打不出去
    best, cost = 0.55, 4 if 45 < glyph.sum() < 220 else None
    for value, sample in COSTS.items():
        for dy in range(-3, 4):
            for dx in range(-3, 4):
                moved = np.roll(glyph, (dy, dx), (0, 1))
                same = (moved & sample).sum() / max((moved | sample).sum(), 1)
                if same > best:
                    best, cost = same, value
    return cost


def join_lines(texts):
    """把几段识别结果按从上到下、从左到右拼起来。"""
    rows = []
    for t in sorted(texts, key=lambda t: t.cy):
        if rows and t.cy - rows[-1][0].cy < 11:
            rows[-1].append(t)
        else:
            rows.append([t])
    return "".join(t.text for row in rows for t in sorted(row, key=lambda t: t.x))


class HandCard:
    """手里的一张牌和它在屏幕上的位置。"""

    def __init__(self, card, x, y):
        self.card, self.x, self.y = card, x, y


class GujiBot:
    UNKNOWN_LIMIT = 8       # 连续多少次看不懂画面就停下

    def __init__(self, context: Context, param):
        self.context = context
        self.controller = context.tasker.controller
        self.param = param
        self.unknown = 0
        self.stage = ""             # 正在打的关，如「第一章第四关」
        self.stage_runs = {}        # 关 -> 已经打了几次
        self.closed = set()         # 打完了或还没解锁的章
        self.claimed = set()        # 看过的星星奖励
        self.guard = 0              # 强化「护盾」每回合自带的护盾
        self.strengthened = False   # 这次回到首页后强化过没有
        self.outside = True         # 还没进活动（刚启动，或在主界面、节日活动页）
        self.festival_tries = 0
        self.blocked = False        # 当前场景不能发起战斗，要先去长安城
        self.moves = 0
        self.reset_stage()

    # ---- 基础 ----

    def reset_stage(self):
        self.deck = ["野猪", "冲撞", "冲撞", "火椒", "防御"]
        self.hp, self.max_hp = 300, 300
        self.card_limit = 99
        self.boss = False
        self.popups = {}         # 弹窗 -> 连着点了几次
        self.unopened = 0        # 撤离时提示几次「还有宝箱未开启」
        self.fast = False        # 游戏开了 2 倍速，动画短一半
        self.cleared = False     # 这回合前排已经清空，而且等过了
        self.seen = None         # 刚出完牌时认过的 (画面, 手牌, 收起的位置)，不用再认一遍
        self.refused = 0         # 这一关点掉了几次不认识的确认框
        self.no_tiles = 0        # 地图上连着几次没找到能走的格子
        self.losses = 0          # 当前这场输了几次
        self.tried = {}          # 地图格子点了几次
        self.event_tried = set()
        self.heading = None      # 刚点的格子：(x, y, 当时的进度, 时间)
        self.rescued = 0         # 连续重进地图几次
        self.reset_battle()

    def reset_battle(self):
        self.round, self.round_seen = 0, 0
        self.free_card = ""      # 本回合刚选到的牌，免费
        self.last, self.mult, self.played, self.shield = None, 0, 0, self.guard
        self.buff, self.boar, self.mana = 0, 0, 3
        self.enemy_max = {}      # 敌人名字 -> 估计的血量上限
        self.pending = None      # 刚打出的攻击，用来反推敌人血量
        self.bad_cards = set()   # 本回合点了没反应的牌
        self.ended = False       # 点过「结束回合」，还没看到新回合
        self.last_play = 0       # 上次认出手牌的时间
        self.blank = 0           # 之后连着几次没认出手牌
        self.unread = 0          # 因为认不出手牌兜底了几次
        self.boss_out = False    # 小怪清完，首领自己站到前排了
        self.battle_seen = 0     # 上次看到战斗画面的时间
        self.usual_hit = 25

    def check(self):
        if self.context.tasker.stopping:
            raise Stop("手动停止")

    def sleep(self, seconds):
        end = time.time() + seconds
        while True:
            self.check()
            left = end - time.time()
            if left <= 0:
                return
            time.sleep(min(left, 0.2))

    def shot(self):
        self.check()
        return self.controller.post_screencap().wait().get()

    def ocr(self, image, roi=(0, 0, 0, 0)):
        detail = self.context.run_recognition("古迹寻宝-识字", image, {
            "古迹寻宝-识字": {"roi": list(roi)}
        })
        self.check()
        return [Text(r.text, r.box) for r in detail.all_results] if detail else []

    def look(self):
        image = self.shot()
        return Page(image, self.ocr(image))

    def tap(self, x, y, wait=1.0):
        self.check()
        self.controller.post_click(int(x), int(y)).wait()
        self.sleep(wait)

    def save(self, image, tag):
        """把画面存下来，方便事后补识别。"""
        try:
            os.makedirs(SHOT_DIR, exist_ok=True)
            path = os.path.join(SHOT_DIR, f"{time.strftime('%m%d-%H%M%S')}-{tag}.npy")
            try:
                path = path[:-4] + ".png"
                cv2.imencode(".png", image)[1].tofile(path)
            except ImportError:
                np.save(path, image)
            return path
        except OSError:
            return ""

    # ---- 总循环 ----

    def run(self):
        handlers = (
            (self.is_reconnect, self.on_reconnect),
            (self.is_defeat, self.on_defeat),
            (self.is_settle, self.on_settle),
            (self.is_reward, self.on_reward),
            (self.is_treasure, self.on_treasure),
            (self.is_gem, self.on_gem),
            (self.is_deck_pick, self.on_deck_pick),
            (self.is_boss_ask, self.on_boss_ask),
            (self.is_event, self.on_event),
            (self.is_story, self.on_story),
            (self.is_confirm, self.on_confirm),
            (self.is_battle, self.on_battle),
            (self.is_intro, self.on_intro),
            (self.is_map, self.on_map),
            (self.is_list, self.on_list),
            (self.is_festival, self.on_festival),
            (self.is_home, self.on_home),
        )
        while True:
            page = self.look()
            if self.close_popup(page.image):
                continue
            for match, handle in handlers:
                if match(page):
                    before = self.unknown
                    if handle(page) is False:
                        self.leave()
                        return True
                    if self.unknown == before:
                        self.unknown = 0
                        self.outside = handle in (self.on_home, self.on_festival)
                    break
            else:
                self.on_unknown(page)

    # 其他任务里现成的弹窗识别，活动中途也会冒出来
    POPUPS = ("关闭X9联赛弹窗", "关闭整点活动弹窗", "清理主界面使用-关闭")

    def close_popup(self, image):
        seen = {}
        for node in self.POPUPS:
            detail = self.context.run_recognition(node, image)
            self.check()
            if detail and detail.hit and detail.box:
                x, y, w, h = detail.box
                key = (node, x // 20, y // 20)
                seen[key] = self.popups.get(key, 0) + 1
                if seen[key] > 2:       # 弹窗压在活动界面下面，隔着看得到、点不到
                    continue
                self.popups = seen
                logger.info(f"古迹寻宝：{node}")
                self.tap(x + w // 2, y + h // 2, 1.5)
                return True
        self.popups = seen              # 弹窗没了就重新计数
        return False

    def on_unknown(self, page):
        self.unknown += 1
        if self.unknown == 2 and self.outside:      # 停在别的界面，或游戏自己弹了「福利」之类：先回主界面
            self.context.run_task("panduan_zhujiemian")
            return
        if self.unknown == 4:
            path = self.save(page.image, "看不懂")
            logger.debug(f"古迹寻宝：看不懂的画面 {path} " + "|".join(t.text for t in page.texts))
        if self.unknown >= self.UNKNOWN_LIMIT:
            raise Stop("画面不认识，已截图停下")
        self.sleep(1.5)

    # ---- 从主界面进活动：节日活动 → 双旦活动 → 古迹寻宝 ----

    @staticmethod
    def is_home(page):
        return page.find("^节日活动$", (70, 135, 130, 45)) and page.find("^福利$", (5, 135, 70, 45))

    def on_home(self, page):
        place = page.find("[\u4e00-\u9fff]{2}", (108, 22, 117, 34))
        if self.blocked or (place and re.search("帮派|家园|庭院|宅", place.text)):
            # 在帮派里能打开活动，但点怪会提示「正在帮派场景中，无法发起战斗」
            self.moves += 1
            if self.moves > 3:
                raise Stop("没能传送到长安城，当前场景不能打古迹寻宝")
            logger.info(f"古迹寻宝：人在「{place.text if place else '不能战斗的场景'}」，先传送到长安城")
            self.blocked = False
            self.context.run_task("打开大地图_69副本")      # 现成流程：开大地图，点长安城
            self.sleep(4)
            return
        icon = page.find("^节日活动$", (70, 135, 130, 45))
        self.tap(icon.cx, icon.cy - 28, 3)

    @staticmethod
    def is_festival(page):
        return page.find("节日活动", (80, 10, 220, 90))

    def on_festival(self, page):
        entry = page.find("古迹寻宝", (300, 240, 980, 230))
        if entry:
            self.tap(entry.cx, entry.cy, 3)
            return
        tab = page.find("双旦", (90, 100, 190, 400))
        self.festival_tries += 1
        if not tab or self.festival_tries > 3:
            raise Stop("节日活动里没找到「古迹寻宝」，可能活动结束了")
        self.tap(tab.cx, tab.cy, 2)

    def leave(self):
        """关掉活动，回到主界面，不挡后面的任务。没打完的关进度会留着。"""
        for _ in range(8):
            page = self.look()
            if self.is_map(page):
                self.tap(1145, 67, 2)
            elif self.is_list(page):
                self.tap(1205, 62, 1.5)
            elif self.is_festival(page):
                self.tap(1125, 43, 1.5)
            else:
                return

    @staticmethod
    def is_reconnect(page):
        return page.find("断线重连|重新连接")

    def on_reconnect(self, page):
        logger.warning("古迹寻宝：断线重连中，等待")
        self.sleep(5)

    # ---- 战败 ----

    @staticmethod
    def is_defeat(page):
        return page.find("挑战失败") and page.find("^重新挑战$")

    def on_defeat(self, page):
        """重新挑战会回到这场开打前的气血，手牌重新抽，值得多试几次。"""
        self.losses += 1
        limit = int(self.param.get("retry", 3))
        self.read_hp(page, (900, 40, 120, 40))
        again = self.losses <= limit
        logger.warning(f"古迹寻宝：这场输了第 {self.losses} 次，" + ("重新挑战" if again else "放弃这一关"))
        button = page.find("^重新挑战$" if again else "^放弃$")
        if not button:
            return self.on_unknown(page)
        self.reset_battle()
        self.tap(button.cx, button.cy, 3)

    # ---- 结算 ----

    @staticmethod
    def is_settle(page):
        return page.find("本关获得|恭喜通关")

    def on_settle(self, page):
        self.save(page.image, "结算")
        won = not page.find("战斗失败|仓皇逃脱")
        got = "".join(t.text for t in page.texts if 255 < t.cy < 310 and 440 < t.cx < 860)
        logger.info(f"古迹寻宝：{self.stage} {'通关' if won else '没通过'}，{got}")
        self.strengthened = False
        button = page.find("^(关\\s*闭|确\\s*定|撤\\s*离|离\\s*开|继\\s*续)$")
        if not button:
            return self.on_unknown(page)
        self.tap(button.cx, button.cy, 2)

    # ---- 选牌（升级、宝箱） ----

    @staticmethod
    def is_reward(page):
        return page.find("确认领取|确定选择") and page.find("可选择|份奖励|请选择")      # 这行字常被拆成两段

    def on_reward(self, page):
        button = page.find("确认领取|确定选择")
        cards = []
        for title in page.texts:
            if not (240 <= title.y <= 300 and title.h >= 20 and re.search("[\u4e00-\u9fff]{2}", title.text)):
                continue
            body = join_lines([t for t in page.texts if abs(t.cx - title.cx) < 95 and 380 < t.cy < 540])
            if body or find_card(title.text):
                card = make_card(title.text, body)
                cost = read_cost(page.image, title.cx, title.cy, 1.6 if "领取" in button.text else 1.4)
                if cost is not None and not card.known:
                    card = replace(card, cost=cost)
                cards.append((title, card))
        if not cards:
            return self.on_unknown(page)
        for title, card in cards:
            if not card.known:
                self.save(page.image, "新牌")
                logger.info(f"古迹寻宝：没见过的牌「{card.name}」费用{card.cost} " + join_lines(
                    [t for t in page.texts if abs(t.cx - title.cx) < 95 and 380 < t.cy < 540]))
        best = pick_card([c for _, c in cards], self.deck, self.hp / max(self.max_hp, 1))
        title, card = cards[best]
        self.tap(title.cx, title.cy + 200, 0.5)
        self.tap(button.cx, button.cy, 1.2)
        if not self.is_reward(self.look()):
            self.deck.append(card.name)
            self.free_card = card.name
            names = "、".join(f"{c.name}{score_card(c, self.deck[:-1], self.hp / max(self.max_hp, 1)):.0f}"
                             for _, c in cards)
            logger.info(f"古迹寻宝：选了「{card.name}」（{names}）")

    # ---- 宝物 ----

    @staticmethod
    def is_treasure(page):
        # 点开了包裹里古董的说明，会挡住「全部拿走」
        return page.find("全部拿走") or (page.find("发现宝物") and page.find("^丢弃$"))

    def on_treasure(self, page):
        if page.find("^丢弃$"):
            self.tap(645, 200, 0.8)         # 点空白处关掉说明
            return
        button = page.find("全部拿走")
        self.tap(button.cx, button.cy, 1.5)
        after = self.look()
        if not self.is_treasure(after):
            logger.info("古迹寻宝：拿走宝物")
            return
        self.save(after.image, "包裹满")
        self.swap_treasure(self.shot())
        button = self.look().find("^放弃$")
        if not button:
            return
        self.tap(button.cx, button.cy, 1.5)
        after = self.look()
        if self.is_confirm(after):
            button = after.find("^确定$")
            self.tap(button.cx, button.cy, 1.5)

    BAG_Y, LOOT_Y = 543, 306        # 「我的包裹」和宝箱里格子的上边框

    def swap_treasure(self, image):
        """包裹满了：用宝箱里更值钱的，换掉包裹里最便宜的。"""
        self.tap(645, 200, 0.8)
        bag = [self.item_value(x, self.BAG_Y + 27) * n for x, n in find_items(image, self.BAG_Y, 440, 900)]
        slots = [x for x, _ in find_items(image, self.BAG_Y, 440, 900)]
        for x, n in find_items(image, self.LOOT_Y, 560, 1000):
            value = self.item_value(x, self.LOOT_Y + 39) * n
            if not bag or not value or not min(bag) or min(bag) >= value:
                logger.info(f"古迹寻宝：包裹满了 {bag}，宝箱里这件值 {value}，不换")
                continue
            low = bag.index(min(bag))
            logger.info(f"古迹寻宝：包裹满了，用值 {value} 的换掉值 {bag[low]} 的")
            self.tap(x, self.LOOT_Y + 39, 1)
            self.tap(slots[low], self.BAG_Y + 27, 1.2)
            bag.pop(low)
            bag.append(value)           # 换进来的排在最后

    def item_value(self, x, y):
        """点开一件古董，读它能换多少古币，读不到返回 0。"""
        self.tap(x, y, 0.9)
        text = join_lines(self.ocr(self.shot(), (300, 60, 980, 640)))
        found = re.search(r"换(\d+)古", text)
        self.tap(645, 200, 0.6)          # 点空白处关掉说明
        return int(found.group(1)) if found else 0

    # ---- 从牌组里选一张（献祭、复制） ----

    @staticmethod
    def is_deck_pick(page):
        title = page.find("选择.*卡", (400, 45, 480, 130)) or page.find("镶嵌", (660, 600, 290, 75))
        return title and GujiBot.deck_button(page)

    @staticmethod
    def deck_button(page):
        """三种样式：献祭是「确定 / 取消」，镶宝石是「镶嵌(0/1) / 取消」，复制是「复制(1/1)」。"""
        if page.find("^取\\s*消$"):
            return page.find("^确\\s*定$|镶嵌")
        return page.find(r"[(（]\d/\d[)）]", (500, 595, 280, 80))

    def on_deck_pick(self, page):
        title = page.find("选择.*卡", (400, 45, 480, 130))
        gem = "" if title else "".join(t.text for t in page.texts if 45 < t.cy < 100 and 500 < t.cx < 1000)
        title = title.text if title else f"宝石「{gem}」"
        cards = []
        for t in page.texts:
            if 130 < t.cy < 570 and 235 < t.cx < 1045 and t.h >= 22:
                card = find_card(t.text)
                if card:
                    cards.append((t, card))
        if not cards:
            return self.on_unknown(page)
        rate = self.hp / max(self.max_hp, 1)
        lose = re.search("献祭|移除|删除|销毁|丢弃|舍弃", title)
        rank = sorted(cards, key=lambda c: score_card(c[1], [n for n in self.deck if n != c[1].name], rate)
                      + (100 if c[1].summon and lose else 0))
        t, card = rank[0] if lose else rank[-1]
        if gem:
            t, card = cards[pick_socket([c[1] for c in cards], gem, self.deck, rate)]
        # 点牌面下部；点图标会变成放大查看。第二排只露出上半截，改点牌名
        self.tap(t.cx, t.cy + 205 if t.cy + 205 < 570 else t.cy, 0.6)
        button = self.deck_button(page)
        self.tap(button.cx, button.cy, 1.5)
        if self.is_deck_pick(self.look()):
            return self.on_unknown(page)
        if lose:
            if card.name in self.deck:
                self.deck.remove(card.name)
        elif not gem:
            self.deck.append(card.name)
        logger.info(f"古迹寻宝：{title}，选了「{card.name}」")

    # ---- 选宝石（第二章开始有） ----

    @staticmethod
    def is_gem(page):
        return page.find("宝石", (400, 165, 480, 75)) and page.find("^放弃$")

    def on_gem(self, page):
        names = [t for t in page.texts if 270 < t.cy < 315 and 300 < t.cx < 960 and len(t.text) >= 2]
        if not names:
            return self.on_unknown(page)
        gems = [(n.text + "".join(t.text for t in sorted(page.texts, key=lambda t: t.cy)
                                  if 420 < t.cy < 485 and abs(t.cx - n.cx) < 85), n) for n in names]
        text, best = max(gems, key=lambda g: score_gem(g[0]))
        self.save(page.image, "宝石")
        logger.info(f"古迹寻宝：宝石选「{best.text}」（{'、'.join(g[0] for g in gems)}）")
        self.tap(best.cx, best.cy + 70, 1.8)

    # ---- 事件 ----

    # 越靠前越优先；(文字, 分数, 需要的牌颜色)
    EVENT_SCORES = (
        ("抽牌数", 95), ("凝视", 85), ("复制", 85), ("鼓起勇气", 80), ("气血上限", 72), ("伤害", 65),
        ("恢复|治疗|气血", 60), ("获得|发现|打开|查看|靠近", 50), ("小心", 40), ("打碎", 20), ("离开|放弃|绕过|无视", 5),
    )
    COLORS = {"白": ("贪婪", "小贪婪"), "黄": ("火椒", "龙葵", "辛香料")}

    @staticmethod
    def is_event(page):
        # 标题是艺术字，有时认不出，用中间的选项按钮位置兜底
        if not page.find("第.章", (140, 40, 240, 50)):      # 事件盖在地图上，左上角还看得到关名
            return False
        return page.find("触发事件") or (page.find(".", (650, 280, 340, 60)) and page.find(".", (400, 175, 480, 45))
                                     and not GujiBot.lit(page.image))

    def on_event(self, page):
        options = [t for t in page.texts if 650 < t.cx < 990 and 285 < t.cy < 545 and len(t.text) >= 2]
        if not options:
            return self.on_unknown(page)

        def value(t):
            for color, names in self.COLORS.items():
                if f"{color}卡" in t.text and not any(n in self.deck for n in names):
                    return 0
            return next((score for word, score in self.EVENT_SCORES if re.search(word, t.text)), 30)

        story = "".join(t.text for t in page.texts if 175 < t.cy < 245 and 200 < t.cx < 1080)
        fresh = [t for t in options if (story, t.text) not in self.event_tried]
        if not fresh:
            close = (966, 131)
            logger.warning(f"古迹寻宝：事件「{story}」选项都点过了，关掉")
            self.tap(*close, 1.5)
            return self.on_unknown(page)
        choice = max(fresh, key=value)
        self.event_tried.add((story, choice.text))
        self.save(page.image, "事件")
        logger.info(f"古迹寻宝：事件「{story}」选「{choice.text}」，全部选项：{'、'.join(t.text for t in options)}")
        self.tap(choice.cx, choice.cy, 1.8)

    # ---- 事件后的旁白，点一下才消失 ----

    @staticmethod
    def is_story(page):
        text = page.find("[\u4e00-\u9fff]{4}", (380, 625, 520, 60))
        return text and text.w > 150 and page.find("第.章", (140, 40, 240, 50)) and not GujiBot.lit(page.image)

    def on_story(self, page):
        text = page.find("[\u4e00-\u9fff]{4}", (380, 625, 520, 60)).text
        logger.info(f"古迹寻宝：{text}")
        if "失去" in text or "增加" in text or "获得" in text:
            self.event_tried.clear()
        self.tap(640, 560, 1.2)

    # ---- 首领前的对话 ----

    @staticmethod
    def is_boss_ask(page):
        return page.find("立即战斗") and page.find("休整再来")

    def on_boss_ask(self, page):
        # 首领格排在最后才点，走到这里别的格子都走完了，不用再休整
        self.boss = True
        button = page.find("立即战斗")
        logger.info(f"古迹寻宝：挑战首领，气血 {self.hp}/{self.max_hp}")
        self.tap(button.cx, button.cy, 3)

    # ---- 确认框 ----

    @staticmethod
    def is_confirm(page):
        return page.find("^确定$") and page.find(r"^取消([(（]\d+[)）])?$")     # 有的取消按钮带倒计时

    def on_confirm(self, page):
        # 只看弹窗里的字：战斗界面右边就有「结束回合」按钮
        if page.find("结束回合|确定要结束", (320, 180, 640, 250)):
            button = page.find("^确定$")
            self.tap(button.cx, button.cy, 1.5)
            return
        if page.find("宝箱未开启"):           # 撤离时宝箱格还没显出来：先回去开，真找不到才走
            self.unopened += 1
            button = page.find("^取消" if self.unopened <= 2 else "^确定$")
            self.tap(button.cx, button.cy, 1.5)
            return
        if page.find("放弃本次奖励"):         # 中途接手时停在这里：先退回去，重新比一遍价值
            button = page.find("^取消")
            self.tap(button.cx, button.cy, 1.5)
            return
        # 其他一概不答应：整点会弹「企鹅蹦蹦跳」之类的活动邀请，点确定就被带走了
        text = "".join(t.text for t in page.texts if 320 < t.cx < 960 and 180 < t.cy < 430)
        self.refused += 1
        if self.refused > 5:            # 一直弹：别没完没了地取消，截图停下
            self.on_unknown(page)
            return
        logger.info(f"古迹寻宝：不认识的确认框，点取消：{text}")
        self.save(page.image, "确认框")
        button = page.find("^取消")
        self.tap(button.cx, button.cy, 1.5)

    # ---- 活动首页、关卡介绍 ----

    @staticmethod
    def is_list(page):
        return page.find("第一章", (60, 140, 200, 80)) and page.find("获得星星|召唤灵卡|剩余")

    def read_stages(self, page):
        """返回 [(关名, x, 星数, 状态)]，从左到右；状态是「已通关」「未解锁」或空。"""
        stages = []
        for t in page.texts:
            if 365 < t.cy < 415 and re.fullmatch("第[一二三四五六七八]关", t.text):
                state = "已通关" if page.find("已通关", (t.cx - 100, 430, 200, 130)) else \
                    "未解锁" if page.find("解锁|开启", (t.cx - 110, 505, 220, 45)) else ""
                stages.append((t.text, t.cx, count_stars(page.image, t.cx, 432), state))
        return sorted(stages, key=lambda s: s[1])

    def on_list(self, page):
        """挑第一个还没打完的关；都打完或都打不了就结束。"""
        if self.param.get("claim", True) and self.claim_stars(page):
            return None
        if self.param.get("strengthen", True) and not self.strengthened:
            self.strengthened = True
            if page.find("^强化$", (985, 630, 75, 40)):
                self.tap(1019, 620, 1.5)
                return self.strengthen()
        chapters = [t for t in page.texts if t.cx < 260 and re.fullmatch("第[一二三四五六]章", t.text)]
        for chapter in sorted(chapters, key=lambda t: t.cy):
            if chapter.text in self.closed:
                continue
            if page.find("开启|解锁", (60, chapter.cy, 200, 55)):
                self.closed.add(chapter.text)
                continue
            self.tap(chapter.cx, chapter.cy, 1.5)
            page = self.look()
            stages = self.read_stages(page)
            for _ in range(3):          # 列表可能停在右边，滑回第一关
                if stages and stages[0][0] == "第一关":
                    break
                self.controller.post_swipe(480, 300, 1100, 300, 500).wait()
                self.sleep(1.2)
                page = self.look()
                stages = self.read_stages(page)
            if not stages:
                return self.on_unknown(page)
            logger.info(f"古迹寻宝：{chapter.text} " + "、".join(
                f"{name}{stars}星{state}" for name, _, stars, state in stages))
            for name, x, stars, state in stages:
                if state == "未解锁":
                    break
                if state == "已通关" and (stars >= 3 or not self.param.get("full_star", True)):
                    continue
                return self.enter_stage(chapter.text, name, x)
            self.closed.add(chapter.text)
        logger.info("古迹寻宝：能打的关都打完了")
        return False

    # ---- 星星奖励 ----

    STAR_REWARDS = ((4, 327), (8, 424), (12, 520), (16, 617), (20, 715), (24, 812), (30, 907))

    def claim_stars(self, page):
        """集够星星就领奖，一次点一个；返回 True 表示点了，要重新看画面。"""
        stars = sum(int(m.group(1)) for t in page.texts if 60 < t.cx < 250 and 190 < t.cy < 420
                    for m in [re.search(r"(\d+)/\d+", t.text)] if m)
        for need, x in self.STAR_REWARDS:
            if stars < need or need in self.claimed:
                continue
            self.claimed.add(need)
            area = page.image[590:636, x - 24:x + 24].astype(np.int16)
            green = (area[..., 1] > area[..., 2] + 50) & (area[..., 1] > area[..., 0] + 50)
            if green.sum() > 250:       # 打了绿勾，领过了
                continue
            logger.info(f"古迹寻宝：领取 {need} 星奖励")
            self.tap(x, 612, 1.8)
            return True
        return False

    # ---- 强化 ----

    @staticmethod
    def number(text):
        return int(re.sub(r"\D", "", text) or 0)

    # 先点哪个：模拟整关对比过，护盾每回合都生效，最划算；气血、力量其次；
    # 魔法多一点用处不大，手牌一般先用完。第二章解锁后才有后面三项
    STRENGTHEN = {"护盾": 0, "气血": 1, "力量": 1, "魔法值": 2, "经验": 3, "唤灵亭": 4}

    def strengthen(self):
        """把古币换成强化。古币没有别的用处，游戏里随时能重置、全额返还。"""
        for _ in range(20):
            page = self.look()
            first = page.find("^气血$", (300, 200, 100, 150))
            coins = first and page.find(r"^\d[\d,.]*$", (870, first.cy - 85, 90, 55))
            if not coins:
                return self.on_unknown(page)
            left, rows = self.number(coins.text), []
            for t in page.texts:
                rank = self.STRENGTHEN.get(t.text)
                if rank is None or not 300 < t.cx < 400:
                    continue
                price = page.find(r"^\d{4,6}$", (770, t.cy - 18, 80, 36))      # 满级就没有价格
                if t.text == "护盾":
                    effect = page.find(r"护盾\+\d+", (430, t.cy - 18, 220, 36))
                    bought = effect and not (price and self.number(price.text) == 3000)
                    self.guard = self.number(effect.text) if bought else 0
                if price and self.number(price.text) <= left:
                    rows.append((rank, self.number(price.text), t.text != "气血", t.text, t.cy))
            if not rows:
                break
            _, price, _, name, y = min(rows)
            self.tap(970, y, 1.2)
            after = self.look().find(r"^\d[\d,.]*$", (870, first.cy - 85, 90, 55))
            if not after or self.number(after.text) >= left:
                logger.warning(f"古迹寻宝：强化「{name}」没点上")
                break
            logger.info(f"古迹寻宝：强化「{name}」花 {price} 古币，剩 {after.text}")
        logger.info(f"古迹寻宝：每回合自带护盾 {self.guard}")
        self.tap(1048, coins.cy - 30, 1.5)

    def enter_stage(self, chapter, name, x):
        stage = chapter + name
        limit = int(self.param.get("tries", 3))
        if self.stage_runs.get(stage, 0) >= limit:
            logger.warning(f"古迹寻宝：{stage} 打了 {limit} 次还没过，停下")
            return False
        self.tap(x, 260, 2)
        for _ in range(4):          # 介绍页弹出来有快有慢
            page = self.look()
            if not self.is_list(page) or self.is_intro(page):
                break
            self.sleep(0.8)
        if self.is_intro(page) or self.is_map(page):
            self.stage = stage
            if not page.find("继续挑战"):
                self.stage_runs[stage] = self.stage_runs.get(stage, 0) + 1
            logger.info(f"古迹寻宝：进入 {stage}（第 {self.stage_runs.get(stage, 1)} 次）")
            return None
        logger.info(f"古迹寻宝：{stage} 还没解锁")
        self.closed.add(chapter)
        return None

    @staticmethod
    def is_intro(page):
        return page.find("开始战斗|继续挑战") and page.find("击败.*敌人")

    def on_intro(self, page):
        self.unopened = self.refused = 0
        if not page.find("继续挑战"):
            self.reset_stage()
        text = "".join(t.text for t in page.texts if 560 < t.x < 1000 and 130 < t.y < 260)
        limit = re.search(r"打出(\d+)张牌", text)
        self.card_limit = int(limit.group(1)) if limit else 99
        button = page.find("开始战斗|继续挑战")      # 打到一半的关是「重新挑战 / 继续挑战」
        self.tap(button.cx, button.cy, 4)

    # ---- 地图 ----

    @staticmethod
    def lit(image):
        """左下「卡组」按钮是亮黄色才说明没有弹窗盖着。"""
        return image[646:676, 215:300, 2].mean() > 190

    @staticmethod
    def is_map(page):
        return page.find("\\d+/\\d+", (140, 90, 280, 40)) and page.find("包裹|逃跑|撤离", (900, 640, 220, 50)) \
            and GujiBot.lit(page.image)

    def read_hp(self, page, roi):
        found = page.find(r"\d+/\d+", roi)
        if found:
            now, top = re.search(r"(\d+)/(\d+)", found.text).groups()
            if 0 < int(top) < 5000 and int(now) <= int(top):
                self.hp, self.max_hp = int(now), int(top)

    # 中途接手时看不到关卡介绍，用这张表补上首领的出牌限制
    BOSS_LIMIT = 6      # 首领自己站到前排后，每回合最多出几张牌；前排还有小怪时不限

    def on_map(self, page):
        self.reset_battle()
        self.boss, self.losses = False, 0
        title = page.find("第.章.*第.关", (140, 40, 260, 50))
        if title:
            self.stage = title.text.replace(" ", "")
        self.read_hp(page, (900, 40, 120, 40))
        tiles = [t for t in find_tiles(page.image) if not t[3]] or find_covered(page.image)
        progress = page.find(r"\d+/\d+", (140, 90, 280, 40))
        logger.debug(f"古迹寻宝：地图 {progress.text if progress else ''} 气血 {self.hp}/{self.max_hp} {tiles}")
        self.sleep(1)
        leave = page.find("撤离", (900, 640, 120, 50))      # 首领打倒后「逃跑」变成「撤离」
        if leave and all(t[0] == "首领" for t in tiles):
            logger.info(f"古迹寻宝：首领已打倒，剩 {self.hp}/{self.max_hp} 气血，撤离结算")
            self.tap(leave.cx, leave.cy - 30, 2.5)
            return
        done = re.search(r"\d+/\d+", progress.text).group() if progress else ""
        if self.heading:        # 人已经走过去了，战斗、事件还没弹出来：这时点别的格子会卡死
            hx, hy, before, since = self.heading
            if before == done and time.time() - since < 8 \
                    and not any(abs(t[1] - hx) < 30 and abs(t[2] - hy) < 30 for t in tiles):
                return
            self.heading = None
        tiles = self.choose_tile(tiles)
        self.no_tiles = 0 if tiles else self.no_tiles + 1
        if 0 < self.no_tiles < 5:           # 地图刚淡进来，格子还没显出来
            return
        if not tiles or self.tried.get((tiles[0], tiles[1] // 20, tiles[2] // 20), 0) >= 3:
            if self.rescued >= 3:
                raise Stop("地图上点不动了，已停下")
            self.rescued += 1
            logger.warning("古迹寻宝：地图卡住了，关掉再继续挑战")
            self.tried = {}
            if self.rescued == 2:
                self.blocked = True         # 提示一闪而过没看到，也按场景不对处理
                return self.leave()
            self.tap(1145, 67, 2.5)         # 只是收起来，进度还在
            return
        kind, x, y, _ = tiles
        self.heading = (x, y, done, time.time())
        logger.info(f"古迹寻宝：{progress.text if progress else ''} 气血 {self.hp}/{self.max_hp}，去「{kind}」")
        self.tried[(kind, x // 20, y // 20)] = self.tried.get((kind, x // 20, y // 20), 0) + 1
        self.tap(x, y, 0.6)
        for _ in range(4):
            if any("无法发起" in t.text for t in self.ocr(self.shot(), (440, 335, 400, 60))):
                logger.warning("古迹寻宝：当前场景不能战斗，退出去换个地方")
                self.blocked = True
                return self.leave()
            self.sleep(0.45)

    def choose_tile(self, tiles):
        """奖励、事件先走；血少先休息，血多先打怪，把休息留到需要时。"""
        rate = self.hp / max(self.max_hp, 1)
        order = {"奖励": 0, "事件": 1, "怪物": 2, "休息": 1.5 if rate <= 0.75 else 3, "首领": 9}
        tiles = [t for t in tiles if self.tried.get((t[0], t[1] // 20, t[2] // 20), 0) < 4]
        return min(tiles, key=lambda t: order[t[0]]) if tiles else None

    # ---- 战斗 ----

    @staticmethod
    def is_battle(page):
        return page.find("可用魔法", (1170, 630, 110, 60)) or page.find("结束回合", (1170, 500, 110, 70))

    def read_hand(self, image):
        """返回 (手牌列表, 收起时最右边那张牌的横坐标)。只认牌名那一条，整块识别要慢 5 倍。"""
        texts = self.ocr(image, (0, 508, 1185, 48))       # 龙葵叠多了有 7 张牌，铺满整行
        titles = [t for t in texts if t.h >= 18 and t.cy <= 545 and re.search("[\u4e00-\u9fff]{2}", t.text)
                  and self.on_card(image, t)]
        hand = []
        for title in sorted(titles, key=lambda t: t.cx):
            name = re.sub("^免?费", "", title.text)       # 「免费」标签会和牌名连成一串
            if len(re.findall("[\u4e00-\u9fff]", name)) < 2:
                continue
            card = find_card(name)
            if card is None:
                text = self.read_body(image, title.cx)
                if len(re.findall("[\u4e00-\u9fff]", text)) < 4:
                    continue        # 下面没有说明文字：是角色名字之类，不是牌
                # 效果看不懂也要算一张牌，不然手里只剩它时会以为没牌，一直等
                card = make_card(name, text)
            cost = read_cost(image, title.cx, title.cy)
            if cost is not None and cost != card.cost:
                card = replace(card, cost=cost)
            if name != title.text or any("免费" in t.text for t in texts if -95 < t.cx - title.cx < 0):
                card = replace(card, free=True)
            hand.append(HandCard(card, title.cx, title.cy + 70))
        if self.free_card and not any(h.card.free for h in hand):
            for h in reversed(hand):        # 「免费」两个字很小，常认不出；新牌在最右边
                if h.card.name == self.free_card:
                    h.card = replace(h.card, free=True)
                    break
        if hand:
            return hand, None
        return [], find_folded(image)

    @staticmethod
    def on_card(image, title):
        """牌名底色是亮的；角色名、聊天文字的底色是暗的。"""
        area = image[title.cy - 12:title.cy + 12, max(0, title.cx - 55):title.cx + 55]
        return area.size and float(np.median(area)) > 130

    def read_body(self, image, x):
        """读一张牌的效果文字。"""
        texts = self.ocr(image, (max(0, int(x) - 72), 618, 144, 76))
        return join_lines(texts)

    def read_enemies(self, image):
        """返回 [(x, 血量比例, 伤害, 名字)]。"""
        bars = find_bars(image)
        if not bars:
            return []
        if len(bars) > self.MAX_FRONT:      # 弹窗动画，不是血条；一个个去认要白花十几秒
            return [(x, rate, 0, "") for x, _, rate in bars]
        top, low = min(b[1] for b in bars) + 112, max(b[1] for b in bars) + 180
        left, right = bars[0][0] - 65, bars[-1][0] + 65
        texts = self.ocr(image, (left, top, right - left, min(low, 500) - top))
        enemies = []
        for x, y, rate in bars:
            name = next((t.text for t in texts if abs(t.cx - x) < 45 and 130 < t.cy - y < 175
                         and re.search("[\u4e00-\u9fff]{2}", t.text)), "")
            if not name and has_name(image, x, y):      # 「僵尸」整场都认不出来，放大了再认
                big = image[y + 136:y + 172, x - 50:x + 50]
                big = np.repeat(np.repeat(big, 2, axis=0), 2, axis=1).copy()
                name = next((t.text for t in self.ocr(big) if re.search("[\u4e00-\u9fff]{2}", t.text)), "怪")
            crop = image[y + 119:y + 145, x - 36:x + 36]
            attack = 0
            if crop.shape == (26, 72, 3):
                icon = crop[4:22, 2:30].astype(np.int16)
                blue = int(((icon[..., 0] - icon[..., 2]) > 40).sum())
                orange = int(((icon[..., 2] - icon[..., 0]) > 60).sum())
                if orange >= blue:           # 橙色剑是要打人，蓝色盾是给自己加盾
                    number = next((re.search(r"\d{2,3}", t.text) for t in texts
                                   if abs(t.cx - x) < 35 and 115 < t.cy - y < 146
                                   and re.search(r"\d{2,3}", t.text)), None)
                    if not number:           # 太小没认出来，放大再认
                        big = np.repeat(np.repeat(crop[:, 26:], 4, axis=0), 4, axis=1).copy()
                        number = re.search(r"\d{2,3}", "".join(t.text for t in self.ocr(big)))
                    attack = int(number.group()) if number else self.usual_hit
                    if attack > self.max_hp * 0.6:      # 边上的花纹被多认成一位
                        attack //= 10
            enemies.append((x, max(rate, 0.03), attack, name))
        # 首领总是单独出来；一排小怪里只有一只上百，是剑的图标被认成了 1
        low = [e[2] for e in enemies if 0 < e[2] < 100]
        return [(x, rate, attack % 100 if low and 100 <= attack < 200 else attack, name)
                for x, rate, attack, name in enemies]

    def learn_enemy(self, enemies):
        """用上一张攻击牌打掉的比例反推敌人血量上限。"""
        if not self.pending:
            return
        damage, before = self.pending
        self.pending = None
        for x, rate, _, name in before:
            now = next((e for e in enemies if abs(e[0] - x) < 12 and e[3] == name), None)
            if now and rate - now[1] > 0.08 and now[1] > 0.04:
                guess = damage / (rate - now[1])
                old = self.enemy_max.get(name)
                self.enemy_max[name] = guess if old is None else (old + guess) / 2

    def on_battle(self, page):
        if page.find("取消托管"):
            button = page.find("取消托管")
            self.tap(button.cx, button.cy, 1)
            return
        if page.find("^1倍速$", (200, 50, 120, 45)):
            self.tap(258, 45, 0.3)      # 点一下变成 2 倍速，游戏会记住
        self.fast = bool(page.find("^[12]倍速$", (200, 50, 120, 45)))
        self.read_hp(page, (1060, 15, 120, 40))
        self.rescued = 0
        if time.time() - self.battle_seen > 5:      # 刚进战斗，重新计时
            self.last_play = time.time()
        image, misses = page.image, 0
        self.seen = None
        while misses < 3:
            self.battle_seen = time.time()
            self.check()
            if self.seen:
                image, hand, folded = self.seen
                self.seen = None
            else:
                hand, folded = self.read_hand(image)
            if folded:
                misses += 1
                self.tap(folded, 620, 0.8)
            elif not hand:
                # 牌出完了、敌人行动、过场或弹窗：几次都没有就交回总循环重新看
                misses += 1
                self.blank += 1
                self.sleep(0.5)
                # 光看时间不够：电脑卡一下就会误判，还要连着多次都没认出来
                if self.blank >= 10 and time.time() - self.last_play > 15 and self.can_end(image):
                    self.save(image, "没认出手牌")
                    self.last_play, self.blank = time.time(), 0
                    self.unread += 1
                    if self.unread % 2:         # 可能是手牌收着没看出来，先点开看看
                        logger.warning("古迹寻宝：很久没认出手牌，点开手牌再看")
                        self.tap(1080, 620, 1)
                    else:
                        logger.warning("古迹寻宝：很久没认出手牌，先结束这回合")
                        self.tap(1235, 505, 1.2)
                    return
            else:
                misses = self.blank = self.unread = 0
                self.last_play = time.time()
                self.sleep(0.12)
                again = self.shot()
                moved = np.abs(again[510:695, 20:1180].astype(np.int16) - image[510:695, 20:1180])
                if moved.mean() < 6:        # 牌停稳了才出，不然会点偏
                    if not self.play(again, hand) or self.bad_cards:
                        return      # 回总循环重新看画面：可能弹出了确认框
                else:
                    image = again
                    continue
            image = None if self.seen else self.shot()

    def can_end(self, image):
        """轮到自己出牌：右下角还有魔法数字。"""
        return self.read_round(image)[1] is not None

    def read_round(self, image):
        """返回 (回合数, 可用魔法)，读不到的为 None。"""
        texts = self.ocr(image, (600, 10, 80, 55))
        turn = next((int(t.text) for t in texts if t.text.isdigit()), None)
        texts = self.ocr(image, (1190, 580, 80, 70))
        mana = next((int(t.text[0]) for t in texts if t.text[:1].isdigit()), None)
        return turn, mana

    MAX_FRONT = 6       # 前排最多站这么多（实测最多 5 只）

    def play(self, image, hand):
        turn, mana = self.read_round(image)
        self.read_hp(Page(image, self.ocr(image, (1060, 15, 120, 40))), (1060, 15, 120, 40))
        # 牌打光了游戏会自动结束回合，没点过按钮；这时魔法会一下子多出来
        # 回合数认得清、又没变的话不算，龙鳞一张就能加好几点魔法
        ended = self.ended or (turn != self.round and mana is not None and mana - self.mana >= 2)
        current = next_round(self.round, turn, self.round_seen, ended, mana)
        if current != self.round:
            self.round, self.ended = current, False
            self.cleared = False
            self.free_card = ""
            self.last, self.mult, self.played, self.shield = None, 0, 0, self.guard
            self.bad_cards = set()
        self.round_seen = turn
        if self.last is None and mana is None:
            self.mana = 3
        elif mana is not None:
            self.mana = mana
        mana = self.mana             # 剩 0 点时数字变样，认不出，用上次的数减去花掉的
        if self.last is None:
            self.resume_chain(image)
        enemies = self.read_enemies(image)
        for _ in range(4):
            if len(enemies) > self.MAX_FRONT:
                return False        # 仗打完了，弹出来的宝箱动画被当成血条；这时点牌会点开包裹里的东西
            # 前排刚清空，要等后排走上来；刚打倒的敌人血条还在、名字没了，也再等等
            if enemies and all(e[3] or e[0] < 540 for e in enemies):
                break
            if not enemies and self.cleared:        # 等过一次了，这回合后排不会上来
                break
            self.sleep(0.4)
            enemies = self.read_enemies(self.shot())
        enemies = [e for e in enemies if e[3] or e[0] < 540]     # 最左边的名字被手牌挡住，本来就读不到
        if len(enemies) > self.MAX_FRONT:
            return False
        self.cleared = not enemies
        self.boss_out = len(enemies) == 1 and (enemies[0][2] >= 100 or self.boss_out)
        if len(enemies) == 1:
            self.read_limit(image)
        if self.boss_out:
            self.boss = True            # 中途接手时不知道在打首领，这里补上
            enemies = [(x, rate, attack, "首领") for x, rate, attack, _ in enemies]     # 和小怪同名，血量差很多
        self.learn_enemy(enemies)
        hits = [e[2] for e in enemies if e[2]]
        if hits:
            self.usual_hit = max(hits)
        self.update_buff(image, hand)
        battle = Battle(
            hp=self.hp, max_hp=self.max_hp, mana=mana, buff=self.buff,
            shield=self.shield, last=self.last, mult=self.mult, played=self.played,
            limit=min(self.card_limit, self.BOSS_LIMIT) if self.boss_out else 99, round=max(self.round, 1), boar=self.boar,
            # 前排已经空了就只剩出盾可做，按补上来一排（两三只）算
            behind=0 if self.boss else self.usual_hit * (1.2 if enemies else 2.5),
            enemies=[Enemy(rate * self.enemy_max.get(name, 1200), attack)
                     for x, rate, attack, name in enemies])
        usable = [h for h in hand if (h.card.name, h.x // 30) not in self.bad_cards]
        path, score = Planner(battle).best([h.card for h in usable])
        logger.debug(
            f"古迹寻宝：第{self.round}回合 魔法{mana} 增伤{self.buff}% 气血{self.hp} 盾{self.shield} "
            f"倍率{self.last}×{self.mult} 敌人{[(e[0], round(e[1], 2), e[2], e[3]) for e in enemies]} "
            f"手牌{[h.card.name for h in hand]} 打{[usable[i].card.name for i in path]} {score:.0f}")
        if not path:
            self.end_turn()
            return False
        self.play_card(usable[path[0]], enemies, sorted(h.card.name for h in hand))
        return True

    def end_turn(self):
        self.ended = True
        self.tap(1235, 505, 0.5)
        for _ in range(3):          # 还有牌时会问「确定要结束吗」。只看弹窗这一块，比整屏识别快
            box = Page(None, self.ocr(self.shot(), (320, 180, 640, 310)))
            button = box.find("^确定$")
            if button and box.find("结束回合|确定要结束"):
                self.tap(button.cx, button.cy, 0.6)
                return
            self.sleep(0.2)

    def read_limit(self, image):
        """首领自己站到前排后限制出牌数，屏幕上方写着「行动上限2/6」，常被公告挡住。"""
        text = "".join(t.text for t in self.ocr(image, (565, 112, 135, 44)))
        found = re.search(r"上限(\d+)/(\d+)", text)
        if found:
            self.played, self.card_limit = int(found.group(1)), int(found.group(2))
            self.boss_out = True

    def resume_chain(self, image):
        """中途接手时（刚启动、取消托管后），从屏幕上的「加倍×2 / 0→1」接上倍率。"""
        texts = self.ocr(image, (700, 410, 190, 90))
        rate = next((re.search(r"[xX×](\d)", t.text) for t in texts if re.search(r"[xX×]\d", t.text)), None)
        line = next((re.findall(r"\d", t.text) for t in texts if t.cy > 465 and re.search(r"\d", t.text)), None)
        if rate and any("万能" in t.text for t in texts):
            self.mult, self.last, self.played = int(rate.group(1)), WILD, max(self.played, 1)
        elif rate and line:
            self.mult, self.last = int(rate.group(1)), int(line[-1])
            self.played = max(self.played, len(line))

    def update_buff(self, image, hand):
        """牌面伤害 ÷ 原始伤害 ÷ 倍率 = 增伤，强化的力量加成也算在内。只读一张攻击牌。"""
        for h in hand:
            base = h.card.single or h.card.aoe
            if h.card.known and base:
                effect = parse_effect(self.read_body(image, h.x))
                shown = effect.get("single") or effect.get("aoe")
                if not shown:
                    continue
                rate = shown / base / chain(self.last, self.mult, h.card.cost)[1]
                if 0.95 <= rate <= 12:
                    self.buff = round((rate - 1) * 100)
                    return

    def play_card(self, item, enemies, names):
        self.tap(item.x, item.y, 0.35)
        button = None
        for _ in range(4):
            image = self.shot()
            button = next((t for t in self.ocr(image, (max(0, item.x - 140), 435, 280, 50)) if "出" in t.text and "牌" in t.text), None)
            if button:
                break
            self.sleep(0.2)
        if not button:
            self.bad_cards.add((item.card.name, item.x // 30))
            return
        self.tap(button.cx, button.cy, 0.5 if self.fast else 0.9)
        # 手牌变了才算打出去；魔法不够等情况牌还在原处。不比张数：有时打出后才读到之前漏掉的牌
        for _ in range(6):
            image = self.shot()
            hand, folded = self.read_hand(image)
            if sorted(h.card.name for h in hand) != names:
                break
            self.sleep(0.25 if self.fast else 0.4)
        else:
            self.bad_cards.add((item.card.name, item.x // 30))
            return
        self.seen = (image, hand, folded)       # 出牌前还会比一次画面，牌挪过位置就重新认
        self.bad_cards.clear()       # 局面变了，之前点不动的牌可以再试
        card = item.card
        self.last, self.mult = chain(self.last, self.mult, card.cost)
        self.played += 1
        self.mana = max(0, self.mana - (0 if card.free else max(card.cost, 0))) + card.mana * self.mult
        self.shield += card.shield * self.mult
        if card.free:
            self.free_card = ""
        if card.summon:
            self.boar = 5
        if card.attack:
            damage = (card.single or card.aoe) * self.mult * (1 + self.buff / 100)
            self.pending = (damage, enemies)
            self.cleared = False
            self.boar = max(0, self.boar - 1)
            self.sleep(0.4 if self.fast else 0.8)       # 等血条掉完


@AgentServer.custom_action("guji_xunbao")
class GujiXunbao(CustomAction):
    """古迹寻宝：从主界面或活动里任何一页开始，自动选关、探索、出牌、选牌、撤离。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        # 选项写在 attach 里：几个选项各写各的键，不会互相覆盖
        param = (context.get_node_data(argv.node_name) or {}).get("attach") or {}
        bot = GujiBot(context, param)
        try:
            return CustomAction.RunResult(success=bot.run())
        except Stop as reason:
            if not context.tasker.stopping:
                logger.error(f"古迹寻宝：{reason}")
            return CustomAction.RunResult(success=False)
        except Exception:
            logger.exception("古迹寻宝：运行出错")
            return CustomAction.RunResult(success=False)
